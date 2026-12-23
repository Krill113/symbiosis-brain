"""Build the read-only tagged helper, or generate/verify its official wheel baseline."""

import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src/symbiosis_brain"
MANIFEST = SRC / "data/update-v0.8.0.json"
OLD_WHEEL = "symbiosis_brain-0.7.10-py3-none-any.whl"
# SHA-256 from the exact PyPI 0.7.10 release metadata, not a local build.
OLD_HASH = "a0dbba2637097c46aa0b188afbc95f16ba473ae910c0e5dad1aefc3344c44a83"
PARSER = "node_modules/jsonc-parser"
JSONC_FILES = ("LICENSE.md", *(f"lib/umd/impl/{name}.js" for name in ("parser", "scanner", "string-intern")))


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def target_resources() -> tuple[dict[str, bytes], dict[str, dict]]:
    files = {f"skills/{p.relative_to(ROOT / 'skills').as_posix()}": p.read_bytes()
             for p in (ROOT / "skills").glob("*/**/*.md")
             if p.name == "SKILL.md" or "references" in p.parts
             or p.parent == ROOT / "skills/brain-save/reminders"}
    skills = sorted(files)
    claude = [*skills, "templates/claude-md-block.md", "commands/brain-sync.md",
              *(p.relative_to(ROOT).as_posix() for p in sorted((ROOT / "hooks").glob("*.sh")))]
    codex = [*skills, "templates/codex/hooks.json"]
    dist = ROOT / "opencode/dist"
    oc = ["opencode/manifest.json", *("opencode/" + p["path"] for p in json.loads(
        (dist / "manifest.json").read_bytes())["files"])]
    for key in set(claude + codex) - files.keys():
        files[key] = (ROOT / key).read_bytes()
    # Text tracked outside opencode/dist may be checked out with CRLF on Windows.
    # Use canonical LF for target comparison, while the official old hashes stay exact.
    files = {key: raw.replace(b"\r\n", b"\n") for key, raw in files.items()}
    for key in oc:
        files[key] = (dist / key.removeprefix("opencode/")).read_bytes()
    return files, {
        "claude-code": {"files": sorted(claude), "verify": ["binding", "claude-settings", "claude-instructions"]},
        "opencode": {"files": sorted(skills + oc), "verify": ["binding", "opencode-receipt", "opencode-tui", "opencode-commands"]},
        "codex": {"files": sorted(codex), "verify": ["binding", "codex-hooks", "codex-skills"]},
        "mcp": {"files": [], "verify": ["binding"]},
    }


def build_manifest(old_wheel: Path) -> bytes:
    if old_wheel.name != OLD_WHEEL or digest(old_wheel.read_bytes()) != OLD_HASH:
        raise ValueError("not the official 0.7.10 wheel")
    targets, adapters = target_resources()
    with ZipFile(old_wheel) as z:
        old_names = set(z.namelist())
        sources = {key: {"old": digest(z.read(f"symbiosis_brain/{key}")) if f"symbiosis_brain/{key}" in old_names else None,
                         "target": digest(raw)} for key, raw in targets.items()}
    data = {"schema": 1, "starting_version": "0.7.10", "target": "0.8.0",
            "guide_url": "https://github.com/Krill113/symbiosis-brain/blob/v0.8.0/docs/updating-brain.md",
            "layouts": ["uv-tool", "pip-venv"], "migrations": [], "old_wheel_sha256": OLD_HASH,
            "sources": sources, "adapters": adapters}
    return (json.dumps(data, indent=2, sort_keys=True) + "\n").encode()


