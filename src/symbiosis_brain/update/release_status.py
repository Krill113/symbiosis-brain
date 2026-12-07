"""Per-user public release cache. No vault or client data enters this module."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Literal
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.tags import Tag, sys_tags
from packaging.utils import parse_sdist_filename, parse_wheel_filename
from packaging.version import InvalidVersion, Version

from symbiosis_brain import __version__
from symbiosis_brain.atomic_write import atomic_write_text

_SIMPLE = "https://pypi.org/simple/symbiosis-brain/"
_REPO = "Krill113/symbiosis-brain"
_INTERVAL = 86400
_MAX_CACHE = 2 * 1024 * 1024
_MAX_FILES = 1024
_TAG_VERSION = re.compile(r"[0-9]+(?:\.[0-9]+)+(?:\.post[0-9]+)?")


@dataclass(frozen=True)
class RuntimeIdentity:
    prefix: Path
    installed_version: str
    python_version: str
    tags: frozenset[Tag]
    running_version: str | None = None


@dataclass(frozen=True)
class ReleaseStatus:
    installed_version: str
    running_version: str | None
    available_version: str | None
    checked_at: str | None
    state: str
    guide_url: str | None = None
    release_url: str | None = None


@lru_cache(maxsize=1)
def _tags() -> frozenset[Tag]:
    return frozenset(sys_tags())


def current_runtime(*, server: bool = True) -> RuntimeIdentity:
    try:
        installed = version("symbiosis-brain")
    except PackageNotFoundError:
        installed = __version__
    return RuntimeIdentity(Path(sys.prefix).resolve(), installed, ".".join(map(str, sys.version_info[:3])),
                           _tags(), __version__ if server else None)


def _disabled() -> bool:
    return os.environ.get("SYMBIOSIS_BRAIN_UPDATE_CHECK", "").strip().lower() in {"off", "false", "0", "no"}


def _directory() -> Path:
    home = Path.home()
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or home / "AppData/Local"
    elif sys.platform == "darwin":
        base = os.environ.get("XDG_CACHE_HOME") or home / "Library/Caches"
    else:
        base = os.environ.get("XDG_CACHE_HOME") or home / ".cache"
    root = Path(base)
    if not root.is_absolute():
        root = home / ".cache"
    return root / "symbiosis-brain" / "releases"


def _snapshot(root: Path) -> dict:
    try:
        with (root / "public.json").open("rb") as stream:
            raw = stream.read(_MAX_CACHE + 1)
        status = json.loads(raw) if len(raw) <= _MAX_CACHE else None
        if isinstance(status, dict) and status.get("schema") == 1:
            return status
    except (OSError, ValueError, RecursionError):
        pass
    return {"schema": 1}


def _time(value: object) -> float:
    return float(value) if type(value) in {int, float} and 0 < value < 10**10 else 0.0


def _public_file(row: object):
    if not isinstance(row, dict) or not isinstance(row.get("yanked"), (bool, str)):
        return None
    name = row.get("filename")
    requirement = row.get("requires-python")
    if not isinstance(name, str) or len(name) > 250:
        return None
    if requirement is not None and (not isinstance(requirement, str) or len(requirement) > 200):
        return None
    try:
        if name.endswith(".whl"):
            project, release, _, tags = parse_wheel_filename(name)
        else:
            project, release = parse_sdist_filename(name)
            tags = frozenset()
        if project == "symbiosis-brain":
            return release, tags, SpecifierSet(requirement or "")
    except (InvalidSpecifier, ValueError):
        pass
    return None


def _eligible_file(row: dict, parsed):
    release, tags, _ = parsed
    return bool(tags) and row["yanked"] is False and _TAG_VERSION.fullmatch(str(release)) is not None


def _newest(snapshot: dict, runtime: RuntimeIdentity) -> str | None:
    rows = snapshot.get("files", [])
    if not isinstance(rows, list) or len(rows) > _MAX_FILES:
        return None
    try:
        best, python = Version(runtime.installed_version), Version(runtime.python_version)
    except InvalidVersion:
        return None
    candidate = None
    for row in rows:
        parsed = _public_file(row)
        if parsed is None or not _eligible_file(row, parsed):
            continue
        ver, tags, requires = parsed
        if ver > best and runtime.tags & tags and requires.contains(python):
            best, candidate = ver, str(ver)
    return candidate


def _urls(target: str) -> tuple[str, str, str, str, str]:
    tag = f"v{target}"
    repo = f"https://github.com/{_REPO}"
    return (f"{repo}/blob/{tag}/docs/updating-brain.md",
            f"https://raw.githubusercontent.com/{_REPO}/{tag}/docs/updating-brain.md",
            f"https://api.github.com/repos/{_REPO}/releases/tags/{tag}",
            f"{repo}/releases/tag/{tag}",
            f"{repo}/releases/download/{tag}/symbiosis-brain-update-{tag}.pyz")


def read_release_status(runtime: RuntimeIdentity) -> ReleaseStatus:
    if _disabled():
        return ReleaseStatus(runtime.installed_version, runtime.running_version, None, None, "disabled")
    cache = _snapshot(_directory())
    checked = _time(cache.get("checked"))
    now = time.time()
    target = _newest(cache, runtime)
    guides = cache.get("guides")
    ready = isinstance(guides, dict) and isinstance(guides.get(target), dict) and guides[target].get("ready") is True
    if cache.get("offline") is True:
        state = "offline"
    elif not checked:
        state = "never_checked"
    elif not 0 <= now - checked < _INTERVAL:
        state = "stale"
    elif target is None:
        state = "current"
    elif not ready:
        state = "guide_pending"
    else:
        state = "available"
    guide, release = (_urls(target)[i] for i in (0, 3)) if target and state == "available" else (None, None)
    return ReleaseStatus(runtime.installed_version, runtime.running_version, target,
                         datetime.fromtimestamp(checked, timezone.utc).isoformat() if checked else None,
                         state, guide, release)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _fetch(url: str, accept: str, limit: int) -> bytes:
    # No inherited proxies, credentials, referer, runtime or vault identifiers.
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    request = Request(url, headers={"Accept": accept, "User-Agent": "symbiosis-brain"})
    deadline = time.monotonic() + 2.0
    data = bytearray()
    with opener.open(request, timeout=2.0) as response:
        while len(data) <= limit:
            if time.monotonic() >= deadline:
                raise TimeoutError("release response deadline exceeded")
            chunk = response.read1(min(65536, limit + 1 - len(data)))
            if not chunk:
                return bytes(data)
            data.extend(chunk)
    raise ValueError("release response exceeds size limit")


def _public_files() -> list[dict]:
    info = json.loads(_fetch(_SIMPLE, "application/vnd.pypi.simple.v1+json", _MAX_CACHE))
    if (not isinstance(info, dict) or info.get("name") != "symbiosis-brain"
            or not isinstance(info.get("files"), list) or len(info["files"]) > _MAX_FILES):
        raise ValueError("unsupported package metadata")
    files = info["files"]
    parsed = [(row, record) for row in files if (record := _public_file(row)) is not None]
    if files and not parsed:
        raise ValueError("package metadata contains no parseable file records")
    return [{key: row.get(key) for key in ("filename", "requires-python", "yanked")}
            for row, record in parsed if _eligible_file(row, record)]


def _guide_ready(target: str) -> bool:
    _, raw, api, _, asset = _urls(target)
    try:
        guide = _fetch(raw, "text/plain", 64 * 1024).decode("utf-8")
        if f"<!-- symbiosis-brain-update v{target} -->" not in guide.splitlines() or asset not in guide:
            return False
        release = json.loads(_fetch(api, "application/vnd.github+json", 256 * 1024))
        return (release.get("tag_name") == f"v{target}" and release.get("draft") is False
                and release.get("prerelease") is False and any(
                    entry.get("name") == f"symbiosis-brain-update-v{target}.pyz" and entry.get("state") == "uploaded"
                    and type(entry.get("size")) is int and entry["size"] > 0 and entry.get("browser_download_url") == asset
                    for entry in release["assets"]))
    except (OSError, ValueError, TypeError, AttributeError, KeyError, RecursionError):
        return False


def refresh_release_cache(*, force: bool = False, runtime: RuntimeIdentity | None = None) -> None:
    if _disabled():
        return
    from .runner import _lease

    root = _directory()
    try:
        root.mkdir(parents=True, exist_ok=True)
        with _lease(root, name="refresh.lock"):
            cache, now = _snapshot(root), time.time()
            attempt = _time(cache.get("attempt"))
            due = not 0 <= now - _time(cache.get("checked")) < _INTERVAL
            if force or (due and not 0 <= now - attempt < _INTERVAL):
                cache["attempt"] = now
                try:
                    rows = _public_files()
                except (OSError, ValueError, RecursionError):
                    cache["offline"] = True
                    atomic_write_text(root / "public.json", json.dumps(cache))
                    return
                cache.update(files=rows, checked=now, offline=False, guides={})
                atomic_write_text(root / "public.json", json.dumps(cache))
            if cache.get("offline") is True or not 0 <= now - _time(cache.get("checked")) < _INTERVAL:
                return
            target = _newest(cache, runtime or current_runtime())
            if target is None:
                return
            guides = cache.get("guides")
            if not isinstance(guides, dict):
                guides = {}
            previous = guides.get(target, {})
            if not isinstance(previous, dict):
                previous = {}
            if force or (previous.get("ready") is not True and not 0 <= now - _time(previous.get("attempt")) < _INTERVAL):
                guides[target] = {"attempt": now, "ready": _guide_ready(target)}
                cache["guides"] = guides
                atomic_write_text(root / "public.json", json.dumps(cache))
    except (OSError, ValueError, RuntimeError):
        # Lock contention, missing home or read-only cache must not hurt Brain.
        pass


def start_refresh(*, force: bool = False) -> threading.Thread | None:
    if _disabled():
        return None
    try:
        worker = threading.Thread(target=refresh_release_cache, kwargs={"force": force}, daemon=True,
                                  name="brain-release-check")
        worker.start()
        return worker
    except RuntimeError:
        return None


def take_notice(runtime: RuntimeIdentity, *, channel: Literal["agent", "tray"],
                status: ReleaseStatus | None = None) -> bool:
    notice = status or read_release_status(runtime)
    if _disabled() or notice.state != "available" or not notice.available_version:
        return False
    # Exclusive creation is cross-process and needs no lock held by HTTP. Reserve
    # a distinct namespace for the future tray; no tray behavior lives here.
    identity = os.path.normcase(str(runtime.prefix)) if channel == "agent" else ""
    key = hashlib.sha256(f"{channel}\0{identity}\0{notice.available_version}".encode()).hexdigest()
    root = _directory()
    try:
        fd = os.open(root / f"notice-{key}", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        return True
    except OSError:
        return False
