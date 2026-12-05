"""Cross-check document passages, spoken question cues, and proposed audio groups."""

import re
import unicodedata
from bisect import bisect_right
from collections import defaultdict

from listening import (
    CHOICE, GUIDE_QUESTION, NEXT_SECTION, NUMBER_WORDS, PASSAGE, PREFIX_TAGS, QUESTION,
    QUESTION_TAGS, SECTIONED_HEADING, SENTENCE_END, align, announcer_matches, attach_evidence,
    listening_section, marked_line, match_passage, timed_words, tokenize,
)


TENS = {name: index * 10 for index, name in enumerate(
    ("twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"), start=2
)}
NUMBER = rf"(?:\d{{1,3}}|(?:{'|'.join(TENS)})(?:[ -](?:{'|'.join(NUMBER_WORDS[1:10])}))?|{'|'.join(reversed(NUMBER_WORDS[1:20]))})"
SPOKEN_RANGE = re.compile(
    rf"\bquestions?\s+({NUMBER})(?:\s*(?:[-–—]|to|through)\s*({NUMBER}))?\s+(?:is|are)\s+based\s+on\b", re.I
)
SPOKEN_PROMPT = re.compile(
    rf"\bquestions?\s+({NUMBER})[.,:–—-]\s*((?:who|whom|whose|what|when|where|why|which|how|according|in|of|from|is|are|do|does|did|can|could|would|will)\b[^?]{{4,230}}\?)", re.I
)


def number_value(text):
    if text.isdecimal():
        return int(text)
    parts = text.lower().replace("-", " ").split()
    if parts[0] in TENS:
        return TENS[parts[0]] + (NUMBER_WORDS.index(parts[1]) if len(parts) == 2 else 0)
    return NUMBER_WORDS.index(parts[0])


def spoken_cues(heard, numbers):
    text, offsets, starts = [], [], []
    offset = 0
    for start, end, line in heard:
        line = unicodedata.normalize("NFKC", line.strip())
        if line:
            text.append(line)
            offsets.append(offset)
            starts.append(start)
            offset += len(line) + 1
    text = " ".join(text)

    def timestamp(position):
        return starts[bisect_right(offsets, position) - 1]

    ranges, prompts = [], defaultdict(list)
    for cue in SPOKEN_RANGE.finditer(text):
        first, last = number_value(cue[1]), number_value(cue[2] or cue[1])
        if first <= last and last - first <= 20 and set(range(first, last + 1)) <= numbers:
            ranges.append((tuple(range(first, last + 1)), timestamp(cue.start())))
    for cue in SPOKEN_PROMPT.finditer(text):
        number = number_value(cue[1])
        if number in numbers and not re.search(r"\bquestions?\s+" + NUMBER, cue[2], re.I):
            prompts[number].append((timestamp(cue.start()), cue[2]))
    return ranges, prompts


def transcript_candidates(text, bold, numbers):
    """Keep English runs even when their headings and numbering are missing."""
    lines = text.splitlines(keepends=True)
    section = listening_section([line.strip() for line in lines])
    result, paragraph = [], []
    offset = length = 0

    def finish():
        nonlocal length
        if length >= 5:
            result.append(paragraph.copy())
        paragraph.clear()
        length = 0

    for index, raw in enumerate(lines):
        line = raw.strip()
        start = offset + len(raw) - len(raw.lstrip())
        offset += len(raw)
        if not section.start <= index < section.stop:
            continue
        words = tokenize(PREFIX_TAGS.sub("", line))
        if (not line or len(words) < 3 or re.search(r"[\u3400-\u9fff]", QUESTION_TAGS.sub("", PREFIX_TAGS.sub("", line)))
                or PASSAGE.match(line) or SECTIONED_HEADING.match(line) or CHOICE.match(line)
                or GUIDE_QUESTION.match(line) or (QUESTION.match(line) and "?" in line) or NEXT_SECTION.match(line)):
            finish()
            continue
        if length + len(words) > 90:
            finish()
        styles = None if bold is None else bold[start:start + len(line)]
        paragraph.append(marked_line(line, styles, numbers))
        length += len(words)
    finish()
    return [clean_reference(pieces, numbers) for pieces in result]


