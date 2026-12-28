"""Offline listening classroom for Windows."""

import argparse
import json
import math
import mimetypes
import msvcrt
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import uuid
import wave
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

import numpy as np
from numpy._core import _multiarray_umath

from listening import ROOT, DOC_TYPES, attach_evidence, parse_questions, parse_guide, read_document, read_guide
from import_review import reconcile, regroup, transcript_candidates
from semantic import suggest

WEB = ROOT / "web"
RUNTIME = ROOT / "runtime"
FFMPEG = RUNTIME / "ffmpeg" / "ffmpeg.exe"
WHISPER = RUNTIME / "whisper" / "whisper-cli.exe"
WHISPER_AVX2 = RUNTIME / "whisper" / "whisper-avx2.exe"
MODEL = "../../runtime/models/ggml-tiny.en.bin"
DATA = ROOT / "lessons"
OFFLINE_PAGE = ROOT / "离线打开课堂.html"
AUDIO_TYPES = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wma", ".mp4", ".webm"}
KEY = r"[0-9a-f]{32}"
SAMPLE_ID = "20261128000000000000000000000001"
JOBS = {}
LOCK = threading.Lock()
WORKER = ThreadPoolExecutor(max_workers=1)
FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def save_lesson(folder, lesson):
    write_atomic(folder / "lesson.json", json.dumps(lesson, ensure_ascii=False, indent=2))


def write_atomic(destination, contents):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent,
                                     suffix=".tmp", delete=False) as file:
        temporary = Path(file.name)
    try:
        temporary.write_text(contents, encoding="utf-8")
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


def run(command, folder, timeout=600):
    result = subprocess.run([str(item) for item in command], cwd=folder, check=False,
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                            timeout=timeout, creationflags=FLAGS)
    if result.returncode:
        error = result.stderr.decode("utf-8", errors="replace").strip().splitlines()
        detail = error[-1][:300] if error else f"退出码 {result.returncode}"
        raise RuntimeError(f"{Path(command[0]).stem} 处理失败。{detail}")
    return result.stderr.decode("utf-8", errors="replace")


def mp3(folder, source, destination, start=None, end=None):
    command = [FFMPEG, "-nostdin", "-v", "error", "-y"]
    if start is not None:
        command.extend(["-ss", str(start)])
    command.extend(["-i", source, "-map", "0:a:0"])
    if end is not None:
        command.extend(["-t", str(round(end - start, 3))])
    command.extend(["-ac", "1", "-c:a", "libmp3lame", "-b:a", "64k", destination])
    run(command, folder)


def recognition(folder):
    features = getattr(_multiarray_umath, "__cpu_features__", {})
    optimized = WHISPER_AVX2.is_file() and all(
        features.get(feature, False) for feature in ("SSE42", "AVX", "AVX2", "FMA3", "F16C"))
    args = ["-m", MODEL, "-f", "speech.wav", "-l", "en", "-ng",
            "-t", str(min(8, os.cpu_count() or 4)), "-oj", "-of", "recognized",
            "-ml", "45", "-sow"]
    output = folder / "recognized.json"
    if optimized:
        try:
            run([WHISPER_AVX2, *args], folder, timeout=2400)
        except (OSError, RuntimeError):
            output.unlink(missing_ok=True)
            run([WHISPER, *args], folder, timeout=2400)
    else:
        run([WHISPER, *args], folder, timeout=2400)
    raw = json.loads(output.read_text(encoding="utf-8"))
    return [(segment["offsets"]["from"] / 1000, segment["offsets"]["to"] / 1000, segment["text"])
            for segment in raw["transcription"]]


def silence_ranges(folder):
    log = run([FFMPEG, "-nostdin", "-hide_banner", "-i", "speech.wav",
               "-af", "silencedetect=noise=-42dB:d=0.24", "-f", "null", "-"], folder)
    starts = re.findall(r"silence_start: ([\d.]+)", log)
    ends = re.findall(r"silence_end: ([\d.]+)", log)
    return [(float(start), float(end)) for start, end in zip(starts, ends)]


