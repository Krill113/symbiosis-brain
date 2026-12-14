"""Release-pinned first-hop inspect and update commands."""

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from tempfile import gettempdir
from dataclasses import asdict, replace
from pathlib import Path

from .inventory import ProfileRoots, bundled_manifest, inspect_existing


def _tool(name: str) -> Path | None:
    filename = f"{name}.exe" if os.name == "nt" else name
    for directory in map(Path, os.get_exec_path()):
        if directory.is_absolute() and (found := shutil.which(str(directory / filename))):
            if Path(found).name.lower() == filename:
                return Path(found)
    return None


def _uv_dir(uv: Path, home: Path, *flags: str) -> Path:
    if not uv.is_absolute() or uv.name.lower() not in {"uv", "uv.exe"} or not uv.is_file():
        raise ValueError("supply a verified absolute uv executable with --uv")
    env = {k: v for k, v in os.environ.items() if k.upper() not in {"UV_CONFIG_FILE", "UV_WORKING_DIR", "UV_PROJECT"}}
    result = subprocess.run((uv, "--no-config", "tool", "dir", *flags), cwd=home, env=env,
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=5, check=True)
    value = result.stdout.decode("utf-8").rstrip("\r\n")
    if not Path(value).is_absolute() or any(ch in value for ch in "\r\n\0"):
        raise ValueError("uv tool dir did not return an absolute directory")
    return Path(value)


def _short(value: object, limit: int = 480) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[:limit - 3] + "..."


def _report(result, target: str) -> int:
    installed = sum(g.state == "installed" for g in result.groups)
    code = int(not result.groups or any(g.state not in {"installed", "no_change"} for g in result.groups))
    if code:
        print(f"needs_action: Update to {target} not fully verified ({installed} group(s) updated on disk).")
    elif installed:
        print(f"installed: Brain {target} verified on disk ({installed} group(s) updated).")
    else:
        print(f"no_change: Existing Brain connections verified on disk for {target}; nothing changed.")

    notes = []
    if any(g.step == "close-before-rerun" for g in result.groups):
        notes.append("Close the indicated clients or processes, rerun the same update, then reopen them.")
    restarts = dict.fromkeys((c.adapter, c.profile, c.version) for g in result.groups for c in g.clients
                            if c.restart_required)
    notes.extend(f"Restart {adapter} ({_short(profile)}) once to load {version}; running version not checked."
                 for adapter, profile, version in restarts)
    for group in result.groups:
        if group.recovery:
            notes.append(_short(group.recovery))
        notes.extend(f"Approval needed: {_short(a.action, 80)}: {_short(a.path, 220)}. "
                     f"Backup: {_short(a.backup, 220)}. Rerun with --approve {a.id}." for a in group.approvals)
        notes.extend(_short(detail) for detail in group.detail)
    unique = tuple(dict.fromkeys(notes))
    for line in unique[:12]:
        print(line)
    if len(unique) > 12:
        print(f"{len(unique) - 12} more items omitted; resolve the listed items first.")
    return code


def _wait_for_launchers(pids: list[int]) -> None:
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    deadline = time.monotonic() + 15
    for pid in pids:
        handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            if ctypes.get_last_error() == 87:  # no such process
                continue
            raise OSError("Could not check whether the Windows update launcher exited.")
        try:
            if kernel.WaitForSingleObject(handle, max(0, int((deadline - time.monotonic()) * 1000))) != 0:
                raise TimeoutError("The update launcher did not exit; rerun the update after it closes.")
        finally:
            kernel.CloseHandle(handle)


