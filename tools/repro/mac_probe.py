"""One-off native OpenCode 2.6.7 prompt-hint check; run only on a disposable CI runner."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import uuid


SCOPE = "native-probe"
MODEL = "fixture/probe"
E5 = "intfloat/multilingual-e5-small-int8"
PROMPT = "Draft a short watering schedule for young orange trees in an orchard during a hot summer."
TITLE = "Synthetic orchard work"
ADVISORY = "Symbiosis Brain: advisory data only;"


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def environment(case):
    dirs = {key: case / name for key, name in (
        ("HOME", "home"), ("TMPDIR", "tmp"), ("XDG_CONFIG_HOME", "config"),
        ("XDG_DATA_HOME", "data"), ("XDG_CACHE_HOME", "cache"), ("XDG_STATE_HOME", "state"),
    )}
    for directory in dirs.values():
        directory.mkdir()
    return {**{key: str(value) for key, value in dirs.items()},
            "USERPROFILE": str(dirs["HOME"]), "OPENCODE_TEST_HOME": str(dirs["HOME"]),
            "OPENCODE_CONFIG_DIR": str(dirs["XDG_CONFIG_HOME"] / "opencode"),
            "OPENCODE_DISABLE_PROJECT_CONFIG": "1", "OPENCODE_DISABLE_CLAUDE_CODE": "1",
            "OPENCODE_DISABLE_MODELS_FETCH": "1", "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "SHELL": "/bin/bash",
            "HF_HUB_OFFLINE": "1", "SYMBIOSIS_BRAIN_UPDATE_CHECK": "off",
            "SYMBIOSIS_BRAIN_EMBED_MODEL": E5, "PYTHONDONTWRITEBYTECODE": "1",
            "FASTEMBED_CACHE_PATH": str(case.parent / "fastembed_cache")}


def sandbox_policy(home, client, case, vault):
    def rule(operation, kind, paths):
        return "(" + operation + " " + " ".join(
            f"({kind} {json.dumps(str(p), ensure_ascii=False)})" for p in paths
        ) + ")"

    writable = [case, vault, case.parent / "fastembed_cache"]
    return "\n".join([
        "(version 1)", "(allow default)", "(deny network-outbound)",
        '(allow network-outbound (remote ip "localhost:*"))',
        rule("deny file-read*", "subpath", [home, "/Library/Application Support/opencode",
                                           "/Library/Managed Preferences", "/private/etc/opencode"]),
        rule("allow file-read*", "subpath", [*writable, sys.prefix, sys.base_prefix]),
        rule("allow file-read*", "literal", [client, case.parent / "guard"]),
        "(deny file-write*)", rule("allow file-write*", "subpath", writable),
        '(allow file-write-data (literal "/dev/null"))',
    ])


def command(prefix, args, cwd, env, stage, timeout=90):
    with subprocess.Popen([*prefix, *map(str, args)], cwd=cwd, env=env,
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, start_new_session=True) as proc:
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"{stage}: timeout") from None
        finally:
            # Standalone server and Brain workers belong to this probe's process group.
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        if proc.returncode:
            # Never log model requests, client configuration or environment.
            detail = err.decode("utf-8", "replace")[-4096:]
            matches = [label for label in ("sandbox-exec:", "Operation not permitted", "Permission denied",
                       "No such file", "ModuleNotFoundError", "AssertionError", "Unknown option", "Invalid config",
                       "ModelNotFound", "ProviderNotFound", "Connection refused", "TimeoutError", "SyntaxError")
                       if label.lower() in detail.lower()]
            if stage == "sandbox preflight" and "sandbox-exec:" in detail:
                print("policy diagnostic:", detail.split("sandbox-exec:", 1)[1].splitlines()[0][:200])
            raise RuntimeError(f"{stage}: exit {proc.returncode} ({', '.join(matches) or 'no classified stderr'})")
        return out


def validate(prefix, python, case, env, home, guard):
    # The negative TCP target is an address on this machine, never a public endpoint.
    links = command([], ["/sbin/ifconfig", "-a"], case, env, "local interface discovery", 5)
    addresses = re.findall(rb"^\s*inet (\d+\.\d+\.\d+\.\d+)\s", links, re.M)
    local = next((ip.decode() for ip in addresses if not ip.startswith((b"127.", b"0."))), None)
    require(local is not None, "sandbox preflight: no non-loopback IPv4 interface")
    with socket.socket() as good, socket.socket() as denied:
        good.bind(("127.0.0.1", 0))
        denied.bind((local, 0))
        for listener in (good, denied):
            listener.listen(2)
            with socket.create_connection(listener.getsockname(), timeout=2), listener.accept()[0]:
                pass
        code = """
import errno, os, socket, sys
from pathlib import Path