def audio_envelope(path):
    blocks = []
    with wave.open(str(path)) as wav:
        step = wav.getframerate() // 100
        while audio := wav.readframes(step * 1000):
            count = len(audio) // (step * 2) * step
            frames = np.frombuffer(audio, dtype="<i2", count=count).reshape(-1, step).astype(np.float32)
            blocks.append(np.log1p(np.sqrt(np.mean(frames ** 2, axis=1)) / 18))
    return np.concatenate(blocks)


def repeated_reading(envelope, end):
    """Verify a copied reading against the audio, then track matching speech in both copies."""
    anchor_end = int((end - 2) * 100)
    anchor_start = anchor_end - 500
    if anchor_start < 0 or anchor_end > len(envelope):
        return None
    anchor = envelope[anchor_start:anchor_end]
    centered = anchor - anchor.mean()
    energy = np.dot(centered, centered)
    if energy < 10:
        return None
    left = max(0, anchor_start - 13000)
    right = min(len(envelope), anchor_end + 13000)
    region = envelope[left:right]
    sums = np.r_[0, np.cumsum(region, dtype=np.float64)]
    squares = np.r_[0, np.cumsum(region ** 2, dtype=np.float64)]
    length = len(anchor)
    power = squares[length:] - squares[:-length] - (sums[length:] - sums[:-length]) ** 2 / length
    scores = np.correlate(region, centered, "valid") / np.sqrt(np.maximum(power, .01) * energy)
    offsets = left + np.arange(len(scores)) - anchor_start
    scores[np.abs(offsets) < 500] = -1
    best = int(np.argmax(scores))
    if scores[best] < .95:
        return None
    shift = int(offsets[best])
    sample_min = max(0, anchor_start - 11000, -shift)
    sample_max = min(anchor_end + 1500, len(envelope) - max(0, shift) - 69)
    matched = []
    for position in range(sample_min, sample_max, 25):
        first = envelope[position:position+70]
        second = envelope[position+shift:position+shift+70]
        if min(first.std(), second.std()) > .35 and np.corrcoef(first, second)[0, 1] > .90:
            matched.append(position)
    inside = [position for position in matched if anchor_start - 100 < position <= anchor_end]
    if not inside:
        return None
    lower, upper = inside[0], inside[-1]
    for position in reversed(matched):
        if 0 < lower - position <= 160:
            lower = position
    for position in matched:
        if 0 < position - upper <= 160:
            upper = position
    earlier = min(0, shift)
    if not 300 <= upper + 70 - lower < abs(shift):
        return None
    return (lower + earlier) / 100, (upper + 70 + earlier) / 100


def refine(points, silences, duration, envelope):
    last_end = 0
    for item in points:
        if item["start"] is None:
            continue
        start, end = item["start"], item["end"]
        repeated = repeated_reading(envelope, end) if item["official"] else None
        if repeated and repeated[0] >= last_end:
            start, end = repeated
            lead = [b for a, b in silences if a <= start <= b and b - start < 1 and b - a >= .45]
            tail = [a for a, b in silences if a <= end <= b and end - a < 1 and b - a >= .45]
            item["start"] = round(max(last_end, lead[0] - .13 if lead else start - .08), 2)
            item["end"] = round(min(duration, tail[-1] + .18 if tail else end + .08), 2)
            last_end = item["end"]
            continue
        candidates = [b for a, b in silences if a - 0.2 <= start <= b and b - start <= 2 and b < end - 1]
        if candidates:
            item["start"] = round(max(0, candidates[0] - 0.12), 2)
        tail = [a for a, b in silences if a <= end <= b + 0.4 and a >= end - 3
                and a > item["start"] + 1]
        if tail:
            item["end"] = round(min(duration, end, tail[-1] + 0.15), 2)
        last_end = item["end"]


def update_job(key, state, detail):
    with LOCK:
        JOBS[key] = {"state": state, "detail": detail}


