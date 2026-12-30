"""Lightweight console entry; hook budgets start before installer imports."""
from __future__ import annotations

import sys


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "update":
        from symbiosis_brain.update.command import main as update_main

        return update_main(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == "hermes-recall":
        from symbiosis_brain.adapters.hermes.recall import main as hermes_recall

        return hermes_recall(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == "codex-hook":
        from importlib import import_module

        backend = import_module("symbiosis_brain.adapters.codex.supervisor")
        sys.exit(backend.run_cli(sys.argv[2:]) or 0)
    from symbiosis_brain.install_cli import main as install_main

    return install_main()
