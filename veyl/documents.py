"""Local text and spreadsheet conversions with bounded input sizes."""
import csv
import zipfile

from .editing import transform_file
from .path_policy import PathDenied

MAX_BYTES = 16 * 1024 * 1024
MAX_EXPANDED = 64 * 1024 * 1024
MAX_ROWS = 10000
MAX_COLUMNS = 128
MAX_TEXT = 2_000_000

PAIRS = frozenset({("csv", "xlsx"), ("xlsx", "csv"), ("txt", "docx"),
                   ("docx", "txt"), ("pdf", "txt")})


def _package(path):
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        if len(entries) > 2000 or sum(e.file_size for e in entries) > MAX_EXPANDED:
            raise PathDenied("Office package exceeds size limits.")
        if any(e.flag_bits & 1 or "vbaproject" in e.filename.lower() for e in entries):
            raise PathDenied("Encrypted or macro-enabled package.")


def _rows(path):
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        for i, row in enumerate(csv.reader(stream, strict=True)):
            if i >= MAX_ROWS or len(row) > MAX_COLUMNS or any(len(v) > 32767 for v in row):
                raise PathDenied("CSV exceeds supported worksheet limits.")
            yield row


def _csv_xlsx(source, output):
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    rows = list(_rows(source))
    book = Workbook(write_only=True)
    sheet = book.create_sheet("Data")
    try:
        for row in rows:
            cells = []
            for value in row:
                cell = WriteOnlyCell(sheet, value=value)
                cell.data_type = "s"
                cells.append(cell)
            sheet.append(cells)
        book.save(output)
    finally:
        book.close()


def _xlsx_csv(source, output):
    from openpyxl import load_workbook
    _package(source)
    book = load_workbook(source, read_only=True, data_only=False, keep_links=False)
    try:
        if len(book.sheetnames) != 1 or len(book.worksheets) != 1:
            raise PathDenied("CSV requires a single worksheet.")
        sheet = book.worksheets[0]
        if (sheet.max_row or 0) > MAX_ROWS or (sheet.max_column or 0) > MAX_COLUMNS:
            raise PathDenied("Worksheet exceeds supported limits.")
        sheet.reset_dimensions()
        with output.open("x", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            for i, row in enumerate(sheet.iter_rows()):
                if i >= MAX_ROWS or len(row) > MAX_COLUMNS:
                    raise PathDenied("Worksheet exceeds supported limits.")
                values = []
                for cell in row:
                    if cell.data_type in {"f", "e"}:
                        raise PathDenied("A values-only worksheet is required.")
                    value = "" if cell.value is None else str(cell.value)
                    if isinstance(cell.value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
                        raise PathDenied("Formula-like text cannot be exported to CSV.")
                    values.append(value)
                writer.writerow(values)
    finally:
        book.close()


def _txt_docx(source, output):
    from docx import Document
    text = source.read_text(encoding="utf-8-sig")
    if len(text) > MAX_TEXT or "\x00" in text:
        raise PathDenied("Choose a bounded UTF-8 text file.")
    document = Document()
    for line in text.split("\n"):
        document.add_paragraph(line)
    document.save(output)


def _docx_txt(source, output):
    from docx import Document
    _package(source)
    document = Document(source)
    if document.tables or document.inline_shapes:
        raise PathDenied("Only paragraph text extraction is supported.")
    text = "\n".join(p.text for p in document.paragraphs)
    if len(text) > MAX_TEXT:
        raise PathDenied("Text exceeds supported limits.")
    output.write_text(text, encoding="utf-8")


def _pdf_txt(source, output):
    from pypdf import PdfReader
    with source.open("rb") as stream:
        reader = PdfReader(stream)
        if reader.is_encrypted or len(reader.pages) > 200:
            raise PathDenied("Choose an unencrypted PDF of at most 200 pages.")
        parts = []
        total = 0
        for page in reader.pages:
            text = page.extract_text() or ""
            total += len(text)
            if total > MAX_TEXT:
                raise PathDenied("Text exceeds supported limits.")
            parts.append(text)
    if not any(p.strip() for p in parts):
        raise PathDenied("No selectable text. Scanned PDFs need OCR.")
    output.write_text("\n\n".join(parts), encoding="utf-8")


_ADAPTERS = {("csv", "xlsx"): _csv_xlsx, ("xlsx", "csv"): _xlsx_csv,
             ("txt", "docx"): _txt_docx, ("docx", "txt"): _docx_txt,
             ("pdf", "txt"): _pdf_txt}


def convert_document(source, target, pair, identity):
    if pair not in PAIRS:
        raise PathDenied("Unsupported document conversion.")
    if identity[2] > MAX_BYTES:
        raise PathDenied("Document exceeds the 16 MiB input limit.")

    def transform(snapshot, output):
        if snapshot.stat().st_size > MAX_BYTES:
            raise PathDenied("Document exceeds the 16 MiB input limit.")
        try:
            _ADAPTERS[pair](snapshot, output)
        except (zipfile.BadZipFile, csv.Error, UnicodeError) as exc:
            raise PathDenied("Invalid document contents.") from exc

    def validate(output):
        if output.stat().st_size > MAX_EXPANDED:
            return False
        if pair[1] == "xlsx":
            from openpyxl import load_workbook
            _package(output)
            book = load_workbook(output, read_only=True, keep_links=False)
            try:
                return len(book.sheetnames) == 1
            finally:
                book.close()
        if pair[1] == "docx":
            from docx import Document
            _package(output)
            Document(output)
            return True
        if pair[1] == "csv":
            for _ in _rows(output):
                pass
            return True
        return len(output.read_text(encoding="utf-8")) <= MAX_TEXT

    return transform_file(source, target, transform, validate, source_identity=identity)
