"""Locate regular files inside the permitted workspace."""
import os
from difflib import SequenceMatcher
from pathlib import Path
from .path_policy import PathDenied


def discover(value, policy, workspace, limit=5000):
    root = Path(workspace)
    path = Path(value)
    if path.is_absolute() or path.name != value:
        exact = policy.check(root / path)
        return ([exact] if exact.is_file() else []), []
    policy.check(root / value)
    queue = [policy.check(root)]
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
                    queue.append(candidate)
                elif candidate.is_file():
                    name = candidate.name.casefold()
                    if name == value.casefold():
                        matches.append(candidate)
                    elif SequenceMatcher(None, name, value.casefold()).ratio() >= .78:
                        similar.append(candidate)
    return sorted(matches), sorted(similar)[:5]
