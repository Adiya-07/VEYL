"""Turn a desired folder layout into a dependency-ordered, review-only plan."""
from dataclasses import dataclass, field
import re
from time import monotonic

from .followups import Followup
from .nlu import outside_quotes, request_body, strict_json, valid_component, is_request_question
from .path_policy import AccessPolicy, PathDenied
from . import workflows as wf

TOKEN = r'(?:"[^"]+"|[\w.-]+)'
FILE = re.compile(r'"[^"]+\.[\w-]+"|(?<![\w./\\-])[\w-]+(?:\.[\w-]+)+(?![\w./\\-])')
DEST = rf'(?:(?:a|the) )?(?:new )?(?:folder|directory)(?: (?:named |called )?({TOKEN}))?'
PRESENCE = re.compile(rf"(?:ensure|make sure) (?:that )?(?:the )?(?:folder )?({TOKEN})"
                      r"(?: folder)? (?:has|contains|includes) (.+)", re.I)
LAYOUT = re.compile(rf"(?:set up|prepare|create|make|build|i need|i want|give me) {DEST} "
                    r"(?:with|containing|holding) (.+)", re.I)
TRANSFER = re.compile(rf"(copy|duplicate|move|relocate|put|organize) (.+?) (?:in|into|to|under) {DEST}", re.I)
BLOCK = re.compile(r"\b(?:delete|remove|erase|trash|access|grant|deny|run|execute|send|upload|"
                   r"download|zip|archive|overwrite|replace|instead|except|without|ignore|open|"
                   r"convert|edit|rename|write|content|contents|undo|rollback)\b", re.I)
ACTIONS = {"copy": r"cop(?:y|ies)|duplicate|backup|spare", "move": r"move|relocate|transfer",
           "create": r"create|blank|empty|fresh|new"}
PROMPT = """Extract a desired folder layout. Return JSON only, never executable commands.
Schema: {"folder":"literal destination name or empty string","items":[{"name":"literal filename.ext","action":"copy|move|create|ensure|ask"}]}
Include each file exactly once, in mention order. Preserve literal spelling, omit surrounding quotes.
Use create for blank files, copy for duplicates, move for explicit relocation. Use ensure for desired file presence without an explicit method. Otherwise use ask.
Never infer a filename, path, or folder name. If other tasks are requested return {}."""


def literal(value):
    if not isinstance(value, str) or not valid_component(value) or len(value) > 150:
        raise PathDenied("Use simple names without paths.")
    if value.lower() in {"it", "this", "that", "there", "folder", "directory", "here", "them"}:
        raise PathDenied("Give the folder or file an explicit name.")
    return value


def local_items(body, action):
    parts = re.split(r'\s*(?:,\s*(?:and\s+)?|\s+and\s+)(?=(?:[^"]*"[^"]*")*[^"]*$)', body, flags=re.I)
    items = []
    for part in parts:
        match = re.fullmatch(r'(?:(?:a |an )?(blank|empty|new|copy of|duplicate of) )?(.+)', part, re.I)
        if not match or not FILE.fullmatch(match[2]):
            return None
        kind = action
        if match[1]:
            if action != "ask":
                return None
            kind = "copy" if match[1].lower().endswith("of") else "create"
        items.append((literal(match[2].strip('"')), kind))
    return items


def extract(text, planner):
    raw = planner.describe_goal(text, PROMPT)
    if not isinstance(raw, str) or len(raw) > 4000:
        raise ValueError
    obj = strict_json(raw)
    if type(obj) is not dict or set(obj) != {"folder", "items"} or type(obj["items"]) is not list:
        raise ValueError
    folder = obj["folder"]
    if type(folder) is not str:
        raise ValueError
    if folder:
        literal(folder)
        if not re.search(r'(?<![\w./\\-])' + re.escape(folder) + r'(?![\w./\\-])', text):
            raise ValueError
    names = [m.group().strip('"') for m in FILE.finditer(text)]
    items = []
    for row in obj["items"]:
        if type(row) is not dict or set(row) != {"name", "action"}:
            raise ValueError
        action = row["action"]
        if action == "ensure" and any(re.search(r"\b(?:" + cue + r")\b", outside_quotes(text), re.I)
                                      for cue in ACTIONS.values()):
            action = "ask"
        if action not in {"ask", "ensure"} and (action not in ACTIONS or not re.search(
                rf'\b(?:{ACTIONS[action]})\b', outside_quotes(text), re.I)):
            raise ValueError
        # Mixed model-suggested actions need per-file clarification. A move
        # cue elsewhere in a sentence is insufficient to relocate this file.
        if (len(names) > 1 and action != "ensure") or action == "move":
            action = "ask"
        items.append((literal(row["name"]), action))
    if names != [name for name, _ in items] or folder in names:
        raise ValueError
    return folder, items


