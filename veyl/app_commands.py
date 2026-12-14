"""Narrow contextual commands for approved Windows applications."""
import json
import re

from .apps import APPS, ALIASES
from .app_discovery import discover_apps, format_inventory
from .conversion_commands import PREFIX, TAIL
from .semantic import NEGATION

_NAMES = "|".join(re.escape(name) for name in sorted((*APPS, *ALIASES), key=len, reverse=True))
_APP = rf"(?:{_NAMES}|it|that app|this app)"
_COMMAND = re.compile(rf"{PREFIX}(?P<verb>open|launch|start|close|exit) (?P<app>{_APP}){TAIL}", re.I)
_LIST = re.compile(rf"{PREFIX}(?:list|show)(?: me)? (?:supported |available )?(?:apps|applications){TAIL}", re.I)


_INVENTORY = re.compile(rf"{PREFIX}(?:list|show)(?: me)? installed (?:apps|applications|software){TAIL}", re.I)
_FIND_INSTALLED = re.compile(rf"{PREFIX}(?:find|search for) installed app(?:lication)? (?P<query>[^?!\r\n]{{1,120}}?){TAIL}", re.I)


_OPEN = re.compile(r"\b(?:open|launch|start|run|bring up|fire up)\b", re.I)
_CLOSE = re.compile(r"\b(?:close|exit|quit|shut)\b", re.I)
_MULTI = re.compile(r"\b(?:and|then|or|also|all|every|how|why|kill|force|terminate|delete)\b", re.I)


def _model_command(text, classify):
    if classify is None or _MULTI.search(text):
        return None
    opening, closing = bool(_OPEN.search(text)), bool(_CLOSE.search(text))
    if opening == closing:
        return None
    matches = list(re.finditer(r"(?<![\w./\\-])" + _APP + r"(?![\w./\\-])", text, re.I))
    names = [m.group() for m in matches if m.group().lower() != "it"]
    if len(names) != 1:
        return None
    data = json.loads(classify(text))
    expected = "open" if opening else "close"
    if (not isinstance(data, dict) or set(data) != {"intent", "application"}
            or data["intent"] != expected or type(data["application"]) is not str
            or data["application"].casefold() != names[0].casefold()):
        raise ValueError("Specify one supported application and action.")
    return expected, names[0]


def run_app_command(text, controller, *, request_user=None, classify=None):
    text = text.strip()
    if NEGATION.search(text):
        return None
    if _LIST.fullmatch(text):
        return controller.list_apps()
    inventory_match = _FIND_INSTALLED.fullmatch(text)
    if _INVENTORY.fullmatch(text) or inventory_match:
        try:
            query = inventory_match["query"] if inventory_match else None
            return format_inventory(discover_apps(), query)
        except (OSError, ValueError, RuntimeError) as exc:
            return f"Application discovery refused: {exc}"
    match = _COMMAND.fullmatch(text)
    try:
        if match:
            name = match["app"]
            verb = match["verb"].lower()
            if name.lower() == "it":
                return "Specify the application name or say 'that app'."
        else:
            proposal = _model_command(text, classify)
            if proposal is None:
                return None
            verb, name = proposal
        method = controller.close if verb in {"close", "exit"} else controller.open
        return method(name, request_user=request_user)
    except (OSError, ValueError, RuntimeError, TypeError) as exc:
        return f"Application request refused: {exc}"
