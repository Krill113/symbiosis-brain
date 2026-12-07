"""Local Phase B first-hop smoke. No network, host activation, or user profile."""

import argparse
import ctypes
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path
from unittest.mock import patch


def run(cmd, env, cwd):
    p = subprocess.run([str(x) for x in cmd], env=env, cwd=cwd, capture_output=True, encoding="utf-8")
    if p.returncode:
        raise RuntimeError(f"{Path(cmd[0]).name} exited {p.returncode}: {p.stderr[-2200:]}")
    return p.stdout


def snapshot(path):
    return {p.relative_to(path).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in path.rglob("*") if p.is_file()}


def smoke(args, root):
    sys.path.insert(0, str(args.helper))
    from symbiosis_brain.update import inventory, runner

    m = inventory.bundled_manifest()
    assert hashlib.sha256(args.old_wheel.read_bytes()).hexdigest() == m.old_wheel_sha256
    env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "COMSPEC") if k in os.environ}
    for key, rel in dict(HOME="home", USERPROFILE="home", APPDATA="app", LOCALAPPDATA="local", TEMP="tmp", TMP="tmp",
                         TMPDIR="tmp", XDG_CONFIG_HOME="config", XDG_CACHE_HOME="cache", XDG_DATA_HOME="data",
                         UV_TOOL_DIR="tools", UV_TOOL_BIN_DIR="bin").items():
        path = root / rel
        path.mkdir(exist_ok=True)
        env[key] = str(path)
    env.update(UV_CACHE_DIR=str(args.cache), PIP_CONFIG_FILE=os.devnull, PIP_DISABLE_PIP_VERSION_CHECK="1")
    home = Path(env["HOME"])
    tools = Path(env["UV_TOOL_DIR"])
    bin_dir = Path(env["UV_TOOL_BIN_DIR"])
    vault = root / "vault"
    vault.mkdir()
    (vault / "sentinel.md").write_bytes(b"synthetic untouched note\n")
    profile = home / ".claude"
    profile.mkdir()
    cmd_name = "symbiosis-brain.exe" if os.name == "nt" else "symbiosis-brain"
    python_name = "Scripts/python.exe" if os.name == "nt" else "bin/python"
    if args.manager == "uv":
        prefix = tools / "symbiosis-brain"
        run([args.uv, "--no-config", "tool", "install", "--offline", "--python", args.python,
             "--no-python-downloads", "--default-index", "https://pypi.org/simple", "symbiosis-brain==0.7.4"], env, root)
        exe = bin_dir / cmd_name
    else:
        prefix = root / "pip-target"
        run([args.python, "-I", "-m", "venv", prefix], env, root)
        # Seed the full dependency closure from the offline uv cache, then let
        # real pip own the exact official 0.7.4 package in that dedicated venv.
        run([args.uv, "--no-config", "pip", "install", "--offline", "--python", prefix / python_name,
             args.old_wheel], env, root)
        run([prefix / python_name, "-I", "-m", "pip", "--isolated", "install", "--force-reinstall",
             "--no-index", "--no-deps", "--no-compile", "--find-links", args.old_wheel.parent, "symbiosis-brain==0.7.4"], env, root)
        exe = (prefix / python_name).with_name(cmd_name)
    cfg = home / ".claude.json"
    cfg.write_text(json.dumps({"mcpServers": {"symbiosis-brain": {"command": "symbiosis-brain",
                            "args": ["serve", "--vault", str(vault)]}}}), encoding="utf-8")
    # Synthetic host has its own explicit PATH. Resolve and invoke there, not
    # in the updater shell. Native Claude process evidence is a separate check.
    host_env = {**env, "PATH": str(exe.parent), "PATHEXT": ".EXE"}
    evidence = run([args.python, "-I", "-c", "import os, shutil, subprocess; "
                    "p = shutil.which('symbiosis-brain'); assert p; "
                    "assert subprocess.check_output([p, '--version']).strip() == b'symbiosis-brain 0.7.4'; "
                    "print(os.path.abspath(p))"], host_env, root).strip()
    assert Path(evidence) == exe
    settings = profile / "settings.json"
    settings.write_text('{"unrelated": true}', encoding="utf-8")
    roots = inventory.ProfileRoots(home=home, uv_tool_dir=tools, uv_tool_bin_dir=bin_dir)
    unproved = inventory.inspect_existing(m, roots)
    assert any(i.code == "host-executable-unverified" for g in unproved.groups for i in g.blockers)
    from dataclasses import replace

    profile_codex = root / "codex"
    profile_codex.mkdir()
    prefix_python = prefix / python_name
    data = run([prefix_python, "-I", "-c", "import symbiosis_brain; print(symbiosis_brain.__file__)"], env, root)
    package = Path(data.strip()).parent
    (profile_codex / "config.toml").write_text('[mcp_servers.symbiosis-brain]\ncommand = '
        + json.dumps(str(exe)) + '\nargs = ' + json.dumps(["serve", "--vault", str(vault)]) + '\n', encoding="utf-8")
    hooks = json.loads(run([exe, "codex-hooks", "--executable", exe, "--vault", vault], env, root))
    hooks["hooks"]["Stop"].append({"hooks": [{"type": "command", "command": "foreign-not-executed"}]})
    codex_hooks = profile_codex / "hooks.json"
    codex_hooks.write_text(json.dumps(hooks), encoding="utf-8")
    import shutil

    shutil.copytree(package / "skills", profile_codex / "skills")
    profile_oc = root / "oc"
    profile_oc.mkdir()
    (profile_oc / "opencode.jsonc").write_text('// foreign comment\n{"theme":"foreign"}\n', encoding="utf-8")
    run([exe, "setup", "opencode", "--vault", vault, "--config-dir", profile_oc, "--node", args.node], env, root)
    codex_before, oc_before = snapshot(profile_codex), snapshot(profile_oc)
    roots = replace(roots, host_executables={cfg: Path(evidence)}, codex=(profile_codex,),
                    opencode=(profile_oc,), node=args.node)
    inspected = inventory.inspect_existing(m, roots)
    g, = inspected.groups
    runtime, = g.runtimes
    assert runtime.version == "0.7.4", inspected
    assert runtime.prefix == prefix.resolve()
    profile_before = cfg.read_bytes()
    vault_before = snapshot(vault)
    calls = []
    original_uv_receipt = inventory._uv_receipt
    fixture_directive = args.candidate_wheel.parent.as_uri()

    def fixture_receipt(raw, *rest):
        # uv persists the fixture source in its real receipt. Only the exact
        # synthetic path and only the candidate pin may cross this test seam.
        options = tomllib.loads(raw.decode()).get("tool", {}).get("options", {})
        if "find-links" in options:
            if options["find-links"] != [fixture_directive] or b'==0.7.5' not in raw or rest[0] != prefix:
                raise ValueError("unexpected test transport receipt")
            lines = raw.splitlines(keepends=True)
            raw = b"".join(line for line in lines if not line.startswith(b"find-links = "))
        return original_uv_receipt(raw, *rest)

    def transport(command, clean, cwd):
        assert Path(cwd).is_relative_to(root) and Path(clean["HOME"]) == home
        assert clean["UV_TOOL_DIR"] == str(tools) and clean["UV_TOOL_BIN_DIR"] == str(bin_dir)
        assert command[-2:] == ("https://pypi.org/simple", "symbiosis-brain==0.7.5")
        calls.append(command[0])
        clean = {**clean, "UV_CACHE_DIR": str(args.cache)}
        if args.manager == "uv":
            assert command[1:4] == ("--no-config", "tool", "install")
            local = (*command[:-1], "--offline", "--find-links", str(args.candidate_wheel.parent), command[-1])
        else:
            assert command[1:6] == ("-I", "-m", "pip", "--isolated", "install")
            local = (*command[:-2], "https://pypi.org/simple", "--no-index", "--no-deps", "--find-links",
                     str(args.candidate_wheel.parent), command[-1])
        return runner._manager(local, clean, cwd)

    with patch.object(inventory, "_uv_receipt", side_effect=fixture_receipt):
        approvals = ()
        if runtime.pinned:
            blocked = runner.update_existing(m, roots, uv=args.uv, manager=transport)
            assert blocked.groups[0].state == "needs_action" and not calls
            approvals = tuple(a.id for a in blocked.groups[0].approvals)
            assert len(approvals) == 1
        if os.name == "nt":
            # Keep a synthetic executable open denying DELETE sharing. Do not start a host.
            k = ctypes.WinDLL("kernel32", use_last_error=True)
            k.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                                      ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
            k.CreateFileW.restype = ctypes.c_void_p
            k.CloseHandle.argtypes = [ctypes.c_void_p]
            handle = k.CreateFileW(str(exe), 0x80000000, 0x1, None, 3, 0, None)
            assert handle != ctypes.c_void_p(-1).value
            try:
                before = (snapshot(prefix), snapshot(profile), cfg.read_bytes(), snapshot(vault))
                blocked = runner.update_existing(m, roots, approvals, uv=args.uv, manager=transport)
                assert blocked.groups[0].step == "close-before-rerun", blocked
                assert not calls and before == (snapshot(prefix), snapshot(profile), cfg.read_bytes(), snapshot(vault))
                print(f"{args.manager}: Windows blocking lock ->zero manager calls; fixture bytes unchanged")
            finally:
                k.CloseHandle(handle)
        result = runner.update_existing(m, roots, approvals, uv=args.uv, manager=transport)
        assert not result.exit_code and result.groups[0].state == "installed", result
        assert len(calls) == 1
        clients = result.groups[0].clients
        assert {client.adapter for client in clients} == {"claude-code", "codex", "opencode"}
        assert all(client.version == "0.7.5" and client.restart_required for client in clients)
        repeat = runner.update_existing(m, roots, uv=args.uv, manager=transport)
        assert repeat.groups[0].state == "no_change" and len(calls) == 1, repeat
        assert cfg.read_bytes() == profile_before and snapshot(vault) == vault_before
        assert json.loads(settings.read_bytes())["unrelated"] is True
        assert (profile / "hooks/brain-session-start.sh").is_file()
        live_metadata = run([prefix / python_name, "-I", "-c",
             "from importlib.metadata import version; import symbiosis_brain; print(version('symbiosis-brain'), symbiosis_brain.__version__)"], env, root)
        assert live_metadata.strip() == "0.7.5 0.7.5", live_metadata
        for name in m.adapter_files["codex"]:
            if name.startswith("skills/") and m.sources[name].old != m.sources[name].target:
                expected = m.sources[name].target
                assert hashlib.sha256((profile_codex / name).read_bytes().replace(b"\r\n", b"\n")).hexdigest() == expected
                codex_before[name] = hashlib.sha256((profile_codex / name).read_bytes()).hexdigest()
        assert codex_before == snapshot(profile_codex) and oc_before == snapshot(profile_oc)
        print(f"{args.manager}: 0.7.4 -> 0.7.5; Claude bare/Codex/OpenCode installed, restart_required; repeat no_change")
        print(f"{args.manager}: vault, bindings, Codex foreign hook and real OpenCode receipt/config unchanged")
        entry = package / "entry_cli.py"
        assert entry.is_file()
        entry.unlink()  # Negative case, only in this throwaway installation.
        broken = runner.update_existing(m, roots, uv=args.uv, manager=transport)
        assert broken.exit_code and len(calls) == 1, broken
        assert any("installed CLI --version not verified" in d for g in broken.groups for d in g.detail), broken
        print(f"{args.manager}: missing entry_cli.py -> needs_action without a manager call")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for option in ("old-wheel", "candidate-wheel", "helper", "cache", "uv", "python", "node"):
        p.add_argument("--" + option, type=Path, required=True)
    p.add_argument("--manager", choices=("uv", "pip"), required=True)
    args = p.parse_args()
    for key in ("old_wheel", "candidate_wheel", "helper", "cache", "uv", "python", "node"):
        setattr(args, key, getattr(args, key).resolve(strict=True))
    with tempfile.TemporaryDirectory(prefix="sb-b-") as name:
        smoke(args, Path(name).resolve())


if __name__ == "__main__":
    main()
