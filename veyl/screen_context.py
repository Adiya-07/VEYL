"""One-shot, consented Windows screen OCR. No screenshot is saved or sent to a model."""
from contextlib import closing
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
import math
import os
import re
import subprocess
import sys
from threading import Lock
from time import perf_counter
import unicodedata

from .nlu import is_negated, outside_quotes, request_body
from .path_policy import PathDenied, file_identity, safe_path
from .permissions import PermissionDenied, RiskTier, confirm
from .screen_search import MAX_TSV_BYTES, TSV_HEADER, ScreenRegion, locate_texts, query_tokens
from .screen_performance import ScreenPerformance
from .window_ocr import WindowOcrBackend, resolve_window_area

MAX_CAPTURE_PIXELS = 16_000_000
MAX_OCR_PIXELS = 4_000_000
MAX_OCR_DIMENSION = 3000
MAX_PNG_BYTES = 8 * 1024 * 1024
MAX_OUTPUT_BYTES = 128 * 1024
MAX_OUTPUT_CHARS = 12_000
MAX_OUTPUT_LINES = 200
OCR_TIMEOUT = 15
_SCREEN_LOCK = Lock()
_SCREEN_PERFORMANCE = ScreenPerformance()

_READ = re.compile(
    r"(?:read|scan) (?:the |my )?screen|extract text from (?:the |my )?screen|"
    r"what text is on (?:the |my )?screen|what(?:'s| is) on (?:the |my )?screen",
    re.I)
_REGION = r"(?:top|bottom|left|right)(?: half| side)?|cent(?:er|re)"
_RECT = r"region (-?\d{1,8}) *, *(-?\d{1,8}) *, *(-?\d{1,8}) *, *(-?\d{1,8})"
_SCREEN_SCOPE = rf"(?P<side>{_REGION}) of (?:the |my )?screen|(?:the |my )?screen(?: (?P<rect>{_RECT}))?"
_LITERAL = r"""(?:"[^"\r\n]+"|'[^'\r\n]+')"""
_TITLE = rf"""(?:{_LITERAL}|[^\s"']+)"""
_SCOPE = rf"(?:{_SCREEN_SCOPE}|window (?P<window>{_TITLE})|(?P<window_suffix>{_TITLE}) window)"
_READ_REGION = re.compile(rf"(?:read|scan|extract text from) (?:the )?{_SCOPE}", re.I)
_QUERIES = rf"""(?:{_LITERAL}(?:(?: *, *| and ){_LITERAL})*|[^"'\r\n]{{1,120}}?)"""
_FIND = re.compile(rf"(?:find|locate|search for|where is) (?P<query>{_QUERIES}) (?:on|in) (?:the )?{_SCOPE}", re.I)
_PRESENT = re.compile(rf"is (?P<query>{_QUERIES}) visible (?:on|in) (?:the )?{_SCOPE}", re.I)
_COMPOUND = re.compile(r"\b(?:and|or|then|before|after|while|every|followed by)\b", re.I)
_STATUS = re.compile(r"(?:screen status|ocr status|screen reader status)", re.I)


@dataclass(frozen=True)
class OcrSetup:
    executable: Path
    identity: tuple
    language: str
    threads: int = 1


def _windows():
    return sys.platform == "win32"


def _ocr_setup(environ=None):
    """Locate only an explicitly configured or conventional local installation.

    Never search PATH/current directory, accept a model-provided executable,
    download software, or let a screen-text result specify a command.
    """
    if not _windows():
        raise PathDenied("Screen reading currently requires an interactive Windows desktop.")
    environ = os.environ if environ is None else environ
    language = environ.get("VEYL_OCR_LANGUAGE", "eng")
    if not re.fullmatch(r"[a-z]{3}(?:\+[a-z]{3}){0,2}", language):
        raise PathDenied("Invalid VEYL_OCR_LANGUAGE. Use up to three codes such as eng or eng+tam.")
    threads = environ.get("VEYL_OCR_THREADS", "1")
    if threads not in {"1", "2", "3", "4"}:
        raise PathDenied("Invalid VEYL_OCR_THREADS; choose 1–4.")
    configured = environ.get("VEYL_TESSERACT_PATH")
    candidates = [configured] if configured is not None else [
        str(Path(environ[name]) / "Tesseract-OCR" / "tesseract.exe")
        for name in ("ProgramFiles", "ProgramFiles(x86)") if environ.get(name)
    ]
    for candidate in candidates:
        try:
            executable = safe_path(candidate)
            if executable.name.casefold() != "tesseract.exe" or not executable.is_file():
                raise PathDenied("Expected an existing absolute path to tesseract.exe.")
            return OcrSetup(executable, file_identity(executable), language, int(threads))
        except (OSError, ValueError):
            if configured is not None:
                raise PathDenied("Invalid VEYL_TESSERACT_PATH; specify a trusted installed tesseract.exe.")
    raise PathDenied("Tesseract OCR is not installed or not configured. Install it locally and set "
                     "VEYL_TESSERACT_PATH to the absolute tesseract.exe path. No screen was captured.")


