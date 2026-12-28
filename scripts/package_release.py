"""Build a clean Windows x64 portable ZIP from the local runtime."""

from pathlib import Path
import sys
from zipfile import ZIP_DEFLATED, ZipFile

REPOSITORY = Path(__file__).resolve().parents[1]
APPLICATION = REPOSITORY / "ListeningClassroom"
sys.path.insert(0, str(APPLICATION))

from app import render_offline_page

APP_FILES = (
    "Start.bat", "打开离线课堂.bat", "导入离线课件.bat", "使用说明.md", "app.py", "listening.py", "pdf_documents.py",
    "import_review.py", "semantic.py",
)
REQUIRED_RUNTIME = (
    "runtime/models/minilm.onnx", "runtime/models/vocab.txt", "runtime/python/onnxruntime/__init__.py",
    "runtime/python/python.exe", "runtime/python/numpy/__init__.py",
    "runtime/ffmpeg/ffmpeg.exe", "runtime/models/ggml-tiny.en.bin",
    "runtime/whisper/whisper-cli.exe", "vendor/pypdf/__init__.py",
    "runtime/ocr/tesseract.exe", "runtime/ocr/tessdata/eng.traineddata",
    "runtime/ocr/tessdata/chi_sim.traineddata", "vendor/pypdfium2_raw/pdfium.dll",
)


def build_release():
    missing = [name for name in (*APP_FILES, *REQUIRED_RUNTIME) if not (APPLICATION / name).is_file()]
    if missing:
        raise SystemExit("缺少发布文件：" + "、".join(missing))
    destination = REPOSITORY / "dist" / "listening-classroom-windows-x64.zip"
    destination.parent.mkdir(exist_ok=True)
    temporary = destination.with_suffix(".tmp")
    paths = [APPLICATION / name for name in APP_FILES]
    for folder in ("web", "vendor", "runtime"):
        paths.extend(path for path in (APPLICATION / folder).rglob("*")
                     if path.is_file() and "__pycache__" not in path.parts
                     and path.suffix not in {".pyc", ".tmp", ".part"})
    try:
        with ZipFile(temporary, "w", ZIP_DEFLATED, compresslevel=4) as archive:
            for path in sorted(paths):
                archive.write(path, path.relative_to(REPOSITORY).as_posix())
            archive.write(REPOSITORY / "LICENSE", "ListeningClassroom/LICENSE")
            archive.writestr("ListeningClassroom/离线打开课堂.html", render_offline_page([]).encode("utf-8"))
        with ZipFile(temporary) as archive:
            bad_file = archive.testzip()
            if bad_file is not None:
                raise RuntimeError(f"发布包校验失败：{bad_file}")
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    print(destination)


if __name__ == "__main__":
    build_release()
