"""Direct, consented Windows accessibility inspection. No activation or screen capture."""
from dataclasses import asdict, dataclass
from importlib.util import find_spec
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from threading import Lock
import unicodedata

from .nlu import is_negated, outside_quotes, request_body, strict_json
from .path_policy import PathDenied
from .permissions import PermissionDenied, RiskTier, confirm
from .window_control import Target
from .window_ocr import WindowArea, WindowOcrBackend, resolve_window_area

MAX_NODES = 400
MAX_DEPTH = 12
MAX_RESULTS = 60
MAX_LABEL = 160
MAX_PAYLOAD = 256 * 1024
WORKER_TIMEOUT = 12
_CONTROL_LOCK = Lock()

# Only interactive roles. No document, text, data item, or arbitrary provider properties.
KINDS = {
    50000: "button", 50002: "checkbox", 50003: "combo box", 50004: "edit field",
    50005: "link", 50007: "list item", 50011: "menu item", 50013: "radio button",
    50015: "slider", 50016: "spinner", 50019: "tab", 50024: "tree item",
    50031: "split button",
}
EDIT = 50004
ROLE_ALIASES = {"control": None, "button": 50000, "checkbox": 50002, "check box": 50002,
                "combo box": 50003, "edit field": EDIT, "link": 50005, "list item": 50007,
                "menu item": 50011, "radio button": 50013, "slider": 50015, "spinner": 50016,
                "tab": 50019, "tree item": 50024, "split button": 50031}
PLURAL_ROLES = {("checkboxes" if k == "checkbox" else
                 "check boxes" if k == "check box" else
                 "combo boxes" if k == "combo box" else k + "s"): v for k, v in ROLE_ALIASES.items()}
_ROLES = "|".join(sorted(ROLE_ALIASES, key=len, reverse=True))
_PLURALS = "|".join(sorted(PLURAL_ROLES, key=len, reverse=True))
_LITERAL = r"""(?:"[^"\r\n]+"|'[^'\r\n]+')"""
_TITLE = rf"""(?:{_LITERAL}|[^\s"']+)"""
_SCOPE = rf"(?:window (?P<window>{_TITLE})|(?P<suffix>{_TITLE}) window)"
_LIST = re.compile(rf"(?:list|show|inspect) (?:the )?(?P<role>{_PLURALS}) (?:in|on) (?:the )?{_SCOPE}", re.I)
_FIND = re.compile(rf"""(?:find|locate|where is|where's) (?:the )?(?P<role>{_ROLES}) (?P<label>{_LITERAL}|[^"'\r\n]{{1,160}}?) (?:in|on) (?:the )?{_SCOPE}""", re.I)
_FIND_SUFFIX = re.compile(
    rf"""(?:find|locate|where is|where's) (?:the )?(?P<label>{_LITERAL}|[^"'\r\n]{{1,160}}?) (?P<role>{_ROLES}) (?:in|on) (?:the )?{_SCOPE}""", re.I)
_QUESTION_LIST = re.compile(rf"what (?P<role>{_PLURALS}) are (?:in|on) (?:the )?{_SCOPE}", re.I)
_COMPOUND = re.compile(r"\b(?:and|or|then|after|before|while|every)\b", re.I)


def _controls(text):
    return any(unicodedata.category(c) in {"Cc", "Cf", "Zl", "Zp", "Cs"} for c in text)


def clean_label(value):
    if not isinstance(value, str):
        return ""
    # Refuse oversized names instead of silently truncating a different target.
    if len(value) > MAX_LABEL:
        return ""
    return " ".join("".join(c if c.isprintable() else " " for c in value).split())


def normalize(value):
    return unicodedata.normalize("NFKC", value).casefold()


@dataclass(frozen=True)
class Selector:
    kind: int | None = None
    label: str | None = None

    def __post_init__(self):
        if self.kind is not None and (type(self.kind) is not int or self.kind not in KINDS):
            raise PathDenied("Unsupported control type.")
        if self.label is not None:
            if (not isinstance(self.label, str) or not self.label.strip()
                    or len(self.label) > MAX_LABEL or _controls(self.label)):
                raise PathDenied("Specify a short printable control label.")
            if self.kind == EDIT:
                raise PathDenied("Edit field labels are not read. Use list edit fields instead.")

    def matches(self, kind, name):
        return ((self.kind is None or self.kind == kind)
                and (self.label is None or (kind != EDIT and
                     normalize(clean_label(self.label)) == normalize(name))))


@dataclass(frozen=True)
class Control:
    kind: int
    name: str
    enabled: bool
    bounds: tuple[int, int, int, int]


def inside(box, frame):
    return (len(box) == 4 and all(type(n) is int for n in box)
            and frame[0] <= box[0] < box[2] <= frame[2]
            and frame[1] <= box[1] < box[3] <= frame[3])


