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
QUESTION = re.compile(r"^\s*(?:Questions?\s+|第\s*)?(\d{1,3})\s*(?:[.．、)）:：]|题\s*[.．、:：]?)\s*(.*)", re.I)
CHOICE = re.compile(r"(?<![A-Za-z])([A-D])\s*[.．、)）]\s*")
PASSAGE = re.compile(r"^\s*(?:Text|Passage|Recording|Dialogue|Conversation|Material|原文|材料|录音|对话)\s*(?:第\s*)?(\d{1,3})(?!\d)", re.I)
RANGE = re.compile(r"听\s*第\s*(\d+)\s*段.*?回答\s*第?\s*([\d\s、，,至到～~—–-]+)\s*题")
SECTION = re.compile(r"^(?:第[一二三四五12345]\s*部分\s*[：: ]*)?\s*(?:英语\s*)?听\s*力(?:[（(：:\s]|$)|^(?:Part\s+(?:[IVX]+|\d+)[.:\s]+)?Listening(?:\s*(?:[（(:：]|Comprehension|Test|$))", re.I)
NEXT_SECTION = re.compile(r"^(?:第[一二三四五12345]\s*部分\s*[：: ]*)?\s*(?:阅\s*读(?:理解)?|语言运用|完形填空|语法填空|写作)(?:[（(：:\s]|$)|^(?:Part\s+[IVX2-9]+[.:\s]+)?Reading(?:\s*[（(:：]|\s+Comprehension|\s*$)", re.I)
ENGLISH_RANGE = re.compile(
    r"^Questions?\s+(\d+)(?:\s*(?:to|through|[-–—])\s*(\d+))?\s+(?:is|are)\s+based\s+on\s+(?:the\s+)?(conversation|passage|recording|dialogue)\b", re.I
)
NUMBER_WORDS = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split()
SECTIONED_HEADING = re.compile(
    rf"^(conversation|passage|recording|dialogue)\s+(\d{{1,2}}|{'|'.join(NUMBER_WORDS[1:])})\s*[.：:;；)]?\s*$", re.I
)
GUIDE_QUESTION = re.compile(r"^(\d{1,3})\s*[.．,，、)）]\s*((?:who|whom|whose|what|when|where|why|which|how|according|in|of|from)\b.*)", re.I)
PREFIX_TAGS = re.compile(r"(?:[\[［]\s*\d{1,3}\s*[\]］]\s*|【\s*\d{1,3}\s*】\s*)+")
SENTENCE_END = re.compile(r"[.!?][’”\"']?(?=\s+[A-Z]|\s*$)")
GUIDE_KEY = re.compile(
    r"(?:正确答案(?:为|是|[:：])|故选)\s*([A-D])(?![A-Za-z])|(?<![A-Za-z])([A-D])\s*(?:项\s*与.{0,18}?相符|(?:项\s*|为\s*|是\s*)?正确)|选项\s*([A-D])\s*.{0,12}?[，,]\s*故正确"
)
ANSWER_ROW_KEY = re.compile(r"(?<!\S)(\d{1,3})\s*[.．、)）]\s*([A-D])(?=\s|$)")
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
        return read_pdf(path, layout=True)[0]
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
    # PDF text layers sometimes join the next instruction or question to the last option.
    text = re.sub(r"(?m)^[ \t]*第\s*\d+\s*页\s*共\s*\d+\s*页[ \t]*$", "", text)
    text = re.sub(r"[ \t]+(?=听\s*第\s*\d+\s*段|第[一二三四五]节\s*听)", "\n", text)
    questions = {}
    blocks = {}
    labels = {}
    sequence = Counter()
    current = None
    lines = []
    for line in listening_lines(text):
        if re.search(r"(?<![a-zA-Z])[BCD][.．、)）]", line):
            lines.extend(re.split(r"[ \t]+(?=\d{1,3}[.．、)）]\s*[A-Z])", line))
        else:
            lines.append(line)
    for line in lines:
        english = ENGLISH_RANGE.match(line)
        if english:
            first, last = int(english[1]), int(english[2] or english[1])
            if 0 <= last - first <= 50:
                kind = english[3].lower()
                sequence[kind] += 1
                labels[first] = (kind, sequence[kind], list(range(first, last + 1)))
            current = None
            continue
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
    section_labels = {}
    for kind, index, numbers in labels.values():
        passage = max(blocks, default=0) + 1
        blocks[passage] = numbers
        section_labels[passage] = (kind, index)
    passage_by_number = {number: passage for passage, numbers in blocks.items() for number in numbers}
    reserved = set(blocks)
    next_passage = 1
    for number, lines in questions.items():
        raw = "\n".join(lines)
        options = list(CHOICE.finditer(raw))
        if options and options[0][1] == "A":
            prompt = raw[:options[0].start()].strip()
            choices = sorted(
                f"{match[1]}. {raw[match.end():options[i+1].start() if i+1 < len(options) else len(raw)].strip()}"
                for i, match in enumerate(options)
            )
        else:
            prompt, choices = raw, []
        passage = passage_by_number.get(number)
        if passage is None:
            while next_passage in reserved or next_passage in groups:
                next_passage += 1
            passage = next_passage
        groups.setdefault(passage, {"id": passage, "nums": []})["nums"].append(number)
        if number in passage_by_number:
            groups[passage]["paper_range"] = True
        if passage in section_labels:
            groups[passage]["label"] = section_labels[passage]
        output[str(number)] = {"prompt": prompt, "options": choices, "group": passage}
    return output, list(groups.values())


