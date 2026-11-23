"""Extract stable paragraphs and publication clues from policy materials."""

from collections.abc import Collection
from contextlib import ExitStack
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone
from io import BytesIO
from pathlib import Path, PurePosixPath
import re
from tempfile import TemporaryDirectory
from unicodedata import normalize
from urllib.parse import urlsplit
from zipfile import BadZipFile, ZipFile

from bs4 import BeautifulSoup
from docx import Document
from docx.opc.exceptions import PackageNotFoundError
from docx.text.paragraph import Paragraph
from lxml.etree import XMLSyntaxError

from src.data.pdf_ocr import MAX_RASTER_BYTES, MAX_RASTER_SIDE, read_ocr_paragraphs
from src.data.policy_download import MAX_DOCUMENT_BYTES, download_policy


BEIJING = timezone(timedelta(hours=8))
MAX_TEXT_CHARS = 250_000
MAX_PDF_PAGES = 150
OCR_WORK_ROOT = Path(__file__).resolve().parents[2] / "data" / "processed"
PUBLISHED_LABEL = re.compile(r"(?:首次公开|公开|发布|公布)(?:日期|时间|于)[：:\s]*")
DATE_PATTERN = re.compile(
    r"([12]\d{3})[-/.年]\s*(\d{1,2})[-/.月]\s*(\d{1,2})(?:日)?"
    r"(?:[T\s]*(\d{1,2})\s*[:时]\s*(\d{2})(?:[:分](\d{2}))?(?:秒)?)?"
)


@dataclass(frozen=True)
class Segment:
    paragraph_id: str
    text: str
    page_no: int | None = None
    from_ocr: bool = False


@dataclass(frozen=True)
class PublicationClue:
    date: str = ""
    time: str = ""
    evidence: str = ""


@dataclass(frozen=True)
class PolicyDraft:
    title: str
    source_kind: str
    source_name: str
    source_url: str
    final_url: str
    raw: bytes
    segments: tuple[Segment, ...]
    clue: PublicationClue
    unreadable_pages: tuple[int, ...] = ()


def _clean(text: str) -> str:
    return " ".join(normalize("NFC", text).split())


def _segments(blocks, ocr_pages: Collection[int] = ()) -> tuple[Segment, ...]:
    clean_blocks = [(_clean(text), page) for text, page in blocks]
    segments = tuple(
        Segment(f"P{i:03d}", text, page, from_ocr=page in ocr_pages)
        for i, (text, page) in enumerate(((t, p) for t, p in clean_blocks if t), start=1)
    )
    if not segments:
        raise ValueError("未提取到正文。请确认材料包含清晰可读的文字。")
    if sum(len(item.text) for item in segments) > MAX_TEXT_CHARS:
        raise ValueError("正文超过 25 万字符，请选用一份独立的政策材料。")
    return segments


def _clue(value: str, position: str) -> PublicationClue:
    value = _clean(value)
    try:
        # ISO timestamps explicitly carrying an offset must be read in Beijing time.
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is not None:
            local = stamp.astimezone(BEIJING)
            return PublicationClue(local.date().isoformat(), local.time().isoformat(), f"{position} · {value}")
    except ValueError:
        pass
    if match := DATE_PATTERN.search(value):
        year, month, day, hour, minute, second = match.groups()
        try:
            day_value = date(int(year), int(month), int(day)).isoformat()
            time_value = time(int(hour), int(minute), int(second or 0)).isoformat() if hour is not None else ""
        except ValueError:
            return PublicationClue()
        return PublicationClue(day_value, time_value, f"{position} · {value}")
    return PublicationClue()


def _text_clue(segments: tuple[Segment, ...]) -> PublicationClue:
    for item in (*segments[:12], *segments[-5:]):
        if label := PUBLISHED_LABEL.search(item.text):
            location = f"{item.paragraph_id}" if item.page_no is None else f"第 {item.page_no} 页 {item.paragraph_id}"
            if (clue := _clue(item.text[label.end():], location)).date:
                return clue
    return PublicationClue()


def _pdf_segments(raw: bytes) -> tuple[tuple[Segment, ...], tuple[int, ...]]:
    try:
        import pymupdf
    except ImportError as error:
        raise ValueError("PDF 解析依赖未安装，请按 README 安装项目依赖。") from error

    try:
        with pymupdf.open(stream=raw, filetype="pdf") as doc, ExitStack() as temporary:
            if doc.needs_pass:
                raise ValueError("请上传已解除密码保护的 PDF。")
            if len(doc) > MAX_PDF_PAGES:
                raise ValueError("PDF 最多支持 150 页，请选取政策正文。")
            pages: dict[int, list[str]] = {}
            raster_pages = []
            image_directory = None
            raster_bytes = 0
            for page in doc:
                number = page.number + 1
                native = [block[4] for block in page.get_text("blocks", sort=True)
                          if block[6] == 0 and block[4].strip()]
                if native:
                    pages[number] = native
                    continue
                scale = min(3.7, MAX_RASTER_SIDE / max(page.rect.width, page.rect.height, 1))
                image = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csGRAY)
                if image.is_unicolor:
                    continue
                png = image.tobytes("png")
                raster_bytes += len(png)
                if raster_bytes > MAX_RASTER_BYTES:
                    raise ValueError("待识别的页面过多或过大，请将 PDF 分段上传。")
                if image_directory is None:
                    OCR_WORK_ROOT.mkdir(parents=True, exist_ok=True)
                    image_directory = Path(temporary.enter_context(
                        TemporaryDirectory(prefix=".policypulse-ocr-", dir=OCR_WORK_ROOT),
                    ))
                (image_directory / f"{number:03d}.png").write_bytes(png)
                raster_pages.append(number)

            recognized = read_ocr_paragraphs(image_directory, raster_pages) if image_directory is not None else {}
            pages.update(recognized)
            blocks = ((text, number) for number in sorted(pages) for text in pages[number])
            unreadable = tuple(number for number in raster_pages if not any(t.strip() for t in recognized[number]))
            return _segments(blocks, recognized), unreadable
    except (pymupdf.FileDataError, RuntimeError) as error:
        raise ValueError("无法读取 PDF 文件，请核对文件是否完整。") from error
    except OSError as error:
        raise ValueError("无法写入本机文字识别的临时目录，请检查项目数据目录权限。") from error


