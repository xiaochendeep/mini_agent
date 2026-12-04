from __future__ import annotations

from ..tools.files import atomic_output, atomic_write_text

from pathlib import Path
from typing import Any

from ..tools.base import Tool, tool
from .base import Plugin, PluginPermissions, safe_export_filename, safe_resolve_path


def _find_input_file(permissions: PluginPermissions, user_path: str) -> Path:
    """Resolve input file from workspace_root, exports_dir, or uploads."""
    for base in (permissions.workspace_root, permissions.exports_dir, permissions.workspace_root / "uploads"):
        try:
            candidate = safe_resolve_path(base, user_path)
            if candidate.exists() and candidate.is_file():
                return candidate
        except ValueError:
            continue
    raise FileNotFoundError(f"File not found inside workspace or exports: {user_path}")


def _find_windows_ttf() -> Path | None:
    """Locate a Unicode/CJK TrueType font on Windows for fpdf2."""
    candidates = [
        Path("C:/Windows/Fonts/simhei.ttf"),
        Path("C:/Windows/Fonts/simkai.ttf"),
        Path("C:/Windows/Fonts/simfang.ttf"),
        Path("C:/Windows/Fonts/arialuni.ttf"),
        Path("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc"),
    ]
    for path in candidates:
        if path.exists():
            return path
    return None


class ExcelPlugin(Plugin):
    id = "excel"
    name = "Excel (.xlsx)"
    description = "读取多 Sheet Excel 表格，生成带表头与数据的 .xlsx 报表。"
    category = "office"

    def get_tools(self, permissions: PluginPermissions) -> list[Tool]:
        @tool(
            name="read_excel",
            description="Read sheets and rows from an .xlsx Excel file inside workspace or exports.", risk="read")
        def read_excel(
            path: str,
            sheet_name: str | None = None,
            max_rows: int = 100,
        ) -> dict[str, Any]:
            import openpyxl

            target = _find_input_file(permissions, path)
            wb = openpyxl.load_workbook(target, data_only=True, read_only=True)
            try:
                sheets_to_read = [sheet_name] if sheet_name else list(wb.sheetnames)
                result: dict[str, Any] = {"file": str(target.name), "sheets": {}}
                for sname in sheets_to_read:
                    if sname not in wb.sheetnames:
                        continue
                    ws = wb[sname]
                    rows: list[list[Any]] = []
                    for idx, row in enumerate(ws.iter_rows(values_only=True)):
                        if idx >= max_rows:
                            break
                        rows.append(["" if v is None else v for v in row])
                    result["sheets"][sname] = rows
                return result
            finally:
                wb.close()

        tools = [read_excel]
        if permissions.file_access != "readonly":

            @tool(
                name="write_excel",
                description="Create an .xlsx Excel workbook with one or more sheets in exports_dir.", risk="write")
            def write_excel(
                filename: str,
                sheets: dict[str, list[list[Any]]],
            ) -> dict[str, Any]:
                import openpyxl

                permissions.exports_dir.mkdir(parents=True, exist_ok=True)
                safe_name = safe_export_filename(filename, ".xlsx")
                out_path = permissions.exports_dir / safe_name
                wb = openpyxl.Workbook()
                default_ws = wb.active
                first = True
                for sname, rows in sheets.items():
                    ws = default_ws if first else wb.create_sheet(title=sname[:31])
                    if first:
                        ws.title = sname[:31]
                        first = False
                    for row in rows:
                        ws.append(list(row))
                with atomic_output(out_path) as temporary:
                    wb.save(temporary)
                return {
                    "filename": safe_name,
                    "saved_path": str(out_path),
                    "download_url": f"/api/files/exports/{safe_name}",
                    "sheets": list(sheets.keys()),
                }

            tools.append(write_excel)
        return tools


class WordPlugin(Plugin):
    id = "word"
    name = "Word (.docx)"
    description = "提取 Word 文档正文与表格，或根据结构化章节生成 .docx 文档。"
    category = "office"

    def get_tools(self, permissions: PluginPermissions) -> list[Tool]:
        @tool(
            name="read_word",
            description="Read paragraphs and tables from a .docx Word document.", risk="read")
        def read_word(path: str) -> dict[str, Any]:
            from docx import Document

            target = _find_input_file(permissions, path)
            doc = Document(str(target))
            paragraphs = [p.text for p in doc.paragraphs if p.text.strip()]
            tables = [
                [[cell.text.strip() for cell in row.cells] for row in tbl.rows]
                for tbl in doc.tables
            ]
            return {
                "file": target.name,
                "paragraphs": paragraphs,
                "tables": tables,
            }

        tools = [read_word]
        if permissions.file_access != "readonly":

            @tool(
                name="create_word",
                description="Generate a structured .docx Word document in exports_dir.", risk="write")
            def create_word(
                filename: str,
                title: str,
                sections: list[dict[str, Any]],
            ) -> dict[str, Any]:
                from docx import Document

                permissions.exports_dir.mkdir(parents=True, exist_ok=True)
                safe_name = safe_export_filename(filename, ".docx")
                out_path = permissions.exports_dir / safe_name

                doc = Document()
                doc.add_heading(title, level=0)
                for sec in sections:
                    heading = str(sec.get("heading") or "").strip()
                    if heading:
                        doc.add_heading(heading, level=1)
                    body = str(sec.get("body") or "").strip()
                    if body:
                        for para in body.split("\n"):
                            if para.strip():
                                doc.add_paragraph(para.strip())
                    bullets = sec.get("bullets") or []
                    for b in bullets:
                        doc.add_paragraph(str(b), style="List Bullet")

                with atomic_output(out_path) as temporary:
                    doc.save(str(temporary))
                return {
                    "filename": safe_name,
                    "saved_path": str(out_path),
                    "download_url": f"/api/files/exports/{safe_name}",
                    "section_count": len(sections),
                }

            tools.append(create_word)
        return tools


