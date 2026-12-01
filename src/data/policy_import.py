"""Extract stable paragraphs and publication clues from policy materials."""

from ast import literal_eval
from collections.abc import Collection
from contextlib import ExitStack
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone
from io import BytesIO
import json
from pathlib import Path, PurePosixPath
import re
from tempfile import TemporaryDirectory
from unicodedata import normalize
from urllib.parse import urlsplit
from zipfile import BadZipFile, ZipFile

from bs4 import BeautifulSoup, Tag
from docx import Document
from docx.opc.exceptions import PackageNotFoundError
from docx.text.paragraph import Paragraph
from lxml.etree import XMLSyntaxError

from src.data.pdf_ocr import MAX_RASTER_BYTES, MAX_RASTER_SIDE, read_ocr_paragraphs
from src.data.policy_download import MAX_DOCUMENT_BYTES, download_policy, normalize_policy_url


BEIJING = timezone(timedelta(hours=8))
MAX_TEXT_CHARS = 250_000
MAX_PDF_PAGES = 150
WECHAT_HOST = "mp.weixin.qq.com"
CCTV_INLINE_BODY = re.compile(
    r"""^[ \t]*(?:var|let|const)\s+contentdate\s*=\s*"""
    r"""('(?:[^'\\\r\n]|\\.)*'|"(?:[^"\\\r\n]|\\.)*")[ \t]*(?:;|\r?$)""",
    flags=re.MULTILINE,
)
ARTICLE_BODY_NAME = re.compile(r"(?:article|detail|entry|news|post|story)(?:body|content|text)|contentbody")
CONTENT_CONTAINERS = ("div", "section", "main", "article", "td")
PAGE_CHROME = "script, style, nav, header, footer, aside, noscript, form, [role=navigation], [role=complementary]"
ARTICLE_DATE_LABEL = re.compile(r"^(?:(?:首次)?公开|发布|发表|公布)?(?:日期|时间)\s*[:：]")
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


def import_pasted_text(value: str, title: str, text: str) -> PolicyDraft:
    """Archive text copied by the user, with its source link as a reference."""
    source = normalize_policy_url(value, reference_only=True)
    title = _clean(title)
    if not title or len(title) > 240:
        raise ValueError("需要填写 1 至 240 字的文章标题。")
    if len(text) > MAX_TEXT_CHARS:
        raise ValueError("正文超过 25 万字符，请粘贴一份独立的政策材料。")
    segments = _segments((paragraph, None) for paragraph in text.splitlines())
    return PolicyDraft(
        title, "text", "用户粘贴正文", value.strip(), source, text.encode("utf-8"),
        segments, _text_clue(segments),
    )


def _structured_article(soup: BeautifulSoup) -> dict:
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.get_text())
        except (ValueError, RecursionError):
            continue
        nodes = data if isinstance(data, list) else [data]
        for node in nodes:
            if not isinstance(node, dict):
                continue
            graph = node.get("@graph")
            for article in [node, *(graph if isinstance(graph, list) else [])]:
                if isinstance(article, dict) and isinstance(article.get("articleBody"), str):
                    if article["articleBody"].strip():
                        return article
    return {}


def _cctv_article_body(soup: BeautifulSoup) -> Tag | None:
    if (container := soup.select_one("#content_area")) and container.get_text(strip=True):
        return container
    # The CCTV article loader inserts this HTML string into #content_area.
    for script in soup.find_all("script", src=False):
        if match := CCTV_INLINE_BODY.search(script.string or ""):
            try:
                html = literal_eval(match[1].replace(r"\/", "/"))
            except (SyntaxError, ValueError):
                continue
            if html.strip():
                return BeautifulSoup(html, "html.parser")
    return None


def _marked_article_body(soup: BeautifulSoup) -> Tag | None:
    for tag in soup.find_all((*CONTENT_CONTAINERS, "span")):
        names = [tag.get("id", ""), *tag.get("class", [])]
        if any(ARTICLE_BODY_NAME.fullmatch(re.sub(r"[^a-z0-9]", "", name.lower())) for name in names):
            if tag.get_text(strip=True):
                return tag
    return None


