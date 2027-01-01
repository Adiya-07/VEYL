"""Reviewable, bounded multi-step workflows over existing registered tools.

Planning only reads metadata. Execution is sequential; every step keeps its
normal permission checks and confirmation. Verified changes can be reviewed for rollback; failed steps never auto-reverse.
"""
from dataclasses import dataclass, replace
from .blank_files import check_creation_format, describe_creation
from .language import typed_creation, looks_like_typed_creation
from pathlib import Path
import re
from time import monotonic

from .executor import workflow_guard
from .objectives import record
from .language import _ABSOLUTE, _CREATE_IN, _TOKEN, _unquote
from .nlu import (is_negated, outside_quotes, parse_intent, parse_pdf_intent,
                  request_body, valid_component)
from .path_policy import AccessPolicy, DEFAULT_WORKSPACE, PathDenied, path_witness
from .resolver import AmbiguousFile, discover, rename_target
from .tools import TOOL_REGISTRY
from .understanding import decode, fallback_allowed, unsafe_request
from .validation import validate_arguments
from .workflow_recovery import Journal, MUTATIONS, MAX_STEPS, journal_message
from .adaptive import checkpoint, clarify_source, displaced_output, page_issue

MAX_REQUEST = 1800
REVIEW_SECONDS = 180
FILE_REF = re.compile(r"(?:it|that file|this file|that one|this one|that|this)", re.I)
FOLDER_REF = re.compile(r"(?:it|that folder|this folder|the new folder)", re.I)
ACTIONS = (r"create|make|add|rename|change|move|put|shift|transfer|relocate|copy|"
           r"duplicate|find|locate|search|list|show|count|how many|rotate|extract|"
           r"delete|remove|convert|compress|zip|unzip|open|close|resize|trim|"
           r"focus|minimize|maximize|restore|send|write|run|execute")
SEPARATOR = re.compile(r"(?<!\S)(?:and then|and after that|and finally|then|after that|"
                       r"afterwards|finally|followed by|and(?=\s+(?:" + ACTIONS + r")\b))(?=\s|$)", re.I)
UNSUPPORTED = re.compile(r"\b(?:overwrite|replace|permanently|force|sudo|shell|powershell|"
                         r"terminal|script|permissions?|automatically|schedule|tomorrow|later|"
                         r"otherwise|or|all|every|everything|both|them|those|these)\b", re.I)
FOLDER_DEST = re.compile(rf"(copy|duplicate|move|put|shift) (?:the )?(?:file )?"
                         rf"(?P<source>{_TOKEN}|that file|this file) (?:to|into|in) "
                         rf"(?P<folder>it|that folder|this folder|the new folder)", re.I)
PDF_CREATE = re.compile(rf"create (?:a )?(?:blank )?PDF (?:called|named) (?P<name>{_TOKEN})"
                        r"(?: with (?P<pages>[0-9]{1,5}) blank pages?)?", re.I)
FOLDER_CREATE = re.compile(rf"create (?:a )?folder (?:called|named) (?P<name>{_TOKEN}) "
                           rf"(?:in|inside) (?P<folder>{_TOKEN}|that folder|this folder|the new folder)", re.I)
PDF_EXPORT = re.compile(r"(?P<operation>.+) save as (?P<destination>" + _TOKEN + r")", re.I)
SUPPORTED_MODEL = {"rename", "move", "copy", "locate", "list_folder", "create_file",
                   "create_folder", "pdf_create", "pdf_count", "pdf_rotate", "pdf_extract"}


