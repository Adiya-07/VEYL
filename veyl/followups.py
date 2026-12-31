"""Direct, local requests with a missing heading or destination folder."""
from collections.abc import Callable
from dataclasses import dataclass
import re
from time import monotonic

from .creation_dialogue import clean_name
from .nlu import is_negated, is_request_question, request_body
from .path_policy import AccessPolicy, DEFAULT_WORKSPACE, PathDenied, file_identity
from .permissions import confirm, RiskTier
from .understanding import _NEW_COMMAND, NAME_REPLY, unsafe_request

HEADING = re.compile(
    r'(?:add|put|insert) (?:a )?(?:heading|title)(?: (?:saying |called )?"([^"]+)")? '
    r'(?:on|to|in) (?:it|(?:this|that|the) (?:pdf|document|file))'
    r'(?:(?: saying| called|:)? "([^"]+)")?', re.I)
ORGANIZE = re.compile(
    r'(?:create|make) (?:a )?(?:new )?folder(?: (?:named|called) ("[^"]+"|[\w-]+))?'
    r'(?:, |,? then | and )(move|copy) (?:my |the )?(assignments?|[\w-]+ files|selected files|those files)'
    r' (?:there|into it|to it|into that folder|to that folder),? (?:and then|and|then) '
    r'(?:zip|archive) (?:it|that folder|the folder|them)\.?', re.I)


@dataclass
class Followup:
    question: str
    finish: Callable[[str], str]
    expires: float
    choices: tuple = ()

    def prompt(self):
        return self.question

    def reply(self, text, context):
        context.language_dialogue = None
        if monotonic() > self.expires:
            return "Request expired. No changes made."
        if is_negated(text) or text.casefold().strip(" .!?") in {"no", "never mind", "nevermind"}:
            return "Request cancelled."
        value = text.strip()
        if self.choices and value.casefold().strip(" .!") in self.choices:
            return self.finish(value)
        match = NAME_REPLY.fullmatch(value)
        if match:
            value = match[1]
        elif _NEW_COMMAND.match(request_body(value)) or re.match(r"^(?:help|history|where|what|how|why|permissions?)\b", value, re.I):
            return None
        if not value or unsafe_request(value) or value.lower() in {"yes", "ok", "okay", "accept plan", "accept workflow"}:
            context.language_dialogue = self
            return self.prompt()
        return self.finish(value)


def add_heading(context, item, title, request_user):
    from .page_editor import save_added_text, text_bytes
    source, identity, _ = item
    if context.resolve() != source or file_identity(source) != identity:
        raise PathDenied("The PDF changed. Select it again.")
    title = title.strip()
    if title.startswith('"') and title.endswith('"'):
        title = title[1:-1]
    text_bytes(title)
    destination = AccessPolicy.load().check(source.with_name(source.stem + " - headed.pdf"), write=True)
    if not confirm("pdf_heading", {"source": str(source), "destination": str(destination),
                                   "heading": title}, RiskTier.REVERSIBLE_WRITE, request_user=request_user):
        return "Heading cancelled."
    result = save_added_text(item, destination, {1: [(0.05, 0.01, title)]}, heading=True)
    context.remember(result, output=True)
    return f"Saved a copy with a first-page heading: {result}"


def organize(context, folder_name, verb, topic, request_user, selection):
    from .workflows import Compiler, Step, Workflow, REVIEW_SECONDS, MAX_STEPS
    name = clean_name(folder_name)
    if not name:
        raise PathDenied("Specify one simple folder name.")
    policy = AccessPolicy.load()
    builder = Compiler(policy, DEFAULT_WORKSPACE, context)
    folder = builder.new(builder.path(name, True))
    builder.emit("create_folder", {"path": str(folder)}, folder, "folder")
    if selection:
        if context.resolve_many(write=verb == "move") != selection:
            raise PathDenied("Selection changed.")
        files = selection
    else:
        term = topic.removesuffix(" files")
        from .discovery import ALIASES, EXTENSIONS, FORMAT_GROUPS, _terms
        kind = ALIASES.get(term, term)
        suffixes = FORMAT_GROUPS.get(kind, {"." + kind} if kind in EXTENSIONS else None)
        terms = {"assignment", "assignments"} if term in {"assignment", "assignments"} else {term}
        files = []
        for index, path in enumerate(builder.workspace.iterdir()):
            if index >= 2000:
                raise PathDenied("Too many entries. Select specific results first.")
            matches = (path.suffix.casefold() in suffixes if suffixes is not None
                       else bool(terms.intersection(_terms(path.stem))))
            if matches:
                path = policy.check(path, write=verb == "move")
                if path.is_file():
                    files.append(path)
        files.sort(key=lambda p: p.name.casefold())
    if not 1 <= len(files) <= MAX_STEPS - 2:
        raise PathDenied("Need 1–4 matching files. Select results explicitly and use 'selected files'.")
    from .archives import MAX_BYTES, _parts
    if sum(path.stat().st_size for path in files) > MAX_BYTES:
        raise PathDenied("ZIP inputs exceed the 128 MiB limit.")
    if len({p.name.casefold() for p in files}) != len(files):
        raise PathDenied("Choose files with distinct names.")
    outputs = []
    for path in files:
        _parts(path.name)
        builder.expect(path.parent, "folder", verb == "move")
        builder.expect(path, "file", verb == "move")
        builder.expect(folder, "folder", True)
        output = builder.new(folder / path.name)
        builder.emit(verb + "_file", {"source": str(path), "destination_folder": str(folder)},
                     output, "file", path if verb == "move" else None)
        outputs.append(output)
    archive = builder.new(builder.path(name + ".zip", True))
    builder.expect(folder, "folder")
    for path in outputs:
        builder.expect(path, "file")
    builder.steps.append(Step("create_zip", (("sources", tuple(outputs)),),
                              tuple(builder.checks.items()), archive, "file"))
    context.workflow = Workflow(tuple(builder.steps), tuple(builder.initial.items()),
                                monotonic() + REVIEW_SECONDS, request_user)
    return context.workflow.preview()


def start_followup(text, context, request_user):
    body = request_body(text).removesuffix(".")
    heading = HEADING.fullmatch(body)
    group = ORGANIZE.fullmatch(body)
    if not (heading or group):
        return None
    if text.rstrip().endswith("?") and not is_request_question(text):
        return "Please state the action directly. No changes made."
    if heading:
        from .pdf_merge import inspect_input
        from pypdf.errors import PdfReadError
        try:
            item = inspect_input(context.resolve())
        except PdfReadError as exc:
            raise PathDenied("Cannot open that PDF for editing.") from exc
        if heading[1] and heading[2]:
            return "Specify just one heading."
        def finish(value):
            return add_heading(context, item, value, request_user)
        if heading[1] or heading[2]:
            return finish(heading[1] or heading[2])
        question = "What heading should I put on page 1? I'll save a new PDF."
    else:
        verb, topic = group[2].lower(), group[3].lower()
        selection = context.resolve_many(write=verb == "move") if topic in {"selected files", "those files"} else ()
        def finish(value):
            return organize(context, value, verb, topic, request_user, selection)
        if group[1]:
            return finish(group[1])
        question = "What should I call the folder? I'll show the exact files before making changes."
    context.language_dialogue = Followup(question, finish, monotonic() + 180)
    return question
