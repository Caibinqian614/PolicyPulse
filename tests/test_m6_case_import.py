from contextlib import closing
import hashlib
from io import BytesIO
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, call, patch

from docx import Document
import pymupdf

from src.data.imported_cases import list_imported_cases, load_imported_case, save_imported_case
from src.data.policy_download import download_policy
from src.data.pdf_ocr import read_ocr_paragraphs
from src.data.policy_import import import_file, import_link, import_pasted_text


URL = "https://example.gov.cn/zhengce/policy.html"
WECHAT_URL = "https://mp.weixin.qq.com/s/example"
WECHAT_VERIFICATION = "https://mp.weixin.qq.com/mp/wappoc_appmsgcaptcha"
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

    def test_wechat_extracts_article_sections_and_ignores_page_chrome(self):
        html = """
        <h1 id="activity-name">公众号文章</h1><time id="publish_time">2025-03-06 09:30</time>
        <div id="js_content" style="visibility: hidden">
        <section><span>支持</span><strong>科技创新</strong>。</section>
        <section><p>申请按规定进行。</p></section></div><aside>转发与关注</aside>
        """.encode("utf-8")
        with patch("src.data.policy_import.download_policy", return_value=(WECHAT_URL, "text/html; charset=UTF-8", html)):
            result = import_link(WECHAT_URL)
        self.assertEqual(result.title, "公众号文章")
        self.assertEqual([s.text for s in result.segments], ["支持科技创新。", "申请按规定进行。"])
        self.assertEqual((result.clue.date, result.clue.time), ("2025-03-06", "09:30:00"))

    def test_wechat_verification_recommends_paste_without_archiving_the_page(self):
        html = "<main>环境异常，请完成验证</main>".encode("utf-8")
        with patch("src.data.policy_import.download_policy", return_value=(WECHAT_VERIFICATION, "text/html", html)):
            with self.assertRaisesRegex(ValueError, "微信要求完成访问验证.*手动粘贴正文"):
                import_link(WECHAT_URL)

    def test_cctv_reads_article_from_inline_payload_when_visible_body_is_empty(self):
        url = "https://news.cctv.cn/2026/11/13/ARTIexample.shtml"
        html = r"""
        <main><h1>储能政策报道</h1><div class="info">来源：央视新闻 | 2026年11月13日 15:58:58</div>
        <div id="content_area"></div></main>
        <script type="text/javascript">
        var contentdate = '<p>强化&nbsp;<strong>产业支持</strong>。</p>\n<p>项目名为 \'示例\'。</p>'
        </script><div class="aside"><p>推荐新闻</p></div>
        """.encode("utf-8")
        with patch("src.data.policy_import.download_policy", return_value=(url, "text/html; charset=UTF-8", html)):
            result = import_link(url)
        self.assertEqual(result.title, "储能政策报道")
        self.assertEqual([s.text for s in result.segments], ["强化 产业支持。", "项目名为 '示例'。"])
        self.assertEqual((result.clue.date, result.clue.time), ("2026-11-13", "15:58:58"))
        self.assertEqual(result.raw, html)
        self.assertEqual(result.final_url, url)

    def test_cctv_prefers_populated_article_html(self):
        url = "https://news.cctv.cn/2026/11/13/ARTIexample.shtml"
        html = """
        <h1>政策报道</h1><div id="content_area"><p>网页正文。</p></div>
        <script>var contentdate = '<p>旧版本正文。</p>';</script>
        """.encode("utf-8")
        with patch("src.data.policy_import.download_policy", return_value=(url, "text/html; charset=UTF-8", html)):
            result = import_link(url)
        self.assertEqual([s.text for s in result.segments], ["网页正文。"])

    def test_reads_structured_article_body_when_html_has_no_article_container(self):
        url = "https://news.example.org/policy.html"
        html = r"""
        <script type="application/ld+json">
        {"@graph":[{"headline":"产业政策报道","articleBody":"明确支持对象。\n下一段报道。","datePublished":"2025-03-06"}]}
        </script><div>导航</div>
        """.encode("utf-8")
        with patch("src.data.policy_import.download_policy", return_value=(url, "text/html; charset=UTF-8", html)):
            result = import_link(url)
        self.assertEqual(result.title, "产业政策报道")
        self.assertEqual([s.text for s in result.segments], ["明确支持对象。", "下一段报道。"])
        self.assertEqual(result.clue.date, "2025-03-06")

    def test_recognizes_body_names_across_html_naming_conventions(self):
        url = "https://news.example.org/policy.html"
        for label in ("article_content", "article-content", "articleContent", "entry-body"):
            with self.subTest(label=label):
                html = f"""
                <h1>公告解读</h1><span id="pubtime_baidu">2025-09-02 17:51:15</span>
                <div class="{label}"><div><p>第一条<strong>政策规定</strong>。</p><p>第二条政策规定。</p></div></div>
                <div><p>猜你喜欢</p></div>
                """.encode("utf-8")
                with patch("src.data.policy_import.download_policy", return_value=(url, "text/html; charset=UTF-8", html)):
                    result = import_link(url)
                self.assertEqual([s.text for s in result.segments], ["第一条政策规定。", "第二条政策规定。"])
                self.assertEqual(result.clue.time, "17:51:15")

    def test_infers_article_body_by_prose_when_page_has_no_article_markup(self):
        url = "https://publisher.example.net/234"
        paragraphs = [
            "有关部门提出根据现有设备运行情况逐步完善相关管理制度，支持符合条件的生产主体办理备案。",
            "各地可以结合实际明确项目申报时间和范围，并按相关标准公开有关项目的核验和评估结果。",
            "经营机构应当按照新规定建立项目跟踪记录，全面说明资金来源、资金用途和主要实施进度。",
        ]
        content = "".join(f"<p>{text}</p>" for text in paragraphs)
        html = f"""
        <header><h1><img src="logo.png" alt="站点标识"></h1><h1>新规解读</h1></header>
        <div data-layout="x17"><h2>实施要求</h2>{content}</div>
        <aside><div>{content * 3}</div></aside>
        """.encode("utf-8")
        with patch("src.data.policy_import.download_policy", return_value=(url, "text/html; charset=UTF-8", html)):
            result = import_link(url)
        self.assertEqual(result.title, "新规解读")
        self.assertEqual([s.text for s in result.segments], ["实施要求", *paragraphs])

    def test_article_metadata_finds_correct_heading_and_visible_publication_date(self):
        url = "https://publisher.example.net/release"
        html = """
        <meta name="ArticleTitle" content="发布会政策全文">
        <meta name="PubDate" content="2026-08-01 21:47:08">
        <h2>发布会政策全文</h2><div>日期：2024-09-24 来源：发布机构</div>
        <div id="article-body"><p>发布会正文。</p></div>
        <div><h1>网站年度报表</h1></div>
        """.encode("utf-8")
        with patch("src.data.policy_import.download_policy", return_value=(url, "text/html; charset=UTF-8", html)):
            result = import_link(url)
        self.assertEqual(result.title, "发布会政策全文")
        self.assertEqual((result.clue.date, result.clue.time), ("2024-09-24", ""))
        self.assertEqual([s.text for s in result.segments], ["发布会正文。"])

    def test_marked_wrapper_prefers_prose_over_surrounding_widgets(self):
        url = "https://publisher.example.net/policy"
        first = "政策机构明确了投资管理的适用范围和具体步骤，并规定受理、审查、公告和反馈的流程。" * 5
        second = "申请主体应当提交项目登记、执行进度和财务状况等材料，以便核对有关条件是否满足。" * 5
        widget = "站点版权与推荐内容，仅供读者继续浏览。" * 10
        html = f"""
        <h1>政策全文</h1><div class="article_content">
        <div><p>{first}</p><p>{second}</p></div><div>{widget}</div>
        </div>
        """.encode("utf-8")
        with patch("src.data.policy_import.download_policy", return_value=(url, "text/html; charset=UTF-8", html)):
            result = import_link(url)
        self.assertEqual([s.text for s in result.segments], [first, second])

    def test_issue_date_by_headline_takes_precedence_over_template_metadata(self):
        url = "https://newspaper.example.org/issue.html"
        html = """
        <meta name="publishdate" content="2013-07-17">
        <h1>政策解读</h1><h2></h2><p class="sec">第 5 版
        <span class="newstime">2025年04月03日</span></p>
        <article><p>这是一篇政策解读。</p></article>
        """.encode("utf-8")
        with patch("src.data.policy_import.download_policy", return_value=(url, "text/html; charset=UTF-8", html)):
            result = import_link(url)
        self.assertEqual(result.clue.date, "2025-04-03")
        self.assertEqual(result.clue.evidence, "网页标题旁 · 2025年04月03日")

    def test_document_title_and_content_body_can_import_without_h1(self):
        url = "https://publisher.example.net/layout"
        html = """
        <head><title>关于资金使用的公告</title></head>
        <div id="ContentBody"><p>先按规定备案。</p><p>再核对资金用途。</p></div>
        """.encode("utf-8")
        with patch("src.data.policy_import.download_policy", return_value=(url, "text/html; charset=UTF-8", html)):
            result = import_link(url)
        self.assertEqual(result.title, "关于资金使用的公告")
        self.assertEqual([s.text for s in result.segments], ["先按规定备案。", "再核对资金用途。"])

    def test_does_not_import_a_news_listing_as_article_text(self):
        url = "https://publisher.example.net/"
        teaser = "点击查看各地产业政策从申报到落地的最新动态，附项目名单及相关事项的办理指南与联系方式。"
        links = "".join(f'<li><p><a href="/{i}">{teaser}</a></p></li>' for i in range(8))
        html = f"<main><h1>政策新闻列表</h1><ul>{links}</ul></main>".encode("utf-8")
        with patch("src.data.policy_import.download_policy", return_value=(url, "text/html; charset=UTF-8", html)):
            with self.assertRaisesRegex(ValueError, "未能从网页响应定位文章正文"):
                import_link(url)

    def test_pasted_article_can_be_reopened_with_provenance_without_downloading(self):
        source = "http://example.org/news/#body"
        body = "第一段政策正文。\r\n\r\n第二段政策正文。"
        with patch("src.data.policy_import.download_policy") as download:
            draft = import_pasted_text(source, "转载文章", body)
            download.assert_not_called()
        self.assertEqual(draft.raw, body.encode("utf-8"))
        self.assertEqual([s.paragraph_id for s in draft.segments], ["P001", "P002"])
        with TemporaryDirectory() as folder:
            path = Path(folder) / "cases.db"
            case_id, _ = save_imported_case(path, draft, title=draft.title, day="", clock="", evidence="")
            case = load_imported_case(path, case_id)
        self.assertEqual((case.source_kind, case.source_url, case.final_url), ("text", source, source))
        self.assertEqual(case.segments, draft.segments)

    def test_pdf_keeps_page_locations_and_blank_scan_is_rejected(self):
        with pymupdf.open() as doc:
            doc.new_page().insert_text((70, 50), "Policy paragraph on the first page.")
            doc.new_page().insert_text((70, 50), "The second page contains another paragraph.")
            result = import_file("policy.pdf", doc.tobytes())
        self.assertEqual([(s.paragraph_id, s.page_no) for s in result.segments], [("P001", 1), ("P002", 2)])
        self.assertFalse(any(s.from_ocr for s in result.segments))
        with pymupdf.open() as scan:
            scan.new_page()
            with patch("src.data.policy_import.read_ocr_paragraphs") as ocr:
                with self.assertRaisesRegex(ValueError, "未提取到正文"):
                    import_file("blank.pdf", scan.tobytes())
                ocr.assert_not_called()

    def test_pdf_mixes_native_and_vector_pages_and_reports_unreadable_pages(self):
        with pymupdf.open() as doc:
            doc.new_page().draw_rect((72, 50, 180, 80), fill=(0, 0, 0))
            doc.new_page().insert_text((72, 50), "Second page selectable.")
            doc.new_page().draw_rect((72, 50, 180, 80), fill=(0, 0, 0))
            raw = doc.tobytes()

        def recognize(folder, pages):
            self.assertEqual(pages, [1, 3])
            self.assertEqual({p.name for p in folder.iterdir()}, {"001.png", "003.png"})
            return {1: ["第一页为图形文字。"], 3: []}

        with (patch("src.data.policy_import.read_ocr_paragraphs", side_effect=recognize),
              patch("src.data.policy_import.download_policy", return_value=(URL, "application/pdf", raw))):
            draft = import_link(URL)
        self.assertEqual(draft.final_url, URL)
        self.assertEqual(draft.unreadable_pages, (3,))
        self.assertEqual([(s.paragraph_id, s.page_no, s.from_ocr) for s in draft.segments],
                         [("P001", 1, True), ("P002", 2, False)])
        with TemporaryDirectory(prefix=".m6-ocr-test-", dir=Path(__file__).resolve().parents[1]) as folder:
            db = Path(folder) / "cases.db"
            case_id, _ = save_imported_case(db, draft, title="混合 PDF", day="", clock="", evidence="")
            saved = load_imported_case(db, case_id)
            self.assertEqual(saved.segments, draft.segments)
            self.assertEqual(saved.unreadable_pages, (3,))
            self.assertIn("第 3 页", saved.coverage_note)
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("ALTER TABLE imported_cases DROP COLUMN unreadable_pages")
            legacy = load_imported_case(db, case_id)
            self.assertIsNone(legacy.unreadable_pages)
            self.assertIn("重新提取", legacy.coverage_note)
            self.assertEqual(save_imported_case(db, draft, title="混合 PDF", day="", clock="", evidence=""),
                             (case_id, False))
            self.assertEqual(load_imported_case(db, case_id).unreadable_pages, (3,))

    def test_ocr_groups_adjacent_lines_and_rejects_missing_pages(self):
        lines = [{"text": "申 报 条 件", "top": 0, "bottom": 20},
                 {"text": "以 公 告 为 准。", "top": 30, "bottom": 50},
                 {"text": "第 二 条", "top": 95, "bottom": 115}]
        with patch("src.data.pdf_ocr._run_windows_ocr", return_value={"001": lines}):
            self.assertEqual(read_ocr_paragraphs(Path("unused"), [1]), {1: ["申报条件以公告为准。", "第二条"]})
            with self.assertRaisesRegex(ValueError, "未返回全部页码"):
                read_ocr_paragraphs(Path("unused"), [1, 2])

    def test_docx_text_and_date_only(self):
        result = import_file("policy.docx", _docx("发布日期：2025年3月5日"))
        self.assertEqual((result.title, result.clue.date, result.clue.time), ("测试通知", "2025-03-05", ""))
        self.assertIsNone(result.segments[0].page_no)
        with self.assertRaises(ValueError):
            import_file("wrong.docx", b"plain text")

    def test_links_validate_destinations_before_connecting(self):
        with patch("src.data.policy_download.socket.getaddrinfo") as resolve:
            for address in (
                "http://example.gov.cn/policy.html",
                "https://localhost/index",
                "https://example.org:8443/policy.html",
                "https://user@example.org/policy.html",
            ):
                with self.subTest(address=address), self.assertRaisesRegex(ValueError, "HTTPS 链接"):
                    download_policy(address)
            resolve.assert_not_called()
        with (
            patch("src.data.policy_download.socket.getaddrinfo", return_value=[(0, 0, 0, "", ("127.0.0.1", 443))]),
            patch("src.data.policy_download._PublicHTTPSConnection") as connection,
        ):
            with self.assertRaisesRegex(ValueError, "公开的服务器"):
                download_policy(URL)
            connection.assert_not_called()

    def test_public_link_import_retains_original_url_and_final_destination(self):
        original = "https://example.org/政策"
        final = "https://publisher.example.net/policy.html"
        redirect = MagicMock(status=302)
        redirect.getheader.return_value = final
        document = MagicMock(status=200)
        document.getheader.return_value = "text/html"
        document.read1.side_effect = [HTML, b""]
        with (
            patch("src.data.policy_download._public_address", return_value="8.8.8.8") as resolve,
            patch("src.data.policy_download._PublicHTTPSConnection") as connect,
        ):
            conn = connect.return_value
            conn.getresponse.return_value.__enter__.side_effect = [redirect, document]
            result = import_link(original)
        self.assertEqual(resolve.call_args_list, [call("example.org"), call("publisher.example.net")])
        self.assertEqual(connect.call_args_list, [call("example.org", "8.8.8.8"), call("publisher.example.net", "8.8.8.8")])
        self.assertEqual(conn.request.call_args_list[0].args[:2], ("GET", "/%E6%94%BF%E7%AD%96"))
        self.assertEqual((result.source_url, result.final_url, result.title), (original, final, "政策标题"))

    def test_redirect_to_nonpublic_address_is_rejected_before_connecting(self):
        with (
            patch("src.data.policy_download.socket.getaddrinfo", side_effect=[
                [(0, 0, 0, "", ("8.8.8.8", 443))],
                [(0, 0, 0, "", ("127.0.0.1", 443))],
            ]),
            patch("src.data.policy_download._PublicHTTPSConnection") as connect,
        ):
            response = connect.return_value.getresponse.return_value.__enter__.return_value
            response.status = 302
            response.getheader.return_value = "https://internal.example.org/policy.html"
            with self.assertRaisesRegex(ValueError, "公开的服务器"):
                download_policy(URL)
            connect.assert_called_once_with("example.gov.cn", "8.8.8.8")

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
