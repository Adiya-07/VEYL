"""Short-lived, bounded read-only UI Automation worker (Windows only)."""
from dataclasses import asdict
import ctypes
import json
import os
from pathlib import Path
import sys

from .path_policy import PathDenied
from .nlu import strict_json
from .ui_controls import (Control, EDIT, KINDS, MAX_DEPTH, MAX_NODES, MAX_RESULTS,
                          MAX_PAYLOAD, clean_label, inside, parse_request)
from .window_ocr import WindowOcrBackend, resolve_window_area

# Metadata cached in one cross-process request. Never cache Name or value/text patterns.
CACHE_PROPERTIES = (30001, 30002, 30003, 30010, 30019, 30022)


def _automation():
    if os.name != "nt":
        raise PathDenied("UI Automation requires Windows.")
    # UIA client on a separate MTA thread/process; comtypes initializes on import.
    sys.coinit_flags = 0
    from comtypes.client import CreateObject, GetModule
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetSystemDirectoryW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint]
    kernel.GetSystemDirectoryW.restype = ctypes.c_uint
    buf = ctypes.create_unicode_buffer(32768)
    length = kernel.GetSystemDirectoryW(buf, len(buf))
    if not 0 < length < len(buf):
        raise PathDenied("Windows system directory unavailable.")
    library = GetModule(str(Path(buf.value) / "UIAutomationCore.dll"))
    # The UIAutomation type library has the CUIAutomation coclass.
    return CreateObject(library.CUIAutomation, interface=library.IUIAutomation)


def _rect(rect):
    return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)


def _hwnd(value):
    return int(getattr(value, "value", value) or 0)


def _metadata_cache(automation):
    cache = automation.CreateCacheRequest()
    for prop in CACHE_PROPERTIES:
        cache.AddProperty(prop)
    # Cache only the returned element, retaining the element reference for navigation.
    cache.TreeScope = 1  # TreeScope_Element
    cache.AutomationElementMode = 1  # AutomationElementMode_Full
    return cache


def _live_branch(node, area, kind):
    """Reject a branch whose provider identity or sensitive state has changed."""
    return (node.CurrentProcessId == area.target.pid
            and not node.CurrentIsPassword
            and not node.CurrentIsOffscreen
            and int(node.CurrentControlType) == kind)


def _live_control(node, area, kind, box):
    return (_live_branch(node, area, kind)
            and _rect(node.CurrentBoundingRectangle) == box)


def collect_controls(automation, area, selector):
    """Bounded control-view walk with metadata cache and selective name reads."""
    root = automation.ElementFromHandle(area.target.handle)
    if (not root or root.CurrentProcessId != area.target.pid
            or _hwnd(root.CurrentNativeWindowHandle) != area.target.handle
            or root.CurrentIsPassword or root.CurrentIsOffscreen):
        raise PathDenied("Accessibility root does not match the approved window.")
    walker = automation.ControlViewWalker
    cache = _metadata_cache(automation)
    stack = [(walker.GetFirstChildElementBuildCache(root, cache), 1)]
    records = []
    visited = 0
    limited = False
    while stack:
        node, depth = stack.pop()
        if not node:
            continue
        if visited >= MAX_NODES or len(records) >= MAX_RESULTS:
            limited = True
            break
        visited += 1
        sibling = walker.GetNextSiblingElementBuildCache(node, cache)
        if sibling:
            stack.append((sibling, depth))
        # Do not traverse password, offscreen, or foreign-process branches.
        if (node.CachedProcessId != area.target.pid or node.CachedIsPassword
                or node.CachedIsOffscreen):
            continue
        kind = int(node.CachedControlType)
        # Do not fetch names of text/document nodes or edit fields.
        if kind in KINDS and (selector.kind is None or kind == selector.kind):
            box = _rect(node.CachedBoundingRectangle)
            if inside(box, area.bounds):
                # Recheck sensitive/visibility state just before reading a label.
                if not _live_control(node, area, kind, box):
                    limited = True
                    continue
                name = "" if kind == EDIT else clean_label(node.CurrentName)
                # Do not expose a result if the role, visibility or bounds
                # changed while the provider was fetching the label.
                enabled = bool(node.CurrentIsEnabled)
                if not _live_control(node, area, kind, box):
                    limited = True
                    continue
                if selector.matches(kind, name):
                    records.append(Control(kind, name, enabled, box))
        if kind in {EDIT, 50020}:
            # Do not descend into text or edit fields; document containers may contain buttons.
            continue
        if depth >= MAX_DEPTH:
            limited = True
            continue
        # A container can become hidden or sensitive after metadata was cached.
        if not _live_branch(node, area, kind):
            limited = True
            continue
        child = walker.GetFirstChildElementBuildCache(node, cache)
        if child:
            stack.append((child, depth + 1))
    # The approved root itself must still be the same visible, non-sensitive window.
    if (root.CurrentProcessId != area.target.pid
            or _hwnd(root.CurrentNativeWindowHandle) != area.target.handle
            or root.CurrentIsPassword or root.CurrentIsOffscreen):
        raise PathDenied("Accessibility root changed during inspection.")
    return {"controls": [asdict(record) for record in records], "limited": limited, "visited": visited}


def main():
    probe = sys.argv[1:] == ["--probe"]
    try:
        if probe:
            automation = _automation()
            _metadata_cache(automation)
            sys.stdout.write("ready")
            return 0
        if sys.argv[1:]:
            return 1
        data = sys.stdin.buffer.read(MAX_PAYLOAD + 1)
        if len(data) > MAX_PAYLOAD:
            return 1
        area, selector, query = parse_request(strict_json(data.decode("utf-8")))
        backend = WindowOcrBackend()
        if resolve_window_area(query, backend, require_uncovered=True) != area:
            return 1
        result = collect_controls(_automation(), area, selector)
        if resolve_window_area(query, backend, require_uncovered=True) != area:
            return 1
        raw = json.dumps(result, ensure_ascii=True).encode("utf-8")
        if len(raw) > MAX_PAYLOAD:
            return 1
        sys.stdout.buffer.write(raw)
        return 0
    except Exception as exc:
        # Probe configures the COM client only (no desktop/provider query).
        # Other provider failures may include private labels; never echo those.
        if probe:
            sys.stderr.write(f"{type(exc).__name__}: {str(exc)[:300]}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