def _inferred_article_body(scope: Tag) -> Tag | None:
    # Rank compact containers with several substantial paragraphs and little link text.
    stats = {}
    for paragraph in scope.find_all("p"):
        if paragraph.find_parent(("nav", "aside", "header", "footer", "form", "ul", "ol")):
            continue
        text = _clean(paragraph.get_text())
        link_length = sum(len(_clean(link.get_text())) for link in paragraph.find_all("a", href=True))
        if len(text) < 30 or 2 * link_length > len(text):
            continue
        parent = paragraph.find_parent(CONTENT_CONTAINERS)
        if parent is None:
            continue
        wrapper = parent.find_parent(CONTENT_CONTAINERS)
        for container, weight in ((parent, 2), (wrapper, 1)):
            if container is not None and (container is scope or any(owner is scope for owner in container.parents)):
                _, count, size, score = stats.get(id(container), (container, 0, 0, 0))
                stats[id(container)] = (container, count + 1, size + len(text), score + weight * len(text))
    eligible = (record for record in stats.values() if record[1] >= 2 and record[2] >= 120)
    best = max(eligible, key=lambda record: record[3], default=None)
    return best[0] if best else None


def _html_blocks(container: Tag) -> list[str]:
    # Keep text split across inline tags together, then split at block boundaries.
    for block in container.find_all(["p", "li", "div", "section", "br", "blockquote", "h2", "h3", "tr"]):
        block.append("\u2029")
    return container.get_text().split("\u2029")


def _article_heading(soup: BeautifulSoup, declared_title: str, wechat: bool) -> Tag | None:
    if declared_title:
        for tag in soup.find_all(("h1", "h2")):
            if _clean(tag.get_text(" ", strip=True)) == _clean(declared_title):
                return tag
    selectors = ("#activity-name, .rich_media_title",) if wechat else ()
    for selector in (*selectors, "article h1", "main h1", "h1"):
        for tag in soup.select(selector):
            if tag.get_text(strip=True):
                return tag
    return None


def _nearby_publication(title_tag: Tag | None) -> str:
    if title_tag is None:
        return ""
    for sibling in title_tag.find_next_siblings(limit=3):
        text = _clean(sibling.get_text(" ", strip=True))
        if len(text) > 120:
            break
        if ARTICLE_DATE_LABEL.match(text):
            return text
        if stamped := sibling.select_one("time, [itemprop=datePublished], .newstime, .pub-time, .publish-time"):
            return stamped.get("datetime") or stamped.get_text(" ", strip=True)
    return ""


