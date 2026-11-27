"""Render the verified research report as a locally downloadable Word file."""

from io import BytesIO

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.shared import Mm, Pt, RGBColor

from src.report.chart_image import chart_image
from src.report.presentation import Charts, Metadata, METHOD_SOURCE, Table, chart_notes, report_header, report_headline, report_sections, report_title
from src.report.research_report import IMPORTED_TEMPLATE_VERSION, ResearchReport


def render_docx(report: ResearchReport) -> bytes:
    document = Document()
    _style_document(document, report)
    document.core_properties.title = report_title(report) if len(report.outcomes) == 1 else f"{report.title} · 分行业报告"
    document.core_properties.subject = report.title
    document.core_properties.author = "PolicyPulse"

    for index, outcome in enumerate(report.outcomes):
        if index:
            document.add_page_break()
        selected = report.for_industry(outcome["index_code"]) if len(report.outcomes) > 1 else report
        _add_body(document, selected)

    output = BytesIO()
    document.save(output)
    return output.getvalue()


def _add_metadata(document, metadata: Metadata) -> None:
    for label, value in metadata.rows:
        paragraph = document.add_paragraph(style="Report Metadata")
        paragraph.add_run(label + "　").bold = True
        paragraph.add_run(value)


def _add_body(document, report: ResearchReport) -> None:
    document.add_paragraph(report_title(report), style="Title")
    document.add_paragraph(report_headline(report), style="Subtitle")
    _add_metadata(document, report_header(report))
    for heading, blocks in report_sections(report):
        document.add_heading(heading, level=1)
        previous_table = False
        for block in blocks:
            if isinstance(block, Table):
                if previous_table:
                    spacer = document.add_paragraph()
                    spacer.paragraph_format.space_after = Pt(0)
                    spacer.paragraph_format.line_spacing = Pt(3)
                _add_table(document, block.headings, block.rows, block.widths, numeric_start=block.numeric_start)
            elif isinstance(block, Charts):
                document.add_picture(chart_image(block), width=Mm(169))
                for note in chart_notes(block):
                    document.add_paragraph(note, style="Report Metadata")
            elif isinstance(block, tuple):
                document.add_heading(block[0], level=block[1])
            elif isinstance(block, Metadata):
                _add_metadata(document, block)
            else:
                document.add_paragraph(block)
            previous_table = isinstance(block, Table)

    heading = document.add_paragraph(style="Report Metadata")
    heading.paragraph_format.keep_with_next = True
    heading.paragraph_format.space_before = Pt(5)
    heading.add_run("原始来源链接").bold = True
    for index, (name, url) in enumerate((*report.sources, METHOD_SOURCE)):
        if index % 2 == 0:
            paragraph = document.add_paragraph(style="Report Metadata")
        else:
            paragraph.add_run("　·　")
        _add_source_link(paragraph, name, url)

def _style_document(document, report: ResearchReport) -> None:
    section = document.sections[0]
    section.page_width = Mm(210)
    section.page_height = Mm(297)
    section.top_margin = Mm(20)
    section.bottom_margin = Mm(19)
    section.left_margin = section.right_margin = Mm(19)
    for name, size in {
        "Normal": 10.5, "Title": 22, "Subtitle": 12, "Heading 1": 14, "Heading 2": 11, "Heading 3": 10.5,
    }.items():
        style = document.styles[name]
        style.font.name = "Calibri"
        style._element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
        style.font.size = Pt(size)
        style.font.color.rgb = RGBColor.from_string("000000")
        style.paragraph_format.line_spacing = 1.22
        if name in ("Normal", "Subtitle"):
            style.paragraph_format.space_after = Pt(5)
        if name in ("Title", "Subtitle"):
            properties = style._element.get_or_add_pPr()
            border = properties.find(qn("w:pBdr"))
            if border is not None:
                properties.remove(border)
    document.styles["Title"].font.bold = True
    metadata = document.styles.add_style("Report Metadata", document.styles["Normal"].type)
    metadata.base_style = document.styles["Normal"]
    metadata.font.size = Pt(9)
    metadata.paragraph_format.line_spacing = 1.04
    metadata.paragraph_format.space_after = Pt(1)
    if report.template_version == IMPORTED_TEMPLATE_VERSION:
        document.styles["Subtitle"].font.italic = False
    if report.sample:
        header = section.header.paragraphs[0]
        header.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        header.add_run("隔离验收样例").font.size = Pt(9)
    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    footer.add_run("PolicyPulse   ").font.size = Pt(8)
    field = OxmlElement("w:fldSimple")
    field.set(qn("w:instr"), "PAGE")
    footer._p.append(field)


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