def read_guide(path, numbers, groups=(), prompts=None, progress=None, candidate_reader=None):
    if path.suffix.lower() == ".docx":
        text, bold = read_word(path, include_bold=True)
    elif path.suffix.lower() == ".pdf":
        text, bold = read_pdf(path, progress=progress)
    else:
        text, bold = read_document(path), None
    if candidate_reader is not None:
        candidate_reader(text, bold, numbers)
    if prompts is not None:
        unlabelled_prompts = defaultdict(set)
        for line in listening_lines(text):
            match = GUIDE_QUESTION.match(line)
            if match and int(match[1]) in numbers and "?" in match[2]:
                unlabelled_prompts[match[1]].add(match[2].split("?", 1)[0].strip() + "?")
        prompts.update((num, next(iter(values))) for num, values in unlabelled_prompts.items() if len(values) == 1)
    sequential = parse_guide(text, numbers, bold)
    if not any(group.get("label") for group in groups):
        return sequential
    texts, answers, notes, evidence, guide_prompts = parse_sectioned_guide(text, bold, groups)
    if not texts:
        return sequential
    if prompts is not None:
        prompts.update(guide_prompts)
    written, keys, explanations, marks = sequential
    unlabelled = {group["id"] for group in groups if "label" not in group}
    texts.update((key, value) for key, value in written.items() if key in unlabelled)
    evidence.update((key, value) for key, value in marks.items() if key in unlabelled)
    return texts, keys | answers, explanations | notes, evidence