def _html_draft(value: str, final_url: str, media: str, raw: bytes) -> PolicyDraft:
    location = urlsplit(final_url)
    host = location.hostname or ""
    wechat = host == WECHAT_HOST
    cctv = host in {"cctv.cn", "cctv.com"} or host.endswith((".cctv.cn", ".cctv.com"))
    if wechat and location.path.rstrip("/") == "/mp/wappoc_appmsgcaptcha":
        raise ValueError("微信要求完成访问验证。请在微信中打开原文，再使用下方「手动粘贴正文」。")

    charset = re.search(r"charset\s*=\s*['\"]?([\w.-]+)", media, flags=re.I)
    soup = BeautifulSoup(raw, "html.parser", from_encoding=charset[1] if charset else None)
    metadata = {
        (tag.get("property") or tag.get("name") or "").lower(): tag.get("content", "")
        for tag in soup.find_all("meta")
        if tag.get("content")
    }
    declared_title = metadata.get("articletitle") or metadata.get("og:title", "")
    title_tag = _article_heading(soup, declared_title, wechat)
    heading = title_tag.get_text(" ", strip=True) if title_tag else ""
    document_title = soup.title.get_text(" ", strip=True) if soup.title else ""
    selectors = ("#UCAP-CONTENT", ".pages_content", ".TRS_Editor", "#zoom",
                 '[itemprop="articleBody"]')
    if wechat:
        selectors = ("#js_content", ".rich_media_content", *selectors)
    container = _cctv_article_body(soup) if cctv else None
    block_boundaries = wechat or cctv
    if container is None:
        container = next(
            (tag for selector in selectors if (tag := soup.select_one(selector)) and tag.get_text(strip=True)),
            None,
        )
    if container is None:
        container = _marked_article_body(soup)
        block_boundaries = container is not None or block_boundaries
    if container is None:
        articles = soup.find_all("article", limit=2)
        if len(articles) == 1:
            container = articles[0]
    if container is None and wechat:
        page_text = soup.get_text(" ", strip=True)
        if "环境异常" in page_text and "完成验证" in page_text:
            raise ValueError("微信要求完成访问验证。请在微信中打开原文，再使用下方「手动粘贴正文」。")

    time_sources = ("#pubtime", "#pubtime_baidu", ".pages-date", ".pubtime", ".pub-time", ".article-time", "time")
    if wechat:
        time_sources = ("#publish_time", "#js_publish_time", *time_sources)
    candidates = [(_nearby_publication(title_tag), "网页标题旁")]
    for selector in time_sources:
        if tag := soup.select_one(selector):
            candidates.append((tag.get("datetime") or tag.get_text(" ", strip=True), "网页发布时间"))
    if cctv and (tag := soup.select_one(".info")):
        candidates.append((tag.get_text(" ", strip=True), "央视网报道发布时间"))
    candidates.extend(
        (metadata[key], "网页发布元数据")
        for key in ("article:published_time", "pubdate", "publishtime", "publishdate")
        if key in metadata
    )
    if title_tag and (following := title_tag.find_next_sibling()):
        next_text = _clean(following.get_text(" ", strip=True))
        if len(next_text) <= 100:
            candidates.append((next_text, "网页标题旁"))
    text = []
    if container is not None:
        for element in container.select(PAGE_CHROME):
            element.decompose()
        if block_boundaries:
            if not (wechat or cctv) and (inner := _inferred_article_body(container)) is not None and inner is not container:
                original_length = len(container.get_text(strip=True))
                inner_length = len(inner.get_text(strip=True))
                if original_length - inner_length >= 180 and inner_length >= 0.55 * original_length:
                    outer_prose = sum(len(p.get_text(strip=True)) for p in container.find_all("p"))
                    inner_prose = sum(len(p.get_text(strip=True)) for p in inner.find_all("p"))
                    if inner_prose >= 0.9 * outer_prose:
                        container = inner
            text = _html_blocks(container)
        else:
            text = [p.get_text(" ", strip=True) for p in container.find_all(["p", "li"])]
            text = text or container.get_text("\n", strip=True).splitlines()
    structured = {}
    if not any(paragraph.strip() for paragraph in text):
        structured = _structured_article(soup)
        text = structured.get("articleBody", "").splitlines()
        if isinstance(stamp := structured.get("datePublished"), str):
            candidates.append((stamp, "网页发布元数据"))
    has_article_title = heading or declared_title or (document_title and metadata.get("description"))
    if not any(paragraph.strip() for paragraph in text) and has_article_title:
        for element in soup.select(PAGE_CHROME):
            element.decompose()
        if inferred := _inferred_article_body(soup):
            text = _html_blocks(inferred)
        elif (main := soup.find("main")) and main.find("h1"):
            text = [p.get_text(" ", strip=True) for p in main.find_all("p", recursive=False) if not p.find("a", href=True)]
    if not any(paragraph.strip() for paragraph in text):
        raise ValueError("未能从网页响应定位文章正文。可打开原链接后手动粘贴正文，或上传 PDF / DOCX。")

    headline = structured.get("headline")
    title_sources = (
        declared_title,
        heading,
        headline if isinstance(headline, str) else "",
        document_title,
    )
    title = next((cleaned for source in title_sources if (cleaned := _clean(source))), "政策材料")
    segments = _segments((line, None) for line in text)
    clue = next((clue for val, pos in candidates if (clue := _clue(val, pos)).date), None)
    return PolicyDraft(
        title[:240], "html", location.netloc, value.strip(), final_url,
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