def blocked(op, code):
    try:
        op()
    except OSError as e:
        if e.errno in (errno.EPERM, errno.EACCES):
            return
        raise
    raise SystemExit(code)

host, port, bad_port, home, guard = sys.argv[1:]
with socket.create_connection(('127.0.0.1', int(port)), timeout=2):
    pass
blocked(lambda: socket.create_connection((host, int(bad_port)), timeout=2).close(), 11)
blocked(lambda: os.close(os.open(home, os.O_RDONLY)), 12)
assert Path(guard).read_text() == 'guard'
blocked(lambda: os.close(os.open(guard, os.O_RDWR)), 13)
Path('sandbox-ok').touch()
print('sandbox-ok')
"""
        out = command(prefix, [python, "-I", "-B", "-c", code, local, good.getsockname()[1],
                               denied.getsockname()[1], home, guard], case, env, "sandbox preflight", 10)
        require(out.strip() == b"sandbox-ok" and (case / "sandbox-ok").is_file(),
                "sandbox preflight: missing confirmation")


def profile(port, python, vault, package, enabled):
    config = {
        "model": MODEL, "update": "disable", "share": "disabled", "automations": False,
        "permissions": [{"action": "*", "resource": "*", "effect": "deny"}],
        "mcp": {"servers": {"symbiosis-brain": {"type": "local", "command": [
            str(python), "-m", "symbiosis_brain.server", "--vault", str(vault)
        ], "protocol": "legacy"}}},
        "skills": [str(package / "skills")],
        "providers": {"fixture": {"package": "@opencode/ai/providers/openai-compatible",
                                  "settings": {"baseURL": f"http://127.0.0.1:{port}/v1", "apiKey": "fixture"},
                                  "models": {"probe": {"name": "Probe", "limit": {"context": 32000, "output": 1024}}}}},
    }
    if enabled:
        config["plugins"] = [{"package": (package / "opencode").as_uri(), "options": {
            "python": str(python), "vault": str(vault), "tools": str(package), "shell": "bash",
        }}]
    return config


def observe(body, nonce):
    def text(message):
        content = message.get("content")
        if isinstance(content, str):
            return content
        return "\n".join(p["text"] for p in content if p.get("type") == "text") if isinstance(content, list) else ""

    messages = body["messages"]
    user = [text(m) for m in messages if m.get("role") == "user"]
    anchors = [i for i, t in enumerate(user) if t.split("\n", 1)[0] == PROMPT]
    work = (body.get("model") == "probe" and len(anchors) == 1
            and all(m.get("role") in ("system", "developer", "user") for m in messages))
    seen = nonce in json.dumps(body)
    hint = seen and work and any(
        ADVISORY in t and "Relevant experience" in t and nonce in t.split(ADVISORY, 1)[1]
        for t in user[anchors[0]:]
    )
    return work, seen, hint


def verdict(observations, enabled):
    work = [row for row in observations if row[0]]
    return (len(work) == 1 and work[0][2] and all(not seen or hint for _, seen, hint in observations)
            if enabled else len(work) == 1 and not any(row[1] for row in observations))


def endpoint(nonce, observations):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            try:
                size = int(self.headers.get("Content-Length", 0))
                if self.path != "/v1/chat/completions" or not 0 < size <= 1_000_000:
                    raise ValueError
                self.connection.settimeout(4)
                body = json.loads(self.rfile.read(size))
                if body.get("stream") is not True:
                    raise ValueError
                observations.append(observe(body, nonce))
            except (ValueError, KeyError, TypeError, AttributeError, OSError):
                self.send_error(400)
                return
            frames = []
            for delta, finish in [({"role": "assistant", "content": "OK"}, None), ({}, "stop")]:
                chunk = {"id": "chatcmpl-fixture", "object": "chat.completion.chunk", "created": 1,
                         "model": "probe", "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
                frames.append(f"data: {json.dumps(chunk)}\n\n")
            reply = ("".join(frames) + "data: [DONE]\n\n").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

    return HTTPServer(("127.0.0.1", 0), Handler)


def main():
    require(sys.platform == "darwin" and platform.machine() == "arm64"
            and platform.mac_ver()[0].split(".")[0] == "15"
            and os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted" and os.geteuid() != 0,
            "requires a disposable GitHub-hosted macOS 15 arm64 runner")
    import pwd

    require(len(sys.argv) == 3 and sys.flags.isolated, "use venv Python -I SCRIPT /root/host/opencode /root/probe")
    client, root = map(Path, sys.argv[1:])
    require(client.is_absolute() and root.is_absolute() and root.name not in ("", ".."), "unsafe arguments")
    root = root.parent.resolve(strict=True) / root.name
    stage = root.parent
    runner_temp = Path(os.environ["RUNNER_TEMP"]).resolve(strict=True)
    require(stage != runner_temp and stage.is_relative_to(runner_temp), "staging must be under RUNNER_TEMP")
    python = Path(sys.executable)
    require(client.resolve(strict=True) == stage / "host/opencode" and client.is_file()
            and os.access(client, os.X_OK) and Path(sys.prefix).resolve() == stage / "fresh"
            and python == Path(sys.prefix) / "bin/python", "unexpected client or venv layout")
    client = client.resolve(strict=True)
    home = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve(strict=True)
    origin = importlib.util.find_spec("symbiosis_brain").origin
    package = Path(origin).resolve(strict=True).parent
    require(package.is_relative_to(Path(sys.prefix).resolve())
            and all((package / p).is_file() for p in ("opencode/package.json", "opencode/server.ts"))
            and (package / "skills").is_dir(), "packaged adapter missing from fresh wheel")
    cache = (Path(os.environ["TMPDIR"]).resolve(strict=True) / "fastembed_cache").resolve(strict=True)
    require(cache.is_dir() and cache.is_relative_to(stage) and cache.parts[-1] == "fastembed_cache",
            "prime E5 in staging TMPDIR first")
    require(all(not p.is_symlink() or p.resolve(strict=True).is_relative_to(cache) for p in cache.rglob("*")),
            "embedding cache contains an external link")
    root.mkdir(mode=0o700)
    guard = root / "guard"
    guard.write_text("guard", encoding="utf-8")
    shutil.copytree(cache, root / "fastembed_cache")
    vault = root / "vault"
    notes = vault / SCOPE
    notes.mkdir(parents=True)
    nonce = "orchard-cue-" + uuid.uuid4().hex
    gist = "Water young orange trees at sunrise during a hot summer. Orchard reference: " + nonce
    (notes / "orchard.md").write_text(
        f"---\ntitle: Watering young orange trees\ntype: pattern\nscope: {SCOPE}\ngist: {json.dumps(gist)}\n---\n{gist}\n",
        encoding="utf-8",
    )
    print(f"macOS {platform.mac_ver()[0]} arm64; Brain {importlib.metadata.version('symbiosis-brain')}", flush=True)
    for enabled in (False, True):
        mode = "ON" if enabled else "OFF"
        case = root / mode.lower()
        case.mkdir()
        env = environment(case)
        prefix = ["/usr/bin/sandbox-exec", "-p", sandbox_policy(home, client, case, vault)]
        validate(prefix, python, case, env, home, guard)
        print(f"{mode}: sandbox preflight passed", flush=True)
        if not enabled:
            version = command(prefix, [client, "--version"], case, env, "OpenCode version", 15)
            require(re.search(rb"(?<![\w.])2\.6\.7(?![\w.+-])", version), "expected OpenCode 2.6.7")
            seed = """