def clean_reference(pieces, numbers):
    text, evidence = "", []
    for line, marks in pieces:
        offset = len(text)
        tags = list(PREFIX_TAGS.finditer(line))
        cursor = 0
        for index, tag in enumerate(tags):
            text += line[cursor:tag.start()]
            upper = tags[index + 1].start() if index + 1 < len(tags) else len(line)
            sentence = SENTENCE_END.search(line, tag.end(), upper)
            end = sentence.end() if sentence else upper
            tagged = sorted({int(n) for n in re.findall(r"\d+", tag[0])} & numbers)
            if end > tag.end() and tagged:
                evidence.append({"start": len(text), "end": len(text) + end - tag.end(), "questions": tagged})
            cursor = tag.end()
        text += line[cursor:] + "\n"
        for mark in marks:
            start, end = (offset + pos - sum(min(pos, tag.end()) - tag.start() for tag in tags
                                             if tag.start() < pos) for pos in (mark["start"], mark["end"]))
            if end > start:
                evidence.append({**mark, "start": start, "end": end})
    return text.rstrip(), sorted(evidence, key=lambda mark: mark["start"])


def merge_spoken_groups(groups, ranges):
    # Explicit groupings on the paper take precedence over spoken proposals.
    result = []
    at = 0
    while at < len(groups):
        group = groups[at]
        candidates = {nums for nums, _ in ranges if nums[0] == group["nums"][0]}
        if len(candidates) == 1:
            nums = next(iter(candidates))
            following = groups[at:at + len(nums)]
            if len(nums) > 1 and [entry["nums"] for entry in following] == [[n] for n in nums] and all(
                not entry.get("paper_range") for entry in following
            ):
                result.append({**group, "nums": list(nums), "inferred_group": True})
                at += len(nums)
                continue
        result.append(group)
        at += 1
    return result


def locate_candidates(candidates, words):
    vocabulary = [word for word, _, _ in words]
    ngrams = defaultdict(list)
    for index in range(len(vocabulary) - 2):
        ngrams[tuple(vocabulary[index:index + 3])].append(index)
    located = []
    for text, marks in candidates:
        tokens = tokenize(re.sub(r"(?m)^\s*[A-Za-z]{1,2}\s*[:：]\s*", "", text))
        match = match_passage(tokens, vocabulary, ngrams, 0)
        if match and match[2] >= .82:
            first, last, _ = match
            start, end = words[first][1], words[last - 1][2]
            if .5 <= end - start <= len(tokens) * 1.1:
                located.append((start, end, text, marks))
    return sorted(located, key=lambda item: (item[0], item[1]))


def unlabelled_reference(located, numbers, lower, upper):
    selected = []
    for start, end, text, marks in located:
        tags = {n for mark in marks for n in mark["questions"]}
        if ((not tags or tags <= numbers) and start >= lower and end <= upper + .75
                and (tags or upper != float("inf")) and (not selected or start >= selected[-1][1] - .3)):
            selected.append((start, end, text, marks))
    if not selected or any(b[0] - a[1] > 12 for a, b in zip(selected, selected[1:])):
        return None
    return selected


