"""Conservative local language routing for explicit single-file requests.

Only recognized, complete grammar is executed. No fuzzy mutation commands,
recursive filename guesses, or permission changes.
"""
import re
from difflib import SequenceMatcher
from pathlib import Path

from .path_policy import AccessPolicy, DEFAULT_WORKSPACE, PathDenied
from .executor import execute_tool_call
from .nlu import valid_component, request_body, is_negated, is_request_question
from .resolver import resolve_unique, rename_target, AmbiguousFile, clarify

READ_ALIASES = {
    "what can you access": "permissions",
    "what folders can you access": "permissions",
    "which folders can you access": "permissions",
    "what permissions do you have": "permissions",
    "where can you read and write": "permissions",
    "show me your access rules": "permissions",
    "recyle bin": "recycle bin",
    "recy cycle bin": "recycle bin",
    "show recycle bin": "recycle bin",
    "show deleted files": "recycle bin",
    "list deleted files": "recycle bin",
    "show undo history": "undo list",
    "permission": "permissions",
    "permissions": "permissions",
    "my permissions": "permissions",
    "access rules": "permissions",
    "show permission": "permissions",
    "show permissions": "permissions",
    "show me permission": "permissions",
    "show me permissions": "permissions",
    "list permission": "permissions",
    "list permissions": "permissions",
    "check permission": "permissions",
    "check permissions": "permissions",
    "check the permissions": "permissions",
}

_TOKEN = r"""(?:"[^"\r\n]+"|'[^'\r\n]+'|[^\s"']+)"""
_ABSOLUTE = re.compile(r"^(?:[A-Za-z]:[/\\]|~[/\\]|/)")
_SIMPLE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
_PATTERN = re.compile(
    rf"(?P<verb>rename|move|copy)(?: file)? (?P<src>{_TOKEN}) (?:to|as) (?P<dest>{_TOKEN})",
    re.IGNORECASE,
)


# Explicit empty-file creation in an existing, named or absolute folder.
# Resolve the current workspace's name directly; never search other folders.
_CREATE_IN = re.compile(
    rf"(?:(?:yo|hey|bro|please)[, ]+)*create(?P<explicit> (?:a )?file(?: called)?)? (?P<name>{_TOKEN}) (?:in|inside) (?P<folder>{_TOKEN})(?: folder)?",
    re.IGNORECASE,
)


# Exact type names are user-supplied evidence, not model guesses. Longer
# aliases come first so "word document" is not mistaken for "word".
_TYPE_NAMES = {
    "txt": ".txt", "txt file": ".txt", "text file": ".txt", "plain text file": ".txt",
    "pdf": ".pdf", "pdf file": ".pdf", "pdf document": ".pdf",
    "word document": ".docx", "word file": ".docx", "docx": ".docx", "docx file": ".docx",
    "excel spreadsheet": ".xlsx", "excel workbook": ".xlsx", "excel file": ".xlsx",
    "spreadsheet": ".xlsx", "xlsx": ".xlsx", "xlsx file": ".xlsx",
    "zip": ".zip", "zip file": ".zip", "zip archive": ".zip",
}
_TYPE_PATTERN = "|".join(sorted(_TYPE_NAMES, key=len, reverse=True))
_TYPED_CREATE = re.compile(
    rf"(?:create|make|add) (?:an? )?(?:new |empty |blank )?(?P<kind>{_TYPE_PATTERN}) "
    rf"(?:called|named) (?P<name>{_TOKEN})(?: (?:in|inside) (?P<folder>{_TOKEN})(?: folder)?)?",
    re.I,
)
_TYPED_PREFIX = re.compile(rf"(?:create|make|add) (?:an? )?(?:new |empty |blank )?(?:{_TYPE_PATTERN})(?=\s|$)", re.I)


def typed_creation(text):
    """Return explicit typed name and optional folder; never replace a mismatched extension."""
    if is_negated(text) or (text.rstrip().endswith("?") and not is_request_question(text)):
        return None
    match = _TYPED_CREATE.fullmatch(request_body(text))
    if not match:
        return None
    name = _unquote(match["name"])
    if (not name or name.casefold() in {"all", "everything", "anything", "it", "them", "this", "that", "file", "files", "folder", "folders"}
            or name.endswith((" ", ".")) or (not _ABSOLUTE.match(name) and not valid_component(name))):
        raise PathDenied("Specify an exact filename.")
    extension = _TYPE_NAMES[match["kind"].casefold()]
    suffix = Path(name).suffix.casefold()
    if suffix and suffix != extension:
        raise PathDenied(f"The requested file type requires {extension}, not {suffix}. Specify the intended filename.")
    return name if suffix else name + extension, match["folder"]


def looks_like_typed_creation(text):
    return bool(_TYPED_PREFIX.match(request_body(text)))


def _resolve_typed_creation(name, folder, policy, workspace):
    if folder is None:
        return _resolve(name, policy, True, workspace)
    if not valid_component(name):
        raise PathDenied("Use a simple filename when specifying a destination folder.")
    workspace = Path(workspace)
    base = (policy.check(workspace, write=True) if Path(_unquote(folder)) == Path(workspace.name)
            else _resolve(folder, policy, True, workspace))
    if not base.is_dir():
        raise PathDenied("An existing destination folder is required.")
    return policy.check(base / name, write=True)