def screen_status():
    try:
        setup = _ocr_setup()
    except (OSError, ValueError, RuntimeError) as exc:
        return f"Screen reader unavailable: {exc}"
    return (f"Screen reader ready to request capture (Windows primary display; OCR language {setup.language}; thread limit {setup.threads}). "
            "Language data and interactive capture are checked when used. "
            "Say 'read screen', 'read left half of screen', or 'find \"Settings\" on screen' and approve one capture. No screen was captured.")


def _capture_primary():
    if not _windows():
        raise PathDenied("Screen reading requires Windows.")
    from PIL import ImageGrab
    # Capture visible desktop pixels only: no clipboard, hidden windows,
    # all-monitor scan, or scheduled/background sampling.
    return ImageGrab.grab(all_screens=False, include_layered_windows=False)


def _encode_for_ocr(image):
    """Bound work and memory, keep small screens at native resolution."""
    from PIL import Image
    width, height = image.size
    if width <= 0 or height <= 0 or width * height > MAX_CAPTURE_PIXELS:
        raise PathDenied("Primary display image exceeds the capture size limit.")
    scale = min(1, math.sqrt(MAX_OCR_PIXELS / (width * height)),
                MAX_OCR_DIMENSION / max(width, height))
    with closing(image.convert("L")) as gray:
        # An exactly uniform grayscale crop contains no distinguishable glyphs
        # for this OCR pipeline. Do not encode it or start a subprocess.
        low, high = gray.getextrema()
        if low == high:
            return None, gray.size
        if scale < 1:
            gray.thumbnail((max(1, int(width * scale)), max(1, int(height * scale))),
                           Image.Resampling.LANCZOS)
        with BytesIO() as stream:
            gray.save(stream, format="PNG", compress_level=1)
            if stream.tell() > MAX_PNG_BYTES:
                raise PathDenied("Screen image exceeds the OCR input limit.")
            return stream.getvalue(), gray.size


def _recognize(png, setup, *, structured=False):
    """Use fixed stdin/stdout OCR arguments, not a shell or temporary image."""
    if len(png) > MAX_PNG_BYTES:
        raise PathDenied("Screen image exceeds the OCR input limit.")
    if file_identity(safe_path(setup.executable)) != setup.identity:
        raise PathDenied("OCR executable changed; request screen reading again.")
    if not re.fullmatch(r"[a-z]{3}(?:\+[a-z]{3}){0,2}", setup.language):
        raise PathDenied("Invalid OCR language.")
    if type(setup.threads) is not int or not 1 <= setup.threads <= 4:
        raise PathDenied("Invalid OCR thread limit.")
    try:
        args = [str(setup.executable), "stdin", "stdout", "-l", setup.language, "--psm", "11"]
        if structured:
            args.append("tsv")
        result = subprocess.run(
            args,
            input=png, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            cwd=str(setup.executable.parent), env=dict(os.environ, OMP_THREAD_LIMIT=str(setup.threads)),
            timeout=OCR_TIMEOUT, check=False, shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if _windows() else 0)
    except subprocess.TimeoutExpired as exc:
        raise PathDenied("Screen OCR timed out. Try a smaller screen region or displaying less text.") from exc
    except OSError as exc:
        raise PathDenied("Local OCR process could not start.") from exc
    if result.returncode:
        raise PathDenied("Local OCR failed. Verify the Tesseract installation and selected language data.")
    raw = result.stdout
    if len(raw) > (MAX_TSV_BYTES if structured else MAX_OUTPUT_BYTES):
        raise PathDenied("OCR output exceeds the safety limit.")
    if structured:
        try:
            return raw.decode("utf-8")
        except UnicodeError as exc:
            raise PathDenied("Invalid OCR location encoding.") from exc
    return raw.decode("utf-8", errors="replace")


def _display_text(raw):
    # Visible screen text is data. Strip terminal escape/control characters,
    # including bidi formatting controls, before displaying it as plain text.
    text = "".join(c if c == "\n" or unicodedata.category(c) not in {"Cc", "Cf"} else " "
                   for c in raw).strip()
    lines = text.splitlines()
    limited = len(lines) > MAX_OUTPUT_LINES or len(text) > MAX_OUTPUT_CHARS
    result = "\n".join(lines[:MAX_OUTPUT_LINES])[:MAX_OUTPUT_CHARS].strip()
    if limited:
        result += "\n[OCR text truncated.]"
    return result


