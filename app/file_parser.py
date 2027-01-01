import csv
import io
import json
import mimetypes
import re
from pathlib import Path
from typing import Tuple

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
TEXT_CODE_EXTS = {
    ".txt", ".md", ".markdown", ".tex", ".bib", ".cls", ".sty",
    ".py", ".r", ".rmd", ".m", ".jl", ".cpp", ".cc", ".cxx", ".c", ".h", ".hpp",
    ".js", ".ts", ".jsx", ".tsx", ".java", ".go", ".rs", ".sh", ".ps1", ".sql",
    ".json", ".yaml", ".yml", ".toml", ".xml", ".html", ".css", ".log", ".ini", ".cfg",
}

MAX_EXTRACTED_CHARS = 2_000_000


def estimate_tokens(text: str) -> int:
    """Fast bilingual (Chinese + English/Code/LaTeX) token estimator."""
    if not text:
        return 0
    cjk_chars = len(re.findall(r"[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]", text))
    other_chars = max(0, len(text) - cjk_chars)
    # Roughly: 1 CJK char ≈ 1.4 tokens; 4 Latin/code chars ≈ 1 token
    return int(cjk_chars * 1.4 + other_chars / 3.6) + 1


def parse_uploaded_file(file_path: Path, filename: str) -> Tuple[str, str, str, int]:
    """
    Returns: (mime_type, file_kind, extracted_text, token_estimate)
    file_kind: 'image' | 'pdf' | 'docx' | 'spreadsheet' | 'notebook' | 'text' | 'binary'
    """
    ext = Path(filename).suffix.lower()
    mime_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"

    if ext in IMAGE_EXTS:
        # Image costs roughly ~1000-1600 tokens in vision models; use 1200 as estimate
        return mime_type, "image", f"[图片附件: {filename}]", 1200

    if ext == ".pdf":
        text = _extract_pdf(file_path)
        return mime_type, "pdf", text, estimate_tokens(text)

    if ext == ".docx":
        text = _extract_docx(file_path)
        return mime_type, "docx", text, estimate_tokens(text)

    if ext in {".xlsx", ".xlsm"}:
        text = _extract_xlsx(file_path)
        return mime_type, "spreadsheet", text, estimate_tokens(text)

    if ext in {".csv", ".tsv"}:
        text = _extract_csv(file_path, delimiter="\t" if ext == ".tsv" else ",")
        return mime_type, "spreadsheet", text, estimate_tokens(text)

    if ext == ".ipynb":
        text = _extract_ipynb(file_path)
        return mime_type, "notebook", text, estimate_tokens(text)

    if ext in TEXT_CODE_EXTS:
        text = _read_text_safe(file_path)
        return mime_type, "text", text, estimate_tokens(text)

    # Fallback: try reading as UTF-8 text if printable
    raw = file_path.read_bytes()
    if len(raw) <= 10 * 1024 * 1024 and b"\x00" not in raw[:4096]:
        try:
            text = raw.decode("utf-8")[:MAX_EXTRACTED_CHARS]
            return mime_type, "text", text, estimate_tokens(text)
        except UnicodeDecodeError:
            pass

    return mime_type, "binary", f"[二进制文件: {filename}，已保存在本地路径供 CLI 按需访问]", 60


