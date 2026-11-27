"""Render the verified research report as a locally downloadable Word file."""

from io import BytesIO

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.shared import Mm, Pt, RGBColor

from src.report.chart_image import chart_image
from src.report.presentation import (
    APPENDIX, Charts, Metadata, METHOD_SOURCE, Table, chart_note, report_header, report_headline, report_sections,
    report_title,
)
from src.report.research_report import ResearchReport


INK = "171E26"
ACCENT = "203951"
MUTED = "46586A"
RULE = "D3DEE6"
SERIF_CJK = "SimSun"
SERIF_LATIN = "Times New Roman"
CONTENT_WIDTH_MM = 165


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


def _add_metadata(document, metadata: Metadata, style: str = "Report Metadata") -> None:
    for label, value in metadata.rows:
        paragraph = document.add_paragraph(style=style)
        paragraph.add_run(label + "　").bold = True
        paragraph.add_run(value)


def _add_body(document, report: ResearchReport) -> None:
    title = report_title(report)
    title_p = document.add_paragraph(style="Title")
    title_run = title_p.add_run(title)
    if len(title) > 38:
        title_run.font.size = Pt(22)
    document.add_paragraph(report_headline(report), style="Subtitle")
    _add_metadata(document, report_header(report), "Report Front Matter")

    for heading, content in report_sections(report):
        section = document.add_heading(heading, level=1)
        if heading == APPENDIX:
            section.paragraph_format.page_break_before = True
            section.paragraph_format.space_before = Pt(0)
        blocks = list(content)
        previous_table = False
        for index, block in enumerate(blocks):
            if isinstance(block, Table):
                if previous_table:
                    document.add_paragraph(style="Report Table Spacer")
                _add_table(document, block)
            elif isinstance(block, Charts):
                _add_charts(document, block)
            elif isinstance(block, tuple):
                document.add_heading(block[0], level=block[1])
            elif isinstance(block, Metadata):
                _add_metadata(document, block)
            else:
                paragraph = document.add_paragraph(block, style="Report Appendix" if heading == APPENDIX else "Normal")
                if previous_table:
                    paragraph.paragraph_format.space_before = Pt(5)
                if index + 1 < len(blocks) and isinstance(blocks[index + 1], Table):
                    paragraph.paragraph_format.keep_with_next = True
            previous_table = isinstance(block, Table)

    paragraph = document.add_paragraph(style="Report Metadata")
    paragraph.paragraph_format.space_before = Pt(3)
    paragraph.add_run("数据与方法来源　").bold = True
    for index, (name, url) in enumerate((*report.sources, METHOD_SOURCE)):
        if index:
            paragraph.add_run(" · ")
        _add_source_link(paragraph, name, url)


def _add_charts(document, block: Charts) -> None:
    figure = document.add_paragraph(style="Report Figure")
    figure.add_run().add_picture(chart_image(block), width=Mm(CONTENT_WIDTH_MM))
    document.add_paragraph(chart_note(block), style="Report Caption")


def _set_fonts(properties) -> None:
    fonts = properties.get_or_add_rFonts()
    for slot in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme", "csTheme"):
        fonts.attrib.pop(qn(f"w:{slot}"), None)
    for slot, name in (("ascii", SERIF_LATIN), ("hAnsi", SERIF_LATIN), ("cs", SERIF_LATIN), ("eastAsia", SERIF_CJK)):
        fonts.set(qn(f"w:{slot}"), name)