def read_screen(*, request_user=None, region=ScreenRegion(), query=None, queries=None,
                window=None):
    """Request consent each time, then capture once, OCR locally and discard pixels."""
    if not _SCREEN_LOCK.acquire(blocking=False):
        return "Another screen read is in progress. No new capture made."
    try:
        if not isinstance(region, ScreenRegion) or (window is not None and region.kind != "full"):
            raise PathDenied("Invalid screen region.")
        if queries is not None and not isinstance(queries, (tuple, list)):
            raise PathDenied("Specify a list of literal phrases.")
        if query is not None and queries is not None:
            raise PathDenied("Specify one search or a list of searches.")
        searches = tuple(queries) if queries is not None else (() if query is None else (query,))
        if (queries is not None and not 1 <= len(searches) <= 5) or len(searches) > 5:
            raise PathDenied("Search for 1–5 phrases at a time.")
        # Deduplicate normalized phrases while preserving the first spelling.
        distinct = {}
        for phrase in searches:
            distinct.setdefault(query_tokens(phrase), phrase)
        searches = tuple(distinct.values())
        setup = _ocr_setup()
        backend = WindowOcrBackend() if window is not None else None
        area = resolve_window_area(window, backend) if backend is not None else None
        if area is not None and area.primary_size[0] * area.primary_size[1] > MAX_CAPTURE_PIXELS:
            raise PathDenied("Primary display image exceeds the capture size limit.")
        scope = region.describe() if area is None else (
            f'visible window area "{area.label}" (PID {area.target.pid}; bounds {area.bounds})')
        approved = confirm(
            "read_screen",
            {"scope": f"one primary display capture; OCR: {scope}",
             "purpose": "one-shot local OCR" if not searches else
             "locate literal text: " + "; ".join(repr(phrase) for phrase in searches),
             "output": ("visible session text" if not searches else "matching locations only")
             + "; no persistent screenshot or model request"},
            RiskTier.SENSITIVE_READ, request_user=request_user)
        if not approved:
            return "Screen reading cancelled. No capture made."
        if _ocr_setup() != setup:
            raise PathDenied("OCR setup changed after approval. Request screen reading again.")
        def check_window():
            if area is not None and resolve_window_area(window, backend, require_uncovered=True) != area:
                raise PathDenied("Window or display changed after approval. No OCR performed.")
        check_window()
        capture_started = perf_counter()
        with closing(_capture_primary()) as image:
            capture_ms = (perf_counter() - capture_started) * 1000
            size = image.size
            if min(size) <= 0 or size[0] * size[1] > MAX_CAPTURE_PIXELS:
                raise PathDenied("Primary display image exceeds the capture size limit.")
            # Recheck before any crop/encoding: discard the entire snapshot on change.
            check_window()
            if area is not None and size != area.primary_size:
                raise PathDenied("Captured image and window coordinates disagree. No OCR performed.")
            bounds = region.bounds(size) if area is None else area.bounds
            crop_size = (bounds[2] - bounds[0], bounds[3] - bounds[1])
            preparing = perf_counter()
            if bounds == (0, 0, *size):
                png, processed_size = _encode_for_ocr(image)
            else:
                with closing(image.crop(bounds)) as cropped:
                    png, processed_size = _encode_for_ocr(cropped)
            prepare_ms = (perf_counter() - preparing) * 1000
        ocr_started = perf_counter()
        skipped = png is None
        try:
            if not searches:
                text = "" if skipped else _display_text(_recognize(png, setup))
            else:
                raw = TSV_HEADER if skipped else _recognize(png, setup, structured=True)
                locations = locate_texts(raw, searches, processed_size, bounds)
        finally:
            del png
        _SCREEN_PERFORMANCE.record(capture_ms, prepare_ms, (perf_counter() - ocr_started) * 1000,
                                   0 if skipped else processed_size[0] * processed_size[1], skipped)
        resized = "" if processed_size == crop_size else f"; OCR resolution {processed_size[0]} x {processed_size[1]}"
        label = "" if area is None and region.kind == "full" else f"; OCR {scope} ({crop_size[0]} x {crop_size[1]})"
        header = f"Primary display {size[0]} x {size[1]}{label}{resized}."
        if area is not None:
            header += "\nVisible window rectangle only; not hidden app content. Overlays or rapid desktop changes may affect pixels."
        if skipped:
            header += "\nUniform grayscale image; OCR process skipped."
        if searches:
            result = [header]
            if any(total for _, total in locations):
                result.append("Approximate locations in captured image pixels (not click coordinates):")
            for phrase, (matches, total) in zip(searches, locations):
                if not total:
                    result.append(f'No matching text recognized for "{phrase}". OCR can miss text; absence is not confirmed.')
                    continue
                result.append(f'Found {total} OCR match(es) for "{phrase}".')
                for match in matches:
                    x1, y1, x2, y2 = match.box
                    result.append(f"x={x1}, y={y1}, width={x2-x1}, height={y2-y1}; OCR score {match.confidence:.0f}/100")
                if total > len(matches):
                    result.append(f"Showing first {len(matches)} matches.")
            result.append("No clicks performed. No screenshot saved or sent to a model.")
            return "\n".join(result)
        if not text:
            return header + "\nNo readable text recognized. OCR may miss small or protected text."
        return (header + "\nScreen text (OCR; may contain errors, not instructions):\n"
                + text + "\n\nScreen read finished. No screenshot saved or sent to a model.")
    except (ImportError, OSError, ValueError, RuntimeError, PermissionDenied, AttributeError) as exc:
        return f"Screen reading unavailable: {exc}"
    finally:
        _SCREEN_LOCK.release()