@dataclass
class FolderGoal:
    folder: str
    items: list
    expires: float
    fresh: bool
    selected: dict = field(default_factory=dict)
    names: tuple = field(init=False)

    def __post_init__(self):
        self.names = tuple(name for name, _ in self.items) if all(
            action == "ensure" for _, action in self.items) else ()

    def review(self, context):
        def ask(question, setter, choices=()):
            def answer(value):
                setter(value.strip('"'))
                return self.review(context)
            context.language_dialogue = Followup(question, answer, self.expires, choices)
            return question

        if not self.folder:
            return ask("What should I call the destination folder?",
                       lambda value: setattr(self, "folder", literal(value)))
        policy = AccessPolicy.load()
        builder = wf.Compiler(policy, wf.DEFAULT_WORKSPACE, context)
        target = builder.path(self.folder)
        layout = (target, self.names) if self.names else ()
        state = builder.observe(target)
        if state not in {"missing", "folder"} or (self.fresh and state != "missing"):
            return ask("That folder name is taken. What other folder should I use?",
                       lambda value: setattr(self, "folder", literal(value)))
        clauses, reasons, retained = [], [], []
        if state == "missing":
            clauses.append(f'create a folder called "{self.folder}"')
        for i, (name, action) in enumerate(self.items):
            if action == "ensure":
                from .resolver import discover
                output = policy.check(target / name)
                observed = builder.observe(output)
                if observed == "file":
                    retained.append(output)
                    reasons.append(f"Keep {output} (already present).")
                    continue
                if observed != "missing":
                    raise PathDenied(f"{name} is not a regular file.")
                candidates, _ = discover(name, policy, builder.workspace)
                candidates = [p for p in candidates if p.name == name and p != output]
                if not candidates:
                    def missing(value):
                        if value.casefold() != "blank":
                            raise PathDenied("No file created. Choose blank explicitly to create an empty file.")
                        self.items[i] = name, "create"
                    return ask(f'I found no exact match for "{name}". Create a blank file or cancel?',
                               missing, ("blank",))
                if i in self.selected:
                    source, witness = self.selected[i]
                    if source not in candidates or wf.snapshot(source, policy) != witness:
                        raise PathDenied("The selected source changed. No steps ran.")
                elif len(candidates) == 1:
                    source = candidates[0]
                else:
                    if len(candidates) > 20:
                        raise PathDenied("Too many matches. Use a specific source path.")
                    choices = [(p, wf.snapshot(p, policy)) for p in candidates]
                    def select(value):
                        if not re.fullmatch(r"[0-9]{1,2}", value) or not 1 <= int(value) <= len(choices):
                            raise PathDenied("Invalid choice. No steps ran.")
                        self.selected[i] = choices[int(value)-1]
                    return ask("Which source should I copy? Reply with its number.\n" +
                               "\n".join(f"{n}. {p}" for n, p in enumerate(candidates, 1)), select)
                if '"' in str(source) or any(ord(c) < 32 for c in str(source)):
                    raise PathDenied("Cannot safely represent that source.")
                reasons.append(f"Copy {name} to preserve its original.")
                clauses.append(f'copy "{source}" to "{self.folder}"')
                continue
            if action == "ask":
                def choose(value):
                    choice = value.casefold().strip(" .!")
                    if choice not in {"copy", "move", "blank", "create"}:
                        raise PathDenied("Expected copy, move or blank. Repeat the request.")
                    self.items[i] = name, "create" if choice == "blank" else choice
                choices = ("copy", "move", "blank")
                question = f'For "{name}", should I copy an existing file, move it, or create a blank file?'
                preference = context.transfer_preference
                if preference in ("copy", "move"):
                    question += f" You last corrected a transfer to {preference}."
                    choices = tuple(sorted(choices, key=lambda item: item != preference))
                return ask(question + f" Reply {choices[0]}, {choices[1]} or blank.", choose, choices)
            if action == "create":
                clauses.append(f'create a file called "{name}" in "{self.folder}"')
            else:
                clauses.append(f'{action} "{name}" to "{self.folder}"')
        if not clauses:
            from .objectives import GoalReport
            context.goal_report = GoalReport(tuple((p, builder.initial[p]) for p in retained), 0, 0, True, layout)
            ok, summary = context.goal_report.check()
            return summary + ("\nAlready present. No changes needed." if ok else "")
        if len(clauses) > 6:
            raise PathDenied("The plan exceeds six steps. Request fewer files.")
        for clause in clauses:
            builder.compile_clause(clause, model_allowed=False)
        if len(builder.steps) != len(clauses) or any(
                step.output is None or step.output.parent != target
                for step in builder.steps[int(state == "missing"):]):
            raise PathDenied("Could not verify all destinations.")
        context.workflow = wf.Workflow(tuple(builder.steps), tuple(builder.initial.items()), self.expires,
                                       clauses=tuple(clauses) if len(clauses) > 1 and not retained else (),
                                       workspace=builder.workspace, retained=tuple(retained), rationale=tuple(reasons),
                                       layout=layout)
        return context.workflow.preview()


