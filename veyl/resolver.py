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
    matches, similar = [], []
    visited = 0
    while queue:
        directory = policy.check(queue.pop())
        with os.scandir(directory) as entries:
            for entry in entries:
                visited += 1
                if visited > limit:
                    raise PathDenied("Search limit reached. Specify a narrower path.")
                try:
                    candidate = policy.check(entry.path)
                except PathDenied:
                    continue
                if candidate.is_dir():
                    if not explicit:
                        queue.append(candidate)
                elif candidate.is_file():
                    name = candidate.name.casefold()
                    stem = candidate.stem.casefold()
                    if name == key or (not with_suffix and stem == key):
                        matches.append(candidate)
                    else:
                        score = max(SequenceMatcher(None, name, key).ratio(),
                                    SequenceMatcher(None, stem, key).ratio())
                        if score >= .65:
                            similar.append((score, candidate))
    order = lambda p: (str(p).casefold(), str(p))
    return sorted(matches, key=order), [p for _, p in sorted(
        similar, key=lambda item: (-item[0], order(item[1])))[:5]]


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