def _available():
    return os.name == "nt" and find_spec("comtypes") is not None


def controls_status():
    if not _available():
        return ("Windows control inspection unavailable. Requires Windows and the comtypes dependency "
                "(python -m pip install -r requirements.txt). No inspection or capture made.")
    return ("Windows control inspection dependency installed. Provider availability is checked on use. "
            "Try list controls in window Notepad. No inspection or capture made.")


def _payload(area, selector, query):
    return {"target": asdict(area.target), "bounds": list(area.bounds),
            "primary_size": list(area.primary_size), "selector": asdict(selector), "window": query}


def parse_request(data):
    """Worker input is fixed schema; there are no command, script or action fields."""
    if type(data) is not dict or set(data) != {"target", "bounds", "primary_size", "selector", "window"}:
        raise PathDenied("Invalid control inspection request.")
    target = data["target"]
    if (type(target) is not dict or set(target) != {"handle", "pid", "thread", "title"}
            or any(type(target[k]) is not int or not 0 < target[k] <= 2**64-1
                   for k in ("handle", "pid", "thread"))
            or not isinstance(target["title"], str) or not 1 <= len(target["title"]) <= 511):
        raise PathDenied("Invalid window identity.")
    size, bounds = data["primary_size"], data["bounds"]
    if (type(size) is not list or len(size) != 2
            or any(type(n) is not int or not 1 <= n <= 32768 for n in size)
            or type(bounds) is not list or not inside(bounds, (0, 0, *size))):
        raise PathDenied("Invalid control inspection area.")
    selector = data["selector"]
    query = data["window"]
    if (type(selector) is not dict or set(selector) != {"kind", "label"}
            or not isinstance(query, str) or not 1 <= len(query) <= 240 or _controls(query)):
        raise PathDenied("Invalid control inspection selector.")
    return (WindowArea(Target(**target), tuple(bounds), tuple(size)),
            Selector(**selector), query)


def parse_result(raw, area, selector):
    """Revalidate bounded worker output and never display unrelated labels."""
    if len(raw) > MAX_PAYLOAD:
        raise PathDenied("Control inspection result exceeds its safety limit.")
    try:
        obj = strict_json(raw.decode("utf-8"))
        if type(obj) is not dict or set(obj) != {"controls", "limited", "visited"}:
            raise ValueError
        rows, limited, visited = obj["controls"], obj["limited"], obj["visited"]
        if (type(rows) is not list or len(rows) > MAX_RESULTS or type(limited) is not bool
                or type(visited) is not int or not len(rows) <= visited <= MAX_NODES):
            raise ValueError
        records = []
        for row in rows:
            if type(row) is not dict or set(row) != {"kind", "name", "enabled", "bounds"}:
                raise ValueError
            kind, name, enabled, bounds = row["kind"], row["name"], row["enabled"], row["bounds"]
            if (type(kind) is not int or kind not in KINDS or not isinstance(name, str)
                    or len(name) > MAX_LABEL or _controls(name) or clean_label(name) != name
                    or (kind == EDIT and name) or type(enabled) is not bool
                    or type(bounds) is not list or not inside(bounds, area.bounds)
                    or not selector.matches(kind, name)):
                raise ValueError
            records.append(Control(kind, name, enabled, tuple(bounds)))
        return records, limited, visited
    except (UnicodeError, ValueError, TypeError, KeyError) as exc:
        raise PathDenied("Invalid control inspection response.") from exc