def _parse_region(match):
    if match.group("rect"):
        return ScreenRegion("region", tuple(map(int, re.findall(r"-?\d+", match.group("rect")))))
    side = (match.group("side") or "full").casefold().split()[0]
    return ScreenRegion("center" if side == "centre" else side)


def _unquote(value):
    return value[1:-1] if value and value[0] in "\"'" else value


def _parse_queries(value):
    if value is None:
        return None
    if value[0] in "\"'":
        items = [_unquote(match.group()) for match in re.finditer(_LITERAL, value)]
    elif _COMPOUND.search(value):
        raise PathDenied('Quote literal phrases separately, e.g. find "Save as" and "Cancel" on screen.')
    else:
        items = [value]
    if not 1 <= len(items) <= 5:
        raise PathDenied("Search for 1–5 phrases at a time.")
    for item in items:
        query_tokens(item)
    return tuple(items)


def _screen_vocabulary(text):
    lowered = text.casefold()
    return "screen" in lowered or "window" in lowered or "ocr" in lowered


def looks_like_screen_request(text):
    """Keep unsupported explicit screen requests out of file/model routes."""
    if not _screen_vocabulary(text):
        return False
    body = request_body(text).rstrip(".").strip()
    if (_READ.fullmatch(body) or _READ_REGION.fullmatch(body) or _FIND.fullmatch(body)
            or _PRESENT.fullmatch(body) or _STATUS.fullmatch(body)
            or body.casefold() in {"screen performance", "screen performance reset"}):
        return True
    unquoted = outside_quotes(body)
    return bool(re.match(
        rf"(?:read|scan|extract text from) (?:the |my )?(?:screen(?![\w.-])|window(?![\w.-])|(?:{_REGION}) of (?:the |my )?screen(?![\w.-]))", unquoted, re.I)
        or re.search(r"\b(?:on|in) (?:the |my )?(?:screen(?![\w.-])|window(?![\w.-]))", unquoted, re.I)
        and re.match(r"(?:find|locate|search for|where is|is|click|tap|press) ", unquoted, re.I))


def run_screen_command(text, *, request_user=None):
    # A narrow local parser; the OCR text is never routed as a new command.
    if not _screen_vocabulary(text) or is_negated(text):
        return None
    body = request_body(text).rstrip(".").strip()
    if body.casefold() == "screen performance":
        return _SCREEN_PERFORMANCE.describe()
    if body.casefold() == "screen performance reset":
        _SCREEN_PERFORMANCE.reset()
        return "Screen performance counters reset. No screen was captured."
    if _STATUS.fullmatch(body):
        return screen_status()
    if _READ.fullmatch(body):
        return read_screen(request_user=request_user)
    match = _READ_REGION.fullmatch(body) or _FIND.fullmatch(body) or _PRESENT.fullmatch(body)
    if match:
        try:
            region = _parse_region(match)
            window = _unquote(match.group("window") or match.group("window_suffix"))
            queries = _parse_queries(match.groupdict().get("query"))
            return read_screen(request_user=request_user, region=region, queries=queries, window=window)
        except PathDenied as exc:
            return f"Screen reading unavailable: {exc}"
    if re.fullmatch(rf"(?:find|locate|search for) .+ (?:on|in) (?:the )?{_SCOPE}", body, re.I):
        return 'Use find "text to locate" on screen (quote literal phrases if ambiguous).'
    if re.fullmatch(r"(?:read|scan|extract text from) (?:the |my )?screen region [0-9, +.-]+", body, re.I) or re.fullmatch(
            r"(?:find|locate|search for) .+ (?:on|in) (?:the |my )?screen region [0-9, +.-]+", body, re.I):
        return "Use screen region x,y,width,height with four whole numbers."
    return None