class PdfPlugin(Plugin):
    id = "pdf"
    name = "PDF (.pdf)"
    description = "按页提取 PDF 文本内容，或生成基础排版 PDF 报告（支持中文 TrueType 字体）。"
    category = "office"

    def get_tools(self, permissions: PluginPermissions) -> list[Tool]:
        @tool(
            name="read_pdf",
            description="Extract text page by page from a .pdf file.", risk="read")
        def read_pdf(path: str, max_pages: int = 30) -> dict[str, Any]:
            from pypdf import PdfReader

            target = _find_input_file(permissions, path)
            reader = PdfReader(str(target))
            pages = []
            for idx, page in enumerate(reader.pages[:max_pages]):
                pages.append({"page": idx + 1, "text": (page.extract_text() or "").strip()})
            return {
                "file": target.name,
                "total_pages": len(reader.pages),
                "pages": pages,
            }

        tools = [read_pdf]
        if permissions.file_access != "readonly":

            @tool(
                name="create_pdf",
                description="Generate a .pdf document from title and paragraphs in exports_dir.", risk="write")
            def create_pdf(
                filename: str,
                title: str,
                paragraphs: list[str],
            ) -> dict[str, Any]:
                from fpdf import FPDF

                permissions.exports_dir.mkdir(parents=True, exist_ok=True)
                safe_name = safe_export_filename(filename, ".pdf")
                out_path = permissions.exports_dir / safe_name

                pdf = FPDF()
                pdf.set_auto_page_break(auto=True, margin=15)
                pdf.add_page()

                ttf = _find_windows_ttf()
                font_name = "Helvetica"
                unicode_ok = False
                if ttf is not None:
                    try:
                        pdf.add_font("CustomCJK", fname=str(ttf))
                        font_name = "CustomCJK"
                        unicode_ok = True
                    except Exception:
                        unicode_ok = False

                def _safe_text(s: str) -> str:
                    if unicode_ok:
                        return s
                    return s.encode("latin-1", "replace").decode("latin-1")

                pdf.set_font(font_name, size=18)
                pdf.multi_cell(0, 10, _safe_text(title))
                pdf.ln(4)
                pdf.set_font(font_name, size=11)
                for p in paragraphs:
                    pdf.multi_cell(0, 7, _safe_text(str(p)))
                    pdf.ln(2)

                with atomic_output(out_path) as temporary:
                    pdf.output(str(temporary))
                return {
                    "filename": safe_name,
                    "saved_path": str(out_path),
                    "download_url": f"/api/files/exports/{safe_name}",
                    "paragraph_count": len(paragraphs),
                }

            tools.append(create_pdf)
        return tools


class PptPlugin(Plugin):
    id = "ppt"
    name = "PowerPoint (.pptx)"
    description = "读取 PPT 幻灯片大纲与备注，或根据大纲自动生成 .pptx 演示文稿。"
    category = "office"

    def get_tools(self, permissions: PluginPermissions) -> list[Tool]:
        @tool(
            name="read_ppt",
            description="Read slide titles and text content from a .pptx PowerPoint file.", risk="read")
        def read_ppt(path: str) -> dict[str, Any]:
            from pptx import Presentation

            target = _find_input_file(permissions, path)
            prs = Presentation(str(target))
            slides = []
            for idx, slide in enumerate(prs.slides, start=1):
                texts = [
                    shape.text.strip()
                    for shape in slide.shapes
                    if getattr(shape, "has_text_frame", False) and shape.text.strip()
                ]
                slides.append({"slide": idx, "texts": texts})
            return {"file": target.name, "slide_count": len(slides), "slides": slides}

        tools = [read_ppt]
        if permissions.file_access != "readonly":

            @tool(
                name="create_ppt",
                description="Generate a .pptx PowerPoint deck in exports_dir.", risk="write")
            def create_ppt(
                filename: str,
                title: str,
                slides: list[dict[str, Any]],
                subtitle: str = "Generated by Mini Agent",
            ) -> dict[str, Any]:
                from pptx import Presentation

                permissions.exports_dir.mkdir(parents=True, exist_ok=True)
                safe_name = safe_export_filename(filename, ".pptx")
                out_path = permissions.exports_dir / safe_name

                prs = Presentation()
                cover = prs.slides.add_slide(prs.slide_layouts[0])
                if cover.shapes.title:
                    cover.shapes.title.text = title
                if len(cover.placeholders) > 1:
                    cover.placeholders[1].text = subtitle

                for s in slides:
                    slide = prs.slides.add_slide(prs.slide_layouts[1])
                    if slide.shapes.title:
                        slide.shapes.title.text = str(s.get("title") or "")
                    if len(slide.placeholders) > 1:
                        tf = slide.placeholders[1].text_frame
                        bullets = [str(b) for b in (s.get("bullets") or [])]
                        if bullets:
                            tf.text = bullets[0]
                            for b in bullets[1:]:
                                p = tf.add_paragraph()
                                p.text = b

                with atomic_output(out_path) as temporary:
                    prs.save(str(temporary))
                return {
                    "filename": safe_name,
                    "saved_path": str(out_path),
                    "download_url": f"/api/files/exports/{safe_name}",
                    "slide_count": len(slides) + 1,
                }

            tools.append(create_ppt)
        return tools