def _inspect_worker(area, selector, query):
    data = json.dumps(_payload(area, selector, query), ensure_ascii=True).encode("utf-8")
    try:
        result = subprocess.run(
            [sys.executable, "-E", "-s", "-m", "veyl.uia_worker"], input=data,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, shell=False,
            cwd=str(Path(__file__).resolve().parent.parent), timeout=WORKER_TIMEOUT,
            check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as exc:
        raise PathDenied("Control inspection timed out. The app may be unresponsive; try a smaller or simpler window.") from exc
    except OSError as exc:
        raise PathDenied("Windows accessibility worker could not start.") from exc
    if result.returncode:
        raise PathDenied("Windows accessibility provider unavailable or window changed. Try a fresh request.")
    return parse_result(result.stdout, area, selector)


def inspect_controls(window, selector=Selector(), *, request_user=None):
    if not _CONTROL_LOCK.acquire(blocking=False):
        return "Another control inspection is in progress. No new inspection made."
    try:
        if not _available():
            return controls_status()
        if not isinstance(selector, Selector) or not isinstance(window, str) or _controls(window):
            raise PathDenied("Invalid control inspection request.")
        backend = WindowOcrBackend()
        area = resolve_window_area(window, backend)
        if not confirm("inspect_controls", {
                "scope": f'one visible window "{area.label}" (PID {area.target.pid})',
                "purpose": "read only control names, types, enabled state and bounds",
                "filter": f"{KINDS.get(selector.kind, 'supported controls')}; "
                          + (repr(selector.label) if selector.label is not None else "list"),
                "output": "session results only; no screen capture, field contents or model request",
        }, RiskTier.SENSITIVE_READ, request_user=request_user):
            return "Control inspection cancelled. No inspection made."
        def recheck():
            if resolve_window_area(window, backend, require_uncovered=True) != area:
                raise PathDenied("Window identity or bounds changed. Request inspection again.")
        recheck()
        records, limited, visited = _inspect_worker(area, selector, window)
        recheck()
        label = f' for "{clean_label(selector.label)}"' if selector.label is not None else ""
        lines = [f'Window: {area.label}. {len(records)} reported control(s){label}.',
                 "Accessibility metadata only; approximate screen rectangles, not click targets.",
                 "This is a point-in-time inspection; controls may change or disappear."]
        for control in records:
            x1, y1, x2, y2 = control.bounds
            name = repr(control.name) if control.name else "(label not read or unavailable)"
            lines.append(f"{KINDS[control.kind]} {name}; "
                         f"{'enabled' if control.enabled else 'disabled'}; "
                         f"x={x1}, y={y1}, width={x2-x1}, height={y2-y1}")
        if selector.label is not None and len(records) > 1:
            lines.append("Multiple matching controls. No unique target; inspect a more specific window or role.")
        if selector.label is not None and limited and len(records) == 1:
            lines.append("One match reported, but uniqueness is not confirmed by a partial inspection.")
        if limited:
            lines.append(f"Partial inspection: bounded traversal ({visited} nodes). More controls may exist.")
        if not records:
            lines.append("No matching supported control reported. App providers may omit controls; absence is not confirmed.")
        lines.append("No clicks, field contents, screen capture or model call. "
                     "For visible text, request a separate approved screen search.")
        return "\n".join(lines)
    except (OSError, ValueError, RuntimeError, ImportError, AttributeError, PermissionDenied) as exc:
        return f"Control inspection unavailable: {exc}"
    finally:
        _CONTROL_LOCK.release()


def _unquote(value):
    return value[1:-1] if value and value[0] in "\"'" else value


def looks_like_control_request(text):
    body = request_body(text).rstrip(".").strip()
    if body.casefold() in {"controls status", "accessibility status"} or _LIST.fullmatch(body) or _FIND.fullmatch(body) or _FIND_SUFFIX.fullmatch(body) or _QUESTION_LIST.fullmatch(body):
        return True
    # Reserve explicit UI intent even if scope is missing or unsupported.
    # Quoted literal searches and filenames like button.txt remain file/text
    # searches, not accessibility requests.
    outside = outside_quotes(body)
    scope = r"\b(?:in|on) (?:the )?(?:screen\b|window\b|[^\r\n]+? window\b)"
    role_first = re.match(
        rf"(?:list|show|inspect|find|locate|where is|where's|what|click|press|tap) (?:the )?(?:{_PLURALS}|{_ROLES})(?=\s|$)",
        outside, re.I)
    role_last = (re.match(r"(?:find|locate|where is|where's|click|press|tap) ", outside, re.I)
                 and re.search(rf"\b(?:{_ROLES})\s+(?={scope})", outside, re.I))
    if (role_first or role_last) and re.search(scope, outside, re.I):
        return True
    if re.fullmatch(rf"(?:list|show|inspect) (?:the )?(?:{_PLURALS})", outside, re.I):
        return True
    # Actions on controls are not implemented, even if no role was given.
    return bool(re.match(r"(?:click|tap|press|scroll)(?=\s|$)", outside, re.I))



def run_control_command(text, *, request_user=None):
    if not looks_like_control_request(text):
        return None
    if is_negated(text):
        return None
    body = request_body(text).rstrip(".").strip()
    if body.casefold() in {"controls status", "accessibility status"}:
        return controls_status()
    match = (_LIST.fullmatch(body) or _QUESTION_LIST.fullmatch(body)
             or _FIND.fullmatch(body) or _FIND_SUFFIX.fullmatch(body))
    if not match:
        return "Control inspection requires a named window. Try list controls in window Notepad or find button Save in window Notepad. Clicking and pressing controls are not supported. No control action taken."
    try:
        label = match.groupdict().get("label")
        if label and label[0] not in "\"'" and _COMPOUND.search(label):
            raise PathDenied("Quote a literal control label or make a separate request.")
        return inspect_controls(_unquote(match.group("window") or match.group("suffix")),
                                Selector((PLURAL_ROLES if label is None else ROLE_ALIASES)[match.group("role").casefold()], _unquote(label)),
                                request_user=request_user)
    except PathDenied as exc:
        return f"Control inspection unavailable: {exc}"