def parse_sectioned_guide(text, bold, groups):
    """Recover transcript and questions from guides with Conversation/Passage/Recording labels."""
    passages = {group["label"]: group for group in groups if "label" in group}
    numbers = {number for group in passages.values() for number in group["nums"]}
    texts, answers, notes, evidence, prompts = {}, {}, {}, {}, {}
    group = question = None
    lines, question_lines = [], []

    def save_question():
        if question is None:
            return
        prompt = " ".join(question_lines[:2]).split("?", 1)
        if len(prompt) == 2:
            value = re.split(r"[\u3400-\u9fff]", prompt[0], maxsplit=1)[0].strip()
            if value:
                prompts[str(question)] = value + "?"
        explanation = "".join(line.strip(" \t|;:.,，。/\\@©") for line in question_lines[1:]
                              if not CHOICE.match(line) and len(re.findall(r"[\u3400-\u9fff]", line)) >= 6)
        if explanation:
            notes[question] = explanation
            for match in GUIDE_KEY.finditer(explanation):
                answers.setdefault(question, next(key for key in match.groups() if key))

    def save_passage():
        if not group or not lines:
            return
        clean, suffix_spans, length = [], [], 0
        for line, offset in lines:
            styles = None if bold is None else bold[offset:offset + len(line)]
            if styles and all(style == UNFORMATTED_SCAN for style in styles):
                line = re.sub(r"[ \t]{2,}", " ", line)
                styles = styles[:len(line)]
            value, suffix = marked_line(line, styles, set(group["nums"]))
            suffix_spans.extend({**span, "start": span["start"] + length,
                                 "end": span["end"] + length} for span in suffix)
            clean.append(value)
            length += len(value) + 1
        # Square-bracket numbers in this format introduce the evidence that follows.
        source = "\n".join(clean)
        output, cursor = "", 0
        spans = []
        tags = list(PREFIX_TAGS.finditer(source))
        for index, tag in enumerate(tags):
            output += source[cursor:tag.start()]
            cursor = tag.end()
            upper = tags[index + 1].start() if index + 1 < len(tags) else len(source)
            excerpt = source[cursor:upper]
            sentence = SENTENCE_END.search(excerpt)
            end = sentence.end() if sentence else min(len(excerpt.rstrip()), 250)
            numbers = sorted(set(map(int, re.findall(r"\d+", tag[0]))) & set(group["nums"]))
            if end > 0 and numbers:
                spans.append({"start": len(output), "end": len(output) + end, "questions": numbers})
        output += source[cursor:]
        for span in suffix_spans:
            start, end = (position - sum(min(position, tag.end()) - tag.start() for tag in tags
                                        if tag.start() < position) for position in (span["start"], span["end"]))
            if start < end:
                spans.append({**span, "start": start, "end": end})
        spans.sort(key=lambda span: span["start"])
        texts[group["id"]], evidence[group["id"]] = output, spans

    offset = 0
    for raw in text.splitlines(keepends=True):
        line = raw.strip()
        left = offset + len(raw) - len(raw.lstrip())
        offset += len(raw)
        if group and (NEXT_SECTION.match(line) or re.match(r"^Section\s+(?:\w|\W)?\s*$", line, re.I)):
            save_question()
            save_passage()
            group = question = None
            lines, question_lines = [], []
            if NEXT_SECTION.match(line):
                break
            continue
        heading = SECTIONED_HEADING.match(line)
        if heading:
            save_question()
            save_passage()
            number = int(heading[2]) if heading[2].isdigit() else NUMBER_WORDS.index(heading[2].lower())
            candidate = passages.get((heading[1].lower(), number))
            group = candidate if candidate and candidate["id"] not in texts else None
            question = None
            lines, question_lines = [], []
        elif group and line:
            match = GUIDE_QUESTION.match(line)
            if match and int(match[1]) in group["nums"]:
                save_question()
                question, question_lines = int(match[1]), [match[2]]
            elif question is not None and not (match and int(match[1]) not in numbers):
                question_lines.append(line)
            elif ((len(re.findall(r"[A-Za-z]+", line)) >= 2 or re.fullmatch(r"[A-Za-z]{4,}[.!?]", line))
                  and not re.search(r"[\u3400-\u9fff]", line) and not CHOICE.match(line)
                  and not re.match(r"^(?:[@©]|.{0,6}\b20\d\d[./]\d+\b)", line)):
                lines.append((line, left))
    save_question()
    save_passage()
    # Some guides repeat the keys in a table at the back, after the explanations.
    for line in text.splitlines():
        row = list(ANSWER_ROW_KEY.finditer(line))
        row_numbers = [int(key[1]) for key in row]
        if (len(row) >= 3 and all(b > a for a, b in zip(row_numbers, row_numbers[1:]))
                and all(number in numbers for number in row_numbers) and not re.search(r"[A-Za-z]{3,}", line)):
            answers.update((int(key[1]), key[2]) for key in row)
    return texts, answers, notes, evidence, prompts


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
    # Replace one space per boundary to keep every font-style offset valid.
    text = re.sub(r"[ \t](?=(?:Text|Dialogue|Recording|Conversation|Passage)\s*\d+\s*(?:$|[MWFB][:：]))",
                  "\n", text, flags=re.I | re.M)
    text = re.sub(r"[ \t](?=[MWFB][:：]\s)", "\n", text)
    # Keep wrapped bold phrases together, including a tag on the following line.
    if bold is not None:
        text = re.sub(r"(?<=[a-zA-Z,])\r?\n(?=[a-z])", lambda m: " " * len(m[0]), text)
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
    indices = list(range(section.start, section.stop))
    appendix = next((i for i in range(section.stop, len(lines))
                     if re.search(r"听力原文|听力材料|录音原文|听力录音稿", lines[i])
                     or re.match(r"^(?:Text|Dialogue|Recording|Conversation)\s*1\b", lines[i], re.I)), None)
    if appendix is not None:
        indices.extend(range(appendix, len(lines)))
    for index in indices:
        line, offset = lines[index], line_offsets[index]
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
    markers = {}
    for i, (word, _, _) in enumerate(words[:-1]):
        if word not in {"text", "passage", "recording", "dialogue", "conversation"}:
            continue
        j = i + 1 + int(words[i + 1][0] == "number")
        if j >= len(words):
            continue
        number = words[j][0]
        if number.isdigit() or number in NUMBER_WORDS:
            value = int(number) if number.isdigit() else NUMBER_WORDS.index(number)
            markers.setdefault((word, value), (i, j + 1))
    return markers


def align(groups, texts, heard, duration):
    words = timed_words(heard)
    vocabulary = [item[0] for item in words]
    ngrams = defaultdict(list)
    for i in range(len(words) - 2):
        ngrams[tuple(vocabulary[i:i+3])].append(i)
    markers = announcer_matches(words)
    generic_markers = {}
    for (_, number), boundary in markers.items():
        generic_markers.setdefault(number, boundary)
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
        marker = markers.get(group["label"]) if "label" in group else generic_markers.get(group["id"])
        if start is None and marker:
            marker_left, left = marker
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
