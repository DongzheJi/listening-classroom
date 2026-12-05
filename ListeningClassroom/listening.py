"""Read exam documents and locate each listening passage in time-coded speech."""

import re
import unicodedata
import zipfile
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from pathlib import Path
from xml.etree import ElementTree as ET

from pdf_documents import UNFORMATTED_SCAN, read_pdf

ROOT = Path(__file__).resolve().parent
DOC_TYPES = {".docx", ".pdf", ".txt"}
WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
QUESTION = re.compile(r"^\s*(\d{1,3})\s*[.．、)）]\s*(.*)")
CHOICE = re.compile(r"(?<![A-Za-z])([A-D])\s*[.．、)）]\s*")
PASSAGE = re.compile(r"^\s*(?:Text|Passage|Recording|Dialogue|Conversation|Material|原文|材料|录音|对话)\s*(?:第\s*)?(\d{1,3})(?!\d)", re.I)
RANGE = re.compile(r"听\s*第\s*(\d+)\s*段.*?回答\s*第?\s*([\d\s、，,至到～~—–-]+)\s*题")
SECTION = re.compile(r"^(?:第[一二三四五12345]\s*部分\s*[：: ]*)?\s*(?:英语\s*)?听\s*力(?:[（(：:\s]|$)|^(?:Part\s+[I1][.:\s]+)?Listening(?:\s*(?:[（(:：]|Comprehension|Test|$))", re.I)
NEXT_SECTION = re.compile(r"^(?:第[一二三四五12345]\s*部分\s*[：: ]*)?\s*(?:阅\s*读(?:理解)?|语言运用|完形填空|语法填空|写作)(?:[（(：:\s]|$)|^(?:Part\s+[IVX2-9]+[.:\s]+)?Reading(?:\s*[（(:：]|\s+Comprehension|\s*$)", re.I)
QUESTION_TAG = r"[（(]\s*(?:第\s*)?\d{1,3}(?:\s*[,，、-]\s*\d{1,3})*(?:\s*题)?\s*[)）]"
QUESTION_TAGS = re.compile(rf"{QUESTION_TAG}(?:\s*{QUESTION_TAG})*")


def read_word(path, include_bold=False):
    with zipfile.ZipFile(path) as archive:
        entry = archive.getinfo("word/document.xml")
        if entry.file_size > 12_000_000:
            raise ValueError("Word 正文超过可处理大小。")
        document = ET.fromstring(archive.read(entry))
    parts = []
    bold = bytearray() if include_bold else None
    for paragraph in document.iter(WORD_NS + "p"):
        for run in paragraph.iter(WORD_NS + "r"):
            formatting = run.find(f"{WORD_NS}rPr/{WORD_NS}b")
            strong = formatting is not None and formatting.get(WORD_NS + "val") not in {"0", "false", "off"}
            for item in run:
                if item.tag == WORD_NS + "t":
                    value = item.text or ""
                elif item.tag == WORD_NS + "tab":
                    value = " "
                elif item.tag in {WORD_NS + "br", WORD_NS + "cr"}:
                    value = "\n"
                else:
                    continue
                parts.append(value)
                if bold is not None:
                    bold.extend(bytes([strong]) * len(value))
        parts.append("\n")
        if bold is not None:
            bold.append(0)
    return "".join(parts), bold


def read_document(path):
    suffix = path.suffix.lower()
    if suffix == ".docx":
        return read_word(path)[0]
    if suffix == ".pdf":
        return read_pdf(path)[0]
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError("TXT 编码无法读取，请另存为 UTF-8。")


def listening_lines(text):
    lines = [line.strip().replace("\xa0", " ") for line in text.splitlines() if line.strip()]
    return lines[listening_section(lines)]


def listening_section(lines):
    start = next((i + 1 for i, line in enumerate(lines) if SECTION.match(line)), 0)
    stop = next((i for i in range(start, len(lines)) if NEXT_SECTION.match(lines[i])), len(lines))
    return slice(start, stop)