def check_import(questions, points, expected, warnings):
    numbers = set(map(int, questions))
    missing = (expected | set(range(min(numbers), max(numbers) + 1))) - numbers
    if missing:
        warnings.append("试卷缺少题号 " + "、".join(map(str, sorted(missing))) + "，请核对原试卷并重新导入。")
    counts = [len(q["options"]) for q in questions.values() if q["options"]]
    common = max(set(counts), key=counts.count) if counts else 0
    for point in points:
        reasons = []
        if missing and point is points[0]:
            reasons.append("试卷题号与答案范围不完整。")
        for number in point["nums"]:
            question = questions[str(number)]
            letters = "".join(option[0] for option in question["options"])
            if common and (len(letters) < common or letters != "ABCD"[:len(letters)]):
                reasons.append(f"第 {number} 题选项可能缺失或重复。")
            if not question["answer"] or (letters and question["answer"] not in letters):
                reasons.append(f"第 {number} 题答案缺失或与选项不符。")
        if reasons:
            if point["method"] == "matched":
                point["method"] = "review"
            point["review_reason"] = point.get("review_reason", "") + "".join(reasons)


def process(key, inputs, title):
    folder = DATA / key
    try:
        update_job(key, "working", "正在读取试卷和答案解析。扫描 PDF 会逐页识别，请稍候…")
        paper = read_document(folder / inputs["paper"]["file"])
        questions, groups = parse_questions(paper)
        expected = set()
        def collect_guide(text, bold, numbers):
            candidates.extend(transcript_candidates(text, bold, numbers))
            expected.update(parse_guide(text, set(range(1, 101)))[1])
        prompts, candidates = {}, []
        texts, answers, notes, evidence = read_guide(
            folder / inputs["guide"]["file"], set(map(int, questions)), groups, prompts,
            progress=lambda page, total: update_job(key, "working", f"正在识别扫描版答案解析，第 {page}/{total} 页…"),
            candidate_reader=collect_guide,
        )
        for num, question in questions.items():
            question.update(answer=answers.get(int(num), ""), explanation=notes.get(int(num), ""))
            if not question["prompt"]:
                question["prompt"] = prompts.get(num, "")
        warnings = []
        if not answers:
            warnings.append("答案解析中未识别出题号与答案，请打开原文件核对。")
        update_job(key, "working", "正在转换听力音频…")
        run([FFMPEG, "-nostdin", "-v", "error", "-y", "-i", inputs["audio"]["file"],
             "-map", "0:a:0", "-t", "5401", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
             "speech.wav"], folder)
        with wave.open(str(folder / "speech.wav")) as wav:
            duration = wav.getnframes() / wav.getframerate()
        if not 0.5 <= duration <= 5400:
            raise ValueError("音频须介于 0.5 秒和 90 分钟之间。")
        mp3(folder, "speech.wav", "source.mp3")
        update_job(key, "working", "正在本机识别英语并匹配原文，长录音可能需要几分钟…")
        try:
            heard = recognition(folder)
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
            heard = []
            warnings.append("语音识别未完成。可以试听原录音并手动设置片段。")
        points = reconcile(questions, groups, texts, evidence, candidates, heard, duration)
        if heard:
            refine(points, silence_ranges(folder), duration, audio_envelope(folder / "speech.wav"))
        check_import(questions, points, expected, warnings)
        if any(point["method"] in {"review", "manual"} for point in points):
            update_job(key, "working", "正在本机查找可供试听的候选录音…")
            try:
                suggest(questions, points, heard)
            except Exception as error:
                warnings.append(f"语义辅助暂不可用，请手动试听。{type(error).__name__}")
        update_job(key, "working", "正在生成逐段播放音频…")
        for item in points:
            if item["start"] is not None:
                mp3(folder, "speech.wav", f"clip-{item['id']}.mp3", item["start"], item["end"])
        lesson = {"id": key, "title": title, "duration": round(duration, 3), "questions": questions,
                  "groups": points, "warnings": warnings,
                  "docs": {part: inputs[part] for part in ("paper", "guide")}}
        (folder / inputs["audio"]["file"]).unlink(missing_ok=True)
        if any(item["method"] in {"review", "manual"} for item in points):
            stage_lesson(folder, lesson)
            update_job(key, "review", "已保存草稿，请在教师后台试听校对。")
        else:
            activate_lesson(folder, lesson)
            update_job(key, "ready", "导入完成")
    except (ValueError, RuntimeError, OSError, KeyError, subprocess.TimeoutExpired) as error:
        update_job(key, "error", str(error)[:650] or "导入失败，请检查文件。")
    except Exception as error:
        update_job(key, "error", f"文件读取失败。{type(error).__name__}: {error}"[:650])
    finally:
        for temp in ("speech.wav", "recognized.json"):
            (folder / temp).unlink(missing_ok=True)