def split_workflow(text):
    """Split only explicit sequence boundaries outside quoted filenames."""
    masked = outside_quotes(text)
    boundaries = list(SEPARATOR.finditer(masked))
    if not boundaries:
        return None
    if len(text) > MAX_REQUEST or len(boundaries) >= MAX_STEPS or unsafe_request(text) or is_negated(text):
        raise PathDenied("Use two to twelve unconditional, explicit steps.")
    clauses = []
    start = 0
    for match in boundaries:
        clauses.append(text[start:match.start()].strip().rstrip(",").strip())
        start = match.end()
    clauses.append(text[start:].strip())
    clauses[0] = re.sub(r"^first[, ]+", "", clauses[0], flags=re.I)
    if any(not clause or UNSUPPORTED.search(outside_quotes(clause)) for clause in clauses):
        raise PathDenied("Bulk, conditional, destructive or scheduled workflows are not supported.")
    # Prevent a bare question such as 'create X then rename it?' from
    # becoming an imperative after we remove its final punctuation.
    from .nlu import is_request_question
    if text.rstrip().endswith("?") and not is_request_question(text):
        raise PathDenied("Ask for the workflow explicitly rather than as a hypothetical question.")
    if text.rstrip().endswith("?"):
        clauses[-1] = clauses[-1].removesuffix("?").rstrip()
    return tuple(clauses)


@dataclass(frozen=True)
class Witness:
    kind: str
    identity: tuple = ()


def snapshot(path, policy):
    return Witness(*path_witness(path, policy))


@dataclass(frozen=True)
class Step:
    action: str
    arguments: tuple
    checks: tuple
    output: Path | None = None
    output_kind: str = ""
    consume: Path | None = None
    last_page: bool = False

    @property
    def args(self):
        return dict(self.arguments)

    def describe(self):
        args = self.args
        if self.action == "create_zip":
            return f"Archive only the files above into {self.output}"
        if self.action == "locate":
            return f"Locate {args['source']}"
        if self.action == "create_folder":
            return f"Create folder {self.output}"
        if self.action == "create_file":
            return f"Create {describe_creation(self.output)} {self.output}"
        if self.action == "pdf_create":
            return f"Create blank PDF {self.output} ({args['pages']} page(s))"
        if self.action == "list_directory":
            return f"List folder {args['directory']}"
        if self.action == "pdf_rotate":
            page = "the last page" if self.last_page else f"page {args['page']}"
            return f"Rotate {page} of {args['source']} by {args['angle']} degrees → {self.output}"
        if self.action == "pdf_page_count":
            return f"Count PDF pages in {args['source']}"
        if self.action in {"move_file", "copy_file", "rename_file"}:
            return f"{self.action.split('_')[0].title()} {args['source']} → {self.output}"
        return f"{self.action.replace('_', ' ').title()} {args['source']} → {self.output} " + str(
            {k: v for k, v in args.items() if k not in {"source", "destination"}})


