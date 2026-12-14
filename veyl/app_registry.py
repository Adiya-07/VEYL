"""Explicit user-managed executable registration; no process execution."""
import json
import os
import re
import tempfile
from pathlib import Path

from .apps import APPS, ALIASES
from .path_policy import AccessPolicy, PathDenied, safe_path, within
from .permissions import confirm, RiskTier
from .publication import _publish_new
from .state import STATE_DIR
from .undo import _fingerprint

REGISTRY_ROOT = STATE_DIR / "registered-apps"
MAX_EXECUTABLE = 512 * 1024 * 1024
MAX_RECORD = 16384
MAX_REGISTRATIONS = 200
RESERVED = set(APPS) | set(ALIASES) | {"it", "that app", "this app", "all", "everything"}
BLOCKED_NAMES = {"cmd.exe", "powershell.exe", "pwsh.exe", "wscript.exe", "cscript.exe",
                 "mshta.exe", "rundll32.exe", "regsvr32.exe", "python.exe", "pythonw.exe",
                 "py.exe", "node.exe", "bash.exe", "wsl.exe", "wt.exe", "windowsterminal.exe"}


def _alias(value):
    name = " ".join(value.strip().casefold().split())
    if not re.fullmatch(r"[a-z0-9][a-z0-9 -]{0,59}", name) or name in RESERVED:
        raise PathDenied("Choose a unique application alias, 1–60 letters, digits, spaces or hyphens.")
    return name


def _record_path(alias, root):
    root = safe_path(root)
    return safe_path(root / (_alias(alias).encode("ascii").hex() + ".json"))


def _inspect_executable(value):
    if not Path(value).is_absolute():
        raise PathDenied("Select an exact absolute executable path.")
    path = safe_path(value)
    if path.suffix.casefold() != ".exe" or path.name.casefold() in BLOCKED_NAMES:
        raise PathDenied("Choose a desktop executable, not a known shell or script interpreter.")
    if not path.is_file() or not 64 <= path.stat().st_size <= MAX_EXECUTABLE:
        raise PathDenied("Executable missing or outside the supported size limit.")
    # This separate application capability never grants ordinary filesystem access.
    if any(within(path, safe_path(root)) for root in (STATE_DIR, Path(__file__).resolve().parent.parent)):
        raise PathDenied("VEYL state and source executables cannot be registered.")
    policy = AccessPolicy.load()
    if any(mode == "blocked" and within(path, Path(root)) for root, mode in policy.rules.items()):
        raise PathDenied("An explicit filesystem restriction blocks this application.")
    before = _fingerprint(path)
    with path.open("rb") as stream:
        header = stream.read(64)
        offset = int.from_bytes(header[60:64], "little")
        if header[:2] != b"MZ" or not 64 <= offset <= path.stat().st_size - 4:
            raise PathDenied("Not a supported Windows executable.")
        stream.seek(offset)
        if stream.read(4) != b"PE\0\0":
            raise PathDenied("Not a supported Windows executable.")
    if _fingerprint(path) != before:
        raise PathDenied("Executable changed during inspection.")
    return str(path), before


def _read_record(path):
    path = safe_path(path)
    if not path.is_file() or path.stat().st_size > MAX_RECORD:
        raise PathDenied("Invalid application registration.")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        fp = data["fingerprint"]
        if (set(data) != {"version", "alias", "path", "fingerprint"} or data["version"] != 1
                or _alias(data["alias"]) != data["alias"]
                or path != _record_path(data["alias"], path.parent)
                or not isinstance(data["path"], str) or not Path(data["path"]).is_absolute()
                or set(fp) != {"identity", "sha256"}
                or not isinstance(fp["identity"], list) or len(fp["identity"]) != 6
                or any(type(v) is not int for v in fp["identity"])
                or not re.fullmatch(r"[0-9a-f]{64}", fp["sha256"])):
            raise ValueError("Invalid record")
        return data
    except (KeyError, TypeError, ValueError, OSError, AttributeError) as exc:
        raise PathDenied("Invalid application registration; no permission inferred.") from exc


def register_app(alias, executable, *, request_user=None, root=None):
    root = REGISTRY_ROOT if root is None else root
    alias = _alias(alias)
    target = _record_path(alias, root)
    if target.exists():
        raise PathDenied("Alias already registered. Revoke it before registering again.")
    path, fingerprint = _inspect_executable(executable)
    if not confirm("register_application", {"alias": alias, "executable": path,
                   "sha256": fingerprint["sha256"],
                   "note": "Register identity only; this does not launch or grant filesystem access."},
                   RiskTier.DESTRUCTIVE, request_user=request_user):
        return "Registration cancelled."
    if _inspect_executable(executable) != (path, fingerprint):
        raise PathDenied("Executable changed after approval.")
    target = _record_path(alias, root)
    target.parent.mkdir(parents=True, exist_ok=True)
    if len(list(target.parent.glob("*.json"))) >= MAX_REGISTRATIONS:
        raise PathDenied("Registration limit reached.")
    with tempfile.TemporaryDirectory(prefix=".register-", dir=target.parent) as folder:
        staged = Path(folder) / "record.json"
        with staged.open("x", encoding="utf-8") as stream:
            json.dump({"version": 1, "alias": alias, "path": path, "fingerprint": fingerprint}, stream)
            stream.flush()
            os.fsync(stream.fileno())
        _publish_new(staged, _record_path(alias, root))
    return f"Registered {alias}. Identity recorded; no application was launched."


def registered_app(alias, *, root=None):
    """Revalidate a record against the current executable; never launch here."""
    target = _record_path(alias, REGISTRY_ROOT if root is None else root)
    if not target.exists():
        raise PathDenied("Application is not registered.")
    data = _read_record(target)
    if _inspect_executable(data["path"]) != (data["path"], data["fingerprint"]):
        raise PathDenied("Registered executable changed; revoke and register again.")
    return data


def registered_names(*, root=None):
    """Return validated record aliases, not permission to execute."""
    root = safe_path(REGISTRY_ROOT if root is None else root)
    if not root.exists():
        return ()
    files = sorted(root.glob("*.json"))
    if len(files) > MAX_REGISTRATIONS:
        raise PathDenied("Application registry exceeds its size limit.")
    return tuple(_read_record(file)["alias"] for file in files)


def list_registered_apps(*, root=None):
    root = safe_path(REGISTRY_ROOT if root is None else root)
    if not root.exists():
        return "No registered applications."
    files = sorted(root.glob("*.json"))
    if len(files) > MAX_REGISTRATIONS:
        raise PathDenied("Application registry exceeds its size limit.")
    lines = []
    for file in files:
        data = _read_record(file)
        lines.append(f'{data["alias"]}: {data["path"]} (identity checked before use)')
    return "\n".join(lines) if lines else "No registered applications."


def revoke_app(alias, *, request_user=None, root=None):
    root = REGISTRY_ROOT if root is None else root
    target = _record_path(alias, root)
    if not target.exists():
        raise PathDenied("Application is not registered.")
    data = _read_record(target)
    identity = _fingerprint(target)
    if not confirm("revoke_application", {"alias": data["alias"], "executable": data["path"]},
                   RiskTier.REVERSIBLE_WRITE, request_user=request_user):
        return "Revocation cancelled."
    if _fingerprint(_record_path(alias, root)) != identity:
        raise PathDenied("Registration changed after confirmation.")
    target.unlink()
    return f"Revoked {data['alias']}. Executable was not deleted."
