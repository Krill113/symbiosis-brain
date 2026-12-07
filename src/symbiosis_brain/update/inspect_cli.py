"""Release-pinned first-hop inspect and update commands."""

import argparse
import json
import os
from dataclasses import asdict, replace
from pathlib import Path

from .inventory import ProfileRoots, bundled_manifest, inspect_existing


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["inspect", "update"])
    parser.add_argument("--uv", type=Path, help="verified absolute uv executable")
    parser.add_argument("--approve", action="append", default=[], metavar="ID")
    parser.add_argument("--host-executable", action="append", default=[], metavar="REGISTRY=EXECUTABLE",
                        help="actual executable independently confirmed in the client host, not on this shell's PATH")
    parser.add_argument("--json", action="store_true", help="emit machine-readable inventory (the default)")
    parser.add_argument("--profile", action="append", default=[], metavar="ADAPTER=PATH")
    parser.add_argument("--claude-project", action="append", type=Path, default=[])
    parser.add_argument("--mcp-config", action="append", type=Path, default=[])
    parser.add_argument("--node", type=Path, help="trusted absolute Node executable for OpenCode JSONC")
    args = parser.parse_args(argv)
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
    try:
        manifest = bundled_manifest()
        if args.command == "update":
            from .runner import update_existing

            result = update_existing(manifest, roots, tuple(args.approve), uv=args.uv)
            print(json.dumps(asdict(result), default=str))
            return result.exit_code
        result = inspect_existing(manifest, roots)
    except (OSError, ValueError, RuntimeError) as exc:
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
