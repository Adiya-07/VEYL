"""Narrow contextual commands for approved Windows applications."""
import re

from .apps import APPS, ALIASES
from .app_discovery import discover_apps, format_inventory
from .running_windows import discover_windows, format_windows
from .window_control import control_window
from .foreground_context import foreground_window
from .window_details import inspect_window
from .display_context import display_inventory
from .desktop_context import desktop_context
from .app_registry import register_app, revoke_app, list_registered_apps, registered_names
from .conversion_commands import PREFIX, TAIL
from .nlu import is_negated, request_body, strict_json

_NAMES = "|".join(re.escape(name) for name in sorted((*APPS, *ALIASES), key=len, reverse=True))
_APP = rf"(?:{_NAMES}|it|that app|this app)"
_COMMAND = re.compile(rf"{PREFIX}(?P<verb>open|launch|start|close|exit) (?P<app>{_APP}){TAIL}", re.I)
_LIST = re.compile(rf"{PREFIX}(?:list|show)(?: me)? (?:supported |available )?(?:apps|applications){TAIL}", re.I)


_INVENTORY = re.compile(rf"{PREFIX}(?:list|show)(?: me)? installed (?:apps|applications|software){TAIL}", re.I)
_FIND_INSTALLED = re.compile(rf"{PREFIX}(?:find|search for) installed app(?:lication)? (?P<query>[^?!\r\n]{{1,120}}?){TAIL}", re.I)


_REMEMBER_WINDOW = re.compile(rf"{PREFIX}remember window (?P<query>[^?!\r\n]{{1,120}}?){TAIL}", re.I)
_FOLLOW_WINDOW = re.compile(rf"{PREFIX}(?P<action>inspect|focus|minimize|maximize|restore) (?:that|the remembered) window{TAIL}", re.I)
_FORGET_WINDOW = re.compile(rf"{PREFIX}forget (?:that|the remembered) window{TAIL}", re.I)
_DESKTOP_CONTEXT = re.compile(rf"{PREFIX}(?:show desktop context|describe desktop|summarize desktop){TAIL}", re.I)
_DISPLAYS = re.compile(rf"{PREFIX}(?:(?:list|show)(?: me)? (?:connected )?(?:displays|monitors)|how many monitors are connected){TAIL}", re.I)
_WINDOW_DETAILS = re.compile(rf"{PREFIX}(?:inspect window|show window details for) (?P<query>[^?!\r\n]{{1,120}}?){TAIL}", re.I)
_FOREGROUND = re.compile(rf"{PREFIX}(?:what (?:window|app) is (?:currently )?(?:active|focused)|(?:show|identify)(?: me)? (?:the )?(?:active|foreground|focused) window){TAIL}", re.I)
_CONTROL_WINDOW = re.compile(rf"{PREFIX}(?P<action>focus|minimize|maximize|restore) window (?P<query>[^?!\r\n]{{1,120}}?){TAIL}", re.I)
_WINDOWS = re.compile(rf"{PREFIX}(?:(?:list|show)(?: me)? (?:running apps|open windows|running windows)|what apps are (?:currently )?open){TAIL}", re.I)
_FIND_WINDOW = re.compile(rf"{PREFIX}(?:find|search for) (?:my )?window (?P<query>[^?!\r\n]{{1,120}}?){TAIL}", re.I)
_IS_RUNNING = re.compile(rf"{PREFIX}is (?P<query>[^?!\r\n]{{1,120}}?) running{TAIL}", re.I)

_REGISTER = re.compile(rf'{PREFIX}register app "(?P<alias>[^"\r\n]+)" (?:at|from) "(?P<path>[^"\r\n]+)"{TAIL}', re.I)
_REVOKE = re.compile(rf'{PREFIX}revoke app "(?P<alias>[^"\r\n]+)"{TAIL}', re.I)
_REGISTERED = re.compile(rf"{PREFIX}(?:list|show)(?: me)? registered apps{TAIL}", re.I)
_REGISTRATION_REQUEST = re.compile(rf"{PREFIX}(?:register|revoke) app\b", re.I)


