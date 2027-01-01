"""Bounded, in-memory context derived only from verified executor outcomes."""
import re
import sqlite3
import stat
from time import monotonic
from pathlib import Path

from .executor import execute_tool_call
from .path_policy import AccessPolicy, PathDenied, file_identity as _selection_identity, stat_identity
from .undo import undo_action, _load, _validate, _fingerprint
from .memory import MemoryStore, handle_memory

REFERENCE = re.compile(r"^(?:it|that file|this file|that|this)$", re.I)
UNDO_REQUEST = re.compile(r"^(?:(?:yo|bro|bruh|please|hey)[ ,]+)*(?:undo(?: (?:that|it|that shit|the last action|my last action|what we just did|what i just did|what you just did|the last thing we did))?|put it back|revert (?:that|it|the last action))(?: (?:please|real quick|now))?[.!]?$", re.I)


MAX_SELECTED_FILES = 100


def is_context_clear(text):
    return " ".join(text.lower().split()).rstrip("?! .") in {
        "forget that", "clear context", "forget context"
    }


class SessionContext:
    def __init__(self, executor=None, *, memory=None):
        self.memory = MemoryStore() if memory is None else memory
        self.memory_warning = None
        self.current_output = None
        self.recent_files = []
        self.transfer_preference = None
        self.goal_report = None
        self.workflow_running = False
        self.executor = execute_tool_call if executor is None else executor
        self.clear()

    def clear(self):
        self.next_hint = None
        self.copy_origin = None
        self.paused = None
        self.workflow = None
        self.workflow_rollback = None
        self.file_choice = None
        self.creation_type = None
        self.language_dialogue = None
        self.discovery_results = None
        self.document_properties = {}
        self.path = None
        self.fingerprint = None
        self.undo_id = None
        self.last_change = None
        self.selection = ()
        self.selection_notice = "No active file selection. Search for files first."

    def offer_creation_type(self, path):
        """Ask for a type before creating a file; the choice is never approval."""
        target = AccessPolicy.load().check(path, write=True)
        from .language import needs_file_type
        if not needs_file_type(target):
            raise PathDenied("File type choice requires an ordinary extensionless name.")
        self.clear()
        self.creation_type = (target, monotonic() + 180)
        return self.creation_type_prompt(target)

    @staticmethod
    def creation_type_prompt(target):
        return (f"What type of file should {target.name!r} be?\n"
                "1. TXT (empty text file)\n"
                "2. PDF (one blank page)\n"
                "3. No extension (empty file)\n"
                "4. DOCX (blank Word document)\n"
                "5. XLSX (blank Excel workbook)\n"
                "6. ZIP (empty archive)\n"
                "Reply with the file type, a number, or cancel. "
                "No file has been created.")

    def handle_creation_type(self, text):
        pending = self.creation_type
        if pending is None:
            return None
        target, expires = pending
        self.creation_type = None
        # Direct commands and conversational requests share the same draft
        # transitions. Keep the verified destination and original expiry.
        from .creation_dialogue import DocumentDraft
        try:
            return DocumentDraft(target.name, None, expires, target.parent).reply(text, self)
        except (ValueError, OSError, RuntimeError) as exc:
            return f"File request blocked: {exc}"

    def offer_file_choice(self, exc, resume, policy):
        """Store a bounded, verified choice; the reply is not itself consent."""
        self.clear()
        if len(exc.candidates) > 30:
            return "Too many matching files. Specify a narrower path."
        entries = tuple((path, _selection_identity(policy.check(path))) for path in exc.candidates)
        self.file_choice = (exc.reference, entries, getattr(self, "resume_route", None) or resume,
                            policy, monotonic() + 180)
        return str(exc) + "\nChoose a number, extension (e.g. PDF), exact filename/path, or cancel."

    def handle_file_choice(self, text):
        if self.file_choice is None:
            return None
        reference, entries, resume, policy, expires = self.file_choice
        value = text.strip().strip('"').strip("'").casefold()
        if value in {"cancel", "never mind", "nevermind", "stop", "no", "not that one"}:
            self.file_choice = None
            return "Selection cancelled."
        if value in {"undo", "history", "permissions", "exit", "quit"}:
            self.file_choice = None
            return None
        if monotonic() > expires:
            self.file_choice = None
            return "File selection expired. Repeat the original request."
        if re.fullmatch(r"[0-9]{1,8}", value):
            index = int(value) - 1
            matches = [entries[index]] if 0 <= index < len(entries) else []
        else:
            extension = re.sub(r"^(?:the |use |choose )+", "", value)
            extension = re.sub(r" (?:one|file|please)$", "", extension).lstrip(".")
            matches = [(path, identity) for path, identity in entries
                       if value in {path.name.casefold(), str(path).casefold()} or
                       (path.suffix and extension == path.suffix[1:].casefold())]
            if not matches and len(value.split()) > 1 and not re.fullmatch(r"(?:the |use |choose )?\.?[a-z0-9]{1,12}(?: one| file| please)?", value):
                self.file_choice = None
                return None
        if len(matches) != 1:
            return "Choose one listed number, extension or exact path; or cancel.\n" + "\n".join(
                f"{i}. {path}" for i, (path, _) in enumerate(entries, 1))
        self.file_choice = None
        path, identity = matches[0]
        try:
            # Check the policy and identity again before resuming.
            if _selection_identity(policy.check(path)) != identity:
                raise PathDenied("The selected file changed.")
        except (OSError, ValueError):
            return "The selected file changed or is unavailable. Repeat the original request."
        from .resolver import selected_file
        token = selected_file.set((reference, path, identity))
        try:
            result = resume()
            return result if result is not None else "That file type is not supported for this operation."
        except (OSError, ValueError, RuntimeError, TypeError) as exc:
            return f"Request refused: {exc}"
        finally:
            selected_file.reset(token)

    def remember_discovery(self, result):
        """A ranked result is a display-only list, never implicit selection."""
        self.clear()
        self.discovery_results = (result, monotonic() + 180)
        self.selection_notice = ("Choose an explicit numbered discovery result first." if result.hits
                                 else "No matching files in the last discovery.")

    def select_discovery(self, text):
        match = re.fullmatch(r"select results? (\d{1,3}(?:\s*,\s*\d{1,3})*)", text.strip(), re.I)
        if not match:
            return None
        self.language_dialogue = None
        self.file_choice = None
        if self.discovery_results is None:
            self.clear()
            return "No active discovery results. Search again."
        result, expires = self.discovery_results
        if monotonic() > expires:
            self.clear()
            return "Discovery results expired. Search again."
        indices = [int(value.strip()) - 1 for value in match[1].split(",")]
        if len(indices) != len(set(indices)) or any(i < 0 or i >= len(result.hits) for i in indices):
            return "Choose distinct numbers from the displayed results."
        try:
            policy = AccessPolicy.load()
            entries = []
            for i in indices:
                hit = result.hits[i]
                path = policy.check(hit.path)
                if path != hit.path or _selection_identity(path) != hit.identity:
                    raise PathDenied("A discovery result changed. Search again.")
                entries.append((path, hit.identity))
        except (OSError, ValueError):
            self.clear()
            return "A discovery result changed or is unavailable. Search again."
        self.clear()
        self.selection = tuple(entries)
        self.selection_notice = ""
        if len(entries) == 1:
            self._recent(entries[0][0], identity=entries[0][1])
        return f"{len(entries)} file(s) explicitly selected:\n" + "\n".join(str(p) for p, _ in entries)

    def _remember_search(self, result):
        """Store all verified results or none; never silently select a subset."""
        if not isinstance(result, list):
            self.selection_notice = "Search failed or returned invalid results. Search again."
            return
        if not result:
            self.selection_notice = "No matching files in the last search."
            return
        if len(result) > MAX_SELECTED_FILES:
            self.selection_notice = f"Too many matches to remember safely (limit {MAX_SELECTED_FILES}). Narrow your search."
            return
        try:
            policy = AccessPolicy.load()
            entries = []
            seen = set()
            for item in result:
                if not isinstance(item, str):
                    raise PathDenied("Invalid search result.")
                path = policy.check(item)
                if path in seen:
                    raise PathDenied("Duplicate search result.")
                seen.add(path)
                entries.append((path, _selection_identity(path)))
            self.selection = tuple(sorted(entries, key=lambda entry: (str(entry[0]).casefold(), str(entry[0]))))
            self.selection_notice = ""
        except (OSError, ValueError, RuntimeError, TypeError):
            self.selection_notice = "Search results could not be verified. Search again."

    def resolve_many(self, write=False):
        """Revalidate the entire selected group; refuse partial or stale results."""
        if not self.selection:
            raise PathDenied(self.selection_notice)
        try:
            policy = AccessPolicy.load()
            paths = []
            for original, identity in self.selection:
                path = policy.check(original, write=write)
                if path != original or _selection_identity(path) != identity:
                    raise PathDenied("A selected file changed. Search again.")
                paths.append(path)
            return tuple(paths)
        except (OSError, ValueError, RuntimeError, TypeError):
            self.selection = ()
            self.selection_notice = "Selection is no longer valid. Search again."
            raise

    def describe_selection(self, count_only=False):
        try:
            paths = self.resolve_many()
            header = f"{len(paths)} selected file(s)."
            if count_only:
                return header
            return header + "\n" + "\n".join(repr(str(path)) for path in paths)
        except (OSError, ValueError, RuntimeError, TypeError) as exc:
            return f"Cannot use selection: {exc}"

    def execute(self, name, args):
        """Track the last successful single-file mutation; never parse model prose."""
        prior, origin = self.path, self.copy_origin
        if name == "copy_file":
            try:
                source = AccessPolicy.load().check(args["source"])
                origin = source, _selection_identity(source)
            except (KeyError, OSError, ValueError, TypeError):
                origin = None
        # A new search supersedes the active reference, including implicit undo.
        # Read-only directory listings preserve context; writes invalidate it.
        if name not in {"list_directory", "pdf_page_count"}:
            self.clear()
        outcome = self.executor(name, args)
        if name == "search_files":
            self._remember_search(outcome.get("result") if "error" not in outcome else None)
            return outcome
        if "error" not in outcome and name in {"rename_file", "move_file", "copy_file"}:
            undo_id = outcome.get("undo_id")
            if isinstance(undo_id, str):
                try:
                    data = _load(undo_id)
                    if data["action"] != name or data["state"] != "ready":
                        raise PathDenied("Unexpected undo record.")
                    self.path = Path(data["destination"])
                    self.fingerprint = data["fingerprint"]
                    self.undo_id = undo_id
                    self.last_change = name
                    if name == "copy_file" or (origin and Path(args.get("source", "")) == prior):
                        self.copy_origin = origin
                except (OSError, ValueError, RuntimeError, TypeError):
                    self.clear()
        if "error" not in outcome and name in {"create_file", "pdf_rotate", "pdf_remove", "pdf_extract", "pdf_insert", "pdf_create"}:
            try:
                self.path = AccessPolicy.load().check(outcome["result"])
                self.fingerprint = _fingerprint(self.path)
            except (OSError, ValueError, RuntimeError, TypeError, KeyError):
                self.clear()
        if "error" not in outcome and name == "pdf_page_count":
            self.remember(args["source"])
            self.document_properties["pages"] = outcome["result"]
        elif self.path and "error" not in outcome and name in {
                "rename_file", "move_file", "copy_file", "create_file",
                "pdf_rotate", "pdf_remove", "pdf_extract", "pdf_insert", "pdf_create"}:
            self._recent(self.path, output=True)
        if "error" not in outcome and not self.workflow_running:
            if name == "delete_file":
                self.next_hint = "recycle bin"
            elif self.path and name in {"create_file", "rename_file", "copy_file", "move_file"}:
                self.next_hint = self.file_suggestions()
        return outcome

    def file_suggestions(self):
        if self.undo_id:
            return "where is it | undo that"
        if self.path and self.path.suffix.lower() == ".pdf":
            return "how many pages are in it | rename it"
        return "rename it | move it"

    def with_suggestions(self, result):
        """Show a hint once, without changing the result used by tools."""
        hint, self.next_hint = self.next_hint, None
        return f"{result}\nNext: {hint}" if hint else result

    def _recent(self, path, *, output=False, identity=None):
        # Reuse the metadata snapshot for the in-memory and persistent
        # contexts; automatic memory failures never undo a completed action.
        try:
            info = AccessPolicy.load().check(path).stat()
            current = stat_identity(info)
            if identity is not None and current != identity:
                raise PathDenied("File changed before it could be remembered.")
            if self.fingerprint is not None and self.path == path:
                # Compare the raw path timestamps used by the fingerprint;
                # memory's separate identity normalizes Windows birth time.
                raw = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
                       info.st_ctime_ns, stat.S_IMODE(info.st_mode))
                if tuple(self.fingerprint["identity"]) != raw:
                    raise PathDenied("File changed before it could be remembered.")
            self.recent_files = ([(path, current)] + [item for item in self.recent_files if item[0] != path])[:20]
            if output:
                self.current_output = path, current
            self.memory.record(path, current, output=output)
            self.memory_warning = None
        except (OSError, ValueError, RuntimeError, TypeError, KeyError, sqlite3.Error):
            self.memory_warning = "Automatic memory recording failed."

    def remember(self, value, *, output=False):
        path = AccessPolicy.load().check(value)
        fingerprint = _fingerprint(path)
        self.clear()
        self.path, self.fingerprint = path, fingerprint
        self._recent(path, output=output)

    def resolve(self, write=False):
        if self.selection:
            paths = self.resolve_many(write=write)
            if len(paths) != 1:
                raise PathDenied("Multiple files are selected. Specify one exact filename.")
            return paths[0]
        if self.path is None:
            raise PathDenied("No unambiguous file in this session. Specify a filename.")
        try:
            path = AccessPolicy.load().check(self.path, write=write)
            if _fingerprint(path) != self.fingerprint:
                raise PathDenied("The referenced file changed; specify it again.")
            return path
        except (OSError, ValueError, RuntimeError, TypeError):
            self.clear()
            raise

    def location(self):
        return f"Current file: {self.resolve()}"

    def undo_latest(self, show=print):
        if not self.undo_id:
            return "No reversible action in this session. Use undo list and an explicit ID."
        undo_id = self.undo_id
        try:
            data = _load(undo_id)
            _validate(data)
            self.resolve(write=True)
            # An explicit, narrowly recognized user undo request is authorization.
            result = undo_action(undo_id, show=show, require_confirmation=False)
            self.clear()
            # Only re-establish a reference after verified completion.
            if _load(undo_id)["state"] == "done":
                source = AccessPolicy.load().check(data["source"])
                self.path = source
                self.fingerprint = _fingerprint(source)
                self._recent(source, output=True)
            return result
        except (OSError, ValueError, RuntimeError, TypeError):
            self.clear()
            raise

    def verified_recent(self, command):
        items = self.recent_files if command == "recent files" else [self.current_output]
        verified = []
        for item in filter(None, items):
            try:
                path = AccessPolicy.load().check(item[0])
                if _selection_identity(path) == item[1]:
                    verified.append(str(path))
            except (OSError, ValueError):
                continue
        return "\n".join(verified) or "No verified files available."

    def conversation_control(self, text):
        command = " ".join(text.casefold().split()).rstrip(" .!?")
        if command in {"replan goal", "repair goal"}:
            from .objectives import replan
            return replan(self)
        if command in {"goal status", "check goal", "verify goal", "did it work", "did you finish"}:
            if self.workflow:
                return "Pending review. " + self.workflow.preview()
            if self.goal_report:
                return self.goal_report.check()[1]
            return "No workflow results in this session."
        if command in {"use the original", "switch to the original", "go back to the original",
                       "use the previous file", "switch to the previous file", "go back to the previous file"}:
            original = command.endswith("original")
            item = self.copy_origin if original else next(
                (entry for entry in self.recent_files if entry[0] != self.path), None)
            if not item:
                return "No matching file reference. Try recent files."
            try:
                path = AccessPolicy.load().check(item[0])
                if _selection_identity(path) != item[1]:
                    raise PathDenied("File changed.")
                self.remember(path)
                return self.location()
            except (OSError, ValueError, RuntimeError):
                return "That reference changed or is inaccessible. Specify the file again."
        if command in {"pause", "hold on", "pause that", "wait a second"}:
            if self.paused:
                return "Already paused. Say resume or cancel."
            for attr in ("workflow", "creation_type", "language_dialogue"):
                draft = getattr(self, attr)
                if draft is not None:
                    self.paused = (attr, draft)
                    setattr(self, attr, None)
                    return "Paused. Say resume or cancel. The original time limit still applies."
            return None
        if self.paused:
            if command in {"resume", "continue", "resume that", "pick up where we left off"}:
                attr, draft = self.paused
                self.paused = None
                expiry = draft[1] if attr == "creation_type" else draft.expires
                if monotonic() > expiry:
                    return "Request expired. Please repeat it."
                setattr(self, attr, draft)
                if attr == "workflow":
                    return draft.preview()
                return self.creation_type_prompt(draft[0]) if attr == "creation_type" else draft.prompt()
            if command in {"cancel", "stop", "never mind", "no"}:
                self.paused = None
                return "Paused request cancelled."
            if command not in {"help", "recent files", "where is it", "where is it now",
                               "where is the output", "what next", "semantic status"}:
                self.paused = None
        # A read-only aside must never become a filename, heading or folder.
        if command in {"recent files", "where is it", "where is it now", "where is the output"}:
            if command.startswith("where is it"):
                try:
                    return self.location()
                except (ValueError, OSError, RuntimeError) as exc:
                    return f"Cannot resolve reference: {exc}"
            return self.verified_recent(command)
        return None

    def handle(self, text, show=print):
        self.next_hint = None
        if not self.workflow_running:
            reply = self.conversation_control(text)
            if reply is not None:
                return reply
        if text.casefold().strip(" .?!") in {"what next", "what's next", "what should i do next",
                                             "what can i do next", "suggestions", "next steps"}:
            if self.workflow:
                return self.workflow.preview()
            if self.creation_type:
                return self.creation_type_prompt(self.creation_type[0])
            if self.language_dialogue:
                return self.language_dialogue.prompt()
            if self.path:
                try:
                    self.resolve()
                    return "Next: " + self.file_suggestions()
                except (OSError, ValueError, RuntimeError):
                    return "That file is no longer available. Try 'recent files'."
            return "Next: recent files | recycle bin | permissions | help"
        from .help_commands import run_help_command
        from .permission_commands import access_question
        access = access_question(text)
        if access is not None:
            self.clear()
            return access
        help_reply = run_help_command(text)
        if help_reply is not None:
            # A help request is a new command, not a slot answer or
            # confirmation of any earlier mutation.
            self.workflow = None
            self.workflow_rollback = None
            self.file_choice = None
            self.creation_type = None
            self.language_dialogue = None
            return help_reply
        creation_reply = self.handle_creation_type(text)
        if creation_reply is not None:
            return creation_reply
        from .workflows import handle_workflow
        from .workflow_recovery import handle_workflow_recovery
        if not self.workflow_running:
            recovery_reply = handle_workflow_recovery(self, text)
            if recovery_reply is not None:
                self.workflow = None
                return recovery_reply
        workflow_reply = handle_workflow(self, text)
        if workflow_reply is not None:
            return workflow_reply
        raw = " ".join(text.lower().split())
        command = raw.rstrip("?! .")
        if is_context_clear(text):
            self.clear()
            self.transfer_preference = None
            self.goal_report = None
            self.recent_files.clear()
            self.current_output = None
            return "Session context cleared."
        memory_reply = handle_memory(self, text)
        if memory_reply is not None:
            return memory_reply
        selection = self.select_discovery(text)
        if selection is not None:
            return selection
        if self.language_dialogue is not None:
            dialogue = self.language_dialogue
            from .creation_dialogue import DocumentDraft
            from .followups import Followup
            from .conversation import IntentChoice
            if isinstance(dialogue, (DocumentDraft, Followup, IntentChoice)):
                try:
                    return dialogue.reply(text, self)
                except (ValueError, OSError, RuntimeError) as exc:
                    return f"File request refused: {exc}"
            accepted = not dialogue.plan.missing and text.strip().casefold() == "accept plan"
            reply, done = dialogue.handle(text)
            if done:
                self.language_dialogue = None
                if accepted and reply is None:
                    try:
                        dialogue.verify_reference(self)
                        previous = self.undo_id
                        result = dialogue.dispatch(dialogue.plan.command())
                        if (dialogue.corrected and self.undo_id and previous != self.undo_id
                                and self.last_change == dialogue.plan.intent + "_file"):
                            self.transfer_preference = dialogue.plan.intent
                        return result
                    except (OSError, ValueError, RuntimeError, TypeError) as exc:
                        return f"Request refused: {exc}"
            if reply is not None:
                return reply
        choice = self.handle_file_choice(text)
        if choice is not None:
            return choice
        if command in {"show selected files", "show those files", "list those files",
                       "show these files", "where are those files", "where are they"}:
            return self.describe_selection()
        if command in {"how many files", "how many files are selected", "how many are selected",
                       "how many did you find"}:
            return self.describe_selection(count_only=True)
        specific = re.fullmatch(r"(?:undo|reverse|revert) (?:the |that |my )?(?:last )?(move|copy|rename)[.!]?", raw)
        if specific and self.last_change != specific[1] + "_file":
            return "That isn't the latest verified change. Use 'undo list' to choose an action."
        if (specific or UNDO_REQUEST.fullmatch(raw)) and not raw.endswith("?"):
            try:
                return self.undo_latest(show=show)
            except (OSError, ValueError, RuntimeError, TypeError) as exc:
                return f"Undo refused or failed: {exc}"
        if command == "where is that file":
            try:
                return self.location()
            except (OSError, ValueError, RuntimeError, TypeError) as exc:
                return f"Cannot resolve reference: {exc}"
        return None