def _style_document(document, report: ResearchReport) -> None:
    section = document.sections[0]
    section.page_width = Mm(210)
    section.page_height = Mm(297)
    section.top_margin, section.bottom_margin = Mm(21), Mm(19)
    section.left_margin = section.right_margin = Mm((210 - CONTENT_WIDTH_MM) / 2)
    section.header_distance, section.footer_distance = Mm(10), Mm(9)
    default_fonts = document.styles.element.find(qn("w:docDefaults")).find(qn("w:rPrDefault"))
    _set_fonts(default_fonts.find(qn("w:rPr")))

    for name, (size, before, after, line_spacing, bold, color) in {
        "Normal": (11, 0, 6, 1.24, False, INK),
        "Title": (25, 0, 8, 1.12, True, INK),
        "Subtitle": (13, 0, 8, 1.16, False, ACCENT),
        "Heading 1": (16, 10, 6, 1.16, True, INK),
        "Heading 2": (12.5, 7, 4, 1.17, True, INK),
        "Heading 3": (10.5, 8, 4, 1.12, True, INK),
        "Report Front Matter": (9.5, 0, 3, 1.12, False, MUTED),
        "Report Metadata": (9, 0, 2, 1.10, False, MUTED),
        "Report Appendix": (10, 0, 5, 1.22, False, INK),
        "Report Table": (10, 0, 0, 1.13, False, INK),
        "Report Figure": (10, 3, 3, 1.0, False, INK),
        "Report Caption": (9, 0, 2, 1.12, False, MUTED),
        "Report Table Spacer": (5, 0, 3, 1.0, False, INK),
        "Header": (9, 0, 0, 1.0, False, MUTED),
        "Footer": (9, 0, 0, 1.0, False, MUTED),
    }.items():
        if name.startswith("Report "):
            style = document.styles.add_style(name, WD_STYLE_TYPE.PARAGRAPH)
            style.base_style = document.styles["Normal"]
        else:
            style = document.styles[name]
        _set_fonts(style.element.get_or_add_rPr())
        style.font.size = Pt(size)
        style.font.color.rgb = RGBColor.from_string(color)
        style.font.bold = bold
        style.font.italic = False
        paragraph_format = style.paragraph_format
        paragraph_format.space_before = Pt(before)
        paragraph_format.space_after = Pt(after)
        paragraph_format.line_spacing = line_spacing
        if name in ("Title", "Subtitle"):
            properties = style.element.get_or_add_pPr()
            if (border := properties.find(qn("w:pBdr"))) is not None:
                properties.remove(border)

    for name in ("Title", "Subtitle", "Report Front Matter", "Report Figure", "Heading 1", "Heading 2"):
        document.styles[name].paragraph_format.keep_with_next = True
    document.styles["Report Figure"].paragraph_format.alignment = WD_ALIGN_PARAGRAPH.CENTER
    document.styles["Footer"].paragraph_format.tab_stops.clear_all()
    header = section.header.paragraphs[0]
    header.add_run("PolicyPulse　|　隔离验收样例" if report.sample else "PolicyPulse　|　A 股行业研究")
    _add_rule(header, "bottom")
    footer = section.footer.paragraphs[0]
    _add_rule(footer, "top")
    footer.paragraph_format.tab_stops.add_tab_stop(Mm(CONTENT_WIDTH_MM), WD_TAB_ALIGNMENT.RIGHT)
    footer.add_run("政策事件研究\t")
    field = OxmlElement("w:fldSimple")
    field.set(qn("w:instr"), "PAGE")
    footer._p.append(field)


def _add_rule(paragraph, side: str) -> None:
    borders = OxmlElement("w:pBdr")
    border = OxmlElement(f"w:{side}")
    for name, value in (("val", "single"), ("sz", "4"), ("space", "5"), ("color", RULE)):
        border.set(qn(f"w:{name}"), value)
    borders.append(border)
    paragraph._p.get_or_add_pPr().append(borders)


def _add_table(document, block: Table) -> None:
    table = document.add_table(rows=1, cols=len(block.headings))
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    widths = [width * CONTENT_WIDTH_MM / sum(block.widths) for width in block.widths]
    for column, width in zip(table.columns, widths):
        column.width = Mm(width)
    properties = table._tbl.tblPr
    border = OxmlElement("w:tblBorders")
    for side in ("top", "bottom", "insideH"):
        edge = OxmlElement("w:" + side)
        edge.set(qn("w:val"), "single")
        edge.set(qn("w:color"), RULE)
        edge.set(qn("w:sz"), "4")
        border.append(edge)
    properties.append(border)
    padding = OxmlElement("w:tblCellMar")
    for side, size in (("top", 69), ("bottom", 69), ("left", 110), ("right", 110)):
        edge = OxmlElement("w:" + side)
        edge.set(qn("w:w"), str(size))
        edge.set(qn("w:type"), "dxa")
        padding.append(edge)
    properties.append(padding)

    for index, values in enumerate((block.headings, *block.rows)):
        row = table.rows[0] if index == 0 else table.add_row()
        row_properties = row._tr.get_or_add_trPr()
        row_properties.append(OxmlElement("w:cantSplit"))
        if index == 0:
            row_properties.append(OxmlElement("w:tblHeader"))
        penultimate_numeric_row = block.numeric_start < len(block.headings) and index == len(block.rows) - 1
        keep_with_next = index == 0 or penultimate_numeric_row
        for col, (cell, value, width) in enumerate(zip(row.cells, values, widths)):
            cell.width = Mm(width)
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            if index % 2 == 0:
                shade = OxmlElement("w:shd")
                shade.set(qn("w:fill"), "E9F0F5" if index == 0 else "F6F8FA")
                cell._tc.get_or_add_tcPr().append(shade)
            paragraph = cell.paragraphs[0]
            paragraph.style = "Report Table"
            paragraph.paragraph_format.keep_with_next = keep_with_next
            if col >= block.numeric_start:
                paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            run = paragraph.add_run(value)
            run.bold = index == 0


def _add_source_link(paragraph, name: str, url: str) -> None:
    relationship = paragraph.part.relate_to(url, RT.HYPERLINK, is_external=True)
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("r:id"), relationship)
    run = paragraph.add_run(name)
    _set_fonts(run._element.get_or_add_rPr())
    run.font.color.rgb = RGBColor.from_string("24586C")
    hyperlink.append(run._element)
    paragraph._p.append(hyperlink)