def reconcile(questions, groups, texts, evidence, candidates, heard, duration):
    ranges, prompts = spoken_cues(heard, set(map(int, questions)))
    groups = merge_spoken_groups(groups, ranges)
    if any(group.get("inferred_group") for group in groups):
        declared = {group["id"] for group in groups if group.get("paper_range")}
        candidates = [*candidates, *((text, evidence.get(key, [])) for key, text in texts.items() if key not in declared)]
        texts = {key: text for key, text in texts.items() if key in declared}
    points = align(groups, texts, heard, duration)
    attach_evidence(points, texts, evidence)
    words = timed_words(heard)
    located = locate_candidates(candidates, words) if any(
        point["method"] != "matched" and not point["official"] for point in points
    ) else []
    markers = announcer_matches(words)
    previous_end = 0
    last_question = 0
    for index, point in enumerate(points):
        nums = tuple(point["nums"])
        next_start = next((item["start"] for item in points[index + 1:] if item["method"] == "matched"), duration)
        cues = [at for numbers, at in ranges if numbers == nums and previous_end <= at < next_start]
        cue = cues[0] if len(cues) == 1 else None
        range_conflict = any(other != nums and other[0] == nums[0] and previous_end <= at < next_start
                             for other, at in ranges)
        if cue is not None and point["start"] is not None:
            if point["start"] >= cue or (point["official"] and point["end"] > cue + 8):
                point.update(start=None, end=None, method="manual", review_reason="解析中的原文位置与录音报题位置冲突。")
            elif point["end"] >= cue:
                point["end"] = round(cue, 2)
        if point["method"] != "matched" and not point["official"]:
            marker = markers.get(point.get("label", ()))
            marker_start = words[marker[1]][1] if marker and marker[1] < len(words) else None
            lower = max(previous_end, last_question)
            if marker_start is not None and (cue is None or marker_start < cue):
                lower = max(lower, marker_start - .5)
            selected = unlabelled_reference(located, set(nums), lower, cue if cue is not None else float("inf"))
            if selected and selected[-1][1] <= next_start and (cue is not None or all(item[3] for item in selected)):
                result, tags = "", []
                for _, _, text, marks in selected:
                    tags.extend({**mark, "start": mark["start"] + len(result), "end": mark["end"] + len(result)} for mark in marks)
                    result += text + "\n"
                end = min(duration, selected[-1][1] + .2, cue if cue is not None else duration)
                tags_cover_group = set(nums) <= {n for tag in tags for n in tag["questions"]}
                certain = cue is not None and (tags_cover_group or (marker_start is not None and abs(marker_start - selected[0][0]) < 4)
                                               or (cue - end < 4 and (index == 0 or last_question > 0)))
                point.update(start=round(max(previous_end, selected[0][0] - .2), 2), end=round(end, 2),
                             transcript=result.rstrip(), official=True, evidence=tags, method="matched" if certain else "review")
            elif point["start"] is None and cue is not None and marker_start is not None and previous_end <= marker_start < cue - .5:
                point.update(start=round(marker_start, 2), end=round(cue, 2), method="review")
        if point["start"] is not None and (point["end"] - point["start"] < .5 or point["start"] < previous_end - .65):
            point.update(start=None, end=None, method="manual", review_reason="定位结果与相邻片段重叠，或片段过短。")
        if range_conflict:
            point.update(method="review" if point["start"] is not None else "manual",
                         review_reason="录音中的报题范围与试卷的分组不一致，请核对小题归属。")
        if point["start"] is not None:
            previous_end = point["end"]
            if not point["official"]:
                point["transcript"] = " ".join(line.strip() for a, b, line in heard if a < point["end"] and b > point["start"])
        if cue is not None or point["start"] is not None:
            after = cue if cue is not None else point["end"] - .5
            for num in nums:
                spoken = [(at, text) for at, text in prompts[num] if after <= at < min(next_start, after + 120)]
                if len(spoken) == 1:
                    at, prompt = spoken[0]
                    last_question = max(last_question, at)
                    if not questions[str(num)]["prompt"]:
                        questions[str(num)]["prompt"] = prompt
                        questions[str(num)]["prompt_source"] = "audio"
        for num in nums:
            questions[str(num)]["group"] = point["id"]
        if point["method"] != "matched":
            point.setdefault("review_reason", "只有部分线索吻合，请试听这段录音。" if point["start"] is not None
                             else "原文和录音未能对应，请在完整录音中设置区间。")
    return points


def regroup(lesson, number, target):
    question = lesson["questions"].get(str(number))
    if question is None:
        raise ValueError("找不到这道小题。")
    groups = lesson["groups"]
    old = next(group for group in groups if group["id"] == question["group"])
    if target == old["id"]:
        return
    if target is None:
        if len(old["nums"]) == 1:
            raise ValueError("这道题已经单独使用一段录音。")
        chosen = {"id": max(group["id"] for group in groups) + 1, "nums": [], "start": None, "end": None,
                  "method": "manual", "transcript": "", "evidence": [], "official": False,
                  "review_reason": "已拆成独立片段，请设置起止时间。"}
        groups.append(chosen)
    else:
        chosen = next((group for group in groups if group["id"] == target), None)
        if chosen is None:
            raise ValueError("找不到目标录音片段。")
    old["nums"].remove(number)
    if not old["nums"]:
        groups.remove(old)
    chosen["nums"].append(number)
    chosen["nums"].sort()
    question["group"] = chosen["id"]
    groups.sort(key=lambda group: min(group["nums"]))