def _read_text_safe(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8", "utf-8-sig", "gb18030", "latin-1"):
        try:
            text = raw.decode(enc)
            if len(text) > MAX_EXTRACTED_CHARS:
                return text[:MAX_EXTRACTED_CHARS] + "\n\n... [内容过长已截断]"
            return text
        except UnicodeDecodeError:
            continue
    return ""


def _extract_pdf(path: Path) -> str:
    try:
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        parts = []
        total_chars = 0
        for idx, page in enumerate(reader.pages, start=1):
            page_text = (page.extract_text() or "").strip()
            if not page_text:
                continue
            chunk = f"--- [Page {idx}/{len(reader.pages)}] ---\n{page_text}"
            if total_chars + len(chunk) > MAX_EXTRACTED_CHARS:
                remain = MAX_EXTRACTED_CHARS - total_chars
                if remain > 200:
                    parts.append(chunk[:remain] + "\n... [PDF 后续页面已截断]")
                break
            parts.append(chunk)
            total_chars += len(chunk)
        if not parts:
            return "[PDF 未能提取出纯文本，可能是扫描版 PDF，原文件已保留在本地路径供模型读取]"
        return "\n\n".join(parts)
    except Exception as exc:
        return f"[PDF 解析出错: {exc}，原文件已保留在本地路径]"


def _extract_docx(path: Path) -> str:
    try:
        from docx import Document

        doc = Document(str(path))
        lines = []
        for p in doc.paragraphs:
            if p.text.strip():
                lines.append(p.text.strip())
        for t_idx, table in enumerate(doc.tables, start=1):
            lines.append(f"\n[表格 {t_idx}]")
            for row in table.rows:
                cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                lines.append("| " + " | ".join(cells) + " |")
        text = "\n".join(lines)
        if len(text) > MAX_EXTRACTED_CHARS:
            text = text[:MAX_EXTRACTED_CHARS] + "\n... [Word 文档过长已截断]"
        return text or "[Word 文档内容为空]"
    except Exception as exc:
        return f"[Word 解析出错: {exc}]"


def _extract_xlsx(path: Path) -> str:
    try:
        import openpyxl

        wb = openpyxl.load_workbook(str(path), data_only=True, read_only=True)
        out = []
        for sheet_name in wb.sheetnames[:20]:
            ws = wb[sheet_name]
            out.append(f"### Sheet: {sheet_name}")
            row_count = 0
            for row in ws.iter_rows(values_only=True):
                if all(v is None for v in row):
                    continue
                vals = ["" if v is None else str(v).replace("\n", " ") for v in row[:100]]
                out.append("| " + " | ".join(vals) + " |")
                if row_count == 0:
                    out.append("| " + " | ".join(["---"] * len(vals)) + " |")
                row_count += 1
                if row_count >= 2000:
                    out.append("... [仅展示前 2000 行]")
                    break
        wb.close()
        text = "\n".join(out)
        if len(text) > MAX_EXTRACTED_CHARS:
            text = text[:MAX_EXTRACTED_CHARS] + "\n... [表格过长已截断]"
        return text or "[Excel 工作簿为空]"
    except Exception as exc:
        return f"[Excel 解析出错: {exc}]"


def _extract_csv(path: Path, delimiter: str = ",") -> str:
    try:
        raw_text = _read_text_safe(path)
        reader = csv.reader(io.StringIO(raw_text), delimiter=delimiter)
        lines = []
        for idx, row in enumerate(reader):
            if idx >= 2000:
                lines.append("... [仅展示前 2000 行]")
                break
            cells = [c.replace("\n", " ") for c in row[:100]]
            lines.append("| " + " | ".join(cells) + " |")
            if idx == 0:
                lines.append("| " + " | ".join(["---"] * len(cells)) + " |")
        return "\n".join(lines) or "[CSV 文件为空]"
    except Exception as exc:
        return f"[CSV 解析出错: {exc}]"


def _extract_ipynb(path: Path) -> str:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        cells = data.get("cells", [])
        parts = []
        for idx, cell in enumerate(cells, start=1):
            ctype = cell.get("cell_type", "code")
            src = "".join(cell.get("source", []))
            if ctype == "markdown":
                parts.append(f"### [Cell {idx} - Markdown]\n{src}")
            else:
                parts.append(f"### [Cell {idx} - Code]\n```python\n{src}\n```")
        text = "\n\n".join(parts)
        if len(text) > MAX_EXTRACTED_CHARS:
            text = text[:MAX_EXTRACTED_CHARS] + "\n... [Notebook 过长已截断]"
        return text or "[Notebook 为空]"
    except Exception as exc:
        return f"[Notebook 解析出错: {exc}]"