def parse_questions(text):
    questions = {}
    blocks = {}
    current = None
    for line in listening_lines(text):
        span = RANGE.search(line)
        if span:
            numbers = [int(n) for n in re.findall(r"\d+", span[2])]
            if len(numbers) == 2 and re.search(r"[至到～~—–-]", span[2]) and 0 <= numbers[1] - numbers[0] <= 50:
                numbers = list(range(numbers[0], numbers[1] + 1))
            blocks[int(span[1])] = numbers
            current = None
            continue
        match = QUESTION.match(line)
        if match:
            number = int(match[1])
            if number in questions:
                current = None
                continue
            current = [match[2]]
            questions[number] = current
        elif re.match(r"^(?:第[一二三四五两12]节|Section\s+[A-Z0-9]|听下面|注意[，,:：])", line, re.I):
            current = None
        elif current is not None:
            current.append(line)
    if not questions:
        raise ValueError("没有找到带题号的听力小题。请检查试卷，或上传包含题号和选项的听力部分。")
    if len(questions) > 100:
        raise ValueError("识别到超过 100 道小题，请仅上传听力部分。")

    output = {}
    groups = {}
    passage_by_number = {number: passage for passage, numbers in blocks.items() for number in numbers}
    reserved = set(blocks)
    next_passage = 1
    for number, lines in questions.items():
        raw = "\n".join(lines)
        options = list(CHOICE.finditer(raw))
        if options and options[0][1] == "A":
            prompt = raw[:options[0].start()].strip()
            choices = [
                f"{match[1]}. {raw[match.end():options[i+1].start() if i+1 < len(options) else len(raw)].strip()}"
                for i, match in enumerate(options)
            ]
        else:
            prompt, choices = raw, []
        passage = passage_by_number.get(number)
        if passage is None:
            while next_passage in reserved or next_passage in groups:
                next_passage += 1
            passage = next_passage
        groups.setdefault(passage, {"id": passage, "nums": []})["nums"].append(number)
        output[str(number)] = {"prompt": prompt, "options": choices, "group": passage}
    return output, list(groups.values())


def read_guide(path, numbers):
    if path.suffix.lower() == ".docx":
        text, bold = read_word(path, include_bold=True)
    elif path.suffix.lower() == ".pdf":
        text, bold = read_pdf(path)
    else:
        text, bold = read_document(path), None
    return parse_guide(text, numbers, bold)


def marked_line(line, bold, numbers):
    parts, evidence = [], []
    cursor = length = 0
    for tags in QUESTION_TAGS.finditer(line):
        before = line[cursor:tags.start()].rstrip()
        parts.append(before)
        if bold is not None and before:
            end = cursor + len(before)
            while end > cursor and not bold[end - 1] and line[end - 1] in ".!?,;:。！？":
                end -= 1
            start = end
            while start > cursor and (bold[start - 1] == 1 or line[start - 1].isspace()):
                start -= 1
            if UNFORMATTED_SCAN in bold[cursor:end]:
                segment = line[cursor:end]
                speaker = re.match(r"\s*[MWFB]\s*[:：]\s*", segment)
                boundary = list(re.finditer(r"[.!?。！？][”’\"']?\s+", segment))
                start = cursor + (boundary[-1].end() if boundary else (speaker.end() if speaker else 0))
            while start < end and line[start].isspace():
                start += 1
            while end > start and line[end - 1].isspace():
                end -= 1
            tags_numbers = sorted({int(value) for value in re.findall(r"\d+", tags[0])} & numbers)
            if start < end and tags_numbers and re.search(r"\w", line[start:end]):
                evidence.append({"start": length + start - cursor, "end": length + end - cursor,
                                 "questions": tags_numbers})
        length += len(before)
        cursor = tags.end()
    parts.append(line[cursor:])
    return "".join(parts).rstrip(), evidence