def load_lesson(key, include_evidence=True):
    folder = DATA / key
    path = folder / "lesson.json"
    if not path.is_file() and key == pending_lesson():
        path = folder / "draft.json"
    lesson = json.loads(path.read_text(encoding="utf-8"))
    if include_evidence and any("evidence" not in group for group in lesson["groups"]):
        # Older lessons already store the answer document. Recover annotations without recutting audio.
        guide = folder / "guide.docx"
        if guide.is_file():
            try:
                texts, _, _, evidence = read_guide(guide, set(map(int, lesson["questions"])))
            except (OSError, ValueError, KeyError, BadZipFile, ParseError):
                evidence = {}
            if evidence:
                attach_evidence(lesson["groups"], texts, evidence)
    return lesson


def pending_lesson():
    try:
        key = (DATA / "pending.txt").read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    if re.fullmatch(KEY, key) and (DATA / key / "draft.json").is_file():
        return key
    return None


def stage_lesson(folder, lesson):
    with lesson_publish_lock():
        previous = pending_lesson()
        lesson["draft"] = True
        write_atomic(folder / "draft.json", json.dumps(lesson, ensure_ascii=False, indent=2))
        write_atomic(DATA / "pending.txt", lesson["id"])
        if previous and previous != lesson["id"]:
            remove_draft(previous)


def remove_draft(key):
    folder = DATA / key
    if folder.resolve() == DATA.resolve() / key and (folder / "draft.json").is_file() and not (folder / "lesson.json").is_file():
        shutil.rmtree(folder, ignore_errors=True)


def accessible_lesson(key):
    return key in (current_lesson(), pending_lesson())


def publish_draft(key):
    with lesson_publish_lock():
        if key != pending_lesson():
            raise ValueError("草稿已被替换，请重新打开教师后台。")
        lesson = load_lesson(key)
        if any(item["method"] in {"review", "manual"} or item["start"] is None for item in lesson["groups"]):
            raise ValueError("请先试听确认或设置所有待校对的片段。")
        lesson.pop("draft", None)
        publish_lesson(DATA / key, lesson)
        return lesson


def save_edits(lesson):
    folder = DATA / lesson["id"]
    if lesson.get("draft"):
        write_atomic(folder / "draft.json", json.dumps(lesson, ensure_ascii=False, indent=2))
    else:
        save_lesson(folder, lesson)
        write_offline_page()


def current_lesson():
    try:
        key = (DATA / "current.txt").read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        key = ""
    if re.fullmatch(KEY, key) and (DATA / key / "lesson.json").is_file():
        return key
    # Existing portable copies may contain lessons from before current.txt was introduced.
    entries = [entry for entry in DATA.glob("*/lesson.json") if re.fullmatch(KEY, entry.parent.name)]
    if not entries:
        return None
    return max(entries, key=lambda entry: (entry.parent.name != SAMPLE_ID, entry.stat().st_mtime_ns)).parent.name


