"""Render hook configuration on stdout; never install or mutate user profiles."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Sequence

from symbiosis_brain.install_lib import packaged_dir

from .hook_template import render_hook_template


def render_hooks(executable: Path, vault: Path) -> dict:
    """Return a fresh JSON-compatible template, without touching either path."""
    package_init = Path(__file__).resolve().parents[2] / "__init__.py"
    template = packaged_dir(str(package_init), "templates") / "codex" / "hooks.json"
    return render_hook_template(template.read_text(encoding="utf-8"), executable, vault)


def run_cli(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m symbiosis_brain.adapters.codex.manual",
        description="Print hook JSON for manual review. No profile files are written.",
    )
    parser.add_argument("operation", choices=["hooks"])
    parser.add_argument("--executable", required=True)
    parser.add_argument("--vault", required=True)
    args = parser.parse_args(argv)
    try:
        output = render_hooks(Path(args.executable), Path(args.vault))
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(run_cli())