class Compiler:
    def __init__(self, policy, workspace, context):
        self.policy = policy
        self.workspace = policy.check(workspace)
        self.context = context
        self.initial = {}
        self.virtual = {}
        self.steps = []
        self.last = None
        self.last_folder = None
        self.previous_kind = None
        self.checks = {}

    def path(self, value, write=False):
        if _ABSOLUTE.match(value):
            return self.policy.check(value, write=write)
        if not valid_component(value):
            raise PathDenied("Use a direct workspace name or a quoted absolute path.")
        return self.policy.check(self.workspace / value, write=write)

    def observe(self, path):
        if path not in self.virtual:
            self.initial[path] = snapshot(path, self.policy)
            self.virtual[path] = self.initial[path].kind
        return self.virtual[path]

    def expect(self, path, kind, write=False):
        self.policy.check(path, write=write)
        actual = self.observe(path)
        if actual != kind:
            raise PathDenied(f"Expected {kind}, but found {actual}: {path}")
        self.checks[path] = self.checks.get(path, False) or write
        return path

    def folder(self, token, write=False):
        value = _unquote(token)
        if FOLDER_REF.fullmatch(value):
            if (token != value or self.last_folder is None or
                    (value.casefold() == "it" and self.previous_kind != "folder")):
                raise PathDenied("Specify an unambiguous destination folder.")
            path = self.last_folder
        elif Path(value) == Path(self.workspace.name):
            path = self.workspace
        else:
            path = self.path(value, write)
        return self.expect(path, "folder", write)

    def source(self, value, write=False):
        if FILE_REF.fullmatch(value):
            path = self.last
            if path is None and not self.steps:
                path = self.context.resolve(write=write)
            if path is None:
                raise PathDenied("No previous file result. Specify the intended file.")
        else:
            raw = Path(value).expanduser()
            explicit = raw.is_absolute() or raw.name != value
            matches, _ = discover(value, self.policy, self.workspace)
            options = {p for p in matches if self.virtual.get(p, "file") == "file"}
            # Earlier planned outputs do not exist on disk yet. Only add
            # literal matches; never select by similarity or rank.
            for p, kind in self.virtual.items():
                if kind != "file":
                    continue
                if explicit:
                    target = self.policy.check(self.workspace / raw)
                    if p == target or (not target.suffix and p.parent == target.parent
                                       and p.stem.casefold() == target.name.casefold()):
                        options.add(p)
                elif (p.name.casefold() == value.casefold() or
                      (not raw.suffix and p.stem.casefold() == value.casefold())):
                    options.add(p)
            if len(options) > 1:
                raise AmbiguousFile(value, sorted(options, key=str))
            if not options:
                raise PathDenied(f"File not found: {value!r}. Use an exact name or path.")
            path = next(iter(options))
        path = self.expect(path, "file", write)
        self.expect(path.parent, "folder", write)
        return path

    def new(self, path):
        self.expect(path.parent, "folder", True)
        return self.expect(path, "missing", True)

    def emit(self, action, args, output=None, output_kind="", consume=None):
        if action == "create_file":
            check_creation_format(args["path"])
        if action != "locate":
            validate_arguments(action, args, TOOL_REGISTRY[action]["input_schema"])
        self.steps.append(Step(action, tuple(args.items()), tuple(self.checks.items()),
                               output, output_kind, consume))
        if consume:
            self.virtual[consume] = "missing"
        self.previous_kind = output_kind or None
        if output is not None:
            self.virtual[output] = output_kind
            # 'it' never implicitly refers to a file from before an intervening
            # folder operation. Folder references remain separately typed.
            if output_kind == "folder":
                self.last_folder, self.last = output, None
            else:
                self.last = output
        elif action == "list_directory":
            self.last = None
        elif action == "pdf_page_count":
            self.previous_kind = "file"
        self.checks = {}

    def compile_clause(self, clause, classify=None, *, model_allowed=True):
        text = request_body(clause)
        if not text or unsafe_request(clause) or is_negated(clause):
            raise PathDenied("Specify one explicit supported action per step.")
        count = re.fullmatch(r"count (?:the )?pages (?:in|of) (.+)", text, re.I)
        if count:
            text = "how many pages are in " + count[1]
        m = PDF_CREATE.fullmatch(text)
        if m:
            name = _unquote(m["name"])
            if not Path(name).suffix:
                name += ".pdf"
            if Path(name).suffix.casefold() != ".pdf":
                raise PathDenied("A PDF output must end in .pdf.")
            target = self.new(self.path(name, True))
            self.emit("pdf_create", {"path": str(target), "pages": int(m["pages"] or 1)}, target, "file")
            return
        typed = typed_creation(clause)
        if typed is not None:
            name, folder = typed
            if folder:
                if not valid_component(name):
                    raise PathDenied("Use a simple filename with a specified folder.")
                target = self.new(self.policy.check(self.folder(folder, True) / name, write=True))
            else:
                target = self.new(self.path(name, True))
            self.emit("create_file", {"path": str(target)}, target, "file")
            return
        if looks_like_typed_creation(clause):
            raise PathDenied("Specify an exact filename for the requested file type.")
        m = PDF_EXPORT.fullmatch(text)
        operation = m["operation"] if m else text
        # Validate the command shape now. Resolve the symbolic page only after
        # verifying the source, which may itself be a previous step's output.
        operation, last_page = re.subn(r"^rotate (?:the )?last page of ", "rotate page 1 of ", operation, flags=re.I)
        pdf = parse_pdf_intent(operation)
        if last_page and (not pdf or pdf["intent"] != "pdf_rotate"):
            raise PathDenied("Specify a PDF rotation and output filename.")
        if pdf:
            action = pdf["intent"]
            if action not in {"pdf_page_count", "pdf_rotate", "pdf_extract"}:
                raise PathDenied("Use a separate command for removing pages.")
            source = self.source(pdf["target"])
            if source.suffix.casefold() != ".pdf":
                raise PathDenied("Specify a PDF file.")
            if action == "pdf_page_count" and not m:
                self.emit(action, {"source": str(source)})
                self.last = source
                return
            if action == "pdf_page_count" or not m:
                raise PathDenied("PDF edits in a workflow require an explicit 'save as' output.")
            target = self.new(self.path(_unquote(m["destination"]), True))
            if target.suffix.casefold() != ".pdf":
                raise PathDenied("A PDF output must end in .pdf.")
            args = {"source": str(source), "destination": str(target),
                    **{k: v for k, v in pdf.items() if k not in {"intent", "target"}}}
            if action == "pdf_extract" and args["start"] > args["end"]:
                raise PathDenied("The first page must precede the last.")
            self.emit(action, args, target, "file")
            if last_page:
                self.steps[-1] = replace(self.steps[-1], last_page=True)
            return
        m = FOLDER_CREATE.fullmatch(text)
        if m:
            folder = self.folder(m["folder"], True)
            name = _unquote(m["name"])
            if not valid_component(name):
                raise PathDenied("Specify a simple folder name.")
            target = self.new(self.policy.check(folder / name, write=True))
            self.emit("create_folder", {"path": str(target)}, target, "folder")
            return
        m = _CREATE_IN.fullmatch(text)
        if m:
            name = _unquote(m["name"])
            if not valid_component(name) or FILE_REF.fullmatch(name) or (not m["explicit"] and not Path(name).suffix):
                raise PathDenied("Specify an exact empty filename, with an extension or explicit file wording.")
            folder = self.folder(m["folder"], True)
            target = self.new(self.policy.check(folder / name, write=True))
            self.emit("create_file", {"path": str(target)}, target, "file")
            return
        m = FOLDER_DEST.fullmatch(text)
        if m and FOLDER_REF.fullmatch(m["folder"]):
            if m["source"] != _unquote(m["source"]) and FILE_REF.fullmatch(_unquote(m["source"])):
                raise PathDenied("A quoted filename cannot act as a reference.")
            data = {"intent": "copy" if m[1].casefold() in {"copy", "duplicate"} else "move",
                    "target": _unquote(m["source"]), "destination": m["folder"]}
        else:
            data = parse_intent(clause, extended=True)
        if data is None:
            if model_allowed and classify is not None and fallback_allowed(clause):
                proposal = decode(classify(clause), clause)
                if proposal is not None and proposal.intent in SUPPORTED_MODEL and not proposal.missing:
                    return self.compile_clause(proposal.command(), None, model_allowed=False)
            raise PathDenied(f"Unsupported or incomplete step: {clause!r}.")
        intent, target, destination = data["intent"], data["target"], data["destination"]
        if intent in {"create_file", "create_folder"}:
            path = self.new(self.path(target, True))
            self.emit(intent, {"path": str(path)}, path, "folder" if intent == "create_folder" else "file")
        elif intent == "list":
            folder = self.folder(target)
            self.emit("list_directory", {"directory": str(folder)})
        elif intent in {"locate", "rename", "copy", "move"}:
            source = self.source(target, intent in {"rename", "move"})
            if intent == "locate":
                self.emit("locate", {"source": str(source)}, source, "file")
                return
            if intent == "rename":
                name = rename_target(source, destination)
                output = self.new(self.policy.check(source.parent / name, write=True))
                args = {"source": str(source), "new_name": name}
            else:
                folder = self.folder(destination, True)
                output = self.new(self.policy.check(folder / source.name, write=True))
                args = {"source": str(source), "destination_folder": str(folder)}
            self.emit(intent + "_file", args, output, "file", source if intent != "copy" else None)
        else:
            raise PathDenied(f"Step {intent!r} is not supported in a workflow. No steps have run.")


