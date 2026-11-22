from contextlib import closing
import hashlib
from io import BytesIO
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from docx import Document
import pymupdf

from src.data.imported_cases import list_imported_cases, load_imported_case, save_imported_case
from src.data.policy_download import download_policy
from src.data.policy_import import import_file, import_link


URL = "https://example.gov.cn/zhengce/policy.html"
HTML = """
<html lang="zh"><head><meta charset="utf-8"><title>政府网站</title>
<meta property="article:published_time" content="2025-03-05T20:30:00Z"></head>
<body><nav>导航项目</nav><article><h1>政策标题</h1>
<p>支持科技企业增加长期投入。</p><p>申报条件以公告为准。</p></article></body></html>
""".encode("utf-8")


def _docx(text: str) -> bytes:
    doc = Document()
    doc.core_properties.title = "测试通知"
    doc.add_paragraph(text)
    output = BytesIO()
    doc.save(output)
    return output.getvalue()


class PolicyImportTests(unittest.TestCase):
    def test_html_source_uses_publication_metadata_and_body(self):
        with patch("src.data.policy_import.download_policy", return_value=(URL, "text/html", HTML)):
            result = import_link(URL)
        self.assertEqual((result.title, result.final_url), ("政策标题", URL))
        self.assertNotIn("导航项目", [segment.text for segment in result.segments])
        self.assertEqual(result.segments[0].paragraph_id, "P001")
        self.assertEqual((result.clue.date, result.clue.time), ("2025-03-06", "04:30:00"))

    def test_pdf_keeps_page_locations_and_blank_scan_is_rejected(self):
        with pymupdf.open() as doc:
            doc.new_page().insert_text((70, 50), "Policy paragraph on the first page.")
            doc.new_page().insert_text((70, 50), "The second page contains another paragraph.")
            result = import_file("policy.pdf", doc.tobytes())
        self.assertEqual([(s.paragraph_id, s.page_no) for s in result.segments], [("P001", 1), ("P002", 2)])
        with pymupdf.open() as scan:
            scan.new_page()
            with self.assertRaisesRegex(ValueError, "未提取到正文"):
                import_file("scan.pdf", scan.tobytes())

    def test_docx_text_and_date_only(self):
        result = import_file("policy.docx", _docx("发布日期：2025年3月5日"))
        self.assertEqual((result.title, result.clue.date, result.clue.time), ("测试通知", "2025-03-05", ""))
        self.assertIsNone(result.segments[0].page_no)
        with self.assertRaises(ValueError):
            import_file("wrong.docx", b"plain text")

    def test_links_validate_destinations_before_connecting(self):
        with patch("src.data.policy_download.socket.getaddrinfo") as resolve:
            for address in ("http://example.gov.cn/policy.html", "https://localhost/index", "https://example.net/"):
                with self.assertRaises(ValueError):
                    download_policy(address)
            resolve.assert_not_called()
        with (
            patch("src.data.policy_download.socket.getaddrinfo", return_value=[(0, 0, 0, "", ("127.0.0.1", 443))]),
            patch("src.data.policy_download._PublicHTTPSConnection") as connection,
        ):
            with self.assertRaisesRegex(ValueError, "公开的服务器"):
                download_policy(URL)
            connection.assert_not_called()

    def test_store_keeps_original_bytes_and_separates_cases(self):
        draft = import_file("a.docx", _docx("第一份政策材料。"))
        other = import_file("b.docx", _docx("第二份政策材料。"))
        with TemporaryDirectory(prefix=".m6-test-", dir=Path(__file__).resolve().parents[1]) as folder:
            path = Path(folder) / "cases.db"
            self.assertEqual(list_imported_cases(path), [])
            args = {"title": "经核对标题", "day": "2025-03-05", "clock": "", "evidence": "仅有公开日期"}
            case_id, inserted = save_imported_case(path, draft, **args)
            self.assertTrue(inserted)
            self.assertEqual(save_imported_case(path, draft, **(args | {"title":"重复材料"})), (case_id, False))
            other_id, _ = save_imported_case(path, other, **(args | {"clock":"15:30"}))
            self.assertNotEqual(case_id, other_id)
            current = load_imported_case(path, case_id)
            self.assertEqual((current.title, current.time_precision, current.published_at), ("经核对标题", "date", ""))
            self.assertIn("第一份政策材料", current.segments[0].text)
            self.assertNotIn("第二份政策材料", current.segments[0].text)
            self.assertEqual(load_imported_case(path, other_id).published_at, "2025-03-05T15:30:00+08:00")
            with closing(sqlite3.connect(path)) as db:
                archived, digest = db.execute("SELECT original, raw_sha256 FROM imported_cases WHERE case_id=?", (case_id,)).fetchone()
            self.assertEqual(archived, draft.raw)
            self.assertEqual(digest, hashlib.sha256(draft.raw).hexdigest())

    def test_invalid_manual_time_leaves_no_case(self):
        draft = import_file("a.docx", _docx("一段政策正文。"))
        with TemporaryDirectory(prefix=".m6-test-", dir=Path(__file__).resolve().parents[1]) as folder:
            path = Path(folder) / "cases.db"
            with self.assertRaisesRegex(ValueError, "公开日期"):
                save_imported_case(path, draft, title="标题", day="", clock="15:00", evidence="")
            self.assertEqual(list_imported_cases(path), [])
            self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
