"""Conservative package update coordinator; only inspect known local bindings."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .adapters import Change, plan_changes, render_change, verify_components
from .inventory import (Connection, Group, Manifest, ProfileRoots, Runtime, _abs, _first_link,
                        _json, _optional, _read, _receipt_release, _sha, _vault_key, inspect_existing)

_OFFICIAL_INDEX = "https://pypi.org/simple"


@dataclass(frozen=True)
class Approval:
    id: str
    path: Path
    backup: Path
    action: str


@dataclass(frozen=True)
class ClientResult:
    adapter: str
    profile: Path
    binding: Path
    version: str | None
    restart_required: bool


@dataclass(frozen=True)
class GroupResult:
    state: str
    step: str
    clients: tuple[ClientResult, ...]
    detail: tuple[str, ...] = ()
    approvals: tuple[Approval, ...] = ()
    recovery: str = ""


@dataclass(frozen=True)
class UpdateReport:
    groups: tuple[GroupResult, ...]

    @property
    def exit_code(self) -> int:
        return int(not self.groups or any(g.state == "needs_action" for g in self.groups))


def _status(group: Group, state: str, step: str, *, detail=(), approvals=(), recovery="", restart=False,
            restart_all=False) -> GroupResult:
    clients = tuple(ClientResult(c.adapter, c.profile, c.source, c.runtime.version if c.runtime else None,
                                 restart and (restart_all or c.disposition != "no-write")) for c in group.connections)
    if state in {"installed", "no_change"} and any(c.hook_runtime_only for c in group.connections):
        detail = (*detail, "Claude Code hook runtime verified on disk; bare MCP runtime not confirmed. Check it after restarting Claude Code.")
    return GroupResult(state, step, clients, tuple(detail), tuple(approvals), recovery)


def _atomic(path: Path, raw: bytes, before: bytes | None) -> None:
    if _first_link(path) is not None or not path.is_absolute():
        raise ValueError(f"unsafe write target: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, filename = tempfile.mkstemp(prefix=".sb-update-", dir=path.parent)
    temp = Path(filename)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        if _first_link(path) is not None or _optional(path) != before:
            raise ValueError(f"file changed after preflight: {path}")
        if before is None:
            # Never replace a file another writer created after an absence check.
            os.link(temp, path)
        else:
            os.chmod(temp, stat.S_IMODE(path.stat().st_mode))
            os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


@contextmanager
def _lease(state: Path, *, name: str = "apply.lock", existing: bool = False):
    path = state / name
    if _first_link(path) is not None or (existing and not path.is_file()):
        raise ValueError(f"unsafe lock: {path}")
    with path.open("r+b" if existing else "a+b") as f:
        if not existing and f.seek(0, os.SEEK_END) == 0:
            f.write(b"0")
            f.flush()
        f.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield  # The OS releases the lease when the handle closes; never unlink it.


def _state_directory(roots: ProfileRoots) -> Path:
    state = _abs(roots.home) / ".symbiosis-brain-update"
    if _first_link(state) is not None or not roots.home.is_dir():
        raise ValueError("unverified update state root")
    state.mkdir(mode=0o700, exist_ok=True)
    if os.name != "nt" and (state.stat().st_uid != os.getuid() or state.stat().st_mode & 0o077):
        raise ValueError("update state is not private")
    return state


def _backup(state: Path, path: Path, raw: bytes) -> Path:
    token = _sha(os.fsencode(str(path)) + b"\0" + raw)
    dest = state / f"{token}.bak"
    before = _optional(dest)
    if before is None:
        _atomic(dest, raw, None)
    elif before != raw:
        raise ValueError(f"backup integrity check failed: {dest}")
    return dest


def _journal(state: Path, runtime: Runtime) -> Path:
    return state / (_sha(os.fsencode(str(runtime.prefix))) + ".json")


def _identity(c: Connection):
    r = c.runtime
    return (c.adapter, c.profile, c.source, c.name, c.argv, c.executable, c.vault, c.project_roots, c.opencode_python,
            None if r is None else (r.prefix, r.python, r.base_python, r.python_version, r.package, r.layout))


def _same_group(inventory, original: Group) -> Group:
    ids = {_identity(c) for c in original.connections}
    matches = [g for g in inventory.groups if ids & {_identity(c) for c in g.connections}]
    if len(matches) != 1 or ids != {_identity(c) for c in matches[0].connections}:
        raise ValueError("a runtime, interpreter, binding or shared dependency changed")
    return matches[0]


def _command(runtime: Runtime, target: str, uv: Path | None) -> tuple[str, ...]:
    requirement = f"symbiosis-brain=={target}"
    if runtime.layout == "pip-venv":
        return (str(runtime.python), "-I", "-m", "pip", "--isolated", "install", "--no-compile", "--index-url", _OFFICIAL_INDEX, requirement)
    if uv is None or not uv.is_absolute() or not uv.is_file() or uv.name.lower() not in {"uv", "uv.exe"}:
        raise ValueError("supply a verified absolute uv executable with --uv")
    if uv.resolve().is_relative_to(runtime.prefix):
        raise ValueError("uv executable must be outside the target runtime")
    # uv tool install persists both requirements and constraints in its receipt.
    # For unpinned tools, upgrade the existing venv without changing that receipt.
    if not runtime.pinned:
        return (str(uv), "--no-config", "pip", "install", "--python", str(runtime.python),
                "--no-python-downloads", "--no-sources", "--default-index", _OFFICIAL_INDEX, requirement)
    return (str(uv), "--no-config", "tool", "install", "--force", "--python", str(runtime.base_python),
            "--no-python-downloads", "--no-sources", "--default-index", _OFFICIAL_INDEX, requirement)


def _manager_env(roots: ProfileRoots, state: Path) -> dict[str, str]:
    env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "COMSPEC", "SSL_CERT_FILE", "SSL_CERT_DIR") if k in os.environ}
    env.update(HOME=str(roots.home), USERPROFILE=str(roots.home), TEMP=str(state), TMP=str(state), TMPDIR=str(state),
               UV_CACHE_DIR=str(state / "uv-cache"), PIP_CONFIG_FILE=os.devnull, PIP_DISABLE_PIP_VERSION_CHECK="1")
    if roots.uv_tool_dir is not None:
        env["UV_TOOL_DIR"] = str(_abs(roots.uv_tool_dir))
    if roots.uv_tool_bin_dir is not None:
        env["UV_TOOL_BIN_DIR"] = str(_abs(roots.uv_tool_bin_dir))
    return env


def _manager(command: tuple[str, ...], env: dict[str, str], cwd: Path) -> int:
    if command[1:4] == ("-I", "-m", "pip"):
        check = subprocess.run([*command[:5], "config", "list"], env=env, cwd=cwd,
                               capture_output=True, check=False)
        if check.returncode or any(not line.startswith(b":env:.") for line in check.stdout.splitlines() if line.strip()):
            raise ValueError("effective isolated pip configuration is not empty")
    return subprocess.run(command, env=env, cwd=cwd, capture_output=True, check=False).returncode


def _locked(runtime: Runtime, group: Group, changes: tuple[Change, ...]) -> tuple[str, ...]:
    if os.name != "nt":
        return ()
    from .windows_locks import blocking_files

    files = {runtime.python, *(c.executable for c in group.connections if c.executable is not None),
             *(r.path for r in group.resources if r.path.is_relative_to(runtime.package)),
             *(change.path for change in changes)}
    return blocking_files(files)


def _verify_cli(c: Connection, roots: ProfileRoots, state: Path) -> None:
    if c.runtime is None or c.executable is None:
        raise ValueError(f"cannot verify CLI for {c.source}")
    if c.executable == c.runtime.python:
        command = [str(c.executable), "-I", "-c", "from symbiosis_brain.entry_cli import main; main()", "--version"]
    else:
        command = [str(c.executable), "--version"]
    env = _manager_env(roots, state)
    env["PYTHONNOUSERSITE"] = "1"
    result = subprocess.run(command, env=env, cwd=state, capture_output=True, timeout=15, check=False)
    expected = f"symbiosis-brain {c.runtime.version}".encode("ascii")
    if result.returncode or result.stdout.strip() != expected:
        raise ValueError(f"installed CLI --version not verified at {c.executable} (exit {result.returncode})")


def _opencode_preimages(c: Connection) -> dict[Path, bytes | None]:
    paths = {r.path for r in c.resources if r.path.is_relative_to(c.profile)
             and (c.runtime is None or not r.path.is_relative_to(c.runtime.package))}
    paths.update(c.profile / name for name in ("opencode.json", "opencode.jsonc"))
    before = {path: _optional(path) for path in paths}
    if c.opencode_python and any(r.state == "owned" and r.path in before
                                 and (before[r.path] is None or _sha(before[r.path]) != r.observed_sha256)
                                 for r in c.resources):
        raise ValueError(f"OpenCode owned files changed during inspection: {c.source}")
    alternate = c.profile / "tui.jsonc"
    if before.get(alternate) is not None:
        raise ValueError(f"OpenCode repair needs review of alternate TUI config: {alternate}")
    return before


def _repair_opencode(c: Connection, roots: ProfileRoots, state: Path) -> None:
    assert c.runtime is not None and c.vault is not None and roots.node is not None
    command = [str(c.runtime.python), "-I", "-c", "from symbiosis_brain.install_cli import main; main()",
               "setup", "opencode", "--repair", "--config-dir", str(c.source),
               "--vault", str(c.vault), "--node", str(roots.node)]
    # Keep automatic legacy discovery away from the real home and project.
    with tempfile.TemporaryDirectory(prefix="opencode-", dir=state) as isolated:
        env = _manager_env(roots, state)
        env.update(HOME=isolated, USERPROFILE=isolated, SYMBIOSIS_BRAIN_OPENCODE_RELEASE_REPAIR="1")
        result = subprocess.run(command, env=env, cwd=isolated, capture_output=True, timeout=150, check=False)
    if result.returncode:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(f"OpenCode installer repair failed for {c.source} (exit {result.returncode}): {detail}")


def verify_existing(group: Group, manifest: Manifest, roots: ProfileRoots | None = None) -> GroupResult:
    if roots is None:
        raise ValueError("verification needs the same bounded profile roots used for discovery")
    if group.blockers:
        return _status(group, "needs_action", "verify", detail=(f"{i.code}: {i.path}" for i in group.blockers))
    try:
        for c in group.connections:
            verify_components(c, manifest, roots)
    except (OSError, ValueError, RuntimeError) as exc:
        return _status(group, "needs_action", "verify", detail=(str(exc),))
    return _status(group, "no_change", "verified")


def update_existing(manifest: Manifest, roots: ProfileRoots, approvals: tuple[str, ...] = (), *,
                    uv: Path | None = None, manager: Callable = _manager, locked: Callable = _locked) -> UpdateReport:
    prospective_state = _abs(roots.home) / ".symbiosis-brain-update"
    preview = inspect_existing(manifest, roots)
    if any(prospective_state.is_relative_to(c.vault) for g in preview.groups for c in g.connections if c.vault):
        raise ValueError("private update state would be written inside a known vault")
    with _lease(state := _state_directory(roots)):
        inventory = inspect_existing(manifest, roots)
        pending = tuple(p for p in state.glob("*.json") if len(p.stem) == 64
                        and all(ch in "0123456789abcdef" for ch in p.stem))
        if pending and not inventory.groups:
            return UpdateReport((_pending_result(Group((), (), (), ()), pending),))
        if not inventory.groups:
            return UpdateReport((_status(Group((), (), (), ()), "needs_action", "inventory",
                    detail=tuple(f"{i.code}: {i.path}" for i in inventory.blockers) or ("no verified existing connections",)),))
        plans = []
        for g in inventory.groups:
            try:
                journals = _matching_journals(g, pending)
                plans.append(_pending_result(g, journals) if journals else
                             _preflight_group(g, manifest, roots, state, approvals, uv, locked))
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                plans.append(_status(g, "needs_action", "preflight", detail=(str(exc),)))
        outcomes = []
        for g, plan in zip(inventory.groups, plans, strict=True):
            if isinstance(plan, GroupResult):
                outcomes.append(plan)
                continue
            try:
                outcomes.append(_apply_group(g, manifest, roots, state, manager, locked, *plan))
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                outcomes.append(_status(g, "needs_action", "preflight", detail=(str(exc),)))
        return UpdateReport(tuple(outcomes))


def _matching_journals(group: Group, pending: tuple[Path, ...]) -> tuple[Path, ...]:
    sources = {c.source for c in group.connections}
    prefixes = {r.prefix for r in group.runtimes}
    vaults = {_vault_key(c.vault) for c in group.connections if c.vault is not None}
    matched = []
    for path in pending:
        try:
            record = _json(_read(path))
            recorded_sources = {_abs(p) for p in record.get("bindings", [])}
            recorded_vaults = {_abs(p) for p in record.get("vaults", [])}
            if (_abs(record["prefix"]) in prefixes or recorded_sources & sources or recorded_vaults & vaults
                    or not recorded_sources and any(c.runtime is None for c in group.connections)):
                matched.append(path)
        except (OSError, ValueError, TypeError, KeyError):
            matched.append(path)  # Cannot prove which group owns a damaged journal.
    return tuple(matched)


def _pending_result(group: Group, journals: tuple[Path, ...]) -> GroupResult:
    return _status(group, "needs_action", "recovery", recovery="Prior transaction was not completed; "
                   "inspect journals and their preimages before manual recovery. Retry is not automated: "
                   + ", ".join(str(path) for path in journals))


def _preflight_group(group, m, roots, state, approvals, uv, locked):
    # A prior crash can leave a manager active or an incompletely replaced environment.
    # Never infer rollback or start another manager against its files.
    if any(_optional(_journal(state, r)) is not None for r in group.runtimes):
        return _status(group, "needs_action", "recovery", recovery="Prior transaction was not completed; inspect its journal and backups. Retry is not automated.")
    approvals_needed = []
    unhandled = []
    for issue in group.blockers:
        resource = next((r for r in group.resources if r.path == issue.path), None)
        if (issue.code == "packaged-skill-modified" and resource is not None and resource.source
                and any(r.version == m.starting_version and issue.path.is_relative_to(r.package)
                        for r in group.runtimes)):
            original = _read(issue.path)
            if _sha(original) != resource.observed_sha256:
                raise ValueError(f"skill changed during preflight: {issue.path}")
            token = _sha(os.fsencode(str(issue.path)) + b"\0replace-skill\0" + original + resource.target_sha256.encode())
            backup = _backup(state, issue.path, original)
            if token not in approvals:
                approvals_needed.append(Approval(token, issue.path, backup, "replace modified packaged skill"))
        elif issue.code == "uv-pin-needs-decision":
            original = _read(issue.path)
            token = _sha(os.fsencode(str(issue.path)) + b"\0change-pin\0" + original + m.target.encode())
            backup = _backup(state, issue.path, original)
            if token not in approvals:
                approvals_needed.append(Approval(token, issue.path, backup, "change uv version pin"))
        else:
            unhandled.append(f"{issue.code}: {issue.path} {issue.detail}".rstrip())
    candidates = tuple(r for r in group.runtimes if r.version == m.starting_version)
    if not candidates and not (unhandled or approvals_needed) and verify_existing(group, m, roots).state == "no_change":
        for c in group.connections:
            _verify_cli(c, roots, state)
        return _status(group, "no_change", "verified")
    changes = ()
    try:
        changes = plan_changes(group, m, roots)
    except (OSError, ValueError, RuntimeError) as exc:
        unhandled.append(str(exc))
    repairs = {}
    for c in group.connections:
        if (c.opencode_repair or c.opencode_receipt_refresh) and c.disposition != "no-write":
            try:
                repairs[c.source] = _opencode_preimages(c)
            except (OSError, ValueError, RuntimeError) as exc:
                unhandled.append(str(exc))
    if any(Path(sys.executable).is_relative_to(r.prefix) or Path(sys.prefix) == r.prefix for r in candidates):
        unhandled.append("run the helper with an independent Python outside the target runtime")
    vaults = {c.vault for c in group.connections if c.vault is not None}
    if any(v.is_relative_to(r.prefix) or r.prefix.is_relative_to(v) for v in vaults for r in candidates):
        unhandled.append("package update overlaps a known vault")
    if any(ch.path.is_relative_to(v) for v in vaults for ch in changes):
        unhandled.append("component reconciliation overlaps a known vault")
    commands = {}
    for r in candidates:
        try:
            commands[r] = _command(r, m.target, uv)
        except ValueError as exc:
            unhandled.append(str(exc))
    if any(c.profile.is_relative_to(v) or v.is_relative_to(c.profile)
           for c in group.connections if c.source in repairs for v in vaults):
        unhandled.append("OpenCode repair overlaps a known vault")
    blocked = _lock_details(group, candidates, changes, repairs, locked)
    unhandled.extend(blocked)
    if unhandled or approvals_needed:
        return _status(group, "needs_action", "close-before-rerun" if blocked and not approvals_needed else "preflight",
                       detail=unhandled, approvals=approvals_needed)
    return changes, repairs, commands


def _lock_details(group, candidates, changes, repairs, locked):
    blocked = tuple(item for r in group.runtimes
                    if r in candidates or changes or any(c.runtime == r and c.source in repairs for c in group.connections)
                    for item in locked(r, group, changes))
    if not blocked:
        return ()
    affected = ", ".join(f"{c.adapter} ({c.profile})" for c in group.connections)
    return (*blocked, f"Affected connections: {affected}")


def _apply_group(group, m, roots, state, manager, locked, changes, repairs, commands) -> GroupResult:
    profiles = {c.profile for c in group.connections if c.opencode_receipt_refresh and c.source in repairs}
    with ExitStack() as locks:
        for profile in sorted(profiles):
            try:
                locks.enter_context(_lease(profile / ".symbiosis-brain-install", name="lock", existing=True))
            except OSError as exc:
                raise ValueError(f"cannot acquire OpenCode installer lock: {profile}") from exc
        return _apply_locked_group(group, m, roots, state, manager, locked, changes, repairs, commands)


def _apply_locked_group(group, m, roots, state, manager, locked, changes, repairs, commands) -> GroupResult:
    candidates = tuple(commands)
    env = _manager_env(roots, state)
    for r, command in commands.items():
        if r.layout == "uv-tool" and not r.pinned and manager((*command, "--dry-run"), env, state):
            return _status(group, "needs_action", "preflight", detail=(
                f"uv could not verify availability of symbiosis-brain {m.target}. "
                f"Installed version {r.version} was not changed; no update was attempted for this group.",))
    # Recheck affected files and bindings before any external write. The lease
    # serializes updaters; this also checks for changes by non-updater processes.
    now = _same_group(inspect_existing(m, roots), group)
    if now.resources != group.resources or now.blockers != group.blockers:
        raise ValueError("components changed after preflight; run inspect again")
    for c in now.connections:
        if c.source in repairs and _opencode_preimages(c) != repairs[c.source]:
            raise ValueError(f"OpenCode profile changed after preflight: {c.source}")
    for change in changes:
        if _optional(change.path) != change.before:
            raise ValueError(f"component changed after preflight: {change.path}")
    # Another process can acquire a lock while earlier groups are updating.
    if blocked := _lock_details(now, candidates, changes, repairs, locked):
        return _status(now, "needs_action", "close-before-rerun", detail=blocked)
    receipt_updates = {}
    for c in now.connections:
        if c.source in repairs and c.opencode_receipt_refresh:
            path = c.profile / ".symbiosis-brain-install/receipt.json"
            before = repairs[c.source][path]
            assert before is not None
            receipt = _json(before)
            receipt["artifacts"]["serverSha256"] = m.sources["opencode/server.ts"].target
            updated = (json.dumps(receipt, indent=2, allow_nan=False) + "\n").encode("utf-8")
            receipt_updates[c.source] = (path, before, updated)
    # Persist preimages only for planned writes, never for unmodified registries.
    preimages = {str(ch.path): str(_backup(state, ch.path, ch.before)) if ch.before is not None else None
                 for ch in changes}
    preimages.update({str(path): str(_backup(state, path, before)) for path, before, _ in receipt_updates.values()})
    journals = {}
    step = "package"
    try:
        for r in (group.runtimes if candidates or changes or repairs else ()):
            journal = _journal(state, r)
            entry = json.dumps({"prefix": str(r.prefix), "from": r.version, "target": m.target,
                                "phase": "pending", "bindings": sorted({str(c.source) for c in group.connections}),
                                "vaults": sorted({str(_vault_key(c.vault)) for c in group.connections if c.vault})
                                if _receipt_release(m) else [], "preimages": preimages}).encode("utf-8")
            _atomic(journal, entry, None)
            journals[journal] = entry
        for r, command in commands.items():
            rc = manager(command, env, state)
            if rc:
                return _status(group, "needs_action", "package", detail=(f"{r.layout} returned {rc}; package state is unknown",),
                               recovery="Retained journal and backups; retry is not automated.")
        after_packages = _same_group(inspect_existing(m, roots), group)
        for r in after_packages.runtimes:
            if any(r.prefix == old.prefix for old in candidates) and r.version != m.target:
                raise ValueError(f"target package not verified at {r.prefix}")
        for c in after_packages.connections:
            # Old installed profile bytes can legitimately be stale after a package
            # transition. Package baseline failures cannot be deferred to repair.
            if c.runtime is None or any(i.path.is_relative_to(c.runtime.package) for i in c.blockers):
                raise ValueError(f"package payload not verified: {c.source}")
            _verify_cli(c, roots, state)
        step = "components"
        if after_packages.blockers:
            raise ValueError("profile preflight after package replacement: " + "; ".join(
                f"{item.code}: {item.path}" for item in after_packages.blockers))
        for ch in changes:
            if _optional(ch.path) != ch.before:
                raise ValueError(f"component changed during package installation: {ch.path}")
        for c in after_packages.connections:
            if c.source in repairs and (not (c.opencode_repair or c.opencode_receipt_refresh)
                    or c.runtime is None or c.runtime.version != m.target or _opencode_preimages(c) != repairs[c.source]):
                raise ValueError(f"OpenCode profile changed during package installation: {c.source}")
        refreshed = {}
        for c in after_packages.connections:
            if c.source not in repairs:
                continue
            before = repairs[c.source]
            if c.opencode_receipt_refresh:
                if _opencode_preimages(c) != before:
                    raise ValueError(f"OpenCode profile changed before receipt refresh: {c.source}")
                path, raw, updated = receipt_updates[c.source]
                _atomic(path, updated, raw)
                refreshed[c.source] = before | {path: updated}
            else:
                _repair_opencode(c, roots, state)
        rendered = [render_change(ch, m, roots) for ch in changes]
        for ch, data in zip(changes, rendered, strict=True):
            if data != ch.before:
                _atomic(ch.path, data, ch.before)
        step = "verify"
        final = _same_group(inspect_existing(m, roots), group)
        for c in final.connections:
            if c.source in refreshed and _opencode_preimages(c) != refreshed[c.source]:
                raise ValueError(f"OpenCode profile changed during receipt refresh: {c.source}")
        verified = verify_existing(final, m, roots)
        if verified.state == "needs_action":
            return _status(final, "needs_action", step, detail=verified.detail,
                           recovery="Retained journal and backups; rollback was not performed.")
        for path, entry in journals.items():
            if _read(path) != entry:
                raise ValueError("transaction journal changed during verification")
            path.unlink()
        modified = bool(candidates or repairs) or any(data != ch.before for ch, data in zip(changes, rendered, strict=True))
        detail = ()
        if candidates and _receipt_release(m):
            detail = ("Restart all clients using the updated vault index. Do not start an old standalone Brain binary "
                      "against this vault; that downgrade is unsupported.",)
        return _status(final, "installed" if modified else "no_change", "verified", detail=detail,
                       restart=modified, restart_all=_receipt_release(m))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        return _status(group, "needs_action", step, detail=(str(exc),),
                       recovery="Retained journal and backups; rollback was not performed; retry is not automated.")
