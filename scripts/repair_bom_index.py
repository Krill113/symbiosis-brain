"""Offline index repair for explicitly reviewed BOM notes. See docs/guarded-note-operations.md."""


import argparse
from pathlib import Path

from symbiosis_brain.markdown_parser import load_frontmatter
from symbiosis_brain.note_io import managed_note_path
from symbiosis_brain.search import SearchEngine
from symbiosis_brain.sections import reject_nested_bom_header
from symbiosis_brain.storage import Storage
from symbiosis_brain.sync import VaultSync, _content_hash


def repair(sync: VaultSync, search: SearchEngine, path: str) -> None:
    path, file = managed_note_path(sync.vault_path, path)
    text = file.read_text(encoding="utf-8")
    reject_nested_bom_header(text.encode("utf-8"))
    if not text.startswith(chr(0xfeff) + "---") or not load_frontmatter(text).metadata:
        raise ValueError(f"Not a leading BOM with YAML metadata: {path}")
    old = sync.storage.get_note(path)
    if not old or old["content_hash"] != _content_hash(text):
        raise ValueError(f"Missing or changed since indexing: {path}")
    if not search._vec_enabled:
        raise RuntimeError("Vector index unavailable")
    # A matching file hash skips normal sync; a present stale vector skips drift repair.
    sync.sync_one(path)
    note = sync.storage.get_note(path)
    search.index_note(path, f"{note['title']}\n{note['content']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vault", type=Path, required=True)
    parser.add_argument("paths", nargs="+")
    args = parser.parse_args()
    db = args.vault / ".index" / "brain.db"
    if not db.is_file():
        parser.error("Expected an existing vault index")
    storage = Storage(db)
    try:
        sync = VaultSync(args.vault, storage)
        search = SearchEngine(storage)
        for path in args.paths:
            repair(sync, search, path)
            print(f"Reindexed: {path}")
    finally:
        storage.close()