def parse_guide(text, numbers, bold=None):
    texts = defaultdict(list)
    evidence = defaultdict(list)
    lengths = defaultdict(int)
    answers = {}
    notes = {}
    passage = None
    question = None
    speaking = False
    lines, line_offsets = [], []
    offset = 0
    for raw in text.splitlines(keepends=True):
        line = raw.strip().replace("\xa0", " ")
        if line:
            lines.append(line)
            line_offsets.append(offset + len(raw) - len(raw.lstrip()))
        offset += len(raw)

    def add_line(value, source_offset):
        styles = None if bold is None else bold[source_offset:source_offset + len(value)]
        clean, marks = marked_line(value, styles, numbers)
        if clean:
            start = lengths[passage]
            texts[passage].append(clean)
            lengths[passage] += len(clean) + 1
            for mark in marks:
                evidence[passage].append({**mark, "start": start + mark["start"], "end": start + mark["end"]})

    section = listening_section(lines)
    for line, offset in zip(lines[section], line_offsets[section]):
        marker = PASSAGE.match(line)
        if marker:
            passage = int(marker[1])
            question = None
            remainder = marker.string[marker.end():].strip()
            if re.match(r"^[：:]?\s*[MWFB]\s*[：:]", remainder):
                content = remainder.lstrip("：: ")
                add_line(content, offset + len(line) - len(content))
            speaking = True
            continue
        compact = re.sub(r"\s", "", line)
        keys = list(re.finditer(r"(\d+)[.．、)）]?([A-D])(?=\d|$|[，,;；])", compact))
        residue = re.sub(r"(\d+)[.．、)）]?([A-D])(?=\d|$|[，,;；])|[，,;；]", "", compact)
        if keys and not residue:
            for key in keys:
                if int(key[1]) in numbers:
                    answers[int(key[1])] = key[2]
            continue
        ranges = list(re.finditer(r"(\d+)[-—–~～至](\d+)[.．:]?([A-D]+)", compact))
        if ranges and "".join(m[0] for m in ranges) == compact:
            for match in ranges:
                first, last = int(match[1]), int(match[2])
                if last - first + 1 == len(match[3]):
                    for offset, key in enumerate(match[3]):
                        if first + offset in numbers:
                            answers[first + offset] = key
            continue
        match = QUESTION.match(line)
        if match:
            question = int(match[1])
            speaking = False
            detail = re.match(r"^([A-D])\s*(?:[.．、：:]\s*|\s+)(.+)", match[2])
            if detail and question in numbers:
                answers[question] = detail[1]
                notes[question] = detail[2]
            continue
        detail = re.match(r"^(?:【解析】|【详解】|解析[：:]|详解[：:])\s*(.*)", line)
        if detail:
            speaking = False
            if question in numbers:
                entry = re.match(r"^([A-D])\s+(.+)", detail[1])
                if entry:
                    answers.setdefault(question, entry[1])
                notes[question] = entry[2] if entry else detail[1]
            continue
        if (speaking and passage is not None and not re.search(r"[\u4e00-\u9fff]", QUESTION_TAGS.sub("", line))
                and re.search(r"[a-z]{2}", line, re.I)):
            add_line(line, offset)
    return {key: "\n".join(value) for key, value in texts.items()}, answers, notes, dict(evidence)


def attach_evidence(groups, texts, evidence):
    for group in groups:
        passage = group["id"]
        annotations = []
        if group["transcript"] == texts.get(passage):
            for span in evidence.get(passage, ()):
                questions = [number for number in span["questions"] if number in group["nums"]]
                if questions:
                    annotations.append({**span, "questions": questions})
        group["evidence"] = annotations


def tokenize(text):
    text = unicodedata.normalize("NFKC", text).lower().replace("’", "'")
    return re.findall(r"[a-z]+(?:'[a-z]+)?|\d+", text)


def timed_words(heard):
    result = []
    for start, end, text in heard:
        words = tokenize(text)
        step = (end - start) / max(1, len(words))
        result.extend((word, start + i * step, start + (i + 1) * step) for i, word in enumerate(words))
    return result