def plan_sequence(body, context, planner, explicit):
    """Use literal boundaries when possible, otherwise ground each proposed span."""
    raw = outside_quotes(body)
    boundary = re.compile(r"(?:,\s*|\s+(?:plus|before|after)\s+)(?=(?:" + wf.ACTIONS + r")\b)", re.I)
    cuts = list(boundary.finditer(raw))
    if not cuts and not explicit:
        return None
    if wf.UNSUPPORTED.search(raw) or re.search(r"\b(delete|remove|grant|access|execute|send|trash|erase|upload)\b", raw, re.I):
        raise PathDenied("This goal contains an unsupported operation.")
    if len(body) > wf.MAX_REQUEST:
        raise PathDenied("Goal is too long.")
    if cuts:
        starts = [0] + [m.end() for m in cuts]
        ends = [m.start() for m in cuts] + [len(body)]
        clauses = [body[a:b].strip() for a, b in zip(starts, ends)]
        if any(m.group().strip().lower() == "after" for m in cuts):
            if len(cuts) > 1:
                raise PathDenied("Specify the order with 'then' for three or more dependent steps.")
            clauses.reverse()
        return wf.offer_workflow(" then ".join(clauses), context)
    if wf.SEPARATOR.search(raw):
        return wf.offer_workflow(body, context, planner.understand)
    clauses = sequence_clauses(body, planner)
    return wf.offer_workflow(" then ".join(clauses), context)


def sequence_clauses(body, planner):
    """Ground model output without compiling or executing filesystem actions."""
    from .understanding import decode, OPERATIONS
    import json
    raw = outside_quotes(body)
    catalog = {k: list(OPERATIONS[k].required + OPERATIONS[k].optional) for k in sorted(wf.SUPPORTED_MODEL)}
    prompt = """Split the request into 2-12 sequential file operations. Return JSON only:
{"steps":[{"phrase":"exact continuous part of input","intent":"catalog key","evidence":"action words from phrase","slots":{"key":"literal value from phrase"}}]}.
Copy every phrase in order, covering the complete input. Omit only connecting words.
Use only exact evidence and slot values. No invented arguments, commands or extra tasks.
Return {} for unsupported requests. Allowed slot names by intent: """ + json.dumps(catalog)
    response = planner.describe_goal(body, prompt)
    if type(response) is not str or len(response) > 8000:
        raise ValueError
    data = strict_json(response)
    if type(data) is not dict or set(data) != {"steps"} or type(data["steps"]) is not list or not 2 <= len(data["steps"]) <= wf.MAX_STEPS:
        raise ValueError
    cursor, clauses = 0, []
    for row in data["steps"]:
        if type(row) is not dict or set(row) != {"phrase", "intent", "evidence", "slots"}:
            raise ValueError
        phrase = row.pop("phrase")
        if type(phrase) is not str or not phrase.strip() or row["intent"] not in catalog:
            raise ValueError
        start = body.find(phrase, cursor)
        gap = body[cursor:start]
        if start < 0 or not re.fullmatch(r"(?:[ ,]|\b(?:and|also|then|plus)\b)*", gap, re.I):
            raise ValueError
        if cursor and not gap:
            raise ValueError
        cursor = start + len(phrase)
        if outside_quotes(phrase) != raw[start:cursor]:
            raise ValueError
        step = decode(json.dumps(row), phrase)
        if not step or step.missing:
            raise ValueError
        clauses.append(step.command())
    if body[cursor:].strip(" .!?"):
        raise ValueError
    return clauses


