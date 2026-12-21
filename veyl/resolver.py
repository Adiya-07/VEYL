"""Bounded filename discovery and exact, permission-checked resolution."""
import os
from contextvars import ContextVar
from difflib import SequenceMatcher
from pathlib import Path

from .path_policy import PathDenied, file_identity
from .nlu import valid_component


class AmbiguousFile(PathDenied):
    def __init__(self, reference, candidates):
        self.reference = reference
        self.candidates = tuple(candidates)
        super().__init__("Multiple matches. Which file?\n" + "\n".join(
            f"{i}. {path}" for i, path in enumerate(candidates, 1)))


# A clarification is scoped to the original request, never another command.
selected_file = ContextVar("selected_file", default=None)


def discover(value, policy, workspace, limit=5000):
    root = Path(workspace)
    path = Path(value).expanduser()
    explicit = path.is_absolute() or path.name != value
    if explicit:
        exact = policy.check(root / path)
        if exact.suffix:
            return ([exact] if exact.is_file() else []), []
        root, value = exact.parent, exact.name
    elif not valid_component(value):
        raise PathDenied("Specify a filename or explicit path.")
    root = policy.check(root)
    if not root.is_dir():
        return [], []
    with_suffix = bool(Path(value).suffix)
    key = value.casefold()
    queue = [root]
    matches, candidates = [], []
    visited = 0
    # DirEntry type information is only a cheap prefilter; all directories
    # we traverse and every file we return still pass full policy checks.
    # Never cache a directory listing across requests: another matching
    # stem may appear at any time, and permissions can change.
    while queue:
        directory = policy.check(queue.pop())
        with os.scandir(directory) as entries:
            for entry in entries:
                visited += 1
                if visited > limit:
                    raise PathDenied("Search limit reached. Specify a narrower path.")
                try:
                    if entry.is_dir(follow_symlinks=False):
                        candidate = policy.check(entry.path)
                        if candidate.is_dir() and not explicit:
                            queue.append(candidate)
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    name = entry.name.casefold()
                    stem = Path(entry.name).stem.casefold()
                    if name == key or (not with_suffix and stem == key):
                        candidate = policy.check(entry.path)
                        if candidate.is_file():
                            matches.append(candidate)
                    elif not matches:
                        candidates.append((entry.path, name, stem))
                except PathDenied:
                    continue
    order = lambda p: (str(p).casefold(), str(p))
    if matches:
        # Fuzzy suggestions are only used when no exact match exists.
        return sorted(matches, key=order), []
    similar = []
    for path, name, stem in candidates:
        # Both quick ratios are upper bounds; only compute the expensive
        # exact similarity for plausible candidates.
        scores = []
        for value in (name, stem):
            matcher = SequenceMatcher(None, value, key)
            if matcher.real_quick_ratio() >= .65 and matcher.quick_ratio() >= .65:
                scores.append(matcher.ratio())
        score = max(scores, default=0)
        if score >= .65:
            try:
                candidate = policy.check(path)
                if candidate.is_file():
                    similar.append((score, candidate))
            except PathDenied:
                continue
    return [], [p for _, p in sorted(similar, key=lambda item: (-item[0], order(item[1])))[:5]]


def resolve_unique(value, policy, workspace, write=False):
    choice = selected_file.get()
    if choice is not None and choice[0] == value:
        path = policy.check(choice[1], write=write)
        if file_identity(path) != choice[2]:
            raise PathDenied("The selected file changed. Repeat the original request.")
        return path
    matches, suggestions = discover(value, policy, workspace)
    if len(matches) > 1:
        raise AmbiguousFile(value, matches)
    if not matches:
        hint = " Similar files: " + ", ".join(str(p) for p in suggestions) if suggestions else ""
        raise PathDenied(f"File not found: {value!r}.{hint} No action taken.")
    return policy.check(matches[0], write=write)


def rename_target(source, name):
    if not valid_component(name):
        raise PathDenied("Specify a valid new filename, not a path.")
    return name + source.suffix if source.suffix and not Path(name).suffix else name


def clarify(exc, context, resume, policy):
    if context is None:
        return str(exc)
    return context.offer_file_choice(exc, resume, policy)