@dataclass(frozen=True)
class Workflow:
    steps: tuple
    initial: tuple
    expires: float
    request_user: object = None
    clauses: tuple = ()
    workspace: object = None
    completed_before: int = 0
    retained: tuple = ()
    rationale: tuple = ()
    layout: tuple = ()

    def preview(self):
        lines = ["Review this workflow. No changes have been made."]
        if self.completed_before:
            lines[0] = f"Review this workflow. {self.completed_before} earlier step(s) verified. Only the remaining steps will run."
        lines.extend(self.rationale)
        lines += [f"{i}. {step.describe()}" for i, step in enumerate(self.steps, 1)]
        if self.clauses:
            lines.append("To revise one step, say 'change step 2 to ...'.")
        return "\n".join(lines + ["Type 'accept workflow' to start, or 'cancel'. Routine file steps may run immediately after acceptance.",
                                  "VEYL stops at the first failure or cancellation. Writes are journaled locally for reviewed rollback; nothing is automatically undone."])

    def run(self, context):
        state = dict(self.initial)
        completed = []
        record(context, self, state, 0)
        counts = {}
        if monotonic() > self.expires:
            return "Workflow expired. Request it again."
        def verify(requirements):
            policy = AccessPolicy.load()
            for path, write in requirements:
                policy.check(path, write=write)
                if snapshot(path, policy) != state[path]:
                    raise PathDenied(f"A planned file or folder changed: {path}")
        # Verify every pre-existing witness before performing any change,
        # even for a later independent step.
        try:
            writes = {p for step in self.steps for p, write in step.checks if write}
            verify(tuple((p, p in writes) for p in state))
        except (OSError, ValueError) as exc:
            message = f"Workflow stopped before step 1: {exc}. No steps ran."
            try:
                index = displaced_output(self.steps, state, AccessPolicy.load())
                if index is not None:
                    message += checkpoint(context, self, state, 0, collision=index)
            except (OSError, ValueError):
                pass
            return message
        journal = None
        if any(step.action in MUTATIONS for step in self.steps):
            try:
                journal = Journal(self.steps)
            except (OSError, ValueError) as exc:
                return f"Workflow stopped before step 1: recovery journal unavailable ({exc}). No steps ran."
        for i, step in enumerate(self.steps, 1):
            declined = False
            started_write = False
            pages = None
            try:
                verify(step.checks)
                pages = page_issue(step, counts)
                if step.last_page:
                    args = step.args
                    args["page"] = counts[args["source"]]
                    step = replace(step, arguments=tuple(args.items()), last_page=False)
                if pages is not None:
                    raise PathDenied("Requested pages exceed the actual document length.")
                if journal is not None and step.action in MUTATIONS:
                    started_write = True
                    journal.before(i - 1)
                if step.action == "locate":
                    context.remember(step.output)
                    result = str(step.output)
                else:
                    # Run the same check inside the executor, also after its
                    # own interactive confirmation, before any side effect.
                    token = workflow_guard.set(lambda: verify(step.checks))
                    try:
                        if step.action == "create_zip":
                            from .archives import create_zip
                            saved = create_zip(step.args["sources"], step.output,
                                               request_user=self.request_user,
                                               verify_inputs=lambda: verify(step.checks))
                            if saved is None:
                                outcome = {"error": "User declined this action."}
                            else:
                                context.remember(saved, output=True)
                                outcome = {"result": saved, "output_path": saved,
                                           "output_witness": path_witness(saved, AccessPolicy.load())}
                        else:
                            outcome = context.execute(step.action, step.args)
                    finally:
                        workflow_guard.reset(token)
                    if not isinstance(outcome, dict) or "error" in outcome:
                        # Only the trusted executor's explicit decline proves no action ran.
                        declined = isinstance(outcome, dict) and outcome.get("error") == "User declined this action."
                        raise PathDenied(outcome.get("error", "Invalid execution outcome.") if isinstance(outcome, dict) else "Invalid execution outcome.")
                    if "result" not in outcome:
                        raise PathDenied("Execution returned no verified result.")
                    result = outcome["result"]
                    if step.output and outcome.get("output_path") != str(step.output):
                        raise PathDenied("Executor did not verify the planned output path.")
                    if step.action == "list_directory" and not isinstance(result, list):
                        raise PathDenied("Executor did not return a directory listing.")
                    if step.action == "pdf_page_count" and (type(result) is not int or result < 1):
                        raise PathDenied("Executor did not return a verified page count.")
                policy = AccessPolicy.load()
                if step.output:
                    witness = snapshot(step.output, policy)
                    if witness.kind != step.output_kind:
                        raise PathDenied("Expected output is missing or invalid.")
                    if step.action == "locate":
                        if witness != state[step.output]:
                            raise PathDenied("Located file changed during verification.")
                    elif outcome.get("output_witness") != (witness.kind, witness.identity):
                        raise PathDenied("Planned output changed before the workflow could verify it.")
                    state[step.output] = witness
                if step.consume:
                    witness = snapshot(step.consume, policy)
                    if witness.kind != "missing":
                        raise PathDenied("Source of move/rename still exists.")
                    state[step.consume] = witness
                if step.action in {"list_directory", "pdf_page_count"}:
                    verify(step.checks)
                if journal is not None:
                    journal.verified(i - 1, step, context,
                                     state.get(step.output), outcome if step.action != "locate" else None)
                if step.action == "pdf_page_count":
                    counts[step.args["source"]] = result
                elif step.action in MUTATIONS:
                    counts.pop(str(step.output), None)
                    counts.pop(str(step.consume), None)
                if step.action == "list_directory":
                    detail = f"{len(result)} accessible entries"
                    if result:
                        detail += ":\n" + "\n".join(str(p) for p in result[:30])
                        if len(result) > 30:
                            detail += "\n(First 30 displayed.)"
                else:
                    detail = str(result)
                completed.append(f"{i}. Completed: {step.describe()}\n{detail}")
                record(context, self, state, i)
            except (KeyboardInterrupt, EOFError) as exc:
                return self.stop_with_journal(journal, completed, i, "Cancelled.")
            except Exception as exc:
                message = self.stop_with_journal(journal, completed, i, str(exc), declined=declined,
                                                 uncertain=started_write and not declined)
                if started_write or declined or (journal is not None and not journal.stop_saved):
                    return message
                try:
                    collision = displaced_output(self.steps[i-1:], state, AccessPolicy.load())
                    return message + checkpoint(context, self, state, i-1, pages=pages,
                                                collision=collision, retry=True)
                except (OSError, ValueError):
                    return message
        if journal is not None:
            try:
                journal.finish()
            except (OSError, ValueError) as exc:
                return f"All steps verified, but journal finalization failed: {exc}. Inspect recovery history." + journal_message(journal)
        verified, report = record(context, self, state, len(completed), finished=True).check()
        headline = (f"Workflow completed: {len(completed)}/{len(self.steps)} steps." if verified
                    else "Steps ran, but the final result could not be verified. Inspect the files before retrying.")
        return "\n".join([headline, *completed, report]) + journal_message(journal)

    def stop_with_journal(self, journal, completed, index, reason, *, declined=False, uncertain=True):
        notice = ""
        if journal is not None:
            try:
                journal.stop(index - 1, declined=declined)
            except (OSError, ValueError) as exc:
                notice = f"\nRecovery journal could not be updated: {exc}. Inspect before retrying."
        return self.stopped(completed, index, reason, uncertain) + journal_message(journal) + notice

    def stopped(self, completed, index, reason, uncertain=True):
        lines = [f"Workflow stopped at step {index}/{len(self.steps)}: {reason}",
                 f"{len(completed)} earlier step(s) verified; no later steps attempted."]
        if completed:
            lines += completed + ["Earlier changes remain. Use individual undo IDs where available."]
        if uncertain:
            lines.append("Inspect the stopped step before retrying; execution might have changed a file before verification failed.")
        else:
            lines.append("The stopped step made no changes.")
        return "\n".join(lines)


