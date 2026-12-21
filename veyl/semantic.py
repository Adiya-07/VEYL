"""Interpret model-proposed intents without trusting model-generated paths."""
import re
from difflib import SequenceMatcher
from pathlib import Path

from .path_policy import AccessPolicy, DEFAULT_WORKSPACE, PathDenied
from .executor import execute_tool_call
from .language import _ABSOLUTE, _resolve
from .nlu import is_negated, parse_intent, strict_json, valid_component

READ_COMMANDS = {"recycle_bin": "recycle bin", "undo_history": "undo list",
                 "permissions": "permissions", "history": "history"}
FIELDS = {"rename": ("target", "destination"), "move": ("target", "destination"),
          "copy": ("target", "destination"), "delete": ("target",),
          "list": ("target",), "locate": ("target",), "create_file": ("target",), "create_folder": ("target",),
          "search": ("target", "destination")}
INTENTS = set(FIELDS) | set(READ_COMMANDS) | {"clarify"}
MUTATIONS = {"rename", "move", "copy", "delete", "create_file", "create_folder"}
REFERENCE = re.compile(r"^(?:it|that file|this file|that one|this one|that|this)$", re.I)
PROMPT = """Classify the latest user request. Return only a JSON object with exactly
three string fields: intent, target, destination. Intent must be one of:
rename, move, copy, delete, list, locate, create_file, create_folder, search, recycle_bin,
undo_history, permissions, history, clarify.
For file/folder references and new names copy the exact words from the user;
For a pronoun such as it or that file, copy that literal reference as target.
Python will resolve it if a verified session file exists.
never generate paths, expand home directories, fix filename spelling, add
extensions, or assume a file. For search, target is the literal filename
glob and destination is the folder. Unused fields must be empty strings.
Understand informal language and slang, but do not guess misspelled filenames or action verbs. If user asks a
question about how to do an action, negates it, requests multiple actions,
bulk changes, permission changes, undo/restore, or is unclear, use clarify.
Read-only bin/history requests are allowed, never empty or restore a bin.
Use locate for questions asking where a file is. Use create_file for a new empty file, never create_folder for a file. For creation in a named folder, use clarify unless the target is an explicit complete path. Do not ignore requested content.
Example: 'I need demo.txt moved to backup' -> {"intent":"move","target":"demo.txt","destination":"backup"}
Example: 'yo change demo name to study' -> {"intent":"rename","target":"demo","destination":"study"}
Example: 'lemme see what i deleted' -> {"intent":"recycle_bin","target":"","destination":""}
Example: 'don't delete demo.txt' -> {"intent":"clarify","target":"","destination":""}
"""


def decode_intent(raw, text):
    data = strict_json(raw)
    if (not isinstance(data, dict) or set(data) != {"intent", "target", "destination"}
            or any(type(v) is not str or len(v) > 1024 for v in data.values())
            or data["intent"] not in INTENTS):
        raise PathDenied("Invalid model intent.")
    if is_negated(text):
        return {"intent": "clarify", "target": "", "destination": ""}
    if data["intent"] == "clarify" and not data["target"] and not data["destination"]:
        return data
    expected = parse_intent(text, extended=True)
    if data != expected:
        raise PathDenied("Model interpretation does not match one clear action and its exact arguments.")
    return data


def _suggest(reference, policy, workspace, write):
    """Suggest visible direct children only; never automatically select one."""
    base = policy.check(workspace)
    if not base.is_dir():
        return []
    matches = []
    for index, child in enumerate(base.iterdir()):
        if index >= 1000:
            break
        try:
            path = policy.check(child, write=write)
            if not path.is_file():
                continue
        except (PathDenied, OSError):
            continue
        score = max(SequenceMatcher(None, reference.casefold(), path.name.casefold()).ratio(),
                    SequenceMatcher(None, reference.casefold(), path.stem.casefold()).ratio())
        if score >= 0.65:
            matches.append((score, path.name))
    return [name for _, name in sorted(matches, key=lambda item: (-item[0], item[1]))[:5]]


def resolve_file(reference, policy, workspace, write):
    source = _resolve(reference, policy, write, workspace)
    if source.is_file():
        return source
    if not _ABSOLUTE.match(reference):
        options = _suggest(reference, policy, workspace, write)
        if options:
            raise PathDenied("Which file did you mean? Repeat the request with an exact filename: "
                             + ", ".join(repr(name) for name in options))
    raise PathDenied(f"File not found: {reference!r}. No action taken.")


