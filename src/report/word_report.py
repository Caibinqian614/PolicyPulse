"""Render the verified research report as a locally downloadable Word file."""

from io import BytesIO

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.shared import Mm, Pt, RGBColor

from src.report.research_report import (
    DIRECTIONS, IMPORTED_TEMPLATE_VERSION, LIMITATION, RELATIONSHIPS, STATUS, ResearchReport,
    evidence_tags, format_coefficient, format_percent, report_metadata,
)


def render_docx(report: ResearchReport) -> bytes:
    document = Document()
    _style_document(document, report)
    document.core_properties.title = "PolicyPulse 政策事件研究报告"
    document.core_properties.subject = report.title
    document.core_properties.author = "PolicyPulse"

    document.add_paragraph("PolicyPulse 政策事件研究报告", style="Title")
    document.add_paragraph(report.title, style="Subtitle")
    document.add_paragraph(report.scope)
    if report.descriptive:
        paragraph = document.add_paragraph("描述性观察。公开时间仅核实到日期，以下按所选参考交易日计算。")
        paragraph.runs[0].bold = True
    document.add_paragraph(report.overview)

    imported = report.template_version == IMPORTED_TEMPLATE_VERSION
    if report.source_note:
        document.add_paragraph(report.source_note)
    if imported:
        _add_policy_sections(document, report)
    _add_market_sections(document, report)
    if not imported:
        _add_policy_sections(document, report)

    document.add_heading("来源与版本", level=1)
    for name, url in report.sources:
        paragraph = document.add_paragraph()
        if imported:
            paragraph.paragraph_format.keep_with_next = True
        _add_source_link(paragraph, name, url)
    metadata = report_metadata(report)
    for index, (label, value) in enumerate(metadata):
        paragraph = document.add_paragraph()
        paragraph.paragraph_format.space_after = Pt(2)
        if imported:
            paragraph.paragraph_format.keep_with_next = index < len(metadata) - 1
            paragraph.paragraph_format.line_spacing = 1.0
        lead = paragraph.add_run(label + "  ")
        lead.bold = True
        lead.font.size = Pt(9.5)
        paragraph.add_run(value).font.size = Pt(9.5)

    output = BytesIO()
    document.save(output)
    return output.getvalue()


def _add_market_sections(document, report: ResearchReport) -> None:
    document.add_heading("市场反应", level=1)
    _add_table(document, (
        "行业", "估计观测", "事件日 AR", "窗口 CAR", "窗口实际收益",
    ), [
        (
            f"{row['index_name']} {row['index_code']}", str(row["n_obs"]),
            format_percent(row["event_ar"]), format_percent(row["car"]),
            format_percent(row["window_actual_return"]),
        )
        for row in report.outcomes
    ], [36, 24, 34, 34, 44])

    document.add_heading("逐日结果", level=2)
    _add_table(document, ("行业", "交易日", "实际收益", "基准收益", "预期收益", "AR", "CAR"), [
        (row["index_name"], row["trade_date"], *(
            format_percent(row[key]) for key in (
                "actual_return", "benchmark_return", "expected_return", "abnormal_return", "car",
            )
        ))
        for row in report.daily_rows
    ], [25, 29, 24, 24, 24, 23, 23], numeric_start=2)

    if report.template_version == IMPORTED_TEMPLATE_VERSION:
        document.add_heading("方向对照", level=2)
        for row in report.outcomes:
            document.add_paragraph(f"{row['index_name']}（{row['index_code']}） {row['direction_comparison']}。")
        left, right = report.inputs["estimation_window"]
        threshold = report.inputs["car_epsilon"] * 100
        document.add_paragraph(f"估计窗口 [{left},{right}]。方向对照的接近零区间为 ±{threshold:.2f} 个百分点。")

    document.add_heading("回归口径与限制", level=2)
    paragraphs = []
    for row in report.outcomes:
        paragraphs.append(
            f"{row['index_name']}（{STATUS.get(row['status'], row['status'])}）"
            f"{row['estimation_start']} 至 {row['estimation_end']}，"
            f"α {format_coefficient(row['alpha'])}，β {format_coefficient(row['beta'])}，"
            f"R² {format_coefficient(row['r_squared'])}。"
        )
    for text in paragraphs:
        document.add_paragraph(text)
    document.add_paragraph(
        "每日 AR 为行业实际收益与市场模型预期收益之差。窗口 CAR 为每日 AR 加总，"
        "窗口实际收益按日复利。" + LIMITATION
    )