def _word_segments(raw: bytes) -> tuple[tuple[Segment, ...], str]:
    try:
        with ZipFile(BytesIO(raw)) as archive:
            if sum(item.file_size for item in archive.infolist()) > 40 * 1024 * 1024:
                raise ValueError("DOCX 解压后的内容超过 40 MiB。")
        doc = Document(BytesIO(raw))
        blocks = []
        for item in doc.iter_inner_content():
            if isinstance(item, Paragraph):
                blocks.append((item.text, None))
            else:
                for row in item.rows:
                    blocks.append((" | ".join(cell.text for cell in row.cells), None))
        return _segments(blocks), _clean(doc.core_properties.title or "")
    except (BadZipFile, KeyError, OSError, NotImplementedError, XMLSyntaxError, PackageNotFoundError) as error:
        raise ValueError("无法读取 DOCX 文件，请核对文件格式和完整性。") from error


def import_file(name: str, raw: bytes) -> PolicyDraft:
    name = PurePosixPath(name.replace("\\", "/")).name
    if not raw or len(raw) > MAX_DOCUMENT_BYTES:
        raise ValueError("请选择有效文件，单份政策材料大小上限为 10 MiB。")
    suffix = PurePosixPath(name).suffix.lower()
    unreadable_pages = ()
    if suffix == ".pdf" and raw.startswith(b"%PDF-"):
        segments, unreadable_pages = _pdf_segments(raw)
        title = PurePosixPath(name).stem
        kind = "pdf"
    elif suffix == ".docx" and raw.startswith(b"PK\x03\x04"):
        segments, title = _word_segments(raw)
        title = title or PurePosixPath(name).stem
        kind = "docx"
    else:
        raise ValueError("请选择有效的 PDF 或 DOCX 文件。")
    return PolicyDraft(title[:240], kind, name, "", "", raw, segments, _text_clue(segments), unreadable_pages)


def _html_draft(value: str, final_url: str, media: str, raw: bytes) -> PolicyDraft:
    charset = re.search(r"charset\s*=\s*['\"]?([\w.-]+)", media, flags=re.I)
    soup = BeautifulSoup(raw, "html.parser", from_encoding=charset[1] if charset else None)
    title_tag = soup.select_one("article h1, main h1, h1") or soup.title
    title = _clean(title_tag.get_text(" ", strip=True)) if title_tag else ""
    container = next(
        (tag for selector in ("#UCAP-CONTENT", ".pages_content", ".TRS_Editor", "#zoom", "article", "main")
         if (tag := soup.select_one(selector)) and tag.get_text(strip=True)),
        None,
    )
    if not title or container is None:
        raise ValueError("未识别到政策正文，请使用公告正文页面或下载原文件后上传。")
    time_sources = ("#pubtime", ".pages-date", ".pubtime", ".pub-time", ".article-time", "time")
    candidates = [
        (tag.get("content", ""), "网页发布元数据")
        for tag in soup.find_all("meta")
        if (tag.get("property") or tag.get("name") or "").lower()
        in {"article:published_time", "pubdate", "publishtime", "publishdate"}
    ]
    for selector in time_sources:
        if tag := soup.select_one(selector):
            candidates.append((tag.get("datetime") or tag.get_text(" ", strip=True), "网页发布时间"))
    # Mobile government pages often place the date and source next to the headline.
    if title_tag and title_tag.name == "h1":
        following = title_tag.find_next_sibling()
        if following and len(_clean(following.get_text(" ", strip=True))) <= 100:
            candidates.append((following.get_text(" ", strip=True), "网页标题旁"))
    for element in container.select("script, style, nav, header, footer, aside"):
        element.decompose()
    paragraphs = [p.get_text(" ", strip=True) for p in container.find_all(["p", "li"])]
    text = paragraphs or container.get_text("\n", strip=True).splitlines()
    segments = _segments((line, None) for line in text)
    clue = next((clue for val, pos in candidates if (clue := _clue(val, pos)).date), None)
    return PolicyDraft(
        title[:240], "html", urlsplit(final_url).netloc, value.strip(), final_url,
        raw, segments, clue or _text_clue(segments),
    )


def import_link(value: str) -> PolicyDraft:
    final_url, media, raw = download_policy(value)
    if raw.startswith(b"%PDF-"):
        draft = import_file(PurePosixPath(urlsplit(final_url).path).stem + ".pdf", raw)
        return replace(draft, source_url=value.strip(), final_url=final_url)
    if media.split(";", 1)[0].strip().lower() not in {"text/html", "application/xhtml+xml"}:
        raise ValueError("政策链接需指向可读取的网页正文或 PDF。")
    return _html_draft(value, final_url, media, raw)
