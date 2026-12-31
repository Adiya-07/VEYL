"""Session-only repairs for reviewed workflows. Never replay a completed step."""
from dataclasses import replace
from pathlib import Path
import re
from time import monotonic

from .followups import Followup
from .nlu import valid_component
from .path_policy import AccessPolicy, PathDenied
from .workflow_recovery import READ_ONLY


def page_issue(step, counts):
    """Check the actual document before starting a write or recording it as pending."""
    if step.action not in {"pdf_rotate", "pdf_extract"}:
        return None
    from .pdf_tools import pdf_page_count
    source = step.args["source"]
    if source not in counts:
        counts[source] = pdf_page_count(source)
    limit = counts[source]
    if step.args.get("page", step.args.get("end")) > limit:
        return limit
    return None


def corrected_page(step, answer, limit):
    args = step.args
    text = re.sub(r"^(?:use |actually |make it )?(?:pages? )?", "", answer.lower()).strip()
    if step.action == "pdf_rotate":
        if text == "last":
            text = str(limit)
        if not re.fullmatch(r"[0-9]{1,5}", text) or not 1 <= int(text) <= limit:
            raise ValueError
        args["page"] = int(text)
    else:
        match = re.fullmatch(r"([0-9]{1,5})(?:\s*(?:to|-)\s*([0-9]{1,5}))?", text)
        if not match:
            raise ValueError
        start, end = int(match[1]), int(match[2] or match[1])
        if not 1 <= start <= end <= limit:
            raise ValueError
        args.update(start=start, end=end)
    return replace(step, arguments=tuple(args.items()))


def displaced_output(steps, state, policy):
    """Only a formerly absent file can be redirected. Never adopt a new input."""
    for index, step in enumerate(steps):
        path = step.output
        if (step.action in {"create_file", "pdf_create", "pdf_rotate", "pdf_extract", "rename_file", "create_zip"}
                and state[path].kind == "missing" and policy.check(path, write=True).is_file()):
            # Reusing a vacated name would make downstream references ambiguous.
            if any(s.output == path and s.action != "locate" for s in steps[index + 1:]):
                continue
            if any(path in dict(s.checks) for s in steps[:index]):
                continue
            return index
    return None


def redirect(steps, state, index, answer, policy):
    from .workflows import snapshot
    old = steps[index].output
    name = answer.strip('"')
    if not valid_component(name) or len(name) > 150 or name.casefold() in {"ok", "yes", "retry", "accept"}:
        raise ValueError
    if not Path(name).suffix:
        name += old.suffix
    if Path(name).suffix.casefold() != old.suffix.casefold():
        raise ValueError
    # Propagate a changed basename through copy/move outputs until an
    # explicit rename or a separately named transformation breaks the chain.
    mapping = {}
    remapped = dict(state)
    for i, step in enumerate(steps):
        path = step.output
        if i != index and not (step.action in {"copy_file", "move_file"}
                               and Path(step.args["source"]) in mapping):
            continue
        new = policy.check(path.with_name(name), write=True)
        witness = snapshot(new, policy)
        if (new in state or new in remapped or witness.kind != "missing"
                or path not in remapped or remapped[path].kind != "missing"
                or any(path in dict(s.checks) for s in steps[:i])):
            raise ValueError
        mapping[path] = new
        del remapped[path]
        remapped[new] = witness
    updated = []
    for i, step in enumerate(steps):
        args = step.args
        for key in ("source", "path", "destination"):
            if key in args and Path(args[key]) in mapping:
                args[key] = str(mapping[Path(args[key])])
        if "sources" in args:
            args["sources"] = tuple(mapping.get(path, path) for path in args["sources"])
        if i == index and step.action == "rename_file":
            args["new_name"] = mapping[old].name
        updated.append(replace(step, arguments=tuple(args.items()),
                               checks=tuple((mapping.get(p, p), w) for p, w in step.checks),
                               output=mapping.get(step.output, step.output),
                               consume=mapping.get(step.consume, step.consume)))
    return tuple(updated), remapped