def prepare_intent(data, policy, workspace, context=None):
    intent, target, dest = data["intent"], data["target"], data["destination"]
    if intent in {"rename", "move", "copy", "delete"}:
        if REFERENCE.fullmatch(target):
            if context is None:
                raise PathDenied("Specify the file you mean.")
            source = context.resolve(write=intent != "copy")
        else:
            source = resolve_file(target, policy, workspace, intent != "copy")
        if intent == "delete":
            return "delete_file", {"path": str(source)}
        if intent == "rename":
            # Never silently append an extension or rewrite a proposed name.
            if source.suffix and not Path(dest).suffix:
                raise PathDenied(f"Specify the exact new filename, including extension if intended (e.g. {dest + source.suffix!r}).")
            return "rename_file", {"source": str(source), "new_name": dest}
        folder = _resolve(dest, policy, True, workspace)
        return intent + "_file", {"source": str(source), "destination_folder": str(folder)}
    if intent in {"create_file", "create_folder"}:
        return intent, {"path": str(_resolve(target, policy, True, workspace))}
    if intent == "list":
        return "list_directory", {"directory": str(_resolve(target, policy, False, workspace))}
    if intent == "search":
        directory = _resolve(dest, policy, False, workspace) if dest else policy.check(workspace)
        return "search_files", {"pattern": target, "directory": str(directory), "recursive": True}
    raise PathDenied("Please clarify one file operation at a time.")


def _run_intent(data, read_command, policy, workspace, execute, context):
    intent = data["intent"]
    if intent in READ_COMMANDS:
        read_command(READ_COMMANDS[intent])
        return "Read-only request completed."
    if intent == "clarify":
        return "Please specify one operation and the exact file or folder you mean."
    policy = AccessPolicy.load() if policy is None else policy
    workspace = DEFAULT_WORKSPACE if workspace is None else workspace
    if intent == "locate":
        target = data["target"]
        if REFERENCE.fullmatch(target):
            if context is None:
                raise PathDenied("Specify a filename.")
            return context.location()
        if context is not None:
            context.clear()
        # Do not retain an unrelated active file after an ambiguous search.
        if _ABSOLUTE.match(target):
            path = resolve_file(target, policy, workspace, False)
            if context is not None:
                context.remember(path)
            return f"Current file: {path}"
        if not valid_component(target):
            raise PathDenied("Specify an exact filename.")
        base = policy.check(workspace)
        matches = []
        pending = [base]
        inspected = 0
        while pending:
            folder = pending.pop()
            for child in folder.iterdir():
                inspected += 1
                if inspected > 5000:
                    raise PathDenied("Search limit reached; specify a folder.")
                try:
                    path = policy.check(child)
                    if path.is_dir():
                        pending.append(path)
                    elif path.is_file() and path.name.casefold() == target.casefold():
                        matches.append(path)
                except (OSError, PathDenied):
                    continue
        matches.sort(key=lambda path: str(path).casefold())
        if len(matches) == 1 and context is not None:
            context.remember(matches[0])
        if len(matches) > 1:
            return "Multiple matches. Specify the exact path:\n" + "\n".join(map(str, matches))
        return str(matches[0]) if matches else "No accessible matching file."
    call = prepare_intent(data, policy, workspace, context)
    result = execute(*call)
    return str(result.get("error", result.get("result")))


def run_local_intent(text, read_command, policy=None, workspace=None,
                     execute=execute_tool_call, context=None):
    """Fast conversational route; only complete, independently parsed commands."""
    data = parse_intent(text)
    if data is None:
        return None
    try:
        return _run_intent(data, read_command, policy, workspace, execute, context)
    except (OSError, ValueError, RuntimeError, TypeError) as exc:
        if context is not None and data["intent"] in MUTATIONS:
            context.clear()
        return f"No action taken or request failed: {exc}"


def run_semantic(text, classify, read_command, policy=None, workspace=None, execute=execute_tool_call, context=None):
    """Model assistance for one grounded request; proposals never authorize actions."""
    candidate = None
    try:
        if is_negated(text):
            return "No action taken. Please clarify your request."
        candidate = parse_intent(text, extended=True)
        if candidate is None:
            return "Please specify one operation and the exact file or folder you mean."
        data = decode_intent(classify(text), text)
        if data["intent"] == "clarify" and context is not None and candidate["intent"] in MUTATIONS:
            context.clear()
        return _run_intent(data, read_command, policy, workspace, execute, context)
    except (OSError, ValueError, RuntimeError, TypeError) as exc:
        if context is not None and candidate is not None and candidate["intent"] in MUTATIONS:
            context.clear()
        return f"No action taken or request failed: {exc}"