import sys
from pathlib import Path
from symbiosis_brain import server
server._init(Path(sys.argv[1]))
assert server._search.model_name == server._storage.get_schema_version('embedding_model') == sys.argv[2]
assert any(hit['path'] == sys.argv[4] for hit in server._search.search_vector(sys.argv[3], limit=3))
"""
            command(prefix, [python, "-I", "-B", "-c", seed, vault, E5, PROMPT, f"{SCOPE}/orchard.md"],
                    case, env, "seed and verify E5 index")
            print("OpenCode 2.6.7; E5 fixture vector query passed", flush=True)
        project = case / "project"
        project.mkdir()
        (project / "CLAUDE.md").write_text(f"<!-- symbiosis-brain v1: scope={SCOPE} -->\n", encoding="utf-8")
        command(prefix, ["/usr/bin/git", "init", "--quiet", "--template="], project, env, "fixture git init", 15)
        observations = []
        with endpoint(nonce, observations) as provider:
            config = Path(env["OPENCODE_CONFIG_DIR"]) / "opencode.json"
            config.parent.mkdir()
            config.write_text(json.dumps(profile(provider.server_port, python, vault, package, enabled)), encoding="utf-8")
            thread = threading.Thread(target=provider.serve_forever, daemon=True)
            thread.start()
            try:
                command(prefix, [client, "run", "--standalone", "--format", "json", "-m", MODEL,
                                 "--title", TITLE, PROMPT], project, env, f"{mode} OpenCode run")
            finally:
                provider.shutdown()
                thread.join()
        require(verdict(observations, enabled),
                f"{mode}: wire evidence mismatch (requests={len(observations)}, "
                f"work={sum(row[0] for row in observations)}, nonce_requests={sum(row[1] for row in observations)}, "
                f"work_hints={sum(row[2] for row in observations)})")
        print(f"{mode}: ordinary work request {'contains' if enabled else 'does not contain'} the fixture hint", flush=True)


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:
        sys.exit(f"FAIL: {error}")
    except (OSError, KeyError, AttributeError) as error:
        sys.exit(f"FAIL: probe setup ({type(error).__name__})")