def checkpoint(context, plan, state, done, *, pages=None, collision=None, retry=False):
    from .workflows import Workflow, snapshot, REVIEW_SECONDS
    steps = plan.steps[done:]
    if not steps:
        return ""
    choices = ()
    if pages is not None:
        kind = "page number or last" if steps[0].action == "pdf_rotate" else "page range (for example 1-2)"
        question = f'{Path(steps[0].args["source"]).name} has {pages} page(s). Which {kind} should I use?'
    elif collision is not None:
        question = f'"{steps[collision].output.name}" already exists. What other filename should I use?'
    elif retry and steps[0].action in READ_ONLY:
        choices = ("retry",)
        question = f"Retry the interrupted read ({steps[0].describe()})? Say retry or cancel."
    else:
        return ""
    frozen = dict(state)
    expires = monotonic() + REVIEW_SECONDS

    def answer(value):
        policy = AccessPolicy.load()
        remaining, expected = steps, frozen
        try:
            if pages is not None:
                remaining = (corrected_page(steps[0], value, pages),) + steps[1:]
            elif collision is not None:
                remaining, expected = redirect(steps, frozen, collision, value, policy)
            elif value.casefold().strip(" .!") != "retry":
                raise ValueError
        except PathDenied:
            raise
        except ValueError:
            context.language_dialogue = draft
            return "That choice doesn't work. " + question
        writes = {path for step in remaining for path, write in step.checks if write}
        for path, witness in expected.items():
            policy.check(path, write=path in writes)
            if snapshot(path, policy) != witness:
                raise PathDenied("A file or folder changed during recovery. No further steps ran.")
        from .objectives import final_paths
        context.workflow = Workflow(remaining, tuple(expected.items()), expires, plan.request_user,
                                    workspace=plan.workspace, completed_before=plan.completed_before + done,
                                    retained=final_paths(plan.steps[:done], plan.retained))
        return context.workflow.preview()

    draft = Followup(question + " Say cancel to stop.", answer, expires, choices)
    context.language_dialogue = draft
    return "\n" + draft.prompt()


def clarify_source(context, compiler, clauses, index, ambiguity, classify, expires):
    """Bind a numbered choice to one exact source span and recompile from scratch."""
    from .workflows import offer_workflow, snapshot
    clause = clauses[index]
    reference = re.escape(ambiguity.reference)
    matches = list(re.finditer(rf'(?<![\w./\\-])(?:"{reference}"|{reference})(?![\w./\\-])', clause))
    candidates = ambiguity.candidates
    if len(matches) != 1 or len(candidates) > 20:
        return None
    witnesses = {p: snapshot(p, compiler.policy) for p in candidates}
    if any(w.kind != "file" for w in witnesses.values()):
        return None
    question = f"Step {index + 1}: {ambiguity}\nChoose a number or cancel. No changes made."

    def choose(value):
        if not re.fullmatch(r"[0-9]{1,2}", value) or not 1 <= int(value) <= len(candidates):
            context.language_dialogue = draft
            return question
        selected = candidates[int(value) - 1]
        policy = AccessPolicy.load()
        if '"' in str(selected) or snapshot(selected, policy) != witnesses[selected]:
            raise PathDenied("Selected file changed. No steps ran.")
        updated = list(clauses)
        match = matches[0]
        updated[index] = clause[:match.start()] + f'"{selected}"' + clause[match.end():]
        result = offer_workflow(" then ".join(updated), context, classify, policy=policy,
                                workspace=compiler.workspace, deadline=expires)
        if context.workflow:
            step = context.workflow.steps[index]
            actual = step.output if step.action == "locate" else step.args.get("source")
            if not actual or Path(actual) != selected or dict(context.workflow.initial).get(selected) != witnesses[selected]:
                context.workflow = None
                raise PathDenied("Could not verify the chosen input.")
        return result

    draft = Followup(question, choose, expires)
    context.language_dialogue = draft
    return question