def _parse_create_in(match, policy, workspace):
    name = _unquote(match["name"])
    if (not _SIMPLE.fullmatch(name) or name in {".", ".."} or name.endswith(".")
            or name.casefold() in {"all", "everything", "anything", "it", "them", "this", "that", "files", "folders"}):
        raise PathDenied("Specify a single, simple filename without a path.")
    if name.casefold() in {"file", "folder", "directory", "a", "an", "the"} and not match["explicit"]:
        raise PathDenied("Specify the exact filename or folder name.")
    if not match["explicit"] and not Path(name).suffix:
        raise PathDenied("For an extensionless file, say 'create a file called NAME in FOLDER'.")
    folder = _unquote(match["folder"])
    workspace = Path(workspace)
    # Native path equality respects the operating system's case semantics.
    if Path(folder) == Path(workspace.name):
        base = policy.check(workspace, write=True)
    else:
        base = _resolve(match["folder"], policy, True, workspace)
    if not base.is_dir():
        raise PathDenied("An existing destination folder is required.")
    target = policy.check(base / name, write=True)
    return "create_file", {"path": str(target)}


def normalize_read_command(text):
    """Exact read-only aliases; never normalize confirmation tokens or paths."""
    # Strip only recognized conversational wrappers for exact read commands.
    # Never normalize paths, confirmation tokens or permission mutations.
    normalized = request_body(text).casefold().rstrip(".").strip()
    if normalized in READ_ALIASES:
        return READ_ALIASES[normalized]
    # Only a two-word near-match to this read-only command is eligible.
    words = normalized.split()
    if len(words) == 2 and words[1] == "bin" and SequenceMatcher(None, words[0], "recycle").ratio() >= 0.80:
        return "recycle bin"
    return text


def _unquote(token):
    return token[1:-1] if len(token) >= 2 and token[0] == token[-1] and token[0] in ("'", '"') else token


def _resolve(token, policy, write, workspace):
    value = _unquote(token)
    if _ABSOLUTE.match(value):
        return policy.check(value, write=write)
    # Bare names resolve only directly inside the configured default workspace.
    # No implicit search across drives, no guessing extensions.
    if not valid_component(value):
        raise PathDenied("Use a filename in the default workspace or an explicit absolute path.")
    base = policy.check(workspace)
    return policy.check(base / value, write=write)


def parse_file_intent(text, policy=None, workspace=None):
    typed = typed_creation(text)
    if typed is not None:
        policy = AccessPolicy.load() if policy is None else policy
        workspace = DEFAULT_WORKSPACE if workspace is None else workspace
        target = _resolve_typed_creation(*typed, policy, workspace)
        return "create_file", {"path": str(target)}
    create = _CREATE_IN.fullmatch(text.strip())
    if create:
        policy = AccessPolicy.load() if policy is None else policy
        workspace = DEFAULT_WORKSPACE if workspace is None else workspace
        return _parse_create_in(create, policy, workspace)
    match = _PATTERN.fullmatch(text.strip())
    if not match:
        return None
    verb, src, dest = match.group("verb", "src", "dest")
    verb = verb.lower()
    if _unquote(src).lower() in {"all", "everything", "anything", "it", "them", "this", "that"}:
        return None
    policy = AccessPolicy.load() if policy is None else policy
    workspace = DEFAULT_WORKSPACE if workspace is None else workspace
    source = resolve_unique(_unquote(src), policy, workspace, write=verb != "copy")
    if verb == "rename":
        name = rename_target(source, _unquote(dest))
        # The common executor additionally validates the new filename.
        return "rename_file", {"source": str(source), "new_name": name}
    folder = _resolve(dest, policy, True, workspace)
    return verb + "_file", {"source": str(source), "destination_folder": str(folder)}


def run_file_intent(text, execute=None, context=None):
    execute = execute_tool_call if execute is None else execute
    match = _PATTERN.fullmatch(text.strip())
    if match and _unquote(match["src"]).lower() in {"all", "everything", "anything", "them"}:
        return "Bulk operations are not supported. Please specify one file."
    try:
        call = parse_file_intent(text)
    except AmbiguousFile as exc:
        return clarify(exc, context, lambda: run_file_intent(text, execute, context), AccessPolicy.load())
    except (PathDenied, OSError) as exc:
        return f"Path blocked or unavailable: {exc}"
    if call is None:
        if looks_like_typed_creation(text):
            return "Specify an exact filename and a supported blank type, e.g. create a Word document called notes. No action taken."
        return None
    if (context is not None and call[0] == "create_file"
            and needs_file_type(call[1]["path"])):
        return context.offer_creation_type(call[1]["path"])
    outcome = execute(*call)
    return str(outcome.get("error", outcome.get("result")))


def needs_file_type(path):
    """Dotfiles are literal names; ordinary extensionless names need a choice."""
    name = Path(path).name
    return not Path(path).suffix and not name.startswith(".")