def _add_policy_sections(document, report: ResearchReport) -> None:
    document.add_heading("政策依据与行业假设", level=1)
    if report.policy_tools:
        document.add_heading("模型提取的政策工具", level=2)
        for fact in report.policy_tools:
            document.add_paragraph(f"{fact['text']}（{evidence_tags(fact, report.pages)}）", style="List Bullet")
    for item in report.hypotheses:
        document.add_heading(f"{item['industry_name']} {item['industry_code']}", level=2)
        decision = "修改后确认" if item["review_status"] == "edited" else "确认"
        document.add_paragraph(
            f"{item['hypothesis_id']} · {RELATIONSHIPS[item['relationship']]}影响 · "
            f"{DIRECTIONS[item['direction']]} · {decision}（复核 {item['review_id']}，{item['reviewer']}）"
        )
        document.add_paragraph(item["mechanism"])
        representative = item["evidence"][0]
        document.add_paragraph(f"原文定位 {evidence_tags(item, report.pages)}。引文示例 “{representative['quote']}”")
        if item["uncertainties"]:
            document.add_paragraph("不确定性包括" + "、".join(u.rstrip("。") for u in item["uncertainties"]) + "。")


def _style_document(document, report: ResearchReport) -> None:
    section = document.sections[0]
    section.page_width = Mm(210)
    section.page_height = Mm(297)
    section.top_margin = Mm(20)
    section.bottom_margin = Mm(19)
    section.left_margin = section.right_margin = Mm(19)
    for name, size in {
        "Normal": 10.5, "Title": 22, "Subtitle": 12, "Heading 1": 14, "Heading 2": 11, "List Bullet": 10.5,
    }.items():
        style = document.styles[name]
        style.font.name = "Calibri"
        style._element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
        style.font.size = Pt(size)
        style.font.color.rgb = RGBColor.from_string("000000")
        style.paragraph_format.line_spacing = 1.22
        if name in ("Normal", "List Bullet", "Subtitle"):
            style.paragraph_format.space_after = Pt(5)
        if name in ("Title", "Subtitle"):
            properties = style._element.get_or_add_pPr()
            border = properties.find(qn("w:pBdr"))
            if border is not None:
                properties.remove(border)
    document.styles["Title"].font.bold = True
    if report.template_version == IMPORTED_TEMPLATE_VERSION:
        document.styles["Subtitle"].font.italic = False
    if report.sample:
        header = section.header.paragraphs[0]
        header.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        header.add_run("隔离验收样例").font.size = Pt(9)


def _add_table(document, headings, rows, widths, *, numeric_start=1) -> None:
    table = document.add_table(rows=1, cols=len(headings))
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    for column, width in zip(table.columns, widths):
        column.width = Mm(width)
    properties = table._tbl.tblPr
    border = OxmlElement("w:tblBorders")
    for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
        edge = OxmlElement("w:" + side)
        edge.set(qn("w:val"), "single")
        edge.set(qn("w:color"), "D9D9D9")
        edge.set(qn("w:sz"), "4")
        border.append(edge)
    properties.append(border)
    padding = OxmlElement("w:tblCellMar")
    for side, size in (("top", 85), ("bottom", 85), ("left", 115), ("right", 115)):
        edge = OxmlElement("w:" + side)
        edge.set(qn("w:w"), str(size))
        edge.set(qn("w:type"), "dxa")
        padding.append(edge)
    properties.append(padding)

    for index, values in enumerate((headings, *rows)):
        row = table.rows[0] if index == 0 else table.add_row()
        row_properties = row._tr.get_or_add_trPr()
        row_properties.append(OxmlElement("w:cantSplit"))
        if index == 0:
            row_properties.append(OxmlElement("w:tblHeader"))
        for col, (cell, value, width) in enumerate(zip(row.cells, values, widths)):
            cell.width = Mm(width)
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            if index == 0:
                shade = OxmlElement("w:shd")
                shade.set(qn("w:fill"), "E8F0F4")
                cell._tc.get_or_add_tcPr().append(shade)
            paragraph = cell.paragraphs[0]
            paragraph.paragraph_format.space_after = Pt(0)
            paragraph.paragraph_format.keep_with_next = index == 0
            if col >= numeric_start:
                paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            run = paragraph.add_run(value)
            run.font.size = Pt(9.5)
            run.bold = index == 0


def _add_source_link(paragraph, name: str, url: str) -> None:
    relationship = paragraph.part.relate_to(url, RT.HYPERLINK, is_external=True)
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("r:id"), relationship)
    run = OxmlElement("w:r")
    properties = OxmlElement("w:rPr")
    color = OxmlElement("w:color")
    color.set(qn("w:val"), "24586C")
    properties.append(color)
    run.append(properties)
    text = OxmlElement("w:t")
    text.text = name
    run.append(text)
    hyperlink.append(run)
    paragraph._p.append(hyperlink)
