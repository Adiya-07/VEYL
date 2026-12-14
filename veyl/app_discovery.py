"""Read-only inventory of registered Windows desktop software.

Inventory records are not execution permissions or verified launch targets.
No executable, installer, shortcut, or registry command is invoked.
"""
from dataclasses import dataclass
import os

from .path_policy import PathDenied

_UNINSTALL = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
_APP_PATHS = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
MAX_KEYS = 10000
MAX_RESULTS = 2000


@dataclass(frozen=True)
class InstalledApp:
    name: str
    publisher: str = ""
    version: str = ""
    registration: str = "installed software"


@dataclass(frozen=True)
class Inventory:
    apps: tuple
    incomplete: bool = False


def _clean(value, limit=240):
    if not isinstance(value, str):
        return ""
    # Keep display records on a single line and discard formatting controls.
    return " ".join("".join(c if c.isprintable() else " " for c in value).split())[:limit]


def _value(reg, key, name):
    try:
        value, kind = reg.QueryValueEx(key, name)
    except OSError:
        return ""
    return _clean(value) if kind in (reg.REG_SZ, reg.REG_EXPAND_SZ) else ""


def discover_apps(registry=None):
    """Inspect HKCU/HKLM uninstall and App Paths entries in both registry views."""
    if registry is None:
        if os.name != "nt":
            raise PathDenied("Installed application discovery currently requires Windows.")
        import winreg as registry
    reg = registry
    found = {}
    scanned = 0
    incomplete = False
    for hive in (reg.HKEY_CURRENT_USER, reg.HKEY_LOCAL_MACHINE):
        for view in (reg.KEY_WOW64_64KEY, reg.KEY_WOW64_32KEY):
            for location in (_UNINSTALL, _APP_PATHS):
                try:
                    root = reg.OpenKey(hive, location, 0, reg.KEY_READ | view)
                except FileNotFoundError:
                    continue
                except OSError:
                    incomplete = True
                    continue
                with root:
                    try:
                        count = reg.QueryInfoKey(root)[0]
                    except OSError:
                        incomplete = True
                        continue
                    for index in range(count):
                        if scanned >= MAX_KEYS or len(found) >= MAX_RESULTS:
                            return Inventory(_sorted(found), True)
                        scanned += 1
                        try:
                            subname = reg.EnumKey(root, index)
                            with reg.OpenKey(root, subname, 0, reg.KEY_READ | view) as key:
                                if location == _UNINSTALL:
                                    try:
                                        hidden, _ = reg.QueryValueEx(key, "SystemComponent")
                                    except OSError:
                                        hidden = 0
                                    if hidden == 1 or _value(reg, key, "ParentKeyName"):
                                        continue
                                    name = _value(reg, key, "DisplayName")
                                    publisher = _value(reg, key, "Publisher")
                                    version = _value(reg, key, "DisplayVersion")
                                    registration = "installed software"
                                else:
                                    # Only the registered executable name is displayed.
                                    # Do not read or execute its command/path value.
                                    name = _clean(subname)
                                    if not name.lower().endswith(".exe"):
                                        continue
                                    publisher = version = ""
                                    registration = "registered app name"
                                if not name:
                                    continue
                                item = InstalledApp(name, publisher, version, registration)
                                identity = tuple(s.casefold() for s in (name, publisher, version, registration))
                                found.setdefault(identity, item)
                        except OSError:
                            incomplete = True
    return Inventory(_sorted(found), incomplete)


def _sorted(found):
    return tuple(sorted(found.values(), key=lambda x: (
        x.name.casefold(), x.publisher.casefold(), x.version.casefold(), x.registration)))


def format_inventory(inventory, query=None):
    items = inventory.apps
    if query is not None:
        query = _clean(query).casefold()
        if not query:
            raise PathDenied("Specify an application name.")
        items = tuple(x for x in items if query in x.name.casefold())
    header = f"{len(items)} matching registered entries. Discovery only; not launch approval."
    if inventory.incomplete:
        header += " Inventory may be incomplete."
    lines = []
    for item in items[:100]:
        details = " | ".join(s for s in (item.publisher, item.version, item.registration) if s)
        lines.append(f"{item.name} ({details})")
    if len(items) > 100:
        lines.append("Showing first 100; use find installed app NAME to narrow results.")
    return "\n".join([header, *lines])