@contextmanager
def lesson_publish_lock():
    # The lock is also shared by the standalone and server import paths.
    with (DATA / "publish.lock").open("a+b") as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def remove_previous_lessons(key):
    data_root = DATA.resolve()
    removed = True
    for previous in DATA.iterdir():
        name = previous.name
        retired = re.fullmatch(rf"retired-({KEY})", name)
        active_copy = name != key and re.fullmatch(KEY, name) and (previous / "lesson.json").is_file()
        if not (retired or active_copy) or previous.resolve() != data_root / name:
            continue
        try:
            target = previous if retired else previous.rename(DATA / f"retired-{name}")
            shutil.rmtree(target)
        except OSError:
            removed = False
    return removed


def activate_lesson(folder, lesson):
    with lesson_publish_lock():
        publish_lesson(folder, lesson)


def publish_lesson(folder, lesson):
    previous = pending_lesson()
    save_lesson(folder, lesson)
    try:
        write_atomic(DATA / "current.txt", lesson["id"])
    except OSError:
        (folder / "lesson.json").unlink(missing_ok=True)
        raise
    (DATA / "pending.txt").unlink(missing_ok=True)
    if previous == lesson["id"]:
        (folder / "draft.json").unlink(missing_ok=True)
    elif previous:
        remove_draft(previous)
    if not remove_previous_lessons(lesson["id"]):
        lesson["warnings"].append("有旧课件文件仍被占用，请关闭旧课件页面后重新打开程序。")
    try:
        write_offline_page()
    except OSError:
        lesson["warnings"].append("离线网页尚未更新，请运行「打开离线课堂.bat」。")
    if lesson["warnings"]:
        save_lesson(folder, lesson)