def verify_release(tag: str, wheels: list[Path], helper: Path) -> None:
    manifest_bytes = MANIFEST.read_bytes()
    manifest = json.loads(manifest_bytes)
    target = manifest["target"]
    root_url = "https://github.com/Krill113/symbiosis-brain"
    guide_url = f"{root_url}/blob/v{target}/docs/updating-brain.md"
    expected_helper = f"symbiosis-brain-update-v{target}.pyz"
    if tag != f"v{target}" or manifest["guide_url"] != guide_url or helper.name != expected_helper:
        raise ValueError("release tag, manifest guide, or helper filename does not agree")
    guide = (ROOT / "docs/updating-brain.md").read_text(encoding="utf-8")
    if (f"<!-- symbiosis-brain-update {tag} -->" not in guide.splitlines()
            or f"{root_url}/releases/download/{tag}/{expected_helper}" not in guide):
        raise ValueError("tagged guide does not advertise this helper")
    for link in ("README.md", "docs/claude-code-setup.md", "docs/codex-quickstart.md", "opencode/README.md",
                 "CHANGELOG.md", f"docs/release-notes/{tag}.md"):
        if guide_url not in (ROOT / link).read_text(encoding="utf-8"):
            raise ValueError(f"missing tagged guide link in {link}")
    prefix = "symbiosis_brain/"
    manifest_member = prefix + MANIFEST.relative_to(SRC).as_posix()
    with ZipFile(helper) as artifact:
        if artifact.read(manifest_member) != manifest_bytes:
            raise ValueError("helper manifest bytes differ")
    for wheel in wheels:
        with ZipFile(wheel) as artifact:
            if artifact.read(manifest_member) != manifest_bytes:
                raise ValueError(f"wheel manifest bytes differ: {wheel.name}")
            info = artifact.read(f"symbiosis_brain-{target}.dist-info/METADATA")
            if f"Version: {target}".encode() not in info.splitlines():
                raise ValueError("wheel version differs from release tag")
            for name, hashes in manifest["sources"].items():
                raw = artifact.read(prefix + name)
                if not name.startswith("opencode/"):
                    raw = raw.replace(b"\r\n", b"\n")
                if digest(raw) != hashes["target"]:
                    raise ValueError(f"wheel managed file differs: {name}")
            for name in ("update/windows/widget.ps1", "update/windows/brain-hats.png", "update/windows/brain.ico"):
                if artifact.read(prefix + name) != (SRC / name).read_bytes():
                    raise ValueError(f"widget file differs: {name}")
    print(f"Verified {tag} guide, helper and {len(wheels)} wheel(s)")


def build_helper(out: Path) -> Path:
    manifest_bytes = MANIFEST.read_bytes()
    manifest = json.loads(manifest_bytes)
    targets, adapters = target_resources()
    if manifest["adapters"] != adapters or {k: v["target"] for k, v in manifest["sources"].items()} != {
        k: digest(v) for k, v in targets.items()
    } or manifest["old_wheel_sha256"] != OLD_HASH:
        raise ValueError("stale update manifest")
    return _package_helper(out, manifest_bytes)


def _package_helper(out: Path, manifest_bytes: bytes) -> Path:
    members = {"__main__.py": b"from symbiosis_brain.update.inspect_cli import main\nraise SystemExit(main())\n",
               "symbiosis_brain/__init__.py": b"",
               "symbiosis_brain/update/__init__.py": (SRC / "update/__init__.py").read_bytes(),
               "symbiosis_brain/data/update-v0.8.0.json": manifest_bytes}
    for path in ("update/inventory.py", "update/inspect_cli.py", "update/runner.py", "update/adapters.py",
                 "update/windows_locks.py", "install_lib.py", "adapters/__init__.py",
                 "adapters/codex/__init__.py", "adapters/codex/hook_template.py"):
        members[f"symbiosis_brain/{path}"] = (SRC / path).read_bytes()
    for path in JSONC_FILES:
        members[f"symbiosis_brain/opencode/{PARSER}/{path}"] = (ROOT / "opencode/dist" / PARSER / path).read_bytes()
    out.mkdir(parents=True, exist_ok=True)
    target = json.loads(manifest_bytes)['target']
    dest = out / f"symbiosis-brain-update-v{target}.pyz"
    with ZipFile(dest, "w") as z:
        for path, data in sorted(members.items()):
            z.writestr(ZipInfo(path), data, compress_type=ZIP_DEFLATED)
    return dest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--old-wheel", type=Path)
    parser.add_argument("--tag")
    parser.add_argument("--verify-wheel", action="append", type=Path, default=[])
    parser.add_argument("--write-manifest", action="store_true", help="regenerate using the verified official wheel")
    args = parser.parse_args()
    if args.write_manifest and args.old_wheel is None:
        parser.error("--write-manifest needs --old-wheel")
    if args.old_wheel:
        expected = build_manifest(args.old_wheel)
        if args.write_manifest:
            MANIFEST.write_bytes(expected)
        elif MANIFEST.read_bytes() != expected:
            parser.error("manifest differs from the verified wheel or checkout resources")
        print("Verified official 0.7.10 managed baseline")
    if bool(args.tag) != bool(args.verify_wheel) or (args.tag and (not args.out or not args.old_wheel)):
        parser.error("release verification needs --tag, --verify-wheel, --old-wheel and --out")
    if args.out:
        helper = build_helper(args.out)
        print(helper)
        if args.tag:
            verify_release(args.tag, args.verify_wheel, helper)
    elif args.old_wheel is None:
        parser.error("provide --out or --old-wheel")


if __name__ == "__main__":
    main()