_OPEN = re.compile(r"\b(?:open|launch|start|run|bring up|fire up)\b", re.I)
_CLOSE = re.compile(r"\b(?:close|exit|quit|shut)\b", re.I)
_MULTI = re.compile(r"\b(?:and|then|or|also|all|every|how|why|if|unless|when|whether|kill|force|terminate|delete)\b", re.I)


def _model_command(text, classify, app_pattern=_APP):
    if classify is None or _MULTI.search(text):
        return None
    body = request_body(text)
    opening, closing = bool(_OPEN.match(body)), bool(_CLOSE.match(body))
    if (opening and _CLOSE.search(body)) or (closing and _OPEN.search(body)):
        return None
    if opening == closing:
        return None
    matches = list(re.finditer(r"(?<![\w./\\-])" + app_pattern + r"(?![\w./\\-])", text, re.I))
    names = [m.group() for m in matches if m.group().lower() != "it"]
    if len(names) != 1:
        return None
    data = strict_json(classify(text))
    expected = "open" if opening else "close"
    if (not isinstance(data, dict) or set(data) != {"intent", "application"}
            or data["intent"] != expected or type(data["application"]) is not str
            or data["application"].casefold() != names[0].casefold()):
        raise ValueError("Specify one supported application and action.")
    return expected, names[0]


def run_app_command(text, controller, *, request_user=None, classify=None, window_session=None):
    text = text.strip()
    if is_negated(text):
        controller.forget()
        if window_session is not None:
            window_session.clear()
        return None
    remember = _REMEMBER_WINDOW.fullmatch(text)
    follow = _FOLLOW_WINDOW.fullmatch(text)
    forget = _FORGET_WINDOW.fullmatch(text)
    if remember or follow or forget:
        if window_session is None:
            return "Window session unavailable."
        try:
            if remember:
                return window_session.remember(remember["query"])
            if forget:
                window_session.clear()
                return "Remembered window cleared."
            return window_session.follow(follow["action"].lower(), request_user=request_user)
        except (OSError, ValueError, RuntimeError) as exc:
            return f"Window session refused: {exc}"
    if _DESKTOP_CONTEXT.fullmatch(text):
        return desktop_context()
    if _DISPLAYS.fullmatch(text):
        try:
            return display_inventory()
        except (OSError, ValueError, RuntimeError) as exc:
            return f"Display discovery refused: {exc}"
    detail = _WINDOW_DETAILS.fullmatch(text)
    if detail:
        try:
            return inspect_window(detail["query"])
        except (OSError, ValueError, RuntimeError) as exc:
            return f"Window inspection refused: {exc}"
    if _FOREGROUND.fullmatch(text):
        try:
            return foreground_window()
        except (OSError, ValueError, RuntimeError) as exc:
            return f"Foreground context refused: {exc}"
    control = _CONTROL_WINDOW.fullmatch(text)
    if control:
        try:
            return control_window(control["action"].lower(), control["query"], request_user=request_user)
        except (OSError, ValueError, RuntimeError) as exc:
            return f"Window control refused: {exc}"
    window_match = _FIND_WINDOW.fullmatch(text) or _IS_RUNNING.fullmatch(text)
    if _WINDOWS.fullmatch(text) or window_match:
        try:
            return format_windows(discover_windows(), window_match["query"] if window_match else None)
        except (OSError, ValueError, RuntimeError) as exc:
            return f"Window discovery refused: {exc}"
    if _REGISTERED.fullmatch(text):
        try:
            return list_registered_apps()
        except (OSError, ValueError) as exc:
            return f"Application registry refused: {exc}"
    if _REGISTRATION_REQUEST.match(text):
        try:
            match = _REGISTER.fullmatch(text)
            if match:
                return register_app(match["alias"], match["path"], request_user=request_user)
            match = _REVOKE.fullmatch(text)
            if match:
                return revoke_app(match["alias"], request_user=request_user)
            return 'Use register app "NAME" at "ABSOLUTE EXE PATH", or revoke app "NAME".'
        except (OSError, ValueError, RuntimeError) as exc:
            return f"Application registration refused: {exc}"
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
        app_pattern = _APP
        if not match and (_OPEN.match(request_body(text)) or _CLOSE.match(request_body(text))):
            names = sorted((*APPS, *ALIASES, *registered_names()), key=len, reverse=True)
            app_pattern = "(?:" + "|".join(re.escape(name) for name in names) + "|it|that app|this app)"
            match = re.fullmatch(
                rf"{PREFIX}(?P<verb>open|launch|start|close|exit) (?P<app>{app_pattern}){TAIL}",
                text, re.I)
        if match:
            name = match["app"]
            verb = match["verb"].lower()
            if name.lower() == "it":
                return "Specify the application name or say 'that app'."
        else:
            proposal = _model_command(text, classify, app_pattern)
            if proposal is None:
                return None
            verb, name = proposal
        method = controller.close if verb in {"close", "exit"} else controller.open
        return method(name, request_user=request_user)
    except (OSError, ValueError, RuntimeError, TypeError) as exc:
        return f"Application request refused: {exc}"


