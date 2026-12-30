"""Trusted CLI permission changes; not a filesystem tool or model capability."""
import re
from pathlib import Path
from .nlu import is_negated, outside_quotes, valid_component
from .path_policy import DEFAULT_WORKSPACE, safe_path
from .path_policy import AccessPolicy, PathDenied

# Deliberately narrow natural-language grammar: only direct user input can
# reach this handler. Quoting a command inside a longer request is not enough.
PREFIX = re.compile(r"^(?:(?:yo|hey|bro|please|pls)[, ]+)*", re.I)
GRANT = r"(?:i (?:give|grant) (?:you|veyl)|give (?:yourself|veyl)|grant(?: veyl)?|allow)"
COMMANDS = [
    (rf"(?:{GRANT} read[- ]only access to|you (?:can|may) (?:read only|only read)) +(.+)", "read_only"),
    (rf"(?:{GRANT} read(?: and |[- ])write access to|you (?:can|may) read and write) +(.+)", "read_write"),
    (rf"(?:{GRANT} access to|(?:i want you to |you (?:can|may) |let veyl )(?:access|have access to)|access) +(.+)", None),
    (r"(?:restrict (?:your )?access (?:to|for)|block(?: access to)?|deny access to)\s+(.+)", "blocked"),
    (r"(?:set read[- ]only access (?:to|for)|make read[- ]only|allow read[- ]only access to)\s+(.+)", "read_only"),
    (r"allow +(.+)", "read_write"),
    (r"(?:remove (?:the )?(?:permission|restriction) (?:for|on|from)|unblock)\s+(.+)", "remove"),
]


def parse_permission(text):
    if is_negated(text) or text.rstrip().endswith("?") or any(ord(c) < 32 for c in text):
        return None
    text = PREFIX.sub("", text.strip())
    for pattern, mode in COMMANDS:
        match = re.fullmatch(pattern, text.strip(), flags=re.IGNORECASE)
        if match:
            path = match.group(1).strip()
            if re.search(r"\b(?:and|then|also|if|unless|or)\b|[;|&]", outside_quotes(path), re.I):
                return None
            if len(path) >= 2 and path[0] == path[-1] and path[0] in "'\"":
                path = path[1:-1]
            return mode, path
    return None


def permission_target(value):
    """Resolve shortcuts without searching drives or following links."""
    home = re.fullmatch(r"(?:(?:my|the) )?(downloads|documents|desktop|pictures)(?: folder)?", value, re.I)
    if home:
        return safe_path(Path.home() / home[1].capitalize())
    if Path(value).is_absolute() or value.startswith("~/"):
        return safe_path(value)
    parts = re.split(r"[/\\]+", value)
    if not all(valid_component(part) for part in parts):
        raise PathDenied("Use a folder name or full path without traversal.")
    if Path(parts[0]) == Path(DEFAULT_WORKSPACE.name):
        parts = parts[1:]
    return safe_path(DEFAULT_WORKSPACE.joinpath(*parts))


def describe_access(policy, path):
    try:
        policy.check(path)
        try:
            policy.check(path, write=True)
        except PathDenied:
            return f"VEYL has read-only access to {path}."
        return f"VEYL rules allow reading and writing in {path}."
    except (PathDenied, OSError) as exc:
        return f"VEYL cannot access {path}: {exc}"


def handle_permission(text, ask=input, show=print):
    """Return True if handled; never send permission edits to Ollama."""
    listing = text.strip().lower() in {"permissions", "show permissions", "list permissions"}
    request = parse_permission(text)
    if not listing and request is None:
        return False
    try:
        policy = AccessPolicy.load()
        if listing:
            for path, mode in sorted(policy.rules.items()):
                show(f"{mode:12} {path!r}")
            show("All other paths are denied; system protections are always active.")
            show("Next: check a folder with 'can you access Demo?' or request a change with 'give VEYL access to Demo'.")
            return True
        mode, value = request
        path = permission_target(value)
        if mode is None:
            policy.preview_change(path, "read_only")
            answer = ask(f"Access to {path}: 1. read only, 2. read and write, or cancel? ")
            mode = {"1": "read_only", "read only": "read_only", "read-only": "read_only",
                    "only for reading": "read_only", "just reading": "read_only",
                    "yeah, but only for reading": "read_only", "2": "read_write",
                    "read and write": "read_write", "read write": "read_write",
                    "read-write": "read_write"}.get(answer.strip().lower().rstrip(".!"))
            if not mode:
                show("Permission unchanged.")
                return True
        target = policy.preview_change(path, mode)
        previous = policy.rules.get(str(target), "no explicit rule")
        show(f"Permission change: {previous} -> {mode} for {target}")
        if mode == "remove":
            show("Removing a rule may restore access inherited from a parent.")
        if ask("Type CONFIRM to save, or anything else to cancel: ").strip() != "CONFIRM":
            show("Permission unchanged.")
            return True
        current = AccessPolicy.load()
        if current.rules != policy.rules or current.preview_change(path, mode) != target:
            raise PathDenied("Rules or target changed. Repeat the request.")
        updated = current.changed(target, mode)
        updated.save()
        show("Permission updated.")
        show(describe_access(updated, target))
        show("Next: type 'permissions' to review all rules.")
    except (PathDenied, OSError, EOFError, KeyboardInterrupt) as exc:
        show(f"Permission change refused: {exc}")
    return True


def access_question(text):
    """Explain configured access without reading folder contents or changing rules."""
    body = PREFIX.sub("", text.strip()).rstrip("?!")
    match = re.fullmatch(
        r"(?:can you access|do you have access to|why can['’]?t you access|"
        r"why cannot you access|are you able to access|do you have permission to access|"
        r"check (?:the )?permissions? (?:for|on)) (.+)", body, re.I)
    if match:
        value = match[1].strip().strip('"')
    else:
        match = re.fullmatch(
            r"(?:can you|are you able to|why can['’]?t you|why cannot you|do you have permission to)"
            r" (?:read|write to|edit|see|open) (?:my |the )?(downloads|documents|desktop|pictures)(?: folder)?",
            body, re.I)
        if not match:
            return None
        value = "my " + match[1]
    try:
        target = permission_target(value)
        return describe_access(AccessPolicy.load(), target) + " No permission changed."
    except (PathDenied, OSError) as exc:
        return f"Cannot verify access: {exc} No permission changed."