def offer_workflow(text, context, classify=None, *, policy=None, workspace=None, deadline=None):
    """Return None for non-workflow requests; failures never fall through."""
    try:
        clauses = split_workflow(text)
        if clauses is None:
            return None
        if context is None:
            raise PathDenied("Workflows require a session.")
        context.workflow = None
        policy = AccessPolicy.load() if policy is None else policy
        compiler = Compiler(policy, DEFAULT_WORKSPACE if workspace is None else workspace, context)
        for index, clause in enumerate(clauses, 1):
            try:
                compiler.compile_clause(clause, classify)
            except AmbiguousFile as exc:
                question = clarify_source(context, compiler, clauses, index - 1, exc, classify,
                                          deadline if deadline is not None else monotonic() + REVIEW_SECONDS)
                if question:
                    return question
                raise PathDenied(f"Step {index}: {exc}\nRepeat the workflow using an exact filename or path.") from exc
            except Exception as exc:
                raise PathDenied(f"Step {index}: {exc}") from exc
        plan = Workflow(tuple(compiler.steps), tuple(compiler.initial.items()),
                        deadline if deadline is not None else monotonic() + REVIEW_SECONDS,
                        clauses=clauses, workspace=compiler.workspace)
        context.file_choice = context.language_dialogue = None
        context.workflow = plan
        return plan.preview()
    except (ValueError, OSError, RuntimeError, TypeError) as exc:
        if context is not None:
            context.workflow = None
        return f"Workflow not planned: {exc}. No changes made."


