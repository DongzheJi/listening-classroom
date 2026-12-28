"""Extract searchable PDF text and recognize scanned pages on the local computer."""

import ctypes
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OCR = ROOT / "runtime" / "ocr"
UNFORMATTED_SCAN = 2


def layout_text(glyphs, width, height):
    """Group glyphs by baseline, then read independent numbered columns in order."""
    def rows(items):
        lines = []
        for x, y, char in sorted(items, key=lambda item: -item[1]):
            if not lines or lines[-1][0] - y > 5:
                lines.append((y, []))
            lines[-1][1].append((x, char))
        return [(y, "".join(c for _, c in sorted(line, key=lambda pair: pair[0])).strip())
                for y, line in lines]

    footer = [y for y, line in rows(glyphs) if y < height * .1 and
              re.fullmatch(r"第\s*\d+\s*页\s*共\s*\d+\s*页", line)]
    content = [item for item in glyphs if not any(abs(item[1] - y) < 3 for y in footer)]
    left, right = [rows([item for item in content if (item[0] >= width / 2) == side])
                   for side in (False, True)]
    def numbers(lines):
        return [int(m[1]) for _, line in lines if (m := re.match(r"^(\d{1,3})[.．、)]", line))]
    first, second = numbers(left), numbers(right)
    if len(first) >= 2 and len(second) >= 2 and max(first) < min(second):
        ordered = left + right
    else:
        ordered = rows(content)
    return "\n".join(line for _, line in ordered if line)


def extracted_text(page, raw, layout=False):
    textpage = page.get_textpage()
    try:
        characters = []
        styles = bytearray()
        glyphs = []
        previous = ""
        for index in range(textpage.count_chars()):
            value = raw.FPDFText_GetUnicode(textpage, index)
            if not 0 < value <= 0x10FFFF:
                continue
            character = chr(value)
            if previous == "\r" and character == "\n":
                previous = character
                continue
            previous = character
            characters.append("\n" if character == "\r" else character)
            if layout and character not in "\r\n":
                if character.isspace() and glyphs:
                    x, y, _ = glyphs[-1]
                else:
                    x, bottom, _, top = textpage.get_charbox(index, loose=True)
                    y = (bottom + top) / 2
                glyphs.append((x, y, character))
            bold = False
            if not character.isspace():
                weight = raw.FPDFText_GetFontWeight(textpage, index)
                bold = weight >= 650
                if not bold:
                    size = raw.FPDFText_GetFontInfo(textpage, index, None, 0, None)
                    if 0 < size <= 512:
                        name = ctypes.create_string_buffer(size)
                        raw.FPDFText_GetFontInfo(textpage, index, name, size, None)
                        bold = bool(re.search(rb"bold|heavy|black|demi|semibold", name.value, re.I))
            styles.append(bold)
        original = "".join(characters)
        if glyphs:
            restored = layout_text(glyphs, page.get_width(), page.get_height())
            pattern = r"(?m)^\s*(\d{1,3})[.．、)]"
            if len(set(re.findall(pattern, restored))) > len(set(re.findall(pattern, original))):
                return restored, bytearray(len(restored))
        return original, styles
    finally:
        textpage.close()


def recognize_page(page):
    exe = OCR / "tesseract.exe"
    model_files = [OCR / "tessdata" / (language + ".traineddata") for language in ("eng", "chi_sim")]
    if not exe.is_file() or not all(path.is_file() for path in model_files):
        raise ValueError("此 PDF 需要文字识别。请使用包含 OCR 组件的新版免安装包。")
    scale = min(300 / 72, 3400 / max(page.get_width(), page.get_height()))
    bitmap = page.render(scale=scale, grayscale=True)
    try:
        view = memoryview(bitmap.buffer).cast("B")
        pixels = b"".join(view[i:i + bitmap.width] for i in range(0, bitmap.stride * bitmap.height, bitmap.stride))
        bitmap_bytes = f"P5\n{bitmap.width} {bitmap.height}\n255\n".encode("ascii") + pixels
        del view
    finally:
        bitmap.close()
    env = os.environ.copy()
    env["OMP_THREAD_LIMIT"] = "2"
    try:
        result = subprocess.run(
            [str(exe), "stdin", "stdout", "--tessdata-dir", "tessdata", "-l", "eng+chi_sim",
             "--dpi", str(round(scale * 72)), "--psm", "6", "-c", "preserve_interword_spaces=1"],
            input=bitmap_bytes, capture_output=True, cwd=OCR, env=env, timeout=90,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError("扫描 PDF 的文字识别未完成。可尝试上传更清晰或页数更少的 PDF。") from error
    if result.returncode:
        raise ValueError("扫描 PDF 的文字识别失败。请检查页面清晰度或重新解压最新运行包。")
    text = result.stdout.decode("utf-8", errors="replace").strip()
    # OCR often adds spaces between adjacent Chinese characters.
    return re.sub(r"(?<=[\u3400-\u9fff])[ \t]+(?=[\u3400-\u9fff])", "", text)


def read_pdf(path, progress=None, layout=False):
    sys.path.insert(0, str(ROOT / "vendor"))
    try:
        try:
            import pypdfium2 as pdfium
            import pypdfium2.raw as raw
        except (ImportError, OSError):
            # An existing checkout can keep parsing text PDFs with its older runtime.
            from pypdf import PdfReader
            text = "\n".join(page.extract_text() or "" for page in PdfReader(path).pages)
            if not text.strip():
                raise ValueError("此 PDF 需要文字识别。请使用包含 OCR 组件的新版免安装包。")
            return text, None
    finally:
        sys.path.pop(0)

    try:
        document = pdfium.PdfDocument(path)
    except pdfium.PdfiumError as error:
        if error.err_code == raw.FPDF_ERR_PASSWORD:
            raise ValueError("此 PDF 受密码保护。请解锁并另存为可打开的 PDF 后重新导入。") from error
        raise ValueError("无法打开这个 PDF，请检查文件是否损坏。") from error
    pieces = []
    styles = bytearray()
    try:
        for index, page in enumerate(document, start=1):
            try:
                text, marks = extracted_text(page, raw, layout)
                if sum(character.isalpha() for character in text) < 12 and any(page.get_objects()):
                    if progress is not None:
                        progress(index, len(document))
                    text = recognize_page(page)
                    marks = bytes([UNFORMATTED_SCAN]) * len(text)
                pieces.append(text)
                styles.extend(marks)
                styles.append(0)
            finally:
                page.close()
    finally:
        document.close()
    text = "\n".join(pieces) + "\n"
    if not any(character.isalpha() for character in text):
        raise ValueError("PDF 中没有识别出可读文字，请检查扫描清晰度。")
    return text, styles
