"""Short-lived bounded PDF text extractor for local discovery."""
from io import BytesIO
import os
import sys


def main():
    from .discovery import MAX_DOCUMENT_BYTES, MAX_TEXT
    if os.name != "nt":
        try:
            import resource
            resource.setrlimit(resource.RLIMIT_AS, (512 * 1024**2, 512 * 1024**2))
            resource.setrlimit(resource.RLIMIT_CPU, (2, 2))
        except (ImportError, OSError, ValueError):
            pass
    from pypdf import PdfReader
    data = sys.stdin.buffer.read(MAX_DOCUMENT_BYTES + 1)
    if len(data) > MAX_DOCUMENT_BYTES:
        return 1
    try:
        reader = PdfReader(BytesIO(data), strict=True)
        if reader.is_encrypted or len(reader.pages) > 40:
            return 1
        parts, length = [], 0
        for page in reader.pages:
            text = page.extract_text() or ""
            length += len(text) + 1
            if length > MAX_TEXT:
                return 1
            parts.append(text)
        sys.stdout.buffer.write("\n".join(parts).encode("utf-8"))
        return 0
    except Exception:
        return 1


if __name__ == "__main__":
    sys.exit(main())
