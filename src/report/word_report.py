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
    Charts, Metadata, METHOD_SOURCE, Table, chart_notes, report_header, report_headline, report_sections, report_title,
)
from src.report.research_report import ResearchReport


INK = "000000"
ACCENT = "203951"
MUTED = "46586A"
RULE = "D9D9D9"
SERIF_CJK = "SimSun"
SERIF_LATIN = "Times New Roman"
CONTENT_WIDTH_MM = 172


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


def _add_metadata(
    document, metadata: Metadata, style: str = "Report Metadata", *, keep_with_sources: bool = False,
) -> None:
    for label, value in metadata.rows:
        paragraph = document.add_paragraph(style=style)
        if keep_with_sources:
            paragraph.paragraph_format.keep_with_next = True
        paragraph.add_run(label + "　").bold = True
        paragraph.add_run(value)


def _add_body(document, report: ResearchReport) -> None:
    document.add_paragraph(report_title(report), style="Title")
    document.add_paragraph(report_headline(report), style="Subtitle")
    _add_metadata(document, report_header(report), "Report Front Matter")

    for section_number, (heading, content) in enumerate(report_sections(report)):
        document.add_heading(heading, level=1)
        blocks = list(content)
        previous_table = False
        for index, block in enumerate(blocks):
            if isinstance(block, Table):
                if previous_table:
                    document.add_paragraph(style="Report Table Spacer")
                _add_table(document, block, summary=section_number == 0)
            elif isinstance(block, Charts):
                _add_charts(document, block)
            elif isinstance(block, tuple):
                document.add_heading(block[0], level=block[1])
            elif isinstance(block, Metadata):
                _add_metadata(document, block, keep_with_sources=heading.startswith("附录二"))
            else:
                paragraph = document.add_paragraph(block)
                if previous_table:
                    paragraph.paragraph_format.space_before = Pt(5)
                if index + 1 < len(blocks) and isinstance(blocks[index + 1], Table):
                    paragraph.paragraph_format.keep_with_next = True
            previous_table = isinstance(block, Table)

    document.add_heading("原始来源链接", level=2)
    sources = [*report.sources, METHOD_SOURCE]
    for index, (name, url) in enumerate(sources):
        if index % 2 == 0:
            paragraph = document.add_paragraph(style="Report Metadata")
            paragraph.paragraph_format.keep_with_next = index + 2 < len(sources)
        else:
            paragraph.add_run("　·　")
        _add_source_link(paragraph, name, url)


def _add_charts(document, block: Charts) -> None:
    figure = document.add_paragraph(style="Report Figure")
    figure.add_run().add_picture(chart_image(block), width=Mm(CONTENT_WIDTH_MM))
    notes = chart_notes(block)
    for index, note in enumerate(notes):
        paragraph = document.add_paragraph(note, style="Report Caption")
        paragraph.paragraph_format.keep_with_next = index < len(notes) - 1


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
    section.top_margin = section.bottom_margin = Mm(17)
    section.left_margin = section.right_margin = Mm((210 - CONTENT_WIDTH_MM) / 2)
    section.header_distance = section.footer_distance = Mm(8)
    default_fonts = document.styles.element.find(qn("w:docDefaults")).find(qn("w:rPrDefault"))
    _set_fonts(default_fonts.find(qn("w:rPr")))

    for name, (size, before, after, line_spacing, bold, color) in {
        "Normal": (10.5, 0, 6, 1.23, False, INK),
        "Title": (22, 0, 6, 1.12, True, INK),
        "Subtitle": (11.5, 0, 9, 1.15, True, INK),
        "Heading 1": (14, 13, 6, 1.12, True, INK),
        "Heading 2": (11.5, 9, 4, 1.12, True, INK),
        "Heading 3": (10.5, 8, 4, 1.12, True, INK),
        "Report Front Matter": (9.5, 0, 3, 1.12, False, MUTED),
        "Report Metadata": (9, 0, 2, 1.10, False, MUTED),
        "Report Table": (9.5, 0, 0, 1.13, False, INK),
        "Report Figure": (10, 7, 3, 1.0, False, INK),
        "Report Caption": (9, 0, 2, 1.12, False, MUTED),
        "Report Table Spacer": (5, 0, 3, 1.0, False, INK),
        "Header": (8.5, 0, 0, 1.0, False, INK),
        "Footer": (8.5, 0, 0, 1.0, False, MUTED),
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

    for name in ("Title", "Subtitle", "Report Front Matter", "Report Figure"):
        document.styles[name].paragraph_format.keep_with_next = True
    document.styles["Report Figure"].paragraph_format.alignment = WD_ALIGN_PARAGRAPH.CENTER
    document.styles["Footer"].paragraph_format.tab_stops.clear_all()
    if report.sample:
        header = section.header.paragraphs[0]
        header.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        header.add_run("隔离验收样例")
    footer = section.footer.paragraphs[0]
    footer.paragraph_format.tab_stops.add_tab_stop(Mm(CONTENT_WIDTH_MM), WD_TAB_ALIGNMENT.RIGHT)
    footer.add_run("PolicyPulse\t")
    field = OxmlElement("w:fldSimple")
    field.set(qn("w:instr"), "PAGE")
    footer._p.append(field)


def _add_table(document, block: Table, *, summary: bool) -> None:
    table = document.add_table(rows=1, cols=len(block.headings))
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    for column, width in zip(table.columns, block.widths):
        column.width = Mm(width)
    properties = table._tbl.tblPr
    border = OxmlElement("w:tblBorders")
    for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
        edge = OxmlElement("w:" + side)
        edge.set(qn("w:val"), "single")
        edge.set(qn("w:color"), RULE)
        edge.set(qn("w:sz"), "4")
        border.append(edge)
    properties.append(border)
    padding = OxmlElement("w:tblCellMar")
    horizontal_padding = 85 if len(block.headings) >= 8 else 125
    for side, size in (("top", 83), ("bottom", 83), ("left", horizontal_padding), ("right", horizontal_padding)):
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
        keep_with_next = index == 0 or penultimate_numeric_row or (summary and index < len(block.rows))
        for col, (cell, value, width) in enumerate(zip(row.cells, values, block.widths)):
            cell.width = Mm(width)
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            if index % 2 == 0:
                shade = OxmlElement("w:shd")
                shade.set(qn("w:fill"), ACCENT if index == 0 else "F1F5F8")
                cell._tc.get_or_add_tcPr().append(shade)
            paragraph = cell.paragraphs[0]
            paragraph.style = "Report Table"
            paragraph.paragraph_format.keep_with_next = keep_with_next
            if col >= block.numeric_start:
                paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            run = paragraph.add_run(value)
            run.bold = index == 0 or (summary and col < 2)
            if index == 0:
                run.font.color.rgb = RGBColor.from_string("FFFFFF")


def _add_source_link(paragraph, name: str, url: str) -> None:
    relationship = paragraph.part.relate_to(url, RT.HYPERLINK, is_external=True)
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("r:id"), relationship)
    run = paragraph.add_run(name)
    _set_fonts(run._element.get_or_add_rPr())
    run.font.color.rgb = RGBColor.from_string("24586C")
    hyperlink.append(run._element)
    paragraph._p.append(hyperlink)
