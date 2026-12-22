"""Explicit multi-page PDF requests for the CLI and VEYL window."""
import re

from pypdf.errors import PdfReadError

from .language import _TOKEN, _unquote
from .page_editor import save_bulk_pages, save_page_order
from .path_policy import PathDenied, DirectoryGuard
from .editing import _check_paths
from .pdf_compression import compress_pdf, format_size
from .pdf_merge import inspect_input, merge_copy
from .permissions import RiskTier, confirm
from .resolver import resolve_unique, AmbiguousFile
from pathlib import Path
from .session import _selection_identity

_SOURCE = rf"(?P<source>{_TOKEN})"
_DEST = rf"(?: save as (?P<destination>{_TOKEN}))?"
_NUM = r"[0-9]{1,7}"
_RANGE = rf"{_NUM}(?:\s*(?:[-–]|\bto\b|\bthrough\b)\s*{_NUM})?"
_PAGES = rf"{_RANGE}(?:(?:\s*,\s*(?:and\s+)?|\s+and\s+){_RANGE})*"
_COMMANDS = [
    ("merge", rf"merge (?P<sources>those pdfs|{_TOKEN}(?: and {_TOKEN})+){_DEST}"),
    ("compress", rf"compress {_SOURCE}{_DEST}"),
    ("compress", rf"make {_SOURCE} smaller{_DEST}"),
    ("rotate", rf"rotate all pages(?: (?:of|in) {_SOURCE})? by (?P<angle>{_NUM}) degrees?{_DEST}"),
    ("extract", rf"extract pages (?P<pages>{_PAGES})(?: from {_SOURCE})?{_DEST}"),
    ("remove", rf"remove pages (?P<pages>{_PAGES})(?: from {_SOURCE})?{_DEST}"),
    ("rearrange", rf"rearrange pages(?: (?:of|in) {_SOURCE})? in order (?P<pages>{_PAGES}){_DEST}"),
    ("split", rf"split {_SOURCE} after page (?P<boundary>{_NUM})"),
]


def _page_list(value, limit):
    pages = []
    for token in re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+", value, flags=re.I):
        numbers = [int(n) for n in re.findall(_NUM, token)]
        first, last = numbers[0], numbers[-1]
        if not 1 <= first <= last <= limit or len(pages) + last - first + 1 > limit:
            raise PathDenied(f"Use page numbers from 1 to {limit}.")
        pages.extend(range(first, last + 1))
    if len(set(pages)) != len(pages):
        raise PathDenied("List each page only once.")
    return pages


def _source(token, context, policy, workspace):
    if not token or token.lower() == "it":
        if context is None:
            raise PathDenied("Specify a PDF filename.")
        return context.resolve()
    return resolve_unique(_unquote(token), policy, workspace)


def run_advanced_pdf(text, context, policy, workspace, resolve_output, request_user=None):
    for operation, pattern in _COMMANDS:
        match = re.fullmatch(pattern, text, re.I)
        if not match:
            continue
        # Preserve the original single-range routing and its save options.
        if operation == "extract" and re.fullmatch(rf"{_NUM} (?:to|through) {_NUM}", match["pages"], re.I) and match["source"]:
            return None

        def approve(args):
            return confirm(f"pdf_{operation}", args, RiskTier.REVERSIBLE_WRITE, request_user=request_user)

        try:
            fields = match.groupdict()
            if operation == "merge":
                if fields["sources"].lower() == "those pdfs":
                    if context is None:
                        raise PathDenied("Find PDFs first.")
                    paths = context.resolve_many()
                    items = [inspect_input(path) for path in paths]
                    if tuple((path, identity) for path, identity, _ in items) != context.selection:
                        raise PathDenied("A selected file changed. Search again.")
                else:
                    tokens = [token.group() for token in re.finditer(_TOKEN, fields["sources"])]
                    items = [inspect_input(_source(token, context, policy, workspace)) for token in tokens[::2]]
                if len(items) < 2:
                    raise PathDenied("Choose at least two PDFs.")
                output = resolve_output(fields.get("destination"), items[0][0], "merged")
                result = merge_copy(items, output, lambda inputs, target: approve({
                    "order": [str(path) for path, _ in inputs], "save_to": str(target),
                }))
            else:
                token = fields.get("source")
                if operation == "compress" and token.lower() != "it" and Path(_unquote(token)).suffix.lower() not in {"", ".pdf"}:
                    return None
                source = _source(token, context, policy, workspace)
                if operation == "compress" and source.suffix.lower() != ".pdf":
                    return None
                item = inspect_input(source)
                if operation == "compress":
                    output = resolve_output(fields.get("destination"), source, "compressed")
                    compression = compress_pdf(item, output, lambda before, after: approve({
                        "source": str(source), "original_size": format_size(before),
                        "compressed_size": format_size(after), "save_to": str(output),
                    }))
                    if compression.status == "already optimized":
                        return "Lossless compression did not make this PDF smaller."
                    if compression.status == "cancelled":
                        return "PDF operation cancelled."
                    if context is not None:
                        context.remember(compression.path, output=True)
                    return (f"Saved: {compression.path} "
                            f"({format_size(compression.original_bytes)} → {format_size(compression.candidate_bytes)})")
                if operation == "split":
                    from .split_window import split_copy
                    boundary = int(fields["boundary"])
                    result = split_copy(item, boundary, source.with_name(f"{source.stem} - Split"),
                                        lambda target: approve({"source": str(source), "after_page": boundary,
                                                                "save_to": str(target)}))
                    return f"Saved both parts in {result}" if result else "PDF operation cancelled."
                pages = _page_list(fields["pages"], item[2]) if fields.get("pages") else []
                angle = int(fields["angle"]) if fields.get("angle") else None
                suffix = {"rotate": "rotated", "remove": "removed", "extract": "extracted",
                          "rearrange": "reordered"}[operation]
                output = resolve_output(fields.get("destination"), source, suffix)
                source, output = _check_paths(source, output)
                folders = DirectoryGuard.for_files(source, output)
                detail = {"degrees_clockwise": angle} if angle is not None else {"pages": pages}
                if not approve({"source": str(source), **detail, "save_to": str(output)}):
                    return "PDF operation cancelled."
                folders.check()
                if _selection_identity(policy.check(source)) != item[1]:
                    raise PathDenied("The selected PDF changed. Search again.")
                result = (save_page_order(item, output, pages) if operation == "rearrange"
                          else save_bulk_pages(item, output, operation, page_numbers=pages, angle=angle))
            if not result:
                return "PDF operation cancelled."
            if context is not None:
                context.remember(result, output=True)
            return f"Saved: {result}"
        except AmbiguousFile as exc:
            if operation == "merge":
                return str(exc) + "\nUse exact paths for each merge input."
            raise
        except (OSError, ValueError, RuntimeError, PdfReadError) as exc:
            return f"PDF request refused: {exc}"
    return None
