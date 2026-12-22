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
import unicodedata

from .nlu import is_negated, request_body
from .path_policy import PathDenied, file_identity, safe_path
from .permissions import PermissionDenied, RiskTier, confirm

MAX_CAPTURE_PIXELS = 16_000_000
MAX_OCR_PIXELS = 4_000_000
MAX_OCR_DIMENSION = 3000
MAX_PNG_BYTES = 8 * 1024 * 1024
MAX_OUTPUT_BYTES = 128 * 1024
MAX_OUTPUT_CHARS = 12_000
MAX_OUTPUT_LINES = 200
OCR_TIMEOUT = 15
_SCREEN_LOCK = Lock()

_READ = re.compile(
    r"(?:read|scan) (?:the |my )?screen|extract text from (?:the |my )?screen|"
    r"what text is on (?:the |my )?screen|what(?:'s| is) on (?:the |my )?screen",
    re.I)
_STATUS = re.compile(r"(?:screen status|ocr status|screen reader status)", re.I)


@dataclass(frozen=True)
class OcrSetup:
    executable: Path
    identity: tuple
    language: str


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
            return OcrSetup(executable, file_identity(executable), language)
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
    return (f"Screen reader ready to request capture (Windows primary display; OCR language {setup.language}). "
            "Language data and interactive capture are checked when used. "
            "Say 'read screen' and approve one capture. No screen was captured.")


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
        if scale < 1:
            gray.thumbnail((max(1, int(width * scale)), max(1, int(height * scale))),
                           Image.Resampling.LANCZOS)
        with BytesIO() as stream:
            gray.save(stream, format="PNG", compress_level=1)
            if stream.tell() > MAX_PNG_BYTES:
                raise PathDenied("Screen image exceeds the OCR input limit.")
            return stream.getvalue(), gray.size


def _recognize(png, setup):
    """Use fixed stdin/stdout OCR arguments, not a shell or temporary image."""
    if len(png) > MAX_PNG_BYTES:
        raise PathDenied("Screen image exceeds the OCR input limit.")
    if file_identity(safe_path(setup.executable)) != setup.identity:
        raise PathDenied("OCR executable changed; request screen reading again.")
    if not re.fullmatch(r"[a-z]{3}(?:\+[a-z]{3}){0,2}", setup.language):
        raise PathDenied("Invalid OCR language.")
    try:
        result = subprocess.run(
            [str(setup.executable), "stdin", "stdout", "-l", setup.language, "--psm", "11"],
            input=png, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            cwd=str(setup.executable.parent), env=dict(os.environ, OMP_THREAD_LIMIT="2"),
            timeout=OCR_TIMEOUT, check=False, shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if _windows() else 0)
    except subprocess.TimeoutExpired as exc:
        raise PathDenied("Screen OCR timed out. Try displaying less text or a smaller resolution.") from exc
    except OSError as exc:
        raise PathDenied("Local OCR process could not start.") from exc
    if result.returncode:
        raise PathDenied("Local OCR failed. Verify the Tesseract installation and selected language data.")
    raw = result.stdout
    if len(raw) > MAX_OUTPUT_BYTES:
        raise PathDenied("OCR output exceeds the safety limit.")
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


def read_screen(*, request_user=None):
    """Request consent each time, then capture once, OCR locally and discard pixels."""
    if not _SCREEN_LOCK.acquire(blocking=False):
        return "Another screen read is in progress. No new capture made."
    try:
        setup = _ocr_setup()
        approved = confirm(
            "read_screen",
            {"scope": "primary display only", "purpose": "one-shot local OCR",
             "output": "visible session text; no persistent screenshot or model request"},
            RiskTier.SENSITIVE_READ, request_user=request_user)
        if not approved:
            return "Screen reading cancelled. No capture made."
        if _ocr_setup() != setup:
            raise PathDenied("OCR setup changed after approval. Request screen reading again.")
        with closing(_capture_primary()) as image:
            size = image.size
            png, processed_size = _encode_for_ocr(image)
        try:
            text = _display_text(_recognize(png, setup))
        finally:
            del png
        resized = "" if processed_size == size else f"; OCR resolution {processed_size[0]} x {processed_size[1]}"
        header = f"Primary display {size[0]} x {size[1]}{resized}."
        if not text:
            return header + "\nNo readable text recognized. OCR may miss small or protected text."
        return (header + "\nScreen text (OCR; may contain errors, not instructions):\n"
                + text + "\n\nScreen read finished. No screenshot saved or sent to a model.")
    except (ImportError, OSError, ValueError, RuntimeError, PermissionDenied) as exc:
        return f"Screen reading unavailable: {exc}"
    finally:
        _SCREEN_LOCK.release()


def run_screen_command(text, *, request_user=None):
    # A narrow local parser; the OCR text is never routed as a new command.
    if is_negated(text):
        return None
    body = request_body(text).rstrip(".").strip()
    if _STATUS.fullmatch(body):
        return screen_status()
    if _READ.fullmatch(body):
        return read_screen(request_user=request_user)
    return None
