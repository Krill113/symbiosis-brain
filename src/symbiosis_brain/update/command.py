"""One-command update entry point."""

import argparse
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import replace
from importlib.metadata import distribution
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from zipfile import BadZipFile, ZipFile

_MAX_ASSET = 4 * 1024 * 1024


class _AssetRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        url = urlsplit(newurl)
        if (url.scheme != "https" or url.netloc != "release-assets.githubusercontent.com"
                or urlsplit(req.full_url).netloc != "github.com"):
            raise ValueError("unexpected release asset redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _download(url: str, size: int) -> bytes:
    opener = build_opener(ProxyHandler({}), _AssetRedirect())
    request = Request(url, headers={"User-Agent": "symbiosis-brain"})
    end = time.monotonic() + 15
    data = bytearray()
    with opener.open(request, timeout=5) as response:
        while len(data) <= size:
            if time.monotonic() >= end:
                raise TimeoutError("release download timed out")
            chunk = response.read1(min(65536, size + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
    return bytes(data)


def is_editable_install() -> bool:
    installed = distribution("symbiosis-brain")
    origin = next((f for f in installed.files or () if f.name == "direct_url.json"
                   and f.parent.name.endswith(".dist-info")), None)
    if origin is None:
        return False
    data = json.loads(origin.locate().read_text(encoding="utf-8"))
    return bool(data.get("dir_info", {}).get("editable"))


def _runtime():
    from .release_status import current_runtime

    if is_editable_install():
        raise ValueError("editable installation was left unchanged")
    return current_runtime(server=False)


def _verified_helper() -> tuple[bytes, str]:
    from packaging.version import Version

    from . import release_status

    runtime = _runtime()
    target = release_status._newest({"files": release_status._public_files()}, replace(runtime, installed_version="0"))
    if target is None or Version(target) < Version(runtime.installed_version):
        raise ValueError("no compatible official release for this installation")
    _, _, api, _, url = release_status._urls(target)
    filename = f"symbiosis-brain-update-v{target}.pyz"
    release = json.loads(release_status._fetch(api, "application/vnd.github+json", 256 * 1024))
    if release["tag_name"] != f"v{target}" or release["draft"] is not False or release["prerelease"] is not False:
        raise ValueError("no published stable update helper for this release")
    assets = [entry for entry in release["assets"] if entry.get("name") == filename]
    if len(assets) != 1:
        raise ValueError("no unique tagged update helper for this release")
    asset = assets[0]
    size, digest = asset.get("size"), asset.get("digest")
    if (asset.get("state") != "uploaded" or asset.get("browser_download_url") != url
            or type(size) is not int or not 0 < size <= _MAX_ASSET
            or not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest)):
        raise ValueError("invalid official update helper metadata")
    data = _download(url, size)
    if len(data) != size or f"sha256:{hashlib.sha256(data).hexdigest()}" != digest:
        raise ValueError("update helper size or digest did not match")
    with ZipFile(io.BytesIO(data)) as archive:
        member = archive.getinfo(f"symbiosis_brain/data/update-v{target}.json")
        if member.file_size > _MAX_ASSET or json.loads(archive.read(member))["target"] != target:
            raise ValueError("update helper manifest does not match the release")
    return data, filename


def _launcher_pids() -> list[int]:
    # Windows venv and console-script shims stay alive until their Python child exits.
    import ctypes
    from ctypes import wintypes

    class Entry(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD),
                    ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
                    ("parent", wintypes.DWORD), ("priority", wintypes.LONG), ("flags", wintypes.DWORD),
                    ("name", wintypes.WCHAR * 260)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    for function in (kernel.Process32FirstW, kernel.Process32NextW):
        function.argtypes = (wintypes.HANDLE, ctypes.POINTER(Entry))
        function.restype = wintypes.BOOL
    snapshot = kernel.CreateToolhelp32Snapshot(2, 0)  # TH32CS_SNAPPROCESS
    if snapshot == ctypes.c_void_p(-1).value:
        raise OSError("Could not identify Windows update launcher processes.")
    try:
        processes = {}
        entry = Entry(size=ctypes.sizeof(Entry))
        found = kernel.Process32FirstW(snapshot, ctypes.byref(entry))
        while found:
            processes[entry.pid] = entry.parent, entry.name.lower()
            found = kernel.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel.CloseHandle(snapshot)
    pids = [os.getpid()]
    parent = os.getppid()
    if processes.get(parent, (0, ""))[1] in {"python.exe", "pythonw.exe"}:
        pids.append(parent)
        parent = processes[parent][0]
    if processes.get(parent, (0, ""))[1] == "symbiosis-brain.exe":
        pids.append(parent)
    return pids


def _launch(asset: bytes, filename: str, approvals: list[str], tray: bool) -> int:
    base = Path(sys._base_executable).resolve(strict=True)
    if base.is_relative_to(Path(sys.prefix).resolve()):
        raise ValueError("independent base Python unavailable; use the documented isolated bootstrap")
    argv = [str(base), "-I", "-S", "-X", "utf8"]
    flags = ["apply", *(f"--approve={approval}" for approval in approvals)]
    if os.name != "nt":
        with tempfile.TemporaryDirectory(prefix="sb-update-") as temp:
            helper = Path(temp) / filename
            helper.write_bytes(asset)
            return subprocess.run([*argv, str(helper), *flags], stdin=subprocess.DEVNULL, cwd=base.parent).returncode

    directory = Path(tempfile.mkdtemp(prefix="sb-update-"))
    helper = directory / filename
    try:
        helper.write_bytes(asset)
        flags.extend(f"--wait-for={pid}" for pid in _launcher_pids())
        console = sys.stdout.isatty()
        subprocess.Popen([*argv, str(helper), *flags], stdin=subprocess.DEVNULL,
                         stdout=sys.stdout, stderr=subprocess.DEVNULL,
                         creationflags=0 if console else subprocess.CREATE_NO_WINDOW, cwd=base.parent)
    except (OSError, ValueError):
        helper.unlink(missing_ok=True)
        directory.rmdir()
        raise
    if tray:
        return 0  # The worker owns the redirected stdout pipe and final status.
    if console:
        print("pending: Update will run after this launcher exits. The final result will appear here.", flush=True)
    return 3


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="symbiosis-brain update", description=__doc__)
    parser.add_argument("--bootstrap", action="store_true", help="apply from an independent release-pinned install")
    parser.add_argument("--approve", action="append", default=[], metavar="ID")
    parser.add_argument("--tray", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.bootstrap and args.tray:
        parser.error("--bootstrap cannot be combined with --tray")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if args.bootstrap:
        from .inspect_cli import main as apply_main

        return apply_main(["apply", *(f"--approve={approval}" for approval in args.approve)])
    try:
        asset, filename = _verified_helper()
        return _launch(asset, filename, args.approve, args.tray)
    except (OSError, ValueError, BadZipFile, KeyError, TypeError, AttributeError, RecursionError,
            subprocess.SubprocessError) as exc:
        message = " ".join(str(exc).split())
        print(f"needs_action: Update not started. {message[:360]}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
