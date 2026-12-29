"""Trusted CLI permission changes; not a filesystem tool or model capability."""
import re
from .path_policy import AccessPolicy, PathDenied

# Deliberately narrow natural-language grammar: only direct user input can
# reach this handler. Quoting a command inside a longer request is not enough.
COMMANDS = [
    (r"(?:restrict (?:your )?access (?:to|for)|block(?: access to)?|deny access to)\s+(.+)", "blocked"),
    (r"(?:set read[- ]only access (?:to|for)|make read[- ]only|allow read[- ]only access to)\s+(.+)", "read_only"),
    (r"(?:allow(?: access to)?|grant (?:read[- ]write )?access to|give yourself access to)\s+(.+)", "read_write"),
    (r"(?:remove (?:the )?(?:permission|restriction) (?:for|on|from)|unblock)\s+(.+)", "remove"),
]


def parse_permission(text):
    for pattern, mode in COMMANDS:
        match = re.fullmatch(pattern, text.strip(), flags=re.IGNORECASE)
        if match:
            path = match.group(1).strip()
            if len(path) >= 2 and path[0] == path[-1] and path[0] in "'\"":
                path = path[1:-1]
            return mode, path
    return None


def handle_permission(text, ask=input, show=print):
    """Return True if handled; never send permission edits to Ollama."""
    listing = text.strip().lower() in {"permissions", "show permissions", "list permissions"}
    request = parse_permission(text)
    # Only literal user input in the terminal may initiate an access change.
    if not listing and request is None:
        from .nlu import request_body, is_negated
        body = request_body(text)
        match = re.fullmatch(
            r"(?:i want (?:you )?to |you (?:can|may) |let veyl )?"
            r"(?:access|read only|only read|read and write|have access to) "
            r"(?P<folder>(?:my )?(?:downloads|documents|desktop|pictures))", body, re.I)
        if match and not is_negated(text) and not text.rstrip().endswith("?"):
            from pathlib import Path
            path = Path.home() / match["folder"].split()[-1].capitalize()
            if not path.is_dir():
                show("I could not verify that folder. Please give its full path.")
                return True
            mode = "read_only" if re.search(r"\b(?:only read|read only)\b", body, re.I) else None
            if "read and write" in body.lower():
                mode = "read_write"
            if mode is None:
                try:
                    answer = ask(f"Access to {path}: read only, read and write, or cancel? ")
                except (KeyboardInterrupt, EOFError):
                    return True
                mode = {"read only": "read_only", "read-only": "read_only",
                        "only for reading": "read_only", "just reading": "read_only",
                        "yeah, but only for reading": "read_only",
                        "read and write": "read_write"}.get(answer.strip().lower().rstrip(".!"))
                if not mode:
                    show("Permission unchanged.")
                    return True
            request = mode, str(path)
    if not listing and request is None:
        return False
    try:
        policy = AccessPolicy.load()
        if listing:
            for path, mode in sorted(policy.rules.items()):
                show(f"{mode:12} {path!r}")
            show("All other paths are denied; system protections are always active.")
            return True
        mode, path = request
        target = policy.preview_change(path, mode)
        show(f"Permission change: {mode} for {str(target)!r}")
        if mode == "remove":
            show("Removing a rule may restore access inherited from a parent.")
        if ask("Type CONFIRM to save, or anything else to cancel: ").strip() != "CONFIRM":
            show("Permission unchanged.")
            return True
        current = AccessPolicy.load()
        if current.preview_change(path, mode) != target:
            raise PathDenied("Target changed after confirmation.")
        current.changed(target, mode).save()
        show("Permission updated.")
    except (PathDenied, OSError, EOFError, KeyboardInterrupt) as exc:
        show(f"Permission change refused: {exc}")
    return True


def access_question(text):
    """Explain configured access without reading folder contents or changing rules."""
    from pathlib import Path
    match = re.fullmatch(
        r"(?:(?:hey|bro|yo)[, ]+)*(?:can you|are you able to|why can['’]?t you|"
        r"why cannot you|do you have permission to) (?:access|read|write to|edit|see|open)"
        r" (?:my |the )?(downloads|documents|desktop|pictures)(?: folder)?[?.!]*",
        text.strip(), re.I)
    if not match:
        return None
    path = Path.home() / match[1].capitalize()
    try:
        policy = AccessPolicy.load()
        policy.check(path)
        try:
            policy.check(path, write=True)
        except PathDenied:
            return f"VEYL has read-only access to {path}. No permission changed."
        return f"VEYL rules allow reading and writing in {path}. No permission changed."
    except (PathDenied, OSError) as exc:
        return (f"VEYL cannot access {path}: {exc} No permission changed. "
                f"To request access in the terminal, say 'You can access my {path.name}'.")