def handle_workflow(context, text):
    if context.workflow_running:
        return "A workflow is already running. Decline the current action to stop it."
    plan = context.workflow
    if plan is None:
        return None
    command = text.strip().casefold()
    if command in {"cancel", "stop", "no", "reject workflow", "never mind", "nevermind"} or is_negated(text):
        context.workflow = None
        return "Workflow cancelled. No steps ran."
    if monotonic() > plan.expires:
        context.workflow = None
        return "Workflow expired. Request it again."
    revision = re.fullmatch(r"(?:actually[, ]+)?(?:change|replace|edit) step (\d{1,2}) (?:to|with) (.+)", text.strip(), re.I)
    if revision:
        context.workflow = None
        index = int(revision[1]) - 1
        if not plan.clauses or not 0 <= index < len(plan.clauses):
            return "Cannot edit that step. Repeat the workflow. No changes made."
        clauses = list(plan.clauses)
        clauses[index] = revision[2]
        rebuilt = " then ".join(clauses)
        try:
            if split_workflow(rebuilt) != tuple(clauses):
                raise PathDenied("Specify exactly one replacement action.")
            policy = AccessPolicy.load()
            if any(snapshot(path, policy) != witness for path, witness in plan.initial):
                raise PathDenied("Workflow inputs changed.")
        except (ValueError, OSError, RuntimeError) as exc:
            return f"Revision refused: {exc} No steps ran."
        result = offer_workflow(rebuilt, context, policy=policy, workspace=plan.workspace, deadline=plan.expires)
        if context.workflow:
            context.workflow = replace(context.workflow, expires=plan.expires)
        return result
    if command in {"yes", "y", "ok", "okay", "accept plan", "review workflow"}:
        return plan.preview()
    context.workflow = None
    if command != "accept workflow":
        return None  # A different command discards the pending plan.
    context.workflow_running = True
    try:
        return plan.run(context)
    finally:
        context.workflow_running = False
