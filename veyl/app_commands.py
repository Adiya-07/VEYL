"""Narrow contextual commands for approved Windows applications."""
import re

from .apps import APPS, ALIASES
from .conversion_commands import PREFIX, TAIL
from .semantic import NEGATION

_NAMES = "|".join(re.escape(name) for name in sorted((*APPS, *ALIASES), key=len, reverse=True))
_APP = rf"(?:{_NAMES}|it|that app|this app)"
_COMMAND = re.compile(rf"{PREFIX}(?P<verb>open|launch|start|close|exit) (?P<app>{_APP}){TAIL}", re.I)
_LIST = re.compile(rf"{PREFIX}(?:list|show)(?: me)? (?:supported |available )?(?:apps|applications){TAIL}", re.I)


def run_app_command(text, controller, *, request_user=None):
    text = text.strip()
    if NEGATION.search(text):
        return None
    if _LIST.fullmatch(text):
        return controller.list_apps()
    match = _COMMAND.fullmatch(text)
    if not match:
        return None
    name = match["app"]
    # Bare "it" is shared with file commands; only accept if an app is current.
    if name.lower() == "it" and controller.current is None:
        return None
    try:
        method = controller.close if match["verb"].lower() in {"close", "exit"} else controller.open
        return method(name, request_user=request_user)
    except (OSError, ValueError, RuntimeError, TypeError) as exc:
        return f"Application request refused: {exc}"