def app_sequence(body, names, planner):
    """Only accept explicit, ordered mentions. Never give the model the registry."""
    allowed = {name.casefold(): ALIASES.get(name.casefold(), name.casefold()) for name in names}
    pattern = "|".join(map(re.escape, sorted(allowed, key=len, reverse=True)))
    mentions = re.findall(r"(?<![\w./\\-])(?:" + pattern + r")(?![\w./\\-])", body, re.I)
    sequence = [allowed[m.casefold()] for m in mentions]
    if not 2 <= len(sequence) <= 6 or len(set(sequence)) != len(sequence):
        raise ValueError("Name two to six distinct supported apps.")
    parts = re.split(r"\s*(?:,\s*(?:and )?|\s+(?:and then|and|then|plus)\s+)\s*", body, flags=re.I)
    direct = [re.sub(r"^(?:open|launch|start|bring up|fire up) ", "", p, flags=re.I).casefold()
              for p in parts]
    if _OPEN.match(body):
        if [allowed.get(p) for p in direct] != sequence:
            raise ValueError("Each launch step needs a supported app.")
        return sequence
    prompt = """Return JSON {"open":["first literal app name","second literal app name"]} only
if the sole goal is to launch these named applications in order. Preserve names exactly.
For questions, conditions, exclusions, other tasks or ambiguity return {}."""
    data = strict_json(planner.describe_goal(body, prompt))
    if data != {"open": mentions}:
        raise ValueError("I couldn't verify which apps to launch.")
    return sequence


def offer_apps(text, context, controller, planner, request_user):
    from time import monotonic
    from .followups import Followup
    from .workflows import REVIEW_SECONDS
    body = request_body(text).rstrip(".!")
    if (not re.match(r"^(?:open|launch|start|bring up|fire up|i (?:need|want|would like)) ", body, re.I)
            or not re.search(r",|\b(?:and|then|plus)\b", body, re.I)
            or re.search(r"[./\\:?!]|\b(?:close|exit|if|unless|without|except|or|before|after|instead|only|file|folder|delete|move|copy|rename|send|type|edit|save|run|install|download)\b", body, re.I)):
        return None
    try:
        names = (*APPS, *ALIASES, *registered_names())
        if not any(re.search(r"\b" + re.escape(name) + r"\b", body, re.I) for name in names):
            return None
        sequence = app_sequence(body, names, planner)
        targets = [controller.resolve_launch(name) for name in sequence]
    except Exception:
        return "I couldn't verify all the apps. Name each available app in launch order. Nothing launched."

    def launch(value):
        if value.casefold() != "accept apps":
            return "Application plan cancelled."
        done = []
        name = sequence[0]
        try:
            if [controller.resolve_launch(item) for item in sequence] != targets:
                return "An application changed. Nothing launched."
            for name, target in zip(sequence, targets):
                response = controller.open(name, request_user=request_user, expected=target)
                done.append(response)
                if response == "Application launch cancelled.":
                    break
        except (ValueError, OSError, RuntimeError) as exc:
            done.append(f"Stopped at {name}. {exc}")
        return "\n".join(done)

    review = "Launch in order: " + " → ".join(sequence) + ". Reply 'accept apps' or cancel."
    context.language_dialogue = Followup(review, launch, monotonic() + REVIEW_SECONDS, ("accept apps",))
    return review
