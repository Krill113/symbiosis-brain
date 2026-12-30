"""Read-only first-hop discovery. Never import or launch a discovered runtime."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import tomllib
from io import BytesIO
from zipfile import BadZipFile, ZipFile
from dataclasses import dataclass, field, replace
from importlib.resources import files
from pathlib import Path, PurePosixPath
from typing import Mapping

from symbiosis_brain import install_lib
from symbiosis_brain.adapters.codex.hook_template import render_hook_template

_NAME = "symbiosis-brain"
_PORTABLE_SERVER = "from symbiosis_brain.install_cli import main; main()"
_ADAPTERS = ("claude-code", "opencode", "codex", "mcp")
_OWNER = "symbiosis-brain-opencode-v1:"
_PARSER = "opencode/node_modules/jsonc-parser/lib/umd"
_MAX_BYTES = 16 * 1024 * 1024
_HASH = re.compile(r"[a-f0-9]{64}")
_VERSION = re.compile(r"\d+\.\d+\.\d+")


@dataclass(frozen=True)
class Source:
    old: str | None
    target: str


@dataclass(frozen=True)
class Manifest:
    starting_version: str
    target: str
    guide_url: str
    layouts: tuple[str, ...]
    old_wheel_sha256: str
    sources: dict[str, Source]
    adapter_files: dict[str, tuple[str, ...]]
    verification: dict[str, tuple[str, ...]]


@dataclass(frozen=True)
class ProfileRoots:
    home: Path
    claude: tuple[Path, ...] = ()
    opencode: tuple[Path, ...] = ()
    codex: tuple[Path, ...] = ()
    mcp_configs: tuple[Path, ...] = ()
    claude_projects: tuple[Path, ...] = ()
    uv_tool_dir: Path | None = None
    uv_tool_bin_dir: Path | None = None
    host_executables: Mapping[Path, Path] = field(default_factory=dict)
    node: Path | None = None


@dataclass(frozen=True)
class Issue:
    code: str
    path: Path
    detail: str = ""


@dataclass(frozen=True)
class Runtime:
    prefix: Path
    python: Path
    base_python: Path
    python_version: str
    package: Path
    version: str
    layout: str
    pinned: bool = False


@dataclass(frozen=True)
class Resource:
    path: Path
    physical: Path
    state: str
    source: str | None = None
    observed_sha256: str | None = None
    old_sha256: str | None = None
    target_sha256: str | None = None


@dataclass
class Connection:
    adapter: str
    profile: Path
    source: Path
    name: str = _NAME
    argv: tuple[str, ...] = ()
    executable: Path | None = None
    vault: Path | None = None
    runtime: Runtime | None = None
    disposition: str = "blocked"
    project_roots: tuple[str | Path, ...] = ()
    resources: list[Resource] = field(default_factory=list)
    blockers: list[Issue] = field(default_factory=list)
    registered_vault: Path | None = None
    opencode_repair: bool = False
    hook_runtime_only: bool = False
    opencode_receipt_refresh: bool = False
    opencode_python: tuple = ()  # Registration evidence only, not updater ownership.


@dataclass(frozen=True)
class Group:
    runtimes: tuple[Runtime, ...]
    connections: tuple[Connection, ...]
    resources: tuple[Resource, ...]
    blockers: tuple[Issue, ...]


@dataclass(frozen=True)
class Inventory:
    groups: tuple[Group, ...]
    inspected: tuple[Path, ...]
    # These issues lack enough identity to exclude a dependency on *any* group.
    blockers: tuple[Issue, ...]


def _mapping(value: object) -> dict:
    if not isinstance(value, dict):
        raise ValueError("expected a mapping")
    return value


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate key")
    return obj


def _json(raw: bytes | str) -> dict:
    def reject_constant(value: str):
        raise ValueError(f"not a JSON number: {value}")

    return _mapping(json.loads(raw, object_pairs_hook=_unique_pairs, parse_constant=reject_constant))


def _strings(value: object) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(s, str) and s and "\0" not in s for s in value):
        raise ValueError("expected strings")
    return tuple(value)


def _abs(value: object) -> Path:
    if not isinstance(value, (str, Path)) or "\0" in str(value):
        raise ValueError("expected an absolute path")
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts or (os.name == "nt" and any(":" in p for p in path.parts[1:])):
        raise ValueError("expected an absolute, traversal-free path")
    return path


def _hash(value: object) -> str:
    if not isinstance(value, str) or not _HASH.fullmatch(value):
        raise ValueError("invalid SHA-256")
    return value


def load_manifest(path: Path) -> Manifest:
    return _parse_manifest(path.read_bytes())


def bundled_manifest() -> Manifest:
    return _parse_manifest(files("symbiosis_brain").joinpath("data", "update-v0.8.2.json").read_bytes())



def _receipt_release(m: Manifest) -> bool:
    return (m.starting_version, m.target) in {("0.8.0", "0.8.1"), ("0.8.1", "0.8.2")}


def _verify_receipt_release(m: Manifest) -> None:
    official = bundled_manifest()
    if m.target == "0.8.1" and official.target != m.target:
        official = _parse_manifest(files("symbiosis_brain").joinpath("data", "update-v0.8.1.json").read_bytes())

    def payload(manifest):
        return {p: manifest.sources[p] for p in manifest.adapter_files["opencode"] if p.startswith("opencode/")}

    sources = payload(m)
    server, tui = (sources.get(p) for p in ("opencode/server.ts", "opencode/tui.tsx"))
    if (sources != payload(official) or server is None or tui is None or not server.old or not tui.old
            or (server.old != server.target) != (m.target == "0.8.1") or tui.old != tui.target):
        raise ValueError("OpenCode receipt requires the verified release payload")


def _parse_manifest(raw: bytes) -> Manifest:
    data = _json(raw)
    try:
        start, target = data["starting_version"], data["target"]
        guide = data["guide_url"]
        layouts = _strings(data["layouts"])
        adapters = _mapping(data["adapters"])
        if (type(data["schema"]) is not int or data["schema"] != 1 or data["migrations"] != []
                or set(layouts) != {"uv-tool", "pip-venv"} or set(adapters) != set(_ADAPTERS)
                or not all(isinstance(v, str) and _VERSION.fullmatch(v) for v in (start, target))
                or tuple(map(int, start.split("."))) >= tuple(map(int, target.split(".")))
                or guide != f"https://github.com/Krill113/symbiosis-brain/blob/v{target}/docs/updating-brain.md"):
            raise ValueError("unsupported manifest")
        sources = {}
        for name, pair in _mapping(data["sources"]).items():
            parts = PurePosixPath(name).parts
            if (not parts or parts[0] not in {"skills", "hooks", "commands", "templates", "opencode"}
                    or not all(re.fullmatch(r"[\w.-]+", p, re.ASCII) and p not in {".", ".."} for p in parts)
                    or PurePosixPath(name).as_posix() != name or len(parts) < 2):
                raise ValueError("invalid managed source path")
            old = _mapping(pair)["old"]
            sources[name] = Source(_hash(old) if old is not None else None, _hash(pair["target"]))
        adapter_files = {a: _strings(_mapping(v)["files"]) for a, v in adapters.items()}
        verification = {a: _strings(v["verify"]) for a, v in adapters.items()}
        if (not sources or set(sources) != set().union(*adapter_files.values()) or adapter_files["mcp"]
                or any("binding" not in checks for checks in verification.values())):
            raise ValueError("inconsistent managed sources or verification")
        return Manifest(start, target, guide, layouts, _hash(data["old_wheel_sha256"]), sources,
                        adapter_files, verification)
    except (KeyError, TypeError) as exc:
        raise ValueError("incomplete manifest") from exc


def _lstat(path: Path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def _linked(st) -> bool:
    return (stat.S_ISLNK(st.st_mode)
            or bool(getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT))


def _first_link(path: Path) -> Path | None:
    for component in (*reversed(path.parents), path):
        st = _lstat(component)
        if st is not None and _linked(st):
            return component
    return None


def _read(path: Path) -> bytes:
    if _first_link(path) is not None:
        raise ValueError("refusing to read through a link")
    st = path.stat()
    if not stat.S_ISREG(st.st_mode) or st.st_size > _MAX_BYTES:
        raise ValueError("expected a bounded regular file")
    with path.open("rb") as f:
        data = f.read(_MAX_BYTES + 1)
    if len(data) > _MAX_BYTES:
        raise ValueError("file exceeds inspection limit")
    return data


def _optional(path: Path) -> bytes | None:
    try:
        return _read(path)
    except FileNotFoundError:
        return None


def _object(path: Path) -> dict:
    raw = _optional(path)
    return {} if raw is None else _json(raw)


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _parser_files() -> dict[str, str]:
    # Only the parser, not the editor/formatter or any discovered package code.
    names = ("impl/parser", "impl/scanner", "impl/string-intern")
    root = files("symbiosis_brain").joinpath(*_PARSER.split("/"))
    if not root.is_dir():  # editable checkout; the wheel and helper ship the same bytes
        root = Path(__file__).resolve().parents[3] / "opencode/dist" / _PARSER.removeprefix("opencode/")
    return {name: root.joinpath(*(name + ".js").split("/")).read_text(encoding="utf-8") for name in names}


_JSONC = r"""
const path = require('node:path').posix;
const data = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const modules = Object.create(null);
function load(id) {
  if (!Object.hasOwn(data.modules, id)) throw Error('unbundled parser module');
  if (!modules[id]) {
    const exports = modules[id] = Object.create(null);
    function local(name) { return load(path.normalize(path.join(path.dirname(id), name))); }
    new Function('module', 'exports', 'require', data.modules[id])({exports}, exports, local);
  }
  return modules[id];
}
const errors = [], root = load('impl/parser').parseTree(data.text, errors, {allowTrailingComma:true});
function noDuplicates(node) {
  if (!node) throw Error('empty JSONC');
  const children = node.children || [];
  if (node.type === 'object' && new Set(children.map(c => c.children[0].value)).size !== children.length)
    throw Error('duplicate key');
  for (const child of children) noDuplicates(child);
}
if (errors.length) throw Error('invalid JSONC');
noDuplicates(root);
process.stdout.write(JSON.stringify(load('impl/parser').getNodeValue(root)));
"""


def _jsonc(raw: bytes, roots: ProfileRoots, profile: Path) -> dict:
    node = roots.node
    if (node is None or not node.is_absolute() or not node.is_file()
            or node.name.lower() not in {"node", "node.exe"}
            or node.resolve().is_relative_to(profile.resolve())):
        raise ValueError("JSONC needs a trusted Node executable supplied to the helper")
    # Inherit no NODE_OPTIONS/NODE_PATH or project cwd. Inputs are data on stdin only.
    env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR") if k in os.environ}
    result = subprocess.run([str(node), "-e", _JSONC],
                            input=json.dumps({"modules": _parser_files(), "text": raw.decode("utf-8-sig")}),
                            capture_output=True, encoding="utf-8", cwd=node.resolve().parent, env=env,
                            timeout=5, check=False)
    if result.returncode:
        raise ValueError("invalid OpenCode JSONC")
    return _json(result.stdout)


def _runtime(manifest: Manifest, roots: ProfileRoots, executable: Path) -> Runtime:
    console_name = _NAME + (".exe" if os.name == "nt" else "")
    uv_prefix = roots.uv_tool_dir / _NAME if roots.uv_tool_dir else None
    shim = (roots.uv_tool_bin_dir / console_name if roots.uv_tool_bin_dir else None)
    uv = uv_prefix is not None and shim == executable
    bindir = "Scripts" if os.name == "nt" else "bin"
    prefix = uv_prefix if uv else executable.parent.parent
    if prefix is None or _first_link(prefix) is not None:
        raise ValueError("runtime prefix unavailable or linked")
    cfg = dict(line.split("=", 1) for line in _read(prefix / "pyvenv.cfg").decode().splitlines() if "=" in line)
    cfg = {k.strip(): v.strip() for k, v in cfg.items()}
    version = cfg.get("version") or cfg.get("version_info", "")
    if not _VERSION.fullmatch(version) or cfg.get("include-system-site-packages", "").lower() != "false":
        raise ValueError("expected a dedicated venv with identifiable Python version")
    minor = ".".join(version.split(".")[:2])
    home = _abs(cfg.get("home"))
    base_python = home / ("python.exe" if os.name == "nt" else f"python{minor}")
    if not base_python.is_file():
        raise ValueError("base interpreter not identified")
    python = prefix / bindir / ("python.exe" if os.name == "nt" else "python")
    if not python.is_file():
        raise ValueError("venv interpreter is missing")
    if executable not in (python, shim):
        if executable != prefix / bindir / console_name:
            raise ValueError("unknown runtime executable")
        _check_launcher(executable, python)
    site = prefix / ("Lib/site-packages" if os.name == "nt" else f"lib/python{minor}/site-packages")
    if _first_link(site) is not None:
        raise ValueError("site-packages is linked")
    infos = list(site.glob("symbiosis_brain-*.dist-info"))
    if len(infos) != 1:
        raise ValueError("distribution metadata absent or ambiguous")
    info = infos[0]
    meta = _read(info / "METADATA").decode()
    pkg_version = info.name.removeprefix("symbiosis_brain-").removesuffix(".dist-info")
    if (f"Name: {_NAME}" not in meta.splitlines() or f"Version: {pkg_version}" not in meta.splitlines()
            or _optional(info / "direct_url.json") is not None):
        raise ValueError("direct URL/editable or unverifiable distribution")
    install = _read(info / "INSTALLER").decode().strip()
    receipt_path = prefix / "uv-receipt.toml"
    receipt = _optional(receipt_path)
    pinned = False
    if receipt is not None:
        if uv_prefix != prefix or install != "uv":
            raise ValueError("uv receipt is not the selected uv tool environment")
        pinned = _uv_receipt(receipt, prefix, executable, shim, python, base_python)
    elif uv or install != "pip" or len(list(site.glob("pip-*.dist-info"))) != 1:
        raise ValueError("not a supported pip venv or uv tool installation")
    return Runtime(prefix.resolve(), python, base_python, version, site / "symbiosis_brain", pkg_version,
                   "uv-tool" if receipt is not None else "pip-venv", pinned)


def _check_launcher(executable: Path, python: Path) -> None:
    raw = _read(executable)
    interpreter = os.fsencode(str(python))
    if os.name == "nt":
        if raw.startswith(b"MZ"):
            try:
                with ZipFile(BytesIO(raw)) as z:
                    info = z.getinfo("__main__.py")
                    if info.file_size < 4096:
                        script = z.read(info)
                        # uv carries the shebang in __main__.py; distlib uses the PE/ZIP boundary.
                        for line in (b"#!" + interpreter + b"\n", b'#!"' + interpreter + b'"\n'):
                            bound = script.startswith(line) or raw[:info.header_offset].endswith(line)
                            if bound and b"from symbiosis_brain.entry_cli import main" in script:
                                return
            except (BadZipFile, KeyError):
                pass
    elif (raw.startswith(b"#!" + interpreter + b"\n")
          or raw.startswith(b"#!/bin/sh\n'''exec' " + interpreter + b' "$0" "$@"\n')
          or raw.startswith(b"#!/bin/sh\n'''exec' \"" + interpreter + b'\" "$0" "$@"\n')):
        if b"from symbiosis_brain.entry_cli import main" in raw:
            return
    raise ValueError("console launcher is not bound to the verified venv interpreter")


def _uv_receipt(raw: bytes, prefix: Path, executable: Path, shim: Path | None, python: Path, base_python: Path) -> bool:
    tool = _mapping(tomllib.loads(raw.decode()).get("tool"))
    requirements = tool.get("requirements")
    if not isinstance(requirements, list) or len(requirements) != 1:
        raise ValueError("nonstandard uv requirements")
    requirement = _mapping(requirements[0])
    specifier = requirement.get("specifier", "")
    if (requirement.get("name") != _NAME or set(requirement) - {"name", "specifier"}
            or not isinstance(specifier, str) or (specifier and not re.fullmatch(r"==\d+\.\d+\.\d+", specifier))
            or set(tool) - {"requirements", "entrypoints", "options", "python"}):
        raise ValueError("nonstandard uv receipt")
    options = _mapping(tool.get("options", {}))
    if set(options) - {"index"}:
        raise ValueError("nonstandard uv receipt options")
    if "index" in options:
        indexes = options["index"]
        if indexes != [{"url": "https://pypi.org/simple", "explicit": False, "default": True,
                        "format": "simple", "authenticate": "auto"}]:
            raise ValueError("uv receipt does not identify the official default index")
    if "python" in tool:
        requested = _abs(tool["python"])
        if not requested.is_file() or requested.resolve() != base_python.resolve():
            raise ValueError("uv receipt targets another base interpreter")
    entries = tool.get("entrypoints")
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        raise ValueError("invalid uv entrypoints")
    paths = [_abs(e.get("install-path")) for e in entries if e.get("name") in {_NAME, _NAME + ".exe"}]
    if shim is None or paths != [shim]:
        raise ValueError("uv entrypoint does not match the selected tool bin directory")
    if executable == shim:
        expected = prefix / python.parent.name / shim.name
        if os.name == "nt":
            _check_launcher(expected, python)
            if _read(shim) != _read(expected):
                raise ValueError("uv shim differs from the venv launcher")
        elif not shim.is_symlink() or shim.resolve(strict=True) != expected.resolve(strict=True):
            raise ValueError("uv shim does not point to the venv launcher")
        else:
            _check_launcher(expected, python)
    return bool(specifier)


def _resource(c: Connection, path: Path, name: str, source: Source, *, packaged: bool = False,
              linked_target: Path | None = None) -> None:
    try:
        link = _first_link(path)
        physical = path.resolve()
        allowed_link = link is not None and linked_target is not None and physical == linked_target
        if link is not None and not allowed_link:
            c.resources.append(Resource(path, physical, "unsafe-link", name))
            c.blockers.append(Issue("unsafe-resource-link", path))
            return
        raw = _optional(physical if allowed_link else path)
        observed = _sha(raw) if raw is not None else None
        normalized = (_sha(raw.replace(b"\r\n", b"\n"))
                      if raw is not None and not name.startswith("opencode/") else observed)
        target_match = source.target in (observed, normalized)
        if observed is None:
            state = "missing"
        elif allowed_link:
            state = "linked-package"
        elif source.old in (observed, normalized):
            state = "baseline"
        elif target_match:
            state = "target"
        elif packaged:
            state = "modified"
        elif source.old == source.target:
            state = "preserve-override"
        else:
            state = "collision"
        c.resources.append(Resource(path, physical, state, name, observed, source.old, source.target))
        if packaged and (state == "modified" or (state == "missing" and source.old is not None)):
            code = "packaged-skill-modified" if state == "modified" and name.startswith("skills/") else "package-baseline-mismatch"
            c.blockers.append(Issue(code, path, "target differs from baseline" if source.old != source.target else "replacement would erase a local edit"))
        elif state == "collision" and (name.startswith("skills/") or source.old != source.target):
            c.blockers.append(Issue("skill-collision" if name.startswith("skills/") else "resource-collision", path))
    except (OSError, ValueError, RuntimeError) as exc:
        c.blockers.append(Issue("resource-unreadable", path, str(exc)))


def _track(c: Connection, path: Path) -> None:
    if any(r.path == path for r in c.resources):
        return
    try:
        if _first_link(path) is not None:
            c.blockers.append(Issue("unsafe-resource-link", path))
        c.resources.append(Resource(path, path.resolve(), "inspect"))
    except (OSError, ValueError, RuntimeError) as exc:
        c.blockers.append(Issue("resource-unreadable", path, str(exc)))


def _mark_owned(c: Connection, path: Path, raw: bytes) -> None:
    for index, resource in enumerate(c.resources):
        if resource.path == path:
            c.resources[index] = replace(resource, state="owned", observed_sha256=_sha(raw))
            break


def _skills(c: Connection, m: Manifest, roots: tuple[Path, ...], *, copy: bool) -> None:
    paths = [name for name in m.adapter_files[c.adapter] if name.startswith("skills/")]
    for name in paths:
        relative = name.removeprefix("skills/")
        installed = c.runtime.package / name if c.runtime else None
        found = []
        for index, root in enumerate(dict.fromkeys(roots)):
            actual = root / relative
            if not (copy and index == 0) and _lstat(actual) is None:
                continue
            if _lstat(actual) is not None:
                found.append(actual)
            if installed == actual:  # could be explicitly linked to the known package
                continue
            _resource(c, actual, name, m.sources[name], linked_target=installed)
        if name.endswith("/SKILL.md") and len(found) > 1:
            c.blockers.append(Issue("duplicate-skill", found[0], ", ".join(str(p) for p in found[1:])))


def _codex_skills(c: Connection, m: Manifest, roots: tuple[Path, ...]) -> None:
    _skills(c, m, roots, copy=False)
    observed = {r.path: r for r in c.resources}
    trusted_markers = {r.path for r in observed.values()
                       if r.path.name == "SKILL.md" and r.state in {"baseline", "target", "linked-package"}}
    proven = tuple(root for root in roots if any(path.is_relative_to(root) for path in trusted_markers))
    for name in m.adapter_files[c.adapter]:
        if not name.startswith("skills/"):
            continue
        relative = PurePosixPath(name).relative_to("skills")
        marker = relative.parts[0] + "/SKILL.md"
        own_roots = tuple(root for root in roots if root / marker in observed)
        candidates = own_roots or proven
        if len(candidates) == 1 and (not own_roots or own_roots[0] / marker in trusted_markers):
            root = candidates[0]
            # A reference in another root does not support this installed skill.
            if root / relative not in observed:
                _resource(c, root / relative, name, m.sources[name])
        elif not own_roots or any(root / relative not in observed for root in own_roots):
            for root in roots:
                if root / relative not in observed:
                    _resource(c, root / relative, name, m.sources[name])
            c.blockers.append(Issue("codex-skill-layout-unverified", c.profile, relative.parts[0]))


def _name(value: str, spec: object) -> bool:
    if value.replace("_", "-").casefold() == _NAME:
        return True
    if not isinstance(spec, dict):
        return False
    cmd = spec.get("command")
    if isinstance(cmd, list):
        if cmd[1:3] == ["-c", _PORTABLE_SERVER] or cmd[1:4] == ["-I", "-c", _PORTABLE_SERVER]:
            return True
        cmd = cmd[0] if cmd else None
    return (isinstance(cmd, str) and Path(cmd).stem.lower() == _NAME
            or isinstance(spec.get("args"), list) and _PORTABLE_SERVER in spec["args"])


def _newer_than_target(runtime: Runtime, m: Manifest) -> bool:
    return bool(_VERSION.fullmatch(runtime.version)
                and tuple(map(int, runtime.version.split("."))) > tuple(map(int, m.target.split("."))))


def _connection(m: Manifest, roots: ProfileRoots, adapter: str, profile: Path, source: Path,
                name: str, spec: object, *, allow_hook_runtime: bool = False) -> Connection:
    c = Connection(adapter, profile, source, name)
    try:
        spec = _mapping(spec)
        command = spec.get("command")
        if adapter == "opencode":
            c.argv = _strings(command)
            if not c.argv or spec.get("type") != "local":
                raise ValueError("not a local OpenCode binding")
            command, *args = c.argv
        else:
            args = list(_strings(spec.get("args", [])))
            if not isinstance(command, str) or spec.get("type", "stdio") != "stdio":
                raise ValueError("unsupported non-stdio or missing command")
            c.argv = (command, *args)
        if adapter == "opencode" and _receipt_release(m) and args[:3] == ["-I", "-c", _PORTABLE_SERVER]:
            args = args[1:]  # Keep the original c.argv for exact binding comparisons.
        portable = args[:2] == ["-c", _PORTABLE_SERVER] and adapter == "opencode"
        if portable:
            args = args[2:]
        if len(args) != 3 or args[:2] != ["serve", "--vault"]:
            raise ValueError("expected a serve --vault registration")
        c.vault = _abs(args[2])
        env = _mapping(spec.get("environment" if adapter == "opencode" else "env", {}))
        unsafe = {"PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV", "PYTHONUSERBASE", "PYTHONSTARTUP"}
        if adapter == "opencode":
            if (spec.get("enabled", _receipt_release(m)) is not True
                    or (_receipt_release(m) and spec.get("disabled", False) is not False)):
                raise ValueError("not an enabled local OpenCode binding (disabled or conflicting flags)")
            if _receipt_release(m):
                unsafe |= {"PATH", "PATHEXT", "LD_PRELOAD", "LD_LIBRARY_PATH", "DYLD_INSERT_LIBRARIES",
                           "DYLD_LIBRARY_PATH", "DYLD_FRAMEWORK_PATH", "PYTHONEXECUTABLE", "__PYVENV_LAUNCHER__"}
                if ({"cwd", "workingDirectory", "working_directory", "env"} & spec.keys()
                        or any(not isinstance(value, str) for value in env.values())):
                    raise ValueError("unsupported OpenCode working-directory or environment override")
        env_keys = {key.upper() for key in env} if adapter == "opencode" and _receipt_release(m) else env.keys()
        if unsafe & env_keys:
            raise ValueError("custom Python environment overrides")
        if not c.vault.is_dir():
            c.blockers.append(Issue("vault-unavailable", c.vault))
        elif _first_link(c.vault) is not None:
            c.blockers.append(Issue("vault-link-unverified", c.vault))
        if ("SYMBIOSIS_BRAIN_VAULT" in env
                and _abs(env["SYMBIOSIS_BRAIN_VAULT"]).resolve() != c.vault.resolve()):
            c.blockers.append(Issue("vault-binding-conflict", source))
        if not Path(command).is_absolute():
            if Path(command).name != command or Path(command).stem.lower() != _NAME:
                raise ValueError("relative executable or wrapper")
            if any(k.upper() in {"PATH", "PATHEXT"} for k in env):
                raise ValueError("custom MCP executable search path")
            verified = roots.host_executables.get(source)
            if (verified is None and allow_hook_runtime and name == _NAME and not c.blockers
                    and spec.get("enabled", True) is True and not env):
                settings = _mapping(_object(profile / "settings.json").get("env", {}))
                if all(f"SYMBIOSIS_BRAIN_{key}" in settings for key in ("PYTHON", "TOOLS", "VAULT")):
                    python = _abs(settings["SYMBIOSIS_BRAIN_PYTHON"])
                    launcher = python.with_name(_NAME + (".exe" if os.name == "nt" else ""))
                    if (roots.uv_tool_dir is not None and roots.uv_tool_bin_dir is not None
                            and python.parent.parent == roots.uv_tool_dir / _NAME):
                        launcher = roots.uv_tool_bin_dir / launcher.name
                    runtime = _runtime(m, roots, launcher)
                    if (runtime.python != python or runtime.package != _abs(settings["SYMBIOSIS_BRAIN_TOOLS"])
                            or c.vault != _abs(settings["SYMBIOSIS_BRAIN_VAULT"])):
                        raise ValueError("installed Claude hook runtime does not match settings")
                    verified = launcher
                    c.hook_runtime_only = True
            if verified is None:
                if not portable and not c.blockers:
                    c.registered_vault = c.vault
                c.blockers.append(Issue("host-executable-unverified", source, command))
                return c
            command = str(verified)
        c.executable = _abs(command)
        if portable != (c.executable.name.lower() in {"python", "python.exe"}):
            raise ValueError("command does not match the supported Brain entry point")
        if not c.blockers and (portable or Path(command).stem.lower() == _NAME):
            c.registered_vault = c.vault
        c.runtime = _runtime(m, roots, c.executable)
        newer = _newer_than_target(c.runtime, m)
        if c.runtime.pinned and c.runtime.version == m.starting_version:
            c.blockers.append(Issue("uv-pin-needs-decision", c.runtime.prefix / "uv-receipt.toml"))
        if c.runtime.version not in {m.starting_version, m.target} and not newer:
            c.blockers.append(Issue("unsupported-starting-version", c.runtime.package, c.runtime.version))
        else:
            if newer and (not c.runtime.package.is_dir() or _first_link(c.runtime.package) is not None):
                c.blockers.append(Issue("package-baseline-mismatch", c.runtime.package))
            paths = m.adapter_files[adapter] if newer else m.sources
            for path in paths:
                hashes = m.sources[path]
                required = hashes if c.runtime.version == m.starting_version else Source(hashes.target, hashes.target)
                _resource(c, c.runtime.package / path, path, required, packaged=True)
                if c.runtime.version == m.starting_version and hashes.old is not None:
                    r = c.resources[-1] if c.resources else None
                    if r is not None and r.path == c.runtime.package / path and r.state == "target" and hashes.old != hashes.target:
                        c.blockers.append(Issue("package-baseline-mismatch", r.path, "new bytes in old runtime"))
    except (OSError, ValueError, RuntimeError) as exc:
        c.blockers.append(Issue("binding-unverified", source, str(exc)))
    return c


def _entries(data: object):
    if data is not None:
        yield from ((name, value) for name, value in _mapping(data).items() if _name(name, value))


def _verify_claude_profile(c: Connection, m: Manifest, roots: ProfileRoots,
                           project_roots: tuple[str | Path, ...], *, allow_settings_repair: bool = False) -> None:
    runtime = c.runtime
    assert runtime is not None
    settings_path = c.profile / "settings.json"
    instructions_path = c.profile / "CLAUDE.md"
    try:
        raw = _read(settings_path)
        settings = _json(raw)
        if c.name != _NAME or settings.get("disableAllHooks") or settings.get("allowManagedHooksOnly"):
            raise ValueError("unsupported server name or managed hook override")
        bindings = {"VAULT": c.vault, "TOOLS": runtime.package, "PYTHON": runtime.python}
        env = _mapping(settings.get("env"))
        if any(_abs(env.get(f"SYMBIOSIS_BRAIN_{key}")) != value for key, value in bindings.items()):
            raise ValueError("managed environment does not match the proven binding")
        permissions = _mapping(settings.get("permissions"))
        if not set(install_lib.SB_PERMISSIONS).issubset(_strings(permissions.get("allow"))):
            raise ValueError("mandatory Brain permissions missing")
        for kind in ("ask", "deny"):
            if any(rule == "*" or rule.startswith(("mcp__*", "mcp__symbiosis-brain", "mcp__symbiosis_brain"))
                   for rule in _strings(permissions.get(kind, []))):
                raise ValueError("Brain permission override")

        hook_dir = c.profile.joinpath("hooks").as_posix()
        allowed_dirs = (["~/.claude/hooks"] if c.profile == roots.home / ".claude" else [])
        if re.fullmatch(r"[\w/.:\-]+", hook_dir, re.ASCII):
            allowed_dirs.append(hook_dir)
        status = _mapping(settings.get("statusLine"))
        choices = [d for d in allowed_dirs if status.get("command") == f"bash {d}/sb-statusline.sh"]
        if status.get("type") != "command" or len(choices) != 1:
            raise ValueError("managed statusline binding unverified")
        hook_groups = _mapping(settings.get("hooks"))
        expected = install_lib._hooks_block(choices[0])
        for event in hook_groups.keys() | expected.keys():
            groups = hook_groups.get(event, [])
            if not isinstance(groups, list):
                raise ValueError(f"invalid hook event: {event}")
            owned = []
            for group in groups:
                entries = _mapping(group).get("hooks")
                if not isinstance(entries, list):
                    raise ValueError(f"invalid hook group: {event}")
                if any(any(script in str(_mapping(hook).get("command", ""))
                           for script in install_lib.OUR_HOOK_SCRIPTS) for hook in entries):
                    owned.append(group)
            required = expected.get(event, [])
            if len(owned) != len(required) or any(entry not in owned for entry in required):
                raise ValueError(f"missing, stale or duplicate managed hook: {event}")

        projects = tuple(dict.fromkeys(_abs(root) for root in project_roots))
        if os.name == "nt" and any(not re.fullmatch(r"[A-Za-z]:", p.drive)
                                   or any(part.endswith((".", " ")) for part in p.parts[1:]) for p in projects):
            raise ValueError("noncanonical local project root")
        overlays = (c.profile / "settings.local.json", *(
            project / ".claude" / name for project in projects
            for name in ("settings.json", "settings.local.json")))
        for path in overlays:
            override = _object(path)
            if {"env", "hooks", "permissions", "statusLine", "disableAllHooks", "allowManagedHooksOnly"} & override.keys():
                raise ValueError("another known settings file may override Brain settings")
        _mark_owned(c, settings_path, raw)
    except (OSError, ValueError) as exc:
        if not allow_settings_repair:
            c.blockers.append(Issue("claude-managed-settings-unverified", settings_path, str(exc)))

    template = "templates/claude-md-block.md"
    source = m.sources.get(template)
    if source is None or (source.old == source.target and not _newer_than_target(runtime, m)):
        return
    try:
        block = _read(runtime.package / template).replace(b"\r\n", b"\n")
        instructions = _read(instructions_path)
        text = instructions.replace(b"\r\n", b"\n")
        marker = install_lib.CLAUDE_MD_MARKER.encode("utf-8")
        expected = source.old if runtime.version == m.starting_version else source.target
        if (_sha(block) != expected or text.count(marker) != 1
                or b"\n" + block.rstrip(b"\n") + b"\n" not in b"\n" + text + b"\n"):
            raise ValueError("managed instruction block missing, stale or duplicate")
        _mark_owned(c, instructions_path, instructions)
    except (OSError, ValueError) as exc:
        c.blockers.append(Issue("claude-managed-instructions-unverified", instructions_path, str(exc)))


def _claude(m: Manifest, roots: ProfileRoots, source: Path, profile: Path, entries: object,
            project_roots: tuple[str | Path, ...], *, allow_hook_runtime: bool = False):
    for name, spec in _entries(entries):
        c = _connection(m, roots, "claude-code", profile, source, name, spec,
                        allow_hook_runtime=allow_hook_runtime)
        c.project_roots = project_roots
        settings = profile / "settings.json"
        _track(c, settings)
        _track(c, profile / "CLAUDE.md")
        try:
            configured = _mapping(_object(settings).get("env", {})).get("SYMBIOSIS_BRAIN_VAULT")
            if configured is not None and (c.vault is None or _abs(configured).resolve() != c.vault.resolve()):
                c.blockers.append(Issue("vault-binding-conflict", settings))
        except (OSError, ValueError) as exc:
            c.blockers.append(Issue("claude-settings-unreadable", settings, str(exc)))
        for path in m.adapter_files[c.adapter]:
            if path.startswith(("hooks/", "commands/")):
                _resource(c, profile / path, path, m.sources[path])
        _skills(c, m, (profile / "skills",), copy=True)
        if c.runtime is not None:
            _verify_claude_profile(c, m, roots, project_roots,
                                   allow_settings_repair=not c.hook_runtime_only and not _newer_than_target(c.runtime, m))
        yield c


def _claude_registry(m: Manifest, roots: ProfileRoots, profile: Path, source: Path):
    data = _object(source)
    projects = _mapping(data.get("projects", {}))
    # The user binding is inherited by projects; a local binding belongs to its own root.
    global_entries = list(_entries(data.get("mcpServers")))
    scoped = any(list(_entries(_mapping(project).get("mcpServers"))) for project in projects.values())
    yield from _claude(m, roots, source, profile, data.get("mcpServers"), (*roots.claude_projects, *projects),
                       allow_hook_runtime=(len(global_entries) == 1 and not scoped))
    for root, project in projects.items():
        yield from _claude(m, roots, source, profile, _mapping(project).get("mcpServers"), (root,))


def _codex_hooks(c: Connection, m: Manifest, path: Path) -> None:
    template = "templates/codex/hooks.json"
    _track(c, path)
    observed = _optional(path)
    hooks = _mapping(_json(observed).get("hooks", {}) if observed is not None else {})
    if c.runtime is None or c.executable is None or c.vault is None or template not in m.sources:
        return
    recorded = _read(c.runtime.package / template)
    known = m.sources[template]
    baseline = known.old if c.runtime.version == m.starting_version else known.target
    checked = recorded if c.runtime.version == m.starting_version else recorded.replace(b"\r\n", b"\n")
    if _sha(checked) != baseline:
        c.blockers.append(Issue("codex-baseline-unverified", path))
        return
    expected = render_hook_template(recorded.decode("utf-8"), c.executable, c.vault)["hooks"]
    matched = set()
    for event, groups in hooks.items():
        if not isinstance(groups, list):
            raise ValueError("invalid Codex hook event")
        for group in groups:
            entries = _mapping(group).get("hooks")
            if not isinstance(entries, list):
                raise ValueError("invalid Codex hook group")
            for hook in entries:
                _mapping(hook)
                brain = any(isinstance(hook.get(key), str) and "codex-hook" in hook[key]
                            for key in ("command", "commandWindows"))
                if not brain:
                    continue
                if group in expected.get(event, ()) and event not in matched:
                    matched.add(event)
                else:
                    c.blockers.append(Issue("codex-hook-collision", path, event))
    if observed is not None and matched and not any(i.code == "codex-hook-collision" for i in c.blockers):
        c.resources[-1] = Resource(path, path.resolve(), "owned" if matched == expected.keys() else "partial",
                                   template, _sha(observed), known.old, known.target)


def _codex(m: Manifest, roots: ProfileRoots, profile: Path, source: Path):
    raw = _optional(source)
    if raw is None:
        return
    cfg = tomllib.loads(raw.decode("utf-8-sig"))
    for name, spec in _entries(cfg.get("mcp_servers")):
        c = _connection(m, roots, "codex", profile, source, name, spec)
        try:
            _codex_hooks(c, m, profile / "hooks.json")
            local = _object(profile / "symbiosis-brain.json")
            if local.get("vault") is not None and (c.vault is None or _abs(local["vault"]).resolve() != c.vault.resolve()):
                c.blockers.append(Issue("vault-binding-conflict", profile / "symbiosis-brain.json"))
        except (OSError, ValueError) as exc:
            c.blockers.append(Issue("codex-config-unreadable", profile, str(exc)))
        _codex_skills(c, m, (profile / "skills", roots.home / ".agents/skills"))
        yield c


def _opencode_duplicate_plugin(plugins: list, owned: list, artifact: Path, entrypoint: str) -> bool:
    paths = (artifact, artifact / entrypoint)
    aliases = {os.path.normcase(str(p)) for p in paths} | {os.path.normcase(p.as_uri()) for p in paths}
    for plugin in plugins:
        if plugin is owned:
            continue
        spec = plugin[0] if isinstance(plugin, list) and plugin else plugin
        if (isinstance(spec, str) and (os.path.normcase(os.path.normpath(spec)) in aliases
                                      or os.path.normcase(spec.rstrip('/')) in aliases)):
            return True
    return False


def _opencode_python_identity(runtime: Runtime) -> tuple:
    return tuple((path.resolve(strict=True), st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
                 for path in (runtime.python, runtime.base_python) for st in (path.stat(),))


def _verify_opencode_receipt_targets(receipt, operations, source: Path, profile: Path, name: str) -> None:
    commands = {str(profile / "command" / f"{cmd}.md") for cmd in ("brain-init", "brain-save", "brain-sync")}
    tui = str(profile / "tui.json")
    targets = _strings(receipt.get("targetManifest"))
    if (set(targets) != {str(source), tui, *commands} or len(targets) != 5
            or not isinstance(receipt.get("installedAt"), str) or not isinstance(receipt.get("transactionId"), str)
            or {op.get("target") for op in operations} != set(targets)):
        raise ValueError("OpenCode receipt has incomplete or non-stock targets")
    backups = profile / ".symbiosis-brain-install/backups"
    for op in operations:
        if "backup" in op:
            backup = _abs(op["backup"])
            if backup.parent != backups or _first_link(backup) is not None:
                raise ValueError("unsafe OpenCode receipt backup path")
        target = op["target"]
        if op.get("kind") == "file":
            if target not in commands and op.get("before") is not None:
                raise ValueError("non-stock OpenCode receipt file operation")
            continue
        path = op.get("path")
        if op.get("kind") != "json" or not isinstance(path, list) or target in commands:
            raise ValueError("invalid OpenCode receipt operation")
        if path == ["plugin"] or (target != tui and path in (["mcp"], ["mcp", name], ["skills"], ["skills", "paths"])):
            continue
        if (path[:-1] in (["plugin"], ["skills", "paths"]) and type(path[-1]) is int and path[-1] >= 0
                and (target != tui or path[0] == "plugin")):
            continue
        raise ValueError("non-stock OpenCode receipt JSON operation")


def _opencode(m: Manifest, roots: ProfileRoots, profile: Path, source: Path):
    state = profile / ".symbiosis-brain-install"
    receipt_path = state / "receipt.json"
    journal = state / "journal.json"
    raw_receipt = _optional(receipt_path)
    receipt = {} if raw_receipt is None else _json(raw_receipt)
    refresh = _receipt_release(m)
    raw = _optional(source)
    if raw is None:
        if receipt or _lstat(journal) is not None:
            raise ValueError("OpenCode receipt/journal without a readable configuration")
        return
    config = _jsonc(raw, roots, profile) if source.suffix == ".jsonc" else _json(raw)
    mcp = config.get("mcp")
    entries = list(_entries(mcp))
    nested = list(_entries(mcp["servers"])) if refresh and isinstance(mcp, dict) and isinstance(mcp.get("servers"), dict) else []
    entries.extend(nested)
    if not entries and (raw_receipt is not None or _lstat(journal) is not None):
        raise ValueError("OpenCode receipt/journal without an identifiable binding")
    for name, spec in entries:
        c = _connection(m, roots, "opencode", profile, source, name, spec)
        if refresh and (raw_receipt is None or nested):
            c.blockers.append(Issue("opencode-unmanaged-profile", source,
                                    "Use the existing profile's supported update procedure; no automatic adoption."))
            yield c
            continue
        for path in (source, receipt_path, journal, profile / "tui.json", profile / "tui.jsonc"):
            _track(c, path)
        if _lstat(journal) is not None:
            c.blockers.append(Issue("opencode-recovery-required", journal))
        try:
            if (c.runtime is None or type(receipt.get("schema")) is not int or receipt["schema"] != 1
                    or _abs(receipt.get("root")) != profile or _abs(receipt.get("packageDir")) != c.runtime.package
                    or _abs(receipt.get("pythonExe")) != c.runtime.python or _abs(receipt.get("journal")) != journal):
                raise ValueError("receipt does not agree with the effective runtime/profile")
            skills = _strings(_mapping(config.get("skills", {})).get("paths", []))
            plugin = config.get("plugin", [])
            package = c.runtime.package
            expected_skills = str(package / "skills")
            migration = (m.starting_version, m.target) == ("0.7.5", "0.7.6")
            same_directory = refresh or m.starting_version in {"0.7.6", "0.7.7"} or (m.starting_version, m.target) in {
                ("0.7.8", "0.7.9"), ("0.7.9", "0.7.10"), ("0.7.10", "0.8.0"),
            }
            contract = migration or same_directory
            artifact = package / "opencode"
            server_path = artifact / "server.ts"
            if not isinstance(plugin, list):
                raise ValueError("invalid OpenCode plugin array")
            owned_plugin = [p for p in plugin if isinstance(p, list) and len(p) == 2
                            and isinstance(p[1], dict) and p[1].get("adapterId") == _OWNER[:-1]]
            registration = owned_plugin[0][0] if len(owned_plugin) == 1 else None
            legacy = registration == str(server_path)
            if not legacy and (not contract or registration != str(artifact)):
                raise ValueError("unexpected OpenCode server registration")
            if refresh:
                _verify_receipt_release(m)
                if (spec.get("enabled") is not True or c.argv[1:3] != ("-c", _PORTABLE_SERVER)
                        or len(entries) != 1 or source.name not in {"opencode.json", "opencode.jsonc"}):
                    raise ValueError("unsupported or ambiguous managed OpenCode binding")
                lock = state / "lock"
                info = _lstat(lock)
                if _first_link(lock) is not None or info is None or not stat.S_ISREG(info.st_mode):
                    raise ValueError("OpenCode installer lock is missing or unsafe")
                for alternate in ({profile / "opencode.json", profile / "opencode.jsonc", profile / "tui.jsonc"} - {source}):
                    if _lstat(alternate) is not None:
                        raise ValueError(f"competing OpenCode configuration: {alternate}")
                if len(owned_plugin) != 1 or _opencode_duplicate_plugin(plugin, owned_plugin[0], artifact, "server.ts"):
                    raise ValueError("ambiguous OpenCode server plugin registration")
                c.opencode_python = _opencode_python_identity(c.runtime)
            pending_refresh = False
            if contract:
                if (legacy and (same_directory or _newer_than_target(c.runtime, m))
                        or migration and not legacy and c.runtime.version == m.starting_version):
                    raise ValueError("OpenCode registration does not match the runtime generation")
                artifacts = _mapping(receipt.get("artifacts"))
                for key, path in (("server", server_path), ("tui", artifact / "tui.tsx")):
                    hashes = m.sources[path.relative_to(package).as_posix()]
                    if same_directory and not refresh and hashes.old != hashes.target:
                        raise ValueError(f"OpenCode receipt entrypoint needs a migration: {path}")
                    recorded = artifacts.get(key + "Sha256")
                    if refresh and key == "server" and c.runtime.version in {m.starting_version, m.target}:
                        pending_refresh = hashes.old != hashes.target and recorded == hashes.old
                        digest = hashes.old if pending_refresh or c.runtime.version == m.starting_version else hashes.target
                    else:
                        digest = hashes.old if legacy else hashes.target
                    if (digest is None or artifacts.get(key + "Path") != str(path) or recorded != digest):
                        raise ValueError(f"OpenCode receipt artifact does not match the release: {path}")
                    if refresh and c.runtime.version in {m.starting_version, m.target}:
                        expected_hash = hashes.old if c.runtime.version == m.starting_version else hashes.target
                        if _sha(_read(path)) != expected_hash:
                            c.blockers.append(Issue("package-baseline-mismatch", path, "OpenCode entrypoint bytes"))
                # A target wheel can be present while the profile still owns the old entries.
                c.opencode_repair = legacy
            if (skills.count(expected_skills) != 1 or len(owned_plugin) != 1
                    or owned_plugin[0][1].get("tools") != str(package)
                    or owned_plugin[0][1].get("python") != str(c.runtime.python)
                    or owned_plugin[0][1].get("vault") != str(c.vault)
                    or owned_plugin[0][1].get("enabled") is not True):
                raise ValueError("owned plugin/skills missing, changed or duplicated")
            expected = {"mcp": spec, "server": owned_plugin[0], "skills": expected_skills}
            prefixes = {"mcp": ["mcp", name], "server": ["plugin"], "skills": ["skills", "paths"]}
            operations = receipt["operations"]
            if not isinstance(operations, list) or not all(isinstance(op, dict) for op in operations):
                raise ValueError("invalid receipt operations")
            if refresh:
                _verify_opencode_receipt_targets(receipt, operations, source, profile, name)
            if contract and legacy:
                allowed = {str(source), str(profile / "tui.json"),
                           *(str(profile / "command" / f"{name}.md") for name in ("brain-init", "brain-save", "brain-sync"))}
                if any(op.get("target") not in allowed for op in operations):
                    raise ValueError("OpenCode receipt contains non-stock repair targets")
            for key, value in expected.items():
                owned = [o for o in operations if o.get("kind") == "json" and o.get("target") == str(source)
                         and o.get("ownershipId") == _OWNER + key
                         and isinstance(o.get("path"), list) and o["path"][:len(prefixes[key])] == prefixes[key]]
                # A fresh stock install can own the entire newly created plugin
                # array, rather than an indexed entry. Compare its recorded
                # Brain tuple without adopting unrelated entries added later.
                if key == "server" and not owned:
                    parents = [o.get("afterValue") for o in operations
                               if o.get("kind") == "json" and o.get("target") == str(source)
                               and o.get("path") == ["plugin"] and "beforeValue" not in o]
                    if len(parents) == 1 and parents[0] == [value]:
                        continue
                if len(owned) != 1 or owned[0].get("afterValue") != value:
                    raise ValueError(f"owned OpenCode keys differ: {key}")
            _skills(c, m, tuple(_abs(s) for s in skills) + (roots.home / ".agents/skills",), copy=False)
            for cmd in ("brain-init", "brain-save", "brain-sync"):
                path = profile / "command" / f"{cmd}.md"
                _track(c, path)
                if refresh:
                    alternate = profile / "commands" / path.name
                    _track(c, alternate)
                    if _lstat(alternate) is not None:
                        c.blockers.append(Issue("opencode-command-collision", alternate))
                raw_command = _optional(path)
                recorded = [o.get("after") for o in operations
                            if o.get("kind") == "file" and o.get("target") == str(path)]
                if raw_command is not None:
                    if len(recorded) != 1 or not isinstance(recorded[0], str) or raw_command != recorded[0].encode("utf-8"):
                        c.blockers.append(Issue("opencode-command-collision", path))
                    else:
                        _mark_owned(c, path, raw_command)
            tui_ops = [o for o in operations if o.get("ownershipId") == _OWNER + "tui"]
            if contract and len(tui_ops) != 1:
                raise ValueError("expected one owned OpenCode TUI registration")
            for o in tui_ops:
                target = _abs(o.get("target"))
                if target not in {profile / "tui.json", profile / "tui.jsonc"}:
                    raise ValueError("unsupported OpenCode TUI target")
                if contract and (target != profile / "tui.json" or o.get("kind") != "json"
                                 or not isinstance(o.get("path"), list) or o["path"][:1] != ["plugin"]
                                 or refresh and len(o["path"]) != 2):
                    raise ValueError("unsupported OpenCode TUI ownership")
                _track(c, target)
                raw_tui = _read(target)
                tui = _jsonc(raw_tui, roots, profile)
                expected_tui = [str(artifact / "tui.tsx" if legacy else artifact),
                                {"adapterId": _OWNER[:-1], "enabled": True}]
                plugins = tui.get("plugin", [])
                if (o.get("afterValue") != expected_tui or not isinstance(plugins, list)
                        or plugins.count(expected_tui) != 1):
                    raise ValueError("owned OpenCode TUI state changed")
                if refresh:
                    owned_tui = next(p for p in plugins if p == expected_tui)
                    if (_opencode_duplicate_plugin(plugins, owned_tui, artifact, "tui.tsx")
                            or sum(isinstance(p, list) and len(p) == 2 and isinstance(p[1], dict)
                                   and p[1].get("adapterId") == _OWNER[:-1] for p in plugins) != 1):
                        raise ValueError("ambiguous OpenCode TUI plugin registration")
                _mark_owned(c, target, raw_tui)
            if refresh:
                _mark_owned(c, source, raw)
                _mark_owned(c, receipt_path, raw_receipt)
                c.opencode_receipt_refresh = pending_refresh
        except (OSError, ValueError, RuntimeError, TypeError, KeyError) as exc:
            c.blockers.append(Issue("opencode-ownership-unverified", receipt_path, str(exc)))
        yield c


def _classify(c: Connection, m: Manifest) -> None:
    if c.runtime is None:
        return
    if not _newer_than_target(c.runtime, m):
        if not c.blockers and c.runtime.version in {m.starting_version, m.target}:
            # Target installs may still need component reconciliation.
            c.disposition = "update" if c.runtime.version == m.starting_version else "verify-target"
        return

    def compatible(r: Resource) -> bool:
        digest = r.observed_sha256
        return r.source in m.sources and (digest == m.sources[r.source].target or r.state == "target")

    def has_owned(path: Path) -> bool:
        return any(r.path == path and r.state == "owned" for r in c.resources)

    if c.adapter == "codex":
        visible = [r for r in c.resources if not r.path.is_relative_to(c.runtime.package)]
        verified = has_owned(c.profile / "hooks.json") and all(
            any(r.source == name and compatible(r) for r in visible)
            and all(compatible(r) for r in visible if r.source == name)
            for name in m.adapter_files[c.adapter] if name.startswith("skills/"))
    elif c.adapter == "opencode":
        # Receipt/config, canonical package and skill paths were checked by _opencode.
        verified = all(has_owned(c.profile / "command" / f"{cmd}.md") for cmd in ("brain-init", "brain-save", "brain-sync"))
        verified = verified and any(r.state == "owned" and r.path.name in {"tui.json", "tui.jsonc"} for r in c.resources)
        verified = verified and all(compatible(r) for r in c.resources
                                    if r.source and r.source.startswith("skills/")
                                    and not r.path.is_relative_to(c.runtime.package))
    elif c.adapter == "claude-code":
        visible = {r.path: r for r in c.resources}
        verified = has_owned(c.profile / "settings.json") and has_owned(c.profile / "CLAUDE.md")
        verified = verified and all((r := visible.get(c.profile / name)) is not None and compatible(r)
                                    for name in m.adapter_files[c.adapter]
                                    if name.startswith(("hooks/", "commands/", "skills/")))
    else:
        verified = c.adapter == "mcp"  # no client-side components
    if not verified or c.blockers:
        c.blockers.append(Issue("newer-compatibility-unverified", c.source, c.runtime.version))
    else:
        c.disposition = "no-write"


def _vault_key(path: Path) -> Path:
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        return path


def _group(connections: list[Connection], unknown: tuple[Issue, ...], *, shared_vaults: bool) -> tuple[Group, ...]:
    components: list[tuple[set[Path], list[Connection]]] = []
    for c in connections:
        keys = {r.physical for r in c.resources}
        if c.runtime:
            keys.add(c.runtime.prefix)
        if shared_vaults and c.vault is not None:
            keys.add(_vault_key(c.vault))
        merged = [c]
        disjoint = []
        for existing, members in components:
            if keys & existing:
                keys |= existing
                merged.extend(members)
            else:
                disjoint.append((existing, members))
        components = disjoint + [(keys, merged)]
    return tuple(Group(tuple(dict.fromkeys(c.runtime for c in members if c.runtime)), tuple(members),
                       tuple(dict.fromkeys(r for c in members for r in c.resources)),
                       tuple(dict.fromkeys((*unknown, *(i for c in members for i in c.blockers)))))
                 for _, members in components)


def inspect_existing(manifest: Manifest, roots: ProfileRoots) -> Inventory:
    connections: list[Connection] = []
    inspected: list[Path] = []
    unknown: list[Issue] = []

    def collect(path, scan):
        if path in inspected:
            return
        inspected.append(path)
        try:
            connections.extend(scan())
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            unknown.append(Issue("profile-unreadable", path, str(exc)))

    home = _abs(roots.home)
    default_claude = home / ".claude"
    claude = tuple(dict.fromkeys(_abs(p) for p in (default_claude, *roots.claude)))
    collect(home / ".claude.json", lambda: _claude_registry(manifest, roots, default_claude, home / ".claude.json"))
    for profile in claude:
        source = profile / ".claude.json"
        collect(source, lambda: _claude_registry(manifest, roots, profile, source))
        if profile != default_claude and _lstat(source) is None and _lstat(profile / "settings.json") is not None:
            unknown.append(Issue("claude-profile-registry-unproven", profile))
    for project in roots.claude_projects:
        source = _abs(project) / ".mcp.json"
        collect(source, lambda: _claude(manifest, roots, source, default_claude,
                                        _object(source).get("mcpServers"), (project,)))
    for profile in tuple(dict.fromkeys((home / ".codex", *roots.codex))):
        source = _abs(profile) / "config.toml"
        collect(source, lambda: _codex(manifest, roots, profile, source))
    for root in dict.fromkeys((home / ".config/opencode", *roots.opencode)):
        root = _abs(root)
        if root.suffix.lower() in {".json", ".jsonc"}:
            candidates = (root,)
        else:
            candidates = (root / "opencode.json", root / "opencode.jsonc")
            if all(_lstat(p) is not None for p in candidates):
                unknown.append(Issue("opencode-config-ambiguous", root))
        for source in candidates:
            collect(source, lambda: _opencode(manifest, roots, source.parent, source)
                    if len(candidates) == 1 or _lstat(source) is not None or not any(_lstat(p) for p in candidates)
                    else ())
    for source in roots.mcp_configs:
        source = _abs(source)
        collect(source, lambda: (_connection(manifest, roots, "mcp", source.parent, source, name, spec)
                                 for name, spec in _entries(_object(source).get("mcpServers"))))
    for connection in connections:
        _classify(connection, manifest)
    shared_vaults = _receipt_release(manifest)
    unknown.extend(Issue("unresolved-runtime-dependency", c.source) for c in connections
                   if c.runtime is None and (not shared_vaults or c.vault is None))
    issues = tuple(dict.fromkeys(unknown))
    return Inventory(_group(connections, issues, shared_vaults=shared_vaults), tuple(inspected), issues)