def _worker(args, parser) -> int:
    # Only the installed launcher sets these flags on its own temporary copy.
    helper = Path(sys.argv[0]).resolve()
    if (args.command != "apply" or os.name != "nt" or not args.wait_for
            or helper.parent.parent != Path(gettempdir()).resolve()
            or not helper.parent.name.startswith("sb-update-")
            or not helper.name.startswith("symbiosis-brain-update-v") or helper.suffix != ".pyz"):
        parser.error("invalid external update handoff")
    try:
        _wait_for_launchers(args.wait_for)
        return _run(args, parser)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"needs_action: {_short(exc)}")
        return 1
    finally:
        try:
            helper.unlink()
            helper.parent.rmdir()
        except OSError:
            pass  # A still-open zipapp may remain in the private temp directory.


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["inspect", "update", "apply"])
    parser.add_argument("--uv", type=Path, help="verified absolute uv executable")
    parser.add_argument("--approve", action="append", default=[], metavar="ID")
    parser.add_argument("--host-executable", action="append", default=[], metavar="REGISTRY=EXECUTABLE",
                        help="actual executable independently confirmed in the client host, not on this shell's PATH")
    parser.add_argument("--json", action="store_true", help="emit machine-readable inventory (the default)")
    parser.add_argument("--profile", action="append", default=[], metavar="ADAPTER=PATH")
    parser.add_argument("--claude-project", action="append", type=Path, default=[])
    parser.add_argument("--mcp-config", action="append", type=Path, default=[])
    parser.add_argument("--node", type=Path, help="trusted absolute Node executable for OpenCode JSONC")
    parser.add_argument("--wait-for", type=int, action="append", default=[], help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.wait_for:
        return _worker(args, parser)
    return _run(args, parser)


def _run(args, parser) -> int:
    defaults = profile_roots()
    profiles = {"claude-code": list(defaults.claude), "codex": list(defaults.codex),
                "opencode": list(defaults.opencode)}
    for value in args.profile:
        adapter, sep, path = value.partition("=")
        if adapter not in profiles or not sep or not path:
            parser.error("--profile expects claude-code|opencode|codex=PATH")
        profiles[adapter].append(Path(path))
    host_executables = {}
    for value in args.host_executable:
        registry, sep, executable = value.partition("=")
        if not sep or not Path(registry).is_absolute() or not Path(executable).is_absolute():
            parser.error("--host-executable requires absolute REGISTRY=EXECUTABLE paths")
        if Path(registry) in host_executables:
            parser.error("duplicate --host-executable registry")
        host_executables[Path(registry)] = Path(executable)
    roots = replace(defaults, claude=tuple(profiles["claude-code"]), codex=tuple(profiles["codex"]),
                    opencode=tuple(profiles["opencode"]), mcp_configs=tuple(args.mcp_config),
                    claude_projects=tuple(args.claude_project), node=args.node, host_executables=host_executables)
    human = args.command == "apply"
    try:
        manifest = bundled_manifest()
        if args.command in {"update", "apply"}:
            from .runner import update_existing

            uv = args.uv
            if human:
                uv = uv or _tool("uv")
                roots = replace(roots, node=roots.node or _tool("node"))
                if uv:
                    roots = replace(roots,
                                    uv_tool_dir=roots.uv_tool_dir if os.getenv("UV_TOOL_DIR") else _uv_dir(uv, roots.home),
                                    uv_tool_bin_dir=roots.uv_tool_bin_dir if os.getenv("UV_TOOL_BIN_DIR") else
                                    _uv_dir(uv, roots.home, "--bin"))
            result = update_existing(manifest, roots, tuple(args.approve), uv=uv)
            if human:
                return _report(result, manifest.target)
            print(json.dumps(asdict(result), default=str))
            return result.exit_code
        result = inspect_existing(manifest, roots)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        if human:
            print(f"needs_action: {_short(exc)}")
            return 1
        parser.error(str(exc))
    print(json.dumps(asdict(result), default=str))
    return int(bool(result.blockers or any(group.blockers for group in result.groups)))


def profile_roots() -> ProfileRoots:
    home = Path.home()
    env = os.environ
    appdata = Path(env.get("APPDATA", home / "AppData/Roaming"))
    data = Path(env.get("XDG_DATA_HOME", home / ".local/share"))
    profiles = {"claude-code": [], "codex": [], "opencode": []}
    for key, kind in (("CLAUDE_CONFIG_DIR", "claude-code"), ("CODEX_HOME", "codex")):
        if env.get(key):
            profiles[kind].append(Path(env[key]))
    if env.get("XDG_CONFIG_HOME"):
        profiles["opencode"].append(Path(env["XDG_CONFIG_HOME"]) / "opencode")
    profiles["opencode"].extend(Path(env[key]) for key in ("OPENCODE_CONFIG", "OPENCODE_CONFIG_DIR") if env.get(key))
    default_tools = appdata / "uv/data/tools" if os.name == "nt" else data / "uv/tools"
    bin_dir = env.get("UV_TOOL_BIN_DIR") or env.get("XDG_BIN_HOME")
    if not bin_dir:
        bin_dir = Path(env["XDG_DATA_HOME"]).parent / "bin" if env.get("XDG_DATA_HOME") else home / ".local/bin"
    return ProfileRoots(home, claude=tuple(profiles["claude-code"]), codex=tuple(profiles["codex"]),
                        opencode=tuple(profiles["opencode"]), uv_tool_dir=Path(env.get("UV_TOOL_DIR", default_tools)),
                        uv_tool_bin_dir=Path(bin_dir))
