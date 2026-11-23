"""Recognize visibly printed PDF pages using the local Windows OCR engine."""

import json
import os
from pathlib import Path
import re
from statistics import median
import subprocess


MAX_RASTER_SIDE = 3200
MAX_RASTER_BYTES = 96 * 1024 * 1024
OCR_TIMEOUT = 180
_SCRIPT = Path(__file__).with_name("windows_ocr.ps1")
_CJK_SPACES = re.compile(r"(?<=[\u3400-\u9fff，。；！？：、（）])\s+(?=[\u3400-\u9fff，。；！？：、（）])")


def _run_windows_ocr(images: Path) -> dict:
    if os.name != "nt":
        raise ValueError("这个 PDF 有网页转曲或扫描页，需要在启用了简体中文 OCR 的 Windows 上识别。")
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    try:
        # Send trusted project code as a command and pass the temporary path separately.
        script = f"& {{\n{_SCRIPT.read_text(encoding='ascii')}\n}}\n\n".encode("ascii")
        process = subprocess.run(
            [str(powershell), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", "-"],
            input=script, capture_output=True, timeout=OCR_TIMEOUT,
            env={**os.environ, "POLICYPULSE_OCR_IMAGES": str(images)}, creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired as error:
        raise ValueError("逐页文字识别超时。请将 PDF 分成较短的文件后上传。") from error
    except OSError as error:
        raise ValueError("无法启动本机文字识别。请检查 Windows OCR 组件。") from error
    if process.returncode == 3:
        raise ValueError("这份 PDF 需要图像识别。请在 Windows 语言设置中安装简体中文的光学字符识别组件。")
    if process.returncode:
        raise ValueError("本机文字识别未能完成。请检查 Windows OCR 组件，或上传含可选文字的 PDF。")
    try:
        pages = json.loads(process.stdout.decode("utf-8-sig"))
    except (ValueError, UnicodeError) as error:
        raise ValueError("本机文字识别返回了无法读取的结果。") from error
    if not isinstance(pages, dict):
        raise ValueError("本机文字识别未返回逐页结果。")
    return pages


def read_ocr_paragraphs(images: Path, page_numbers: list[int]) -> dict[int, list[str]]:
    pages = _run_windows_ocr(images)
    if set(pages) != {f"{page:03d}" for page in page_numbers}:
        raise ValueError("本机文字识别未返回全部页码，请重新提取正文。")

    paragraphs = {}
    for page in page_numbers:
        lines = pages[f"{page:03d}"]
        blocks = []
        if lines:
            typical_height = median(line["bottom"] - line["top"] for line in lines)
            last_bottom = None
            for line in lines:
                # Adjacent lines at normal leading belong to the same printable paragraph.
                if last_bottom is None or line["top"] - last_bottom > typical_height * 1.3:
                    blocks.append([])
                blocks[-1].append(line["text"])
                last_bottom = line["bottom"]
        paragraphs[page] = [_CJK_SPACES.sub("", " ".join(block)) for block in blocks]
    return paragraphs