def match_passage(reference, vocabulary, ngrams, cursor):
    """Find increasingly ordered anchors, preferring the first good complete reading."""
    if len(reference) < 3:
        return None
    votes = Counter()
    for i in range(len(reference) - 2):
        for position in ngrams.get(tuple(reference[i:i+3]), ()):
            if position >= cursor:
                votes[max(cursor, position - i)] += 1
    candidates = []
    for guess, _ in votes.most_common(100):
        lower = max(cursor, guess - 7)
        upper = min(len(vocabulary), guess + len(reference) + 12)
        matcher = SequenceMatcher(None, reference, vocabulary[lower:upper], autojunk=False)
        blocks = [block for block in matcher.get_matching_blocks() if block.size]
        if not blocks:
            continue
        first, last = blocks[0], blocks[-1]
        start = lower + first.b
        stop = lower + last.b + last.size
        matched = sum(block.size for block in blocks)
        score = 2 * matched / (len(reference) + stop - start)
        if score >= 0.62 and matched / len(reference) >= 0.60:
            # If the first or last written word was missed, reserve nearby audio.
            start = max(cursor, start - min(3, first.a))
            stop = min(len(vocabulary), stop + min(3, len(reference) - last.a - last.size))
            candidates.append((start, stop, score))
    if not candidates:
        return None
    best = max(item[2] for item in candidates)
    eligible = [item for item in candidates if item[2] >= max(0.62, best - 0.08)]
    earliest = min(item[0] for item in eligible)
    return max((item for item in eligible if item[0] <= earliest + 4), key=lambda item: item[2])


def announcer_matches(words):
    number_words = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split()
    markers = {}
    for i, (word, _, _) in enumerate(words[:-1]):
        if word not in {"text", "passage", "recording", "dialogue", "conversation"}:
            continue
        j = i + 1 + int(words[i + 1][0] == "number")
        if j >= len(words):
            continue
        number = words[j][0]
        if number.isdigit() or number in number_words:
            value = int(number) if number.isdigit() else number_words.index(number)
            markers.setdefault(value, (i, j + 1))
    return markers


def align(groups, texts, heard, duration):
    words = timed_words(heard)
    vocabulary = [item[0] for item in words]
    ngrams = defaultdict(list)
    for i in range(len(words) - 2):
        ngrams[tuple(vocabulary[i:i+3])].append(i)
    markers = announcer_matches(words)
    result = []
    cursor = 0
    for group in groups:
        reference_text = texts.get(group["id"], "")
        reference = tokenize(re.sub(r"(?m)^\s*[A-Za-z][A-Za-z0-9 ]{0,11}\s*[:：]\s*", "", reference_text))
        match = match_passage(reference, vocabulary, ngrams, cursor)
        start, end, method = None, None, "manual"
        if match:
            left, right, score = match
            # ASR can compress a partial repeat into a single candidate.
            if words[right - 1][2] - words[left][1] <= max(15, len(reference) * 1.1):
                start = max(0, words[left][1] - 0.25)
                end = min(duration, words[right - 1][2] + 0.35)
                method = "matched" if score >= 0.81 else "review"
                cursor = right
        if start is None and group["id"] in markers:
            marker_left, left = markers[group["id"]]
            right = min((item[0] for item in markers.values() if item[0] > left), default=len(words))
            if marker_left >= cursor and left + 1 < right:
                # Locate a repeated opening within the announced passage when present.
                for i in range(left, min(left + 8, right - 3)):
                    repeat = next((j for j in ngrams[tuple(vocabulary[i:i+3])] if j >= left + 8), right)
                    if repeat < right:
                        right = repeat
                        break
                if 0 < words[right - 1][2] - words[left][1] < 150:
                    start = max(0, words[left][1] - 0.25)
                    end = min(duration, words[right - 1][2] + 0.35)
                    cursor, method = right, "review"
        if end is not None and end - start < 0.5:
            start, end, method = None, None, "manual"
        transcript = reference_text
        if not transcript and start is not None:
            transcript = " ".join(line.strip() for a, b, line in heard if a < end and b > start)
        result.append({**group, "start": None if start is None else round(start, 2),
                       "end": None if end is None else round(end, 2), "method": method,
                       "transcript": transcript, "official": bool(reference_text)})
    return result