class Handler(BaseHTTPRequestHandler):
    def end_headers(self):
        self.send_header("X-Listening-Classroom", "1")
        super().end_headers()

    protocol_version = "HTTP/1.1"

    def setup(self):
        self.request.settimeout(180)
        super().setup()

    def reply(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def serve_file(self, path, download=False):
        if not path.is_file():
            self.reply({"error": "文件不存在。"}, 404)
            return
        with path.open("rb") as stream:
            size = os.fstat(stream.fileno()).st_size
            start, end, status = 0, size - 1, 200
            if self.headers.get("Range"):
                parts = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers["Range"])
                if parts and parts[1]:
                    start, end = int(parts[1]), min(end, int(parts[2])) if parts[2] else end
                elif parts and parts[2]:
                    start = max(0, size - int(parts[2]))
                if not parts or (not parts[1] and not parts[2]) or start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status = 206
            self.send_response(status)
            self.send_header("Content-Type", mimetypes.guess_type(path.name)[0] or "application/octet-stream")
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Content-Type-Options", "nosniff")
            if download:
                self.send_header("Content-Disposition", f'attachment; filename="{path.name}"')
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            if self.command == "HEAD":
                return
            stream.seek(start)
            remaining = end - start + 1
            while remaining:
                chunk = stream.read(min(256 * 1024, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def route_path(self):
        return urlsplit(self.path).path

    def has_local_host(self):
        port = self.server.server_port
        return self.headers.get("Host") in {f"127.0.0.1:{port}", f"localhost:{port}"}

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        try:
            self.get_route()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except FileNotFoundError:
            self.reply({"error": "课件不存在。"}, 404)

    def get_route(self):
        if not self.has_local_host():
            self.reply({"error": "请使用本地地址打开此网页。"}, 403)
            return
        path = self.route_path()
        static = {"/": "index.html", "/styles.css": "styles.css", "/classroom.js": "classroom.js", "/favicon.svg": "favicon.svg"}
        if path in static:
            self.serve_file(WEB / static[path])
        elif path == "/api/lessons":
            key = current_lesson()
            lesson = load_lesson(key, include_evidence=False) if key else None
            self.reply([{"id": key, "title": lesson["title"], "count": len(lesson["questions"])}] if lesson else [])
        elif path == "/api/teacher":
            self.reply({"draft": pending_lesson(), "current": current_lesson()})
        elif match := re.fullmatch(f"/api/jobs/({KEY})", path):
            key = match[1]
            with LOCK:
                job = JOBS.get(key)
            self.reply(job or {"error": "任务不存在。"}, 200 if job else 404)
        elif match := re.fullmatch(f"/api/lessons/({KEY})", path):
            if not accessible_lesson(match[1]):
                raise FileNotFoundError
            self.reply(load_lesson(match[1]))
        elif match := re.fullmatch(f"/media/({KEY})/(source\\.mp3|clip-\\d+\\.mp3)", path):
            if not accessible_lesson(match[1]):
                raise FileNotFoundError
            self.serve_file(DATA / match[1] / match[2])
        elif match := re.fullmatch(f"/documents/({KEY})/(paper|guide)", path):
            if not accessible_lesson(match[1]):
                raise FileNotFoundError
            lesson = load_lesson(match[1])
            self.serve_file(DATA / match[1] / lesson["docs"][match[2]]["file"], download=True)
        else:
            self.reply({"error": "页面不存在。"}, 404)

    def valid_write(self):
        allowed_origin = f"http://{self.headers.get('Host')}"
        if (self.has_local_host() and self.headers.get("X-Listening-Classroom") == "1"
                and self.headers.get("Origin", allowed_origin) == allowed_origin):
            return True
        self.close_connection = True
        self.reply({"error": "只允许本地课堂网页提交文件。"}, 403)
        return False

    def content_size(self, limit):
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 < size <= limit:
            raise ValueError("文件为空或超过大小限制。")
        return size

    def read_json(self):
        return json.loads(self.rfile.read(self.content_size(64 * 1024)).decode("utf-8"))

    def do_PUT(self):
        if not self.valid_write():
            return
        match = re.fullmatch(f"/api/upload/({KEY})/(audio|paper|guide)", self.route_path())
        if not match:
            self.close_connection = True
            self.reply({"error": "上传地址不存在。"}, 404)
            return
        key, part = match.groups()
        temporary = None
        try:
            folder = DATA / key
            name = unquote(self.headers.get("X-File-Name", "")).replace("\\", "/").rsplit("/", 1)[-1]
            extension = Path(name).suffix.lower()
            extensions = AUDIO_TYPES if part == "audio" else DOC_TYPES
            if extension not in extensions:
                raise ValueError(f"文件格式不支持。可上传 {' / '.join(sorted(extensions))}。")
            remaining = self.content_size((180 if part == "audio" else 20) * 1024 * 1024)
            with LOCK:
                if key in JOBS or (folder / "lesson.json").exists():
                    raise ValueError("课件已经提交。")
                folder.mkdir(exist_ok=True)
            target = folder / (part + extension)
            temporary = folder / (part + "-" + uuid.uuid4().hex + ".part")
            with temporary.open("wb") as stream:
                while remaining:
                    chunk = self.rfile.read(min(256 * 1024, remaining))
                    if not chunk:
                        raise ValueError("文件上传中断，请重试。")
                    stream.write(chunk)
                    remaining -= len(chunk)
            temporary.replace(target)
            self.reply({"file": target.name, "name": name})
        except (ValueError, OSError) as error:
            self.close_connection = True
            if temporary is not None:
                temporary.unlink(missing_ok=True)
            self.reply({"error": str(error)}, 400)

    def do_POST(self):
        if not self.valid_write():
            return
        try:
            path = self.route_path()
            payload = self.read_json()
            if match := re.fullmatch(f"/api/jobs/({KEY})", path):
                self.submit(match[1], payload)
            elif match := re.fullmatch(f"/api/lessons/({KEY})/trim/(\\d+)", path):
                self.trim(match[1], int(match[2]), payload)
            elif match := re.fullmatch(f"/api/lessons/({KEY})/regroup", path):
                self.move_question(match[1], payload)
            elif match := re.fullmatch(f"/api/lessons/({KEY})/publish", path):
                self.reply(publish_draft(match[1]))
            else:
                self.reply({"error": "该操作不存在。"}, 404)
        except (ValueError, TypeError, KeyError, RuntimeError, OSError, subprocess.TimeoutExpired) as error:
            self.close_connection = True
            self.reply({"error": str(error)}, 400)

    def submit(self, key, payload):
        folder = DATA / key
        inputs = payload["inputs"]
        for part in ("audio", "paper", "guide"):
            entry = inputs[part]
            extension = Path(entry["file"]).suffix.lower()
            extensions = AUDIO_TYPES if part == "audio" else DOC_TYPES
            if entry["file"] != part + extension or extension not in extensions or not (folder / entry["file"]).is_file():
                raise ValueError("请先上传音频、试卷和答案解析。")
        title = str(payload.get("title", "")).strip()[:100] or Path(inputs["paper"]["name"]).stem
        with LOCK:
            if key in JOBS or (folder / "lesson.json").exists():
                raise ValueError("任务已经提交。")
            JOBS[key] = {"state": "working", "detail": "等待本机处理…"}
        WORKER.submit(process, key, inputs, title)
        self.reply({"id": key}, 202)

    def trim(self, key, passage, payload):
        folder = DATA / key
        with lesson_publish_lock():
            if not accessible_lesson(key):
                raise ValueError("该课件已被替换，请刷新课堂。")
            lesson = load_lesson(key)
            item = next((group for group in lesson["groups"] if group["id"] == passage), None)
            if item is None:
                raise ValueError("找不到录音片段。")
            start, end = round(float(payload["start"]), 2), round(float(payload["end"]), 2)
            if not (math.isfinite(start) and math.isfinite(end) and
                    0 <= start < end <= lesson["duration"] + 0.005 and end - start >= 0.49):
                raise ValueError("请填写有效的起止时间，片段至少 0.5 秒。")
            target = folder / f"clip-{passage}.mp3"
            if (start, end) != (item["start"], item["end"]) or not target.is_file():
                temp = f"trim-{passage}.mp3"
                mp3(folder, "source.mp3", temp, start, end)
                (folder / temp).replace(target)
                if not item.get("official"):
                    item["transcript"] = ""
            item.update(start=start, end=end, method="edited")
            item.pop("review_reason", None)
            save_edits(lesson)
        self.reply(lesson)

    def move_question(self, key, payload):
        number, target = payload["question"], payload["target"]
        if type(number) is not int or (target is not None and type(target) is not int):
            raise ValueError("请选择小题和录音片段。")
        with lesson_publish_lock():
            if not accessible_lesson(key):
                raise ValueError("该课件已被替换，请刷新课堂。")
            lesson = load_lesson(key)
            regroup(lesson, number, target)
            save_edits(lesson)
        self.reply(lesson)


class LocalClassroomServer(ThreadingHTTPServer):
    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def render_offline_page(lessons):
    encoded = json.dumps(lessons, ensure_ascii=False).replace("<", r"\u003c")
    html = (WEB / "index.html").read_text(encoding="utf-8")
    for asset in ("favicon.svg", "styles.css", "classroom.js"):
        html = html.replace(f'="/{asset}"', f'="web/{asset}"')
    html = html.replace('<a class="brand" href="/"', '<a class="brand" href="离线打开课堂.html"')
    return html.replace("</head>", f'<script type="application/json" id="offline-lessons">{encoded}</script>\n</head>')


def write_offline_page():
    key = current_lesson()
    write_atomic(OFFLINE_PAGE, render_offline_page([load_lesson(key)] if key else []))


def choose_import_files():
    # Windows file dialogs run independently from the browser and its proxy settings.
    script = """
        Add-Type -AssemblyName System.Windows.Forms
        [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
        $dialog = New-Object System.Windows.Forms.OpenFileDialog
        $result = @()
        foreach ($title in @('Choose audio', 'Choose question paper', 'Choose answer guide')) {
            $dialog.Title = $title
            $dialog.Filter = 'All supported files|*.mp3;*.wav;*.m4a;*.aac;*.flac;*.ogg;*.opus;*.wma;*.mp4;*.webm;*.docx;*.pdf;*.txt'
            if ($dialog.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) { exit 2 }
            $result += $dialog.FileName
        }
        ConvertTo-Json -InputObject $result -Compress
    """
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    selected = subprocess.run([str(powershell), "-NoProfile", "-STA", "-Command", script],
                              capture_output=True, encoding="utf-8", errors="replace")
    if selected.returncode == 2:
        return []
    selected.check_returncode()
    return json.loads(selected.stdout)


def import_offline(files):
    inputs = {}
    limits = {"audio": (AUDIO_TYPES, 180), "paper": (DOC_TYPES, 20), "guide": (DOC_TYPES, 20)}
    for (part, (extensions, limit)), filename in zip(limits.items(), files, strict=True):
        source = Path(filename)
        extension = source.suffix.lower()
        if extension not in extensions or not source.is_file() or not 0 < source.stat().st_size <= limit * 1024 * 1024:
            raise ValueError(f"文件类型或大小不符合要求：{source.name}")
        inputs[part] = {"file": part + extension, "name": source.name}
    key = uuid.uuid4().hex
    folder = DATA / key
    folder.mkdir()
    for part, filename in zip(inputs, files, strict=True):
        shutil.copyfile(filename, folder / inputs[part]["file"])
    print("正在本机识别并切分录音，长录音可能需要几分钟…", flush=True)
    process(key, inputs, Path(files[1]).stem)
    if JOBS[key]["state"] == "review":
        print("新课件已保存为草稿。请双击 Start.bat，打开「教师后台」试听校对。", flush=True)
        return "review"
    if JOBS[key]["state"] != "ready":
        raise RuntimeError(JOBS[key]["detail"])
    print(f"已导入 {Path(files[1]).stem}", flush=True)


def open_classroom(url):
    folders = [Path(os.environ[key]) for key in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")
               if os.environ.get(key)]
    profiles = Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()) / "ListeningClassroom" / "Browser"
    for executable, relative in (("msedge.exe", "Microsoft/Edge/Application"),
                                 ("chrome.exe", "Google/Chrome/Application")):
        candidates = [folder / relative / executable for folder in folders]
        found = shutil.which(executable)
        if found:
            candidates.append(Path(found))
        for browser in candidates:
            if not browser.is_file():
                continue
            profile = profiles / browser.stem
            try:
                subprocess.Popen([str(browser), f"--user-data-dir={profile}", "--no-proxy-server",
                                  "--disable-extensions", "--no-first-run", "--no-default-browser-check",
                                  "--new-window", url], creationflags=FLAGS)
                return True
            except OSError:
                continue
    return webbrowser.open(url)


def main():
    parser = argparse.ArgumentParser(description="英语听力课堂（本机离线）")
    parser.add_argument("--port", type=int, default=0, help="指定端口。默认自动使用空闲端口。")
    parser.add_argument("--no-browser", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--offline-page", action="store_true", help="更新已导入课件的本地 HTML。")
    mode.add_argument("--import-offline", nargs="*", metavar="FILE", help="从本地文件导入课件。")
    args = parser.parse_args()
    DATA.mkdir(exist_ok=True)
    if (DATA / "current.txt").is_file():
        with lesson_publish_lock():
            key = current_lesson()
            if key:
                remove_previous_lessons(key)
    if args.offline_page or args.import_offline is not None:
        if args.import_offline is not None:
            files = args.import_offline or choose_import_files()
            if not files:
                return
            if len(files) != 3:
                parser.error("--import-offline 需要依次提供音频、试卷和答案解析。")
            if import_offline(files) == "review":
                return
        write_offline_page()
        if not args.no_browser:
            os.startfile(OFFLINE_PAGE)
        return
    server = LocalClassroomServer(("127.0.0.1", args.port), Handler)
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"英语听力课堂  {url}\n保持此窗口开启。按 Ctrl+C 可结束。", flush=True)
    if not args.no_browser and not open_classroom(url):
        print("请把上方地址复制到 Edge 或 Chrome 打开。", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