def offer_goal(text, context, planner):
    body = request_body(text).removesuffix(".")
    explicit = re.match(r"^plan(?: for me)?[ :,]+", body, re.I)
    if explicit:
        body = body[explicit.end():]
    layout, transfer = LAYOUT.fullmatch(body), TRANSFER.fullmatch(body)
    presence = PRESENCE.fullmatch(body)
    raw = outside_quotes(body)
    # Route indirect folder goals through one structured model call, without
    # sending directory listings, file contents or session history.
    if (not explicit and not (layout or transfer or presence) and FILE.search(body)
            and re.search(r"\b(?:folder|directory)\b", raw, re.I)
            and re.match(r"^(?:i (?:need|want|would like)|i['’]d like|make sure|ensure)\b", raw, re.I)
            and not wf.SEPARATOR.search(raw)):
        explicit = True
    # A second result described indirectly can lack a workflow separator.
    implied = (not explicit and FILE.search(body) and
               re.search(r"\b(?:and|also) (?:give|leave|keep|have|get|i (?:need|want))\b", raw, re.I)
               and re.search(r"\b(?:copy|move|rename|rotate|extract|duplicate|relocate)\b", raw, re.I))
    if implied and not (layout or transfer) and not wf.SEPARATOR.search(raw):
        explicit = True
    if not (layout or transfer or presence) and (implied or not explicit or not re.search(r"\b(?:folder|directory)\b", outside_quotes(body), re.I)
                                     or wf.SEPARATOR.search(outside_quotes(body))):
        if not explicit and (wf.SEPARATOR.search(outside_quotes(body)) or not re.match(r"(?:" + wf.ACTIONS + r")\b", body, re.I)):
            return None
        if text.rstrip().endswith("?") and not is_request_question(text):
            return None if not explicit else "State the proposed actions directly."
        try:
            return plan_sequence(body, context, planner, explicit)
        except (ValueError, OSError, RuntimeError, TypeError, KeyError, AttributeError):
            context.workflow = None
            return "I couldn't verify every step. Specify the files and actions in order. No changes made."
        except Exception:
            context.workflow = None
            return "The local planner is unavailable. No changes made."
    if transfer and not explicit and (not FILE.search(transfer[2]) or
            (len(FILE.findall(transfer[2])) == 1 and "new folder" not in body.lower() and "new directory" not in body.lower())):
        return None
    if not explicit and wf.SEPARATOR.search(outside_quotes(body)):
        return None
    context.workflow = context.language_dialogue = context.creation_type = context.file_choice = None
    raw = outside_quotes(body)
    if (len(text) > wf.MAX_REQUEST or wf.UNSUPPORTED.search(raw) or BLOCK.search(raw)
            or (text.rstrip().endswith("?") and not is_request_question(text))):
        return "Only unconditional folder and file goals are supported. No changes made."
    try:
        folder, items = "", None
        if presence:
            folder = presence[1].strip('"')
            items = local_items(presence[2], "ensure")
            if not items:
                raise ValueError
        elif layout:
            folder = (layout[1] or "").strip('"')
            items = local_items(layout[2], "ask")
        elif transfer:
            folder = (transfer[3] or "").strip('"')
            verb = transfer[1].lower()
            action = {"duplicate": "copy", "relocate": "move", "put": "ask", "organize": "ask"}.get(verb, verb)
            items = local_items(transfer[2], action)
        if not items:
            if not FILE.search(body) or not re.search(r"\b(folder|directory)\b", raw, re.I):
                raise ValueError
            folder, items = extract(body, planner)
        if folder:
            literal(folder)
        if not 1 <= len(items) <= 6 or len({n.casefold() for n, _ in items}) != len(items):
            raise PathDenied("Specify one to six distinct file names.")
        fresh = bool(re.search(r"\bnew (folder|directory)\b", raw, re.I))
        return FolderGoal(folder, items, monotonic() + wf.REVIEW_SECONDS, fresh).review(context)
    except (PathDenied, OSError) as exc:
        return f"Cannot plan: {exc} No changes made."
    except Exception:
        return "I couldn't verify the folder layout. Give the folder name and exact filenames with extensions. No changes made."
