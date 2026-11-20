"""Identity and revision of managed Markdown notes."""
import hashlib
import os
import stat
from pathlib import Path

from symbiosis_brain.sync import MATERIAL_DIRS, SKIP_FILES


def note_revision(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def managed_note_path(vault: Path, path: str) -> tuple[str, Path]:
    relative = Path(path)
    parts = relative.parts
    if relative.anchor or ".." in parts:
        raise ValueError("path must be within vault")
    if (not parts or parts[0].startswith(".")
            or not os.path.normcase(parts[-1]).endswith(".md")
            or os.path.normcase(parts[-1]) in {os.path.normcase(n) for n in SKIP_FILES}
            or any(os.path.normcase(p) in MATERIAL_DIRS for p in parts[:-1])
            or any(":" in p or p.endswith((" ", ".")) for p in parts)):
        raise ValueError("path is not a managed Markdown note")
    current = vault.resolve()
    canonical = []
    for i, part in enumerate(parts):
        candidate = current / part
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            canonical.extend(parts[i:])
            return Path(*canonical).as_posix(), current.joinpath(*parts[i:])
        if stat.S_ISLNK(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError("managed note paths cannot traverse links")
        if not (stat.S_ISREG(info.st_mode) if i == len(parts) - 1 else stat.S_ISDIR(info.st_mode)):
            raise ValueError("path is not a regular managed note")
        if os.name == "nt":
            # Refuse aliases such as DOS short names; preserve real spelling for the index.
            part = next((name for name in os.listdir(current) if name == part), None) or next(
                (name for name in os.listdir(current) if os.path.normcase(name) == os.path.normcase(candidate.name)), None
            )
            if part is None:
                raise ValueError("path uses an unsupported alias")
        canonical.append(part)
        current /= part
    return Path(*canonical).as_posix(), current
