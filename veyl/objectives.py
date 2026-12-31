"""Session-scoped postconditions derived from the reviewed operations."""
from dataclasses import dataclass
from pathlib import Path
from .path_policy import AccessPolicy, path_witness


def final_paths(steps, retained=()):
    # Later moves supersede earlier writes. The final state of each path,
    # including a consumed source, is taken from the executor's observations.
    paths = dict.fromkeys(retained)
    for step in steps:
        if step.action == "copy_file":
            paths[Path(step.args["source"])] = None
        if step.consume:
            paths[step.consume] = None
        if step.output:
            paths[step.output] = None
    return tuple(paths)


@dataclass(frozen=True)
class GoalReport:
    expected: tuple
    completed: int
    total: int
    finished: bool
    layout: tuple = ()

    def check(self):
        try:
            policy = AccessPolicy.load()
        except (ValueError, OSError, RuntimeError):
            return False, "Goal unverified. Access rules are unavailable."
        issues = []
        for path, witness in self.expected:
            try:
                kind, identity = path_witness(path, policy)
                if (kind, identity) != (witness.kind, witness.identity):
                    issues.append(f"{path} — expected {witness.kind}, found " +
                                  ("a changed item" if kind == witness.kind else kind))
            except (ValueError, OSError, RuntimeError):
                issues.append("An item is no longer accessible.")
        if not self.finished:
            label = "Goal incomplete"
        elif issues:
            label = "Goal no longer verified"
        elif not self.expected:
            label = "Read steps completed"
        else:
            label = "Goal verified"
        detail = f"{label} · {self.completed}/{self.total} steps" if self.total else label
        if self.expected:
            detail += f" · {len(self.expected) - len(issues)}/{len(self.expected)} path checks passed"
        return self.finished and not issues, "\n".join([detail, *issues])


def record(context, plan, state, completed, finished=False):
    paths = final_paths(plan.steps[:completed], plan.retained)
    context.goal_report = GoalReport(tuple((p, state[p]) for p in paths),
                                     plan.completed_before + completed,
                                     plan.completed_before + len(plan.steps), finished, plan.layout)
    return context.goal_report

def replan(context):
    """Reconcile a completed presence request. Never replay prior mutations."""
    from .goals import FolderGoal
    from .workflows import REVIEW_SECONDS
    from time import monotonic
    report = context.goal_report
    if not report or not report.finished or not report.layout:
        return "Only completed folder-presence goals can be replanned."
    if any((context.workflow, context.language_dialogue, context.creation_type, context.paused,
            context.file_choice, context.workflow_rollback)):
        return "Finish or cancel the pending request first."
    folder, names = report.layout
    try:
        policy = AccessPolicy.load()
        for path, expected in report.expected:
            kind, identity = path_witness(path, policy)
            if (kind, identity) == (expected.kind, expected.identity):
                continue
            if kind != "missing" or path.parent != folder or path.name not in names:
                return "An input or existing result changed. Inspect it before asking for a new goal."
        from . import workflows
        if policy.check(workflows.DEFAULT_WORKSPACE) != folder.parent:
            return "The workspace changed. Request a new goal."
        goal = FolderGoal(folder.name, [(name, "ensure") for name in names],
                          monotonic() + REVIEW_SECONDS, False)
        return goal.review(context)
    except (OSError, ValueError, RuntimeError):
        return "Unable to verify the previous layout. Check your files and permissions."
