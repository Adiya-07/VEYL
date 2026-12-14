"""Read-only combined desktop context, requested explicitly."""
from .foreground_context import foreground_window
from .display_context import display_inventory
from .running_windows import discover_windows, format_windows


def desktop_context(active=None, displays=None, windows=None):
    readers = (
        ("Foreground", active or foreground_window),
        ("Displays", displays or display_inventory),
        ("Windows", windows or (lambda: format_windows(discover_windows(), None))),
    )
    sections = ["Desktop context (on demand; sections may reflect different moments)."]
    for label, reader in readers:
        try:
            value = reader()
        except (OSError, ValueError, RuntimeError):
            value = "Unavailable."
        sections.append(f"{label}:\n{value}")
    return "\n\n".join(sections)
