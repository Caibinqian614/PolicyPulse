"""Import and review policy material in the browser."""

from pathlib import Path
import sqlite3

import streamlit as st

from src.data.imported_cases import ImportedCase, save_imported_case
from src.data.policy_download import MAX_DOCUMENT_BYTES, is_government_url
from src.data.policy_import import MAX_TEXT_CHARS, PublicationClue, Segment, import_file, import_link, import_pasted_text


NEW_CASE = "new"
DEMO_CASE = "demo"
CASE_LIBRARY = "library"


def _source(name: str, url: str, kind: str) -> None:
    if url:
        st.link_button("打开政策来源", url)
        if kind == "text":
            st.caption("本案正文由用户粘贴。请对照来源页面核对内容及完整性。")
        if not is_government_url(url):
            st.warning("来源域名不属于 gov.cn。请对照发布机构的原始公告，核对正文及首次公开时间。")
    else:
        st.text(f"上传文件  {name}")


def _clue(clue: PublicationClue) -> None:
    if clue.evidence:
        st.text(f"来源中的公开时间线索  {clue.evidence}")
    else:
        st.caption("材料中未识别到明确的公开时间，可按来源填写或留空。")


def _preview(segments: tuple[Segment, ...]) -> None:
    ocr_pages = {segment.page_no for segment in segments if segment.from_ocr}
    if ocr_pages:
        st.warning(f"{len(ocr_pages)} 页使用本机 OCR 识别。请对照原 PDF 核对日期、数字和引文。")
    with st.expander(f"查看政策原文（{len(segments)} 段）", expanded=True):
        blocks = [
            f"{segment.paragraph_id}{f' · 第 {segment.page_no} 页' if segment.page_no else ''}"
            f"{' · OCR' if segment.from_ocr else ''}  {segment.text}"
            for segment in segments
        ]
        st.code("\n\n".join(blocks), language=None, wrap_lines=True, height=330)


def render_case_library(cases: list[tuple[str, str]]) -> None:
    st.header("案例列表")
    if not cases:
        st.info("保存政策材料后，案例会出现在这里。")
        return
    keyword = st.text_input("搜索案例", placeholder="输入政策标题或案例 ID").strip().casefold()
    visible = [(case_id,title) for case_id,title in cases if keyword in title.casefold() or keyword in case_id]
    if not visible:
        st.info("没有匹配的案例。")
    for case_id, title in visible:
        label, action = st.columns([5,1], vertical_alignment="center")
        with label:
            st.text(title)
            st.caption(case_id)
        with action:
            if st.button("打开案例", key=f"m9_open_{case_id}"):
                st.session_state["m6_next_case"] = case_id
                st.rerun()


def render_new_case(store_path: Path) -> None:
    st.header("新建分析")
    mode = st.radio("材料来源", ["政策链接", "上传文件"], horizontal=True)
    by_link = mode == "政策链接"
    if by_link:
        url = st.text_input("政策链接", placeholder="https://…", max_chars=2000)
        st.caption("请优先使用政府官方网站发布的政策原文，选择域名为 `gov.cn` 或以 `.gov.cn` 结尾的链接。若页面要求登录、验证，或正文提取失败，可手动粘贴正文。")
    else:
        file = st.file_uploader("政策文件", type=["pdf", "docx"], max_upload_size=MAX_DOCUMENT_BYTES // (1024 * 1024))
        st.caption("支持 PDF 和 DOCX，每份最多 10 MiB。Windows 可在本机识别没有可提取文字的页面。")

    fingerprint = (mode, url.strip()) if by_link else (mode, file.file_id if file else None)
    prepared = None
    extract_failed = False
    if st.button("提取正文", type="primary"):
        st.session_state.pop("m6_draft", None)
        try:
            with st.spinner("正在提取政策正文，图像页面需要逐页识别…"):
                if by_link:
                    prepared = import_link(url)
                elif file is not None:
                    prepared = import_file(file.name, file.getvalue())
                else:
                    raise ValueError("请先上传政策文件。")
        except ValueError as error:
            extract_failed = True
            st.error(str(error))

    if by_link and url.strip():
        with st.expander("手动粘贴正文", expanded=extract_failed):
            st.caption("打开上方来源链接，复制文章标题和正文。图片为主的材料可另存为 PDF 后上传。")
            with st.form(f"m6_paste_{hash(url.strip())}"):
                article_title = st.text_input("文章标题", max_chars=240)
                body = st.text_area("文章正文", max_chars=MAX_TEXT_CHARS, height=170)
                pasted = st.form_submit_button("核对粘贴的正文")
            if pasted:
                st.session_state.pop("m6_draft", None)
                try:
                    prepared = import_pasted_text(url, article_title, body)
                except ValueError as error:
                    st.error(str(error))

    if prepared is not None:
        st.session_state["m6_draft"] = prepared
        st.session_state["m6_draft_input"] = fingerprint
        st.session_state["m6_draft_revision"] = st.session_state.get("m6_draft_revision", 0) + 1

    draft = st.session_state.get("m6_draft")
    if draft is None or st.session_state.get("m6_draft_input") != fingerprint:
        return

    st.subheader("核对材料")
    _source(draft.source_name, draft.final_url, draft.source_kind)
    _clue(draft.clue)
    if draft.unreadable_pages:
        pages = "、".join(map(str, draft.unreadable_pages))
        st.warning(f"第 {pages} 页未识别到文字。请核对缺失页面后再保存。")
    revision = st.session_state["m6_draft_revision"]
    _preview(draft.segments)
    with st.form(f"m6_save_{revision}"):
        name = st.text_input("案例标题", draft.title, max_chars=240)
        left, right = st.columns(2)
        with left:
            day = st.text_input("公开日期", draft.clue.date, placeholder="YYYY-MM-DD", max_chars=10)
        with right:
            clock = st.text_input("公开时间（北京时间）", draft.clue.time, placeholder="HH:MM，可留空", max_chars=8)
        evidence = st.text_area("公开时间依据", draft.clue.evidence, max_chars=500)
        submitted = st.form_submit_button("保存案例", type="primary")

    if submitted:
        try:
            case_id, inserted = save_imported_case(
                store_path, draft, title=name, day=day, clock=clock, evidence=evidence,
            )
        except (OSError, sqlite3.Error, ValueError) as error:
            st.error(f"案例未保存。{error}")
        else:
            st.session_state.pop("m6_draft", None)
            st.session_state["m6_next_case"] = case_id
            st.session_state["m6_notice"] = "案例已保存。" if inserted else "相同正文已归档，已打开原案例。"
            st.rerun()


def render_imported_case(case: ImportedCase) -> None:
    st.header("案例与资料")
    st.text(case.title)
    st.caption(f"案例 {case.case_id} · 文档 {case.doc_id}")
    _source(case.source_name, case.final_url, case.source_kind)
    shown = {
        "datetime": case.published_at,
        "date": f"{case.published_date}（仅日期）",
        "unknown": "待确认",
    }
    st.text(f"已登记公开时间  {shown[case.time_precision]}")
    if case.time_evidence:
        st.text(f"时间依据  {case.time_evidence}")
    if case.coverage_note:
        st.warning(case.coverage_note)
    _clue(case.clue)
    _preview(case.segments)
