"""Local binding and release data for the Windows tray. No GUI or server imports."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import sysconfig
import threading
from dataclasses import dataclass
from importlib.metadata import Distribution
from pathlib import Path

from packaging.tags import Tag

from symbiosis_brain.atomic_write import atomic_write_text

from . import release_status as releases
from .inspect_cli import profile_roots
from .inventory import Inventory, Manifest, ProfileRoots, _abs, _entries, _first_link, _mapping, _object, bundled_manifest, inspect_existing

_WINDOWS = sys.platform == "win32"


@dataclass(frozen=True)
class Binding:
    runtime: releases.RuntimeIdentity
    vault: Path | None
    site: Path | None = None
    claude_registry: Path | None = None
    process: tuple[int, int] | None = None

    @property
    def id(self):
        key = os.path.normcase(f"{self.runtime.prefix}\0{self.vault}\0{self.claude_registry}")
        return hashlib.sha256(os.fsencode(key)).hexdigest()


def presentation(status: releases.ReleaseStatus) -> dict:
    available = status.state == "available" and status.available_version and status.guide_url
    return {"installed": status.installed_version, "state": status.state,
            "target": status.available_version if available else None, "checked": status.checked_at,
            "release_url": status.release_url if available else None,
            "prompt": (f"Run `symbiosis-brain update` for the {status.available_version} update. "
                       "Read stdout through EOF (Windows exit 3 means handoff). Report the final result "
                       "and any restart needed. If blocked, stop; do not repair manually.") if available else None}


def snapshot(bindings: tuple[Binding, ...], *, claim: bool = False) -> dict:
    rows = []
    balloon = None
    for binding in bindings:
        vault = binding.vault
        status = releases.read_release_status(binding.runtime)
        rows.append({**presentation(status), "id": binding.id, "runtime": str(binding.runtime.prefix),
                     "vault": str(vault) if vault and vault.is_absolute() and vault.is_dir() else None})
        if claim and balloon is None and releases.take_notice(binding.runtime, channel="tray", status=status):
            balloon = {"id": binding.id, "version": status.available_version}
    return {"connections": rows, "balloon": balloon}


def remember(directory: Path, binding: Binding) -> None:
    if binding.vault is None or not binding.vault.is_absolute() or not binding.vault.is_dir():
        return
    runtime = binding.runtime
    atomic_write_text(directory / f"binding-{binding.id}.json", json.dumps({"vault": str(binding.vault),
        "prefix": str(runtime.prefix), "installed": runtime.installed_version, "python": runtime.python_version,
        "site": str(binding.site) if binding.site is not None else None,
        "claude_registry": str(binding.claude_registry) if binding.claude_registry is not None else None,
        "process": binding.process,
        "tags": [[t.interpreter, t.abi, t.platform] for t in sorted(runtime.tags, key=str)]}))


def known_bindings(directory: Path) -> tuple[Binding, ...]:
    from itertools import islice

    result = []
    for path in islice(directory.glob("binding-*.json"), 64):
        try:
            if path.is_symlink() or path.stat().st_size > 128 * 1024:
                continue
            data = json.loads(path.read_bytes())
            vault, prefix = Path(data["vault"]), Path(data["prefix"])
            if not (vault.is_absolute() and prefix.is_absolute() and vault.is_dir()):
                continue
            site = Path(data["site"]) if data.get("site") else None
            installed = data["installed"]
            if site is not None:
                if not site.is_absolute() or not site.is_relative_to(prefix):
                    continue
                matches = list(Distribution.discover(name="symbiosis-brain", path=[str(site)]))
                if len(matches) != 1 or not matches[0].version:
                    continue
                installed = matches[0].version
            registry = _abs(data["claude_registry"]) if data.get("claude_registry") else None
            process = data.get("process")
            if process is not None and (not isinstance(process, list) or len(process) != 2
                    or any(type(n) is not int or n <= 0 for n in process) or process[0] > 0xffffffff):
                continue
            result.append(Binding(releases.RuntimeIdentity(prefix, installed, data["python"],
                frozenset(Tag(*t) for t in data["tags"])), vault, site, registry,
                (process[0], process[1]) if process else None))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return tuple(sorted(result, key=lambda b: (str(b.vault).casefold(), str(b.runtime.prefix).casefold())))


def _process_birth(pid: int) -> int | None:
    if not _WINDOWS:
        return None
    import ctypes
    from ctypes import wintypes as w

    kernel = ctypes.WinDLL("kernel32")
    kernel.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    kernel.OpenProcess.restype = w.HANDLE
    kernel.GetExitCodeProcess.argtypes = [w.HANDLE, ctypes.POINTER(w.DWORD)]
    kernel.GetProcessTimes.argtypes = [w.HANDLE, *(ctypes.POINTER(w.FILETIME),) * 4]
    kernel.CloseHandle.argtypes = [w.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        status = w.DWORD()
        times = tuple(w.FILETIME() for _ in range(4))
        if (kernel.GetExitCodeProcess(handle, ctypes.byref(status)) and status.value == 259
                and kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in times))):
            return times[0].dwHighDateTime << 32 | times[0].dwLowDateTime
        return None
    finally:
        kernel.CloseHandle(handle)


def _bare_claude_matches(registry: Path, vault: Path) -> bool:
    try:
        if registry.name != ".claude.json" or not vault.is_dir() or _first_link(vault) is not None:
            return False
        data = _object(registry)
        candidates = list(_entries(data.get("mcpServers")))
        if len(candidates) != 1 or candidates[0][0] != "symbiosis-brain":
            return False
        # A scoped Brain entry could shadow the user binding; never choose between them.
        if any(list(_entries(_mapping(project).get("mcpServers")))
               for project in _mapping(data.get("projects", {})).values()):
            return False
        entry = _mapping(candidates[0][1])
        args = entry.get("args")
        env = _mapping(entry.get("env", {}))
        return (entry.get("command") in ("symbiosis-brain", "symbiosis-brain.exe")
                and entry.get("type", "stdio") == "stdio" and entry.get("enabled", True) is True
                and isinstance(args, list) and len(args) == 3 and args[:2] == ["serve", "--vault"]
                and _abs(args[2]) == vault
                and ("SYMBIOSIS_BRAIN_VAULT" not in env or _abs(env["SYMBIOSIS_BRAIN_VAULT"]) == vault))
    except (OSError, ValueError, RuntimeError):
        return False


def server_binding(runtime: releases.RuntimeIdentity, vault: Path, site: Path, roots: ProfileRoots) -> Binding:
    profile = roots.claude[0] if roots.claude else roots.home
    registry = profile / ".claude.json"
    birth = _process_birth(os.getpid()) if _bare_claude_matches(registry, vault) else None
    if birth:
        return Binding(runtime, vault, site, registry, (os.getpid(), birth))
    return Binding(runtime, vault, site)


def _confirmed(binding: Binding, known: set[tuple[Path, Path]]) -> bool:
    if binding.claude_registry is not None:
        return bool(binding.process and binding.vault and _process_birth(binding.process[0]) == binding.process[1]
                    and _bare_claude_matches(binding.claude_registry, binding.vault))
    return (binding.runtime.prefix, binding.vault) in known


def _standalone_vault(inventory: Inventory) -> Path | None:
    if any(issue.code != "unresolved-runtime-dependency" for issue in inventory.blockers):
        return None
    vaults = set()
    for group in inventory.groups:
        for connection in group.connections:
            vault = connection.registered_vault
            if vault is None or any(issue.code in {"vault-binding-conflict", "claude-settings-unreadable",
                                                  "codex-config-unreadable"} for issue in connection.blockers):
                return None
            if not vault.is_dir() or _first_link(vault) is not None:
                return None
            vaults.add(vault.resolve(strict=True))
    return next(iter(vaults)) if len(vaults) == 1 else None


def _current_evidence(roots: ProfileRoots, manifest: Manifest, *, standalone: bool = False):
    try:
        inventory = inspect_existing(manifest, roots)
        vault = _standalone_vault(inventory) if standalone else None
    except (OSError, ValueError, RuntimeError):
        return set(), (), None
    # Component repair can be blocked even with a known vault. Only reject
    # uncertainty about the binding itself, not unrelated hook/skill drift.
    ambiguous = {issue.path for issue in inventory.blockers}
    bindings = {(c.runtime.prefix, c.vault) for group in inventory.groups for c in group.connections
                if c.runtime is not None and c.vault is not None and c.source not in ambiguous
                and c.profile not in ambiguous and not any(
                    i.code in {"binding-unverified", "vault-unavailable", "vault-link-unverified", "vault-binding-conflict"}
                    for i in c.blockers)}
    return bindings, inventory.inspected[:128], vault


def current_view(directory: Path, roots: ProfileRoots, manifest: Manifest, *,
                 claim: bool = False, refresh: bool = False) -> dict:
    remembered = known_bindings(directory)
    confirmed, watched, vault = _current_evidence(roots, manifest, standalone=not remembered)
    bindings = remembered or (Binding(releases.current_runtime(server=False), vault),)
    for i, binding in enumerate(bindings):
        releases.refresh_release_cache(force=refresh and i == 0, runtime=binding.runtime)
    view = snapshot(bindings, claim=claim)
    for binding, row in zip(bindings, view["connections"], strict=True):
        if remembered and not _confirmed(binding, confirmed):
            row["vault"] = None  # Do not expose a historical path as a current action.
    watched = tuple(dict.fromkeys((*watched, *(b.claude_registry for b in remembered if b.claude_registry))))
    return {**view, "watch": [str(path) for path in watched]}


def folder_for(directory: Path, selected: str, roots: ProfileRoots, manifest: Manifest) -> Path | None:
    remembered = known_bindings(directory)
    confirmed, _, vault = _current_evidence(roots, manifest, standalone=not remembered)
    if not remembered:
        binding = Binding(releases.current_runtime(server=False), vault)
        return vault if binding.id == selected else None
    binding = next((b for b in remembered if b.id == selected), None)
    return binding.vault if binding is not None and _confirmed(binding, confirmed) else None


def _desktop_session() -> int | None:
    if os.environ.get("SESSIONNAME", "").lower().startswith(("services", "rdp")):
        return None
    import ctypes
    from ctypes import wintypes as w

    kernel, user = ctypes.WinDLL("kernel32"), ctypes.WinDLL("user32")
    kernel.ProcessIdToSessionId.argtypes = [w.DWORD, ctypes.POINTER(w.DWORD)]
    user.GetSystemMetrics.argtypes = [ctypes.c_int]
    user.GetProcessWindowStation.restype = w.HANDLE
    user.GetUserObjectInformationW.argtypes = [w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD, ctypes.POINTER(w.DWORD)]
    session, needed = w.DWORD(), w.DWORD()
    flags = (w.DWORD * 3)()  # USEROBJECTFLAGS: two BOOLs followed by dwFlags
    if (not kernel.ProcessIdToSessionId(os.getpid(), ctypes.byref(session)) or not session.value
            or user.GetSystemMetrics(0x1000) or not user.GetUserObjectInformationW(
                user.GetProcessWindowStation(), 1, ctypes.byref(flags), ctypes.sizeof(flags), ctypes.byref(needed))
            or not flags[2] & 1):  # WSF_VISIBLE
        return None
    return session.value


def _launch(vault: Path | None, automatic: bool) -> bool:
    try:
        session = _desktop_session()
        if session is None:
            return False
        runtime = releases.current_runtime(server=False)
        directory = releases._directory() / f"desktop-{session}"
        directory.mkdir(parents=True, exist_ok=True)
        if vault is not None:
            remember(directory, server_binding(runtime, vault, Path(sysconfig.get_path("purelib")), profile_roots()))
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        script = Path(__file__).with_name("windows") / "widget.ps1"
        subprocess.Popen([str(powershell), "-NoProfile", "-NonInteractive", "-STA", "-WindowStyle", "Hidden",
                          "-File", str(script), "-Python", sys.executable, "-State", str(directory),
                          *(["-Automatic"] if automatic else [])], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, cwd=directory,
                         creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP)
        return True
    except (OSError, KeyError, ValueError, RuntimeError):
        return False  # The independent agent channel must keep working.


def start(*, vault: Path | None = None, automatic: bool = False) -> bool:
    if not _WINDOWS or os.environ.get("SESSIONNAME", "").lower().startswith(("services", "rdp")):
        return False
    if not automatic:
        return _launch(vault, False)
    try:
        threading.Thread(target=_launch, args=(vault, True), daemon=True, name="brain-tray-start").start()
    except RuntimeError:
        return False
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state", type=Path)
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--no-balloon", action="store_true")
    parser.add_argument("--folder")
    args = parser.parse_args()
    allowed = releases._directory()
    if (args.state.parent != allowed or not args.state.name.startswith("desktop-")
            or not args.state.name.removeprefix("desktop-").isdigit()):
        parser.error("invalid tray state directory")
    roots, manifest = profile_roots(), bundled_manifest()
    if args.folder:
        folder = folder_for(args.state, args.folder, roots, manifest)
        print(json.dumps({"folder": str(folder) if folder is not None else None}))
        return
    # The window process displays the notice; only this worker claims its dedup key.
    print(json.dumps(current_view(args.state, roots, manifest, claim=not args.no_balloon,
                                  refresh=args.refresh)))


if __name__ == "__main__":
    main()
