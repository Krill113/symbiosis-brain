"""CLI entry-point for Symbiosis Brain user-facing commands.

Subcommands:
  serve            — launch MCP server (delegates to server.main)
  setup            — install Symbiosis Brain into Claude Code
  doctor           — health-check current installation
  uninstall        — remove Symbiosis Brain (vault preserved)
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

# Force UTF-8 on stdout/stderr — Windows defaults to CP1251 which crashes on
# argparse arrows (→), doctor checkmarks (✓/✗), and Cyrillic user-facing copy.
for _stream in (sys.stdout, sys.stderr):
    if _stream.encoding and _stream.encoding.lower() not in ("utf-8", "utf8"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError):
            pass

from symbiosis_brain import action_rules, install_lib, sqlite_health
from symbiosis_brain import storage as storage_mod

DEFAULT_VAULT = Path.home() / "symbiosis-brain-vault"

SB_PERMISSIONS = install_lib.SB_PERMISSIONS

PROMPT_TEXT = """
Symbiosis Brain — shared memory for you and Claude. Notes live in a plain
folder of markdown files, which you can:
  • open in Obsidian for a graph view of everything you know
  • keep under git and sync between machines

Where should the notes folder live?
[default: {default}]
> """


def _settings_path() -> Path:
    return Path.home() / ".claude" / "settings.json"


def _claude_md_path() -> Path:
    return Path.home() / ".claude" / "CLAUDE.md"


def _hook_dir_str() -> str:
    return "~/.claude/hooks"


def _skill_dir() -> Path:
    return Path.home() / ".claude" / "skills"


def _hook_dir() -> Path:
    return Path.home() / ".claude" / "hooks"


def _command_dir() -> Path:
    return Path.home() / ".claude" / "commands"


def _resolve_vault_path() -> Path | None:
    """Resolve vault path with fallback chain:

    1. `SYMBIOSIS_BRAIN_VAULT` env var — set on every live install and free to read.
    2. Parse `claude mcp list` output looking for symbiosis-brain registration.
       Handles paths-with-spaces (quoted or unquoted-as-tail). Deliberately second:
       the command health-checks every MCP server (~7-10s) and starts a second
       `symbiosis-brain serve` against the live vault while doing it.
    3. `DEFAULT_VAULT` if it exists on disk.
    4. None.
    """
    env_vault = os.environ.get("SYMBIOSIS_BRAIN_VAULT")
    if env_vault:
        return Path(env_vault).expanduser()

    try:
        proc = subprocess.run(
            ["claude", "mcp", "list"], capture_output=True, timeout=10,
            text=True, encoding="utf-8", errors="replace",
        )
        registered = _vault_from_mcp_listing(proc.stdout)
        if registered is not None:
            return registered
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass

    if DEFAULT_VAULT.exists():
        return DEFAULT_VAULT
    return None


def _vault_from_mcp_listing(stdout: str | None) -> Path | None:
    """The vault our server is registered with, read from `claude mcp list`
    output; None when it is not registered with a --vault. One parser, two
    readers: _resolve_vault_path, and _register_mcp, which compares it with the
    vault setup was asked for."""
    import shlex

    for line in (stdout or "").splitlines():
        if "symbiosis-brain" not in line or "--vault" not in line:
            continue
        tail = line.split("--vault", 1)[1].strip()
        try:
            tokens = shlex.split(tail, posix=False)
        except ValueError:
            tokens = tail.split()
        if tokens:
            # First token is the vault path (quoted forms come back unstripped from shlex non-posix).
            return Path(tokens[0].strip('"').strip("'"))
    return None


def _same_path(a: Path | str, b: Path | str) -> bool:
    return (os.path.normcase(os.path.abspath(os.path.expanduser(str(a))))
            == os.path.normcase(os.path.abspath(os.path.expanduser(str(b)))))


def _settings_env(settings: Path) -> dict:
    """settings.json's env block as it stands, {} when unreadable or absent."""
    try:
        data = json.loads(settings.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    env = data.get("env") if isinstance(data, dict) else None
    return env if isinstance(env, dict) else {}


def _check_mcp_running() -> bool:
    """Best-effort check that the MCP server starts and responds."""
    # For v0.1 we just verify the package is importable; deep MCP-roundtrip in v0.2.
    try:
        from symbiosis_brain import server  # noqa
        return True
    except ImportError:
        return False


SKILL_NAMES = ("brain-init", "brain-recall", "brain-save", "brain-project-init",
               "brain-welcome", "brain-tools", "brain-backfill-gists", "brain-autolearn")

# Subdirectories of a skill that never leave the maintainer's machine. `evals/` holds
# real session digests; CLAUDE.md forbids shipping non-synthetic material, and a user
# has no use for someone else's transcripts.
SKILL_COPY_EXCLUDE_DIRS = ("evals",)

# Bash is the single source of truth. All shipped hooks are .sh (the Python hook
# shims were removed to kill dual-maintenance drift). brain-pre-action-trigger.sh
# also runs from the tools repo via $SYMBIOSIS_BRAIN_TOOLS, but we ship it too so a
# fresh install has it locally; brain-sync.sh backs the SessionEnd vault sync.
HOOK_FILES_SH = (
    "sb-hooklib.sh",
    "brain-session-start.sh",
    "brain-save-trigger.sh",
    "brain-save-marker.sh",
    "brain-pre-action-trigger.sh",
    "brain-sync.sh",
    "sb-statusline.sh",
    "sb-export.sh",
    "sb-line.sh",
    "sb-base-statusline.sh",
)

# Hooks whose CONTENT doctor compares against the package. Upgrading the package
# does not touch ~/.claude/hooks — copying happens only from setup/--repair
# (install_cli.py:245-266) — so an upgrade without --repair silently keeps the old
# bash next to the new python. The first three are the hooks Stage 2 changed: the
# model bridge lives in sb-export.sh, --hook-started-at in brain-save-trigger.sh,
# and the bridge's own startup in brain-session-start.sh (CP-5, Task 5.3).
#
# brain-pre-action-trigger.sh cannot go stale for an install registered by THIS
# installer — the PreToolUse command it writes is 'bash
# "$SYMBIOSIS_BRAIN_TOOLS/hooks/…"' (install_lib.py:226-229), which always reads
# straight out of the current package. But the file is copied into hook_dir the
# same as the other three (it is in HOOK_FILES_SH), and a legacy install can
# still be registered against THAT copy — three different command prefixes are
# ours in the wild (install_lib.py's OUR_HOOK_SCRIPTS comment) — so checking it
# too costs nothing on a fresh install and catches the legacy one.
STALE_CHECKED_HOOKS = ("sb-export.sh", "brain-save-trigger.sh",
                       "brain-session-start.sh", "brain-pre-action-trigger.sh")


def _hook_is_stale(name: str, hook_dir: Path) -> bool:
    """True when the installed hook differs from the packaged one.

    Line endings are normalized: git may check the repo out with CRLF, and that is
    not a content difference. A file missing on either side is NOT stale — a
    missing hook is check 3's finding, and reporting it twice reads as two
    separate breakages.
    """
    try:
        installed = (hook_dir / name).read_text(encoding="utf-8", errors="replace")
        packaged = (_packaged_hooks_dir() / name).read_text(encoding="utf-8",
                                                            errors="replace")
    except OSError:
        return False
    return installed.replace("\r\n", "\n") != packaged.replace("\r\n", "\n")


# Slash commands shipped with the package. /brain-sync used to exist only on the
# author's machine — hooks/README.md documented the manual sync mode and a fresh
# install had no way to reach it.
COMMAND_FILES = ("brain-sync.md",)


def _packaged_skills_dir() -> Path:
    """Path to skills/ shipped with the package (wheel force-include or dev checkout)."""
    return install_lib.packaged_dir(__file__, "skills")


def _packaged_hooks_dir() -> Path:
    """Path to hooks/ shipped with the package (wheel force-include or dev checkout)."""
    return install_lib.packaged_dir(__file__, "hooks")


def _packaged_commands_dir() -> Path:
    """Path to commands/ shipped with the package (wheel force-include or dev checkout)."""
    return install_lib.packaged_dir(__file__, "commands")


def _mcp_add(vault_path: Path):
    return subprocess.run(
        ["claude", "mcp", "add", "-s", "user", "symbiosis-brain", "--",
         "symbiosis-brain", "serve", "--vault", str(vault_path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
    )


def _register_mcp(vault_path: Path, *, replace: bool = False) -> Path | None:
    """Register our MCP server for `vault_path`. Returns the vault it was
    registered with BEFORE this call — None if it was not registered, or if the
    listing could not be read.

    An existing registration is left alone unless `replace` is set and it points
    somewhere else. `replace` is what an explicit `setup --vault` means: the old
    code returned on the mere word "symbiosis-brain" in the listing, so a move
    printed "Done" while every session kept the old vault (backlog, 2026-08-29).
    A replace is remove + add; if the add then fails, the old registration is
    put back before raising — a failed move must not leave the user with no
    memory server at all.
    """
    try:
        # encoding is explicit on purpose. `text=True` alone decodes with the
        # locale's preferred encoding, and `claude mcp list` emits UTF-8: on a
        # localised Windows (cp1251 here) a single unmapped byte killed the
        # reader thread, and subprocess handed back an EMPTY stdout instead of
        # raising. The check below then found no "symbiosis-brain", ran the add
        # anyway, and setup died on "already exists" and rolled itself back —
        # the idempotency guard was present the whole time, just fed nothing.
        listing = subprocess.run(
            ["claude", "mcp", "list"], capture_output=True, timeout=30,
            text=True, encoding="utf-8", errors="replace",
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as e:
        # `claude mcp list` health-checks every registered server, so 10s was simply
        # too tight and the scary wording made a harmless timeout look like a failed
        # install. Nothing is lost: on an existing install the server is already there.
        print(f"WARN: `claude mcp list` did not answer in time ({e}). "
              f"MCP registration skipped (the server is most likely already "
              f"registered). Verify with `claude mcp list`, or add it manually: "
              f"claude mcp add -s user symbiosis-brain -- "
              f"symbiosis-brain serve --vault {vault_path}")
        return None

    registered = _vault_from_mcp_listing(listing.stdout)
    if registered is not None:
        if not replace or _same_path(registered, vault_path):
            return registered
        remove = subprocess.run(
            ["claude", "mcp", "remove", "-s", "user", "symbiosis-brain"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
        )
        if remove.returncode != 0:
            raise RuntimeError(f"`claude mcp remove` failed, the registration for "
                               f"{registered} is unchanged: {remove.stderr}")
        add = _mcp_add(vault_path)
        if add.returncode != 0:
            restored = _mcp_add(registered).returncode == 0
            raise RuntimeError(
                f"`claude mcp add` failed: {add.stderr}. The previous registration "
                f"({registered}) was " + ("restored." if restored else
                "NOT restored - run: claude mcp add -s user symbiosis-brain -- "
                f"symbiosis-brain serve --vault {registered}"))
        return registered

    if "symbiosis-brain" in (listing.stdout or ""):
        # Registered, but not in a form that names a --vault: leave it be.
        if replace:
            print("WARN: symbiosis-brain is registered without a readable --vault; "
                  "left as is. Re-register it by hand to point at "
                  f"{vault_path}: claude mcp remove -s user symbiosis-brain, then "
                  f"claude mcp add -s user symbiosis-brain -- symbiosis-brain serve "
                  f"--vault {vault_path}")
        return None

    add = _mcp_add(vault_path)
    if add.returncode != 0:
        raise RuntimeError(f"`claude mcp add` failed: {add.stderr}")
    return None


def _copy_skills(target_dir: Path) -> list[str]:
    """Copy shipped skills into target_dir. Returns names missing from the package.

    Copies the whole skill directory — SKILL.md plus references/** recursively —
    skipping SKILL_COPY_EXCLUDE_DIRS. Per file: identical → skip, different →
    backup_file() then overwrite. Until brain-autolearn shipped, every skill was a
    lone SKILL.md and this copied exactly that one file; its two reference files
    would have been dropped on the floor.
    """
    target_dir.mkdir(parents=True, exist_ok=True)
    src_root = _packaged_skills_dir()
    missing: list[str] = []
    for name in SKILL_NAMES:
        src_dir = src_root / name
        if not (src_dir / "SKILL.md").exists():
            print(f"WARN: skill {name} not found in package, skipping")
            missing.append(name)
            continue
        for src in sorted(src_dir.rglob("*")):
            if not src.is_file():
                continue
            rel = src.relative_to(src_dir)
            if any(part in SKILL_COPY_EXCLUDE_DIRS for part in rel.parts[:-1]):
                continue
            dst = target_dir / name / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            if dst.exists():
                if dst.read_text(encoding="utf-8", errors="replace") == \
                        src.read_text(encoding="utf-8", errors="replace"):
                    continue  # identical, skip
                install_lib.backup_file(dst)
            shutil.copyfile(src, dst)
    return missing


def _copy_hooks(target_dir: Path) -> list[str]:
    """Copy shipped hooks into target_dir. Returns names missing from the package."""
    target_dir.mkdir(parents=True, exist_ok=True)
    src_root = _packaged_hooks_dir()
    missing: list[str] = []
    for name in HOOK_FILES_SH:
        src = src_root / name
        if not src.exists():
            print(f"WARN: hook {name} missing in package, skipping")
            missing.append(name)
            continue
        dst = target_dir / name
        if dst.exists() and dst.read_text(encoding="utf-8", errors="replace") == src.read_text(encoding="utf-8", errors="replace"):
            continue
        if dst.exists():
            install_lib.backup_file(dst)
        shutil.copyfile(src, dst)
        try:
            dst.chmod(dst.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
        except OSError:
            pass  # Windows etc. — chmod is no-op
    return missing


def _copy_commands(target_dir: Path) -> list[str]:
    """Copy shipped slash commands into target_dir. Returns names missing from the package."""
    target_dir.mkdir(parents=True, exist_ok=True)
    src_root = _packaged_commands_dir()
    missing: list[str] = []
    for name in COMMAND_FILES:
        src = src_root / name
        if not src.exists():
            print(f"WARN: command {name} missing in package, skipping")
            missing.append(name)
            continue
        dst = target_dir / name
        if dst.exists() and dst.read_text(encoding="utf-8") == src.read_text(encoding="utf-8"):
            continue
        if dst.exists():
            install_lib.backup_file(dst)
        shutil.copyfile(src, dst)
    return missing


def _ask_vault_path(default: Path) -> Path:
    try:
        answer = input(PROMPT_TEXT.format(default=default)).strip()
    except EOFError:
        print(
            "\nNo interactive stdin (headless/CI) — cannot ask where the vault should live.\n"
            "Pass it explicitly: `symbiosis-brain setup claude-code --vault <path>`\n"
            "(or `--repair`, if it is already configured).",
            file=sys.stderr,
        )
        sys.exit(1)
    return Path(answer).expanduser() if answer else default


def _restore_latest_bak(target: Path) -> bool:
    backups = sorted(target.parent.glob(f"{target.name}.bak.*"))
    if not backups:
        return False
    shutil.copyfile(backups[-1], target)
    return True


def cmd_setup(args):
    repair = getattr(args, "repair", False)
    if getattr(args, "vault", None):
        vault = Path(args.vault).expanduser()
    elif repair:
        vault = _resolve_vault_path() or DEFAULT_VAULT
    else:
        vault = _ask_vault_path(DEFAULT_VAULT)

    # After the priority swap in _resolve_vault_path (env var before `claude mcp
    # list`), an inherited SYMBIOSIS_BRAIN_VAULT silently steers the install to a
    # different vault than the one already registered. Name the source so that
    # is visible instead of a quiet surprise, and refuse a --repair that would
    # otherwise scaffold a brand-new vault at a path the owner did not ask for.
    origin = ("from SYMBIOSIS_BRAIN_VAULT"
              if os.environ.get("SYMBIOSIS_BRAIN_VAULT") else "resolved")
    print(f"Vault: {vault} ({origin})")
    if repair and not vault.exists():
        print(f"ERROR: --repair points at a vault that does not exist: {vault}. "
              f"Run without --repair to create it, or unset SYMBIOSIS_BRAIN_VAULT.")
        return 1

    settings = _settings_path()
    claude_md = _claude_md_path()
    skill_dir = _skill_dir()
    hook_dir = Path(_hook_dir_str().replace("~", str(Path.home())))
    command_dir = _command_dir()

    settings_existed = settings.exists()
    claude_md_existed = claude_md.exists()
    settings_pre_backup = install_lib.backup_file(settings) if settings_existed else None
    claude_md_pre_backup = install_lib.backup_file(claude_md) if claude_md_existed else None

    # Track files we create so we can clean them up on rollback
    created_files: list[Path] = []

    mcp_registered = False
    # An explicit --vault is the owner saying where the vault is: it overrides
    # the env value and the MCP registration. Without it (repair, the prompt)
    # whatever is already configured wins, as it always did.
    explicit_vault = bool(getattr(args, "vault", None))
    env_vault_before = _settings_env(settings).get("SYMBIOSIS_BRAIN_VAULT")
    registered_before: Path | None = None

    try:
        install_lib.scaffold_vault(vault)
        install_lib.merge_settings_json(
            settings,
            hook_dir=_hook_dir_str(),
            statusline_cmd=f"bash {_hook_dir_str()}/sb-statusline.sh",
            permissions=SB_PERMISSIONS,
            vault_path=str(vault),
            tools_path=str(_packaged_hooks_dir().parent),
            override_env={"SYMBIOSIS_BRAIN_VAULT": str(vault)} if explicit_vault else None,
        )
        install_lib.append_claude_md_block(claude_md)

        # Track pre-existing skill/hook/command files BEFORE copying so we don't
        # delete unrelated user files
        skills_pre_existing: set[Path] = set()
        hooks_pre_existing: set[Path] = set()
        commands_pre_existing: set[Path] = set()
        # Whole tree, not just SKILL.md: a skill ships references/** too (brain-autolearn
        # has two), and a rollback that only knows about SKILL.md leaves those behind in
        # ~/.claude/skills/<name>/references/.
        for name in SKILL_NAMES:
            d = skill_dir / name
            if d.is_dir():
                skills_pre_existing.update(f for f in d.rglob("*") if f.is_file())
        for name in HOOK_FILES_SH:
            f = hook_dir / name
            if f.exists():
                hooks_pre_existing.add(f)
        for name in COMMAND_FILES:
            f = command_dir / name
            if f.exists():
                commands_pre_existing.add(f)

        missing_skills = _copy_skills(skill_dir)
        missing_hooks = _copy_hooks(hook_dir)
        missing_commands = _copy_commands(command_dir)

        # After copy, anything new (not pre-existing) is ours to rollback
        for name in SKILL_NAMES:
            d = skill_dir / name
            if d.is_dir():
                created_files.extend(f for f in sorted(d.rglob("*"))
                                     if f.is_file() and f not in skills_pre_existing)
        for name in HOOK_FILES_SH:
            f = hook_dir / name
            if f.exists() and f not in hooks_pre_existing:
                created_files.append(f)
        for name in COMMAND_FILES:
            f = command_dir / name
            if f.exists() and f not in commands_pre_existing:
                created_files.append(f)

        if missing_skills or missing_hooks or missing_commands:
            # Пакет не довёз часть файлов (например баг сборки wheel). Бросаем
            # ДО регистрации MCP — сработает существующий except-блок ниже:
            # восстановит settings.json/CLAUDE.md из бэкапа, удалит уже
            # скопированные наши файлы и завершится sys.exit(1) вместо «Готово».
            parts = []
            if missing_skills:
                parts.append(f"skills: {', '.join(missing_skills)}")
            if missing_hooks:
                parts.append(f"hooks: {', '.join(missing_hooks)}")
            if missing_commands:
                parts.append(f"commands: {', '.join(missing_commands)}")
            raise RuntimeError(
                "the package is missing part of the setup payload (" + "; ".join(parts) + "). "
                "This looks like a build bug — reinstall the package and re-run "
                "`symbiosis-brain setup claude-code --repair`."
            )

        registered_before = _register_mcp(vault, replace=explicit_vault)
        mcp_registered = True

        # Stage-1 action-recall: compile action-rules.tsv now so the very
        # first PreToolUse hook after setup already has fresh rules to match
        # against, instead of waiting for the first brain_sync. Best-effort —
        # a failure here must not roll back an otherwise-successful setup.
        try:
            from symbiosis_brain.action_rules import compile_action_rules
            compile_action_rules(vault)
        except Exception:
            pass
    except Exception as e:
        print(f"setup failed: {e}\nRolling back...", file=sys.stderr)

        # Restore settings.json
        if settings_pre_backup:
            shutil.copyfile(settings_pre_backup, settings)
        elif settings.exists() and not settings_existed:
            settings.unlink()

        # Restore CLAUDE.md
        if claude_md_pre_backup:
            shutil.copyfile(claude_md_pre_backup, claude_md)
        elif claude_md.exists() and not claude_md_existed:
            claude_md.unlink()

        # Remove skill/hook files we created
        for f in created_files:
            try:
                f.unlink()
            except OSError:
                pass

        # Unregister MCP if we registered it
        if mcp_registered:
            try:
                subprocess.run(["claude", "mcp", "remove", "symbiosis-brain"],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10)
            except (FileNotFoundError, subprocess.TimeoutExpired):
                pass

        print(f"Vault kept at {vault} (not deleted).", file=sys.stderr)
        sys.exit(1)

    moved_from = [str(p) for p in (env_vault_before, registered_before)
                  if p and not _same_path(p, vault)]
    if explicit_vault and moved_from:
        print(f"Vault changed: {moved_from[0]} -> {vault}\n"
              "The notes were NOT copied: the old vault stays where it was. "
              "Restart every Claude Code window to pick up the new one.")
    print(
        f"Done. Vault: {vault}\n"
        "If Obsidian is missing, I will offer to install it after you restart Claude Code.\n"
        "Restart Claude Code and I will introduce myself."
    )
    resources = Path("brain-save/reminders")
    if all((root / resources / name).is_file()
           for root in (_packaged_skills_dir(), skill_dir)
           for name in ("authoring.md", "run.md")):
        print('Field checks: after restart, verify the Brain connection and vault access. '
              'Then try "Next time we use the exporter, check whether the fix helped." '
              'Your agent reports at wrap-up. '
              'Setup does not create checks. See the README: '
              'https://github.com/Krill113/symbiosis-brain#field-checks')
    else:
        print("Field checks are unavailable: the installed skill resources are incomplete.")


def _report_action_rules(vault: Path) -> int:
    """Whether the recall rules were compiled at all. Returns 1 if an issue.

    The matcher check above asks whether the hook is wired; this asks whether
    it has anything to say. Only the first was ever made, so an install with
    zero compiled rules printed a green "Action-recall OK" while recall did
    nothing — the report was about the plumbing and read as being about the
    water.
    """
    meta_path = vault / ".index" / action_rules.META_BASENAME
    if not meta_path.exists():
        print("✗ Action rules   NONE COMPILED (no action-rules.meta.json)"
              " — run `symbiosis-brain compile-action-rules`")
        return 1
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        compiled = int(meta.get("rules_compiled") or 0)
        total = int(meta.get("rules_total") or 0)
    except Exception as e:
        # Unreadable is not healthy. An OK here would be the exact defect this
        # section exists to remove.
        print(f"⚠ Action rules   cannot read {meta_path.name}: {e}")
        return 0
    if total == 0 and compiled == 0 and not any((
        meta.get("skipped"), meta.get("unmatched_patterns"),
        meta.get("prompt_route_warnings"), meta.get("kept_previous"),
        meta.get("validation") == "unavailable",
    )):
        print("✓ Action rules   OK (no action rules declared)")
        return 0
    skipped = [s for s in (meta.get("skipped") or []) if isinstance(s, dict)]
    if compiled < total and skipped:
        # Recompiling does not help a rule the compiler refused: the fix is in
        # the route itself, so name each one and where it lives. A bare count
        # sent people to a command that would refuse the same rule again.
        state = "NONE COMPILED" if compiled == 0 else "PARTIAL"
        print(f"✗ Action rules   {state} ({compiled} of {total} compiled)"
              f" — skipped {len(skipped)}:")
        for s in skipped:
            print(f"    - {s.get('id') or '?'}: {s.get('reason') or 'no reason given'}")
        print(f"    Fix the route in {vault / 'tool-routing.local.json'},"
              " then run `symbiosis-brain compile-action-rules`")
        return 1
    if compiled == 0:
        print(f"✗ Action rules   NONE COMPILED ({total} declared)"
              " — run `symbiosis-brain compile-action-rules`")
        return 1
    if compiled < total:
        print(f"✗ Action rules   PARTIAL ({compiled} of {total} compiled)"
              " — run `symbiosis-brain compile-action-rules`")
        return 1
    print(f"✓ Action rules   OK ({compiled} compiled)")
    return 0


def _report_vector_index(vault: Path) -> int:
    """Whether every note is in the vector index. Returns 1 if an issue.

    On 2026-09-02 every surface reported health while notes_vec was empty and
    semantic search was dead: outside brain_status, which a person has to think
    to run, nothing compared the two counts.

    Read-only, and deliberately NOT through Storage — that runs migrations, and
    an instrument that changes what it inspects is not a diagnostic.
    """
    db_path = vault / ".index" / "brain.db"
    try:
        ro = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
        try:
            drift = storage_mod.vector_drift(ro)
        finally:
            ro.close()
    except Exception as e:
        print(f"⚠ Vector index   cannot read: {e}")
        return 0
    if drift is None:
        # Not "there is no index": this connection could not ask. Saying the
        # stronger thing is how the first version of this check announced an
        # empty index against a vault holding 1628 of them.
        print("⚠ Vector index   could not be read (sqlite-vec unavailable here)")
        return 0
    notes, vec = drift
    if notes != vec:
        print(f"✗ Vector index   INCOMPLETE ({notes} notes, {vec} indexed)"
              " — semantic search is degraded; restart the server to rebuild")
        return 1
    print(f"✓ Vector index   OK ({vec} of {notes} indexed)")
    return 0


def _pid_is_alive(pid: int) -> bool | None:
    """True / False / None when it cannot be told.

    NOT `os.kill(pid, 0)`. That is the POSIX idiom for "does this process
    exist", but Windows has no signals and CPython implements os.kill there
    through TerminateProcess — the argument is an exit code, not a no-op. The
    POSIX one-liner would therefore KILL the process doctor came to ask about.
    search.py:431 says the same thing, which is the only reason this was caught
    before it ran. Do not "simplify" this back.

    Two Windows details, each of which silently empties the check:

    * argtypes/restype are mandatory — without them ctypes truncates the handle
      on x64 and the answer becomes meaningless (see the vault note on the
      vacuous None test).
    * ERROR_ACCESS_DENIED means the process EXISTS and belongs to someone else.
      Reading any zero handle as "gone" declares a live foreign process dead.

    Caveat no API can remove: pids are reused, so a match is not proof that
    this is the same process that wrote the file.
    """
    if pid <= 0:
        return None
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True          # exists, not ours
        except OSError:
            return None
        return True

    import ctypes
    from ctypes import wintypes

    ERROR_INVALID_PARAMETER, ERROR_ACCESS_DENIED, SYNCHRONIZE = 87, 5, 0x00100000
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        k32.CloseHandle.restype = wintypes.BOOL
        handle = k32.OpenProcess(SYNCHRONIZE, False, pid)
        if handle:
            k32.CloseHandle(handle)
            return True
        err = ctypes.get_last_error()
    except Exception:
        return None
    if err == ERROR_INVALID_PARAMETER:
        return False
    if err == ERROR_ACCESS_DENIED:
        return True
    return None


# Minutes a search waits on the reindex lock, and after how long the lock is
# broken automatically. These mirror search._REINDEX_LOCK_WAIT_S and
# _REINDEX_LOCK_STALE_S, restated rather than imported because importing
# search pulls numpy into a command that must stay light. Restating a number is
# how two numbers start disagreeing, so a test asserts these still match the
# originals — the duplicate is allowed, the drift is not.
_REINDEX_WAIT_MIN = 3
_REINDEX_STALE_MIN = 30


def _report_reindex_lock(vault: Path) -> int:
    """Print the reindex lock's state. Returns 1 if it is an issue, else 0.

    Every search waits on this lock for search._REINDEX_LOCK_WAIT_S before
    giving up, so one left behind by a killed process is minutes of silence per
    query with nothing on screen to explain it.
    """
    import hashlib
    import tempfile
    import time

    db_path = vault / ".index" / "brain.db"
    tag = hashlib.sha256(str(db_path).encode()).hexdigest()[:12]
    lockfile = Path(tempfile.gettempdir()) / f"sb-reindex-{tag}.lock"
    try:
        if not lockfile.exists():
            print("✓ Reindex lock   OK (not held)")
            return 0
        age_s = int(time.time() - lockfile.stat().st_mtime)
        pid_line = lockfile.read_text(encoding="utf-8").splitlines()[:1]
        pid = int(pid_line[0]) if pid_line and pid_line[0].strip().isdigit() else 0
    except OSError as e:
        print(f"⚠ Reindex lock   cannot read: {e}")
        return 0

    mins = age_s // 60
    alive = _pid_is_alive(pid)
    if alive is True:
        # Held by something running: that is a reindex in progress, not a fault.
        print(f"✓ Reindex lock   held {mins}m by live pid {pid} (reindex in progress)")
        return 0
    if alive is False:
        # Says what it costs and what happens next, rather than only "delete
        # this". The check itself was right on its first live run — 29 minutes
        # of a dead pid holding the lock — but the advice beside it was not: the
        # lock is swept automatically at the stale threshold, so "delete it" as
        # a bare imperative invents an urgency that is not there. Tests could
        # not catch that; they ask whether the state is detected, never whether
        # the sentence about it is true.
        print(f"✗ Reindex lock   HELD {mins}m by pid {pid}, which is NOT running"
              f" — every search waits up to {_REINDEX_WAIT_MIN}m on it."
              f" It is broken automatically at {_REINDEX_STALE_MIN}m;"
              f" delete {lockfile} now if you would rather not wait")
        return 1
    # Unknown is reported as unknown. Saying "no process holds it" from the file's
    # age alone is a guess, and acting on that guess deletes a live process's lock.
    print(f"⚠ Reindex lock   held {mins}m by pid {pid}; could not determine whether"
          f" that process is running — check before deleting {lockfile}")
    return 0


def cmd_doctor(args) -> int:
    issues = 0
    sb_perms: list[str] = []
    # Filled only when settings.json parsed: a missing file keeps this empty, so the
    # "file absent" case prints exactly what it printed before.
    missing_perms: list[str] = []

    # 1. MCP server
    if _check_mcp_running():
        print("✓ MCP server     OK (package imports)")
    else:
        print("✗ MCP server     FAIL (cannot import symbiosis_brain)")
        issues += 1

    # 2. settings.json
    s = _settings_path()
    settings_ok = False
    if s.exists():
        try:
            data = json.loads(s.read_text(encoding="utf-8"))
            hooks = data.get("hooks", {})
            sl = (data.get("statusLine") or {}).get("command", "")
            perms = (data.get("permissions") or {}).get("allow", [])
            sb_perms = [p for p in perms if p.startswith("mcp__symbiosis-brain__")]
            # Set inclusion, not a count: `len(sb_perms) >= 7` passed with any one
            # name missing, which is exactly how a tool goes silently unusable
            # (spec §8.2). The list is written only by setup/--repair.
            granted = set(perms)
            missing_perms = [p for p in SB_PERMISSIONS if p not in granted]
            settings_ok = (bool(hooks.get("SessionStart")) and "sb-statusline" in sl
                           and not missing_perms)
        except Exception:
            pass
    if settings_ok:
        print(f"✓ Settings.json  OK (hooks + statusLine + {len(sb_perms)} permissions)")
    else:
        print("✗ Settings.json  FAIL (missing hooks/statusLine/permissions)")
        if missing_perms:
            print(f"                 missing tool permissions: {', '.join(missing_perms)}")
            print("                 run `symbiosis-brain setup claude-code --repair`")
        issues += 1

    # 3. Hooks
    hook_dir = _hook_dir()
    required_hooks = ("brain-session-start.sh", "brain-save-trigger.sh",
                      "brain-sync.sh", "sb-statusline.sh",
                      "sb-hooklib.sh", "sb-export.sh", "brain-save-marker.sh")
    missing_hooks = [h for h in required_hooks if not (hook_dir / h).exists()]
    if not missing_hooks:
        print(f"✓ Hooks          OK ({len(required_hooks)}/{len(required_hooks)} present)")
    else:
        print(f"✗ Hooks          MISSING: {', '.join(missing_hooks)}")
        issues += 1

    # 3b. Installed hooks vs the packaged copies (spec §8.2). An upgrade without
    # --repair keeps the OLD bash while the new python expects the new one, and
    # doctor used to print "All OK" through exactly that. Same shape as the
    # action-recall STALE check below (install_cli.py:586-608).
    stale_hooks = [h for h in STALE_CHECKED_HOOKS if _hook_is_stale(h, hook_dir)]
    if stale_hooks:
        print(f"✗ Hooks          STALE: {', '.join(stale_hooks)} "
              f"(differ from the packaged copy — run "
              f"`symbiosis-brain setup claude-code --repair`)")
        issues += 1

    # 4. Skills
    skill_dir = _skill_dir()
    missing_skills = [s for s in SKILL_NAMES if not (skill_dir / s / "SKILL.md").exists()]
    if not missing_skills:
        print(f"✓ Skills         OK ({len(SKILL_NAMES)}/{len(SKILL_NAMES)} present)")
    else:
        print(f"✗ Skills         MISSING: {', '.join(missing_skills)}")
        issues += 1

    # 5. Slash commands
    command_dir = _command_dir()
    missing_commands = [c for c in COMMAND_FILES if not (command_dir / c).exists()]
    if not missing_commands:
        print(f"✓ Commands       OK ({len(COMMAND_FILES)}/{len(COMMAND_FILES)} present)")
    else:
        print(f"✗ Commands       MISSING: {', '.join(missing_commands)}")
        issues += 1

    # Resolved once and reused by both blocks below: _resolve_vault_path() may
    # shell out to `claude mcp list`, which is the most expensive thing doctor does.
    vault = _resolve_vault_path()

    # 6. SQLite engine (WAL-Reset detector — report only, never patch: the fix
    # ships with CPython 3.15, and patching the interpreter's sqlite3.dll or
    # swapping in APSW was rejected deliberately).
    sqlite_version = sqlite3.sqlite_version
    sqlite_note = sqlite_health.sqlite_warning(sqlite_version)
    if sqlite_note is None:
        print(f"✓ SQLite         {sqlite_version} (WAL-Reset fix present)")
    else:
        # A warning, NOT an issue: the parking is a decision, not a defect to fix here.
        print(f"⚠ SQLite         {sqlite_note}")

    # quick_check runs ALWAYS — owner decision 3 names it as part of what doctor does.
    # Measured 1.87 s on the live 24 MB vault, against the ~10 s `claude mcp list`
    # doctor already pays for above. Guarded on db_path.exists(): a fresh install that
    # has never run `serve` has no brain.db yet, and that is not corruption to report —
    # it is the same "nothing to check yet" case as vault being unconfigured below.
    if vault is not None:
        db_path = vault / ".index" / "brain.db"
        if db_path.exists():
            ok, detail = sqlite_health.quick_check(db_path)
            if ok:
                print("✓ quick_check    ok")
            else:
                print(f"✗ quick_check    {detail}")
                issues += 1

            # --deep adds the expensive one: integrity_check also walks index-vs-table
            # cross-references, which quick_check skips.
            if getattr(args, "deep", False):
                ok, detail = sqlite_health.integrity_check(db_path)
                if ok:
                    print("✓ integrity_check ok")
                else:
                    print(f"✗ integrity_check {detail}")
                    issues += 1

    # 7. Vault
    if vault and vault.exists() and (vault / "reference" / "scope-taxonomy.md").exists():
        print(f"✓ Vault          OK ({vault})")
    else:
        print(f"✗ Vault          FAIL ({vault or 'not configured'})")
        issues += 1

    # 8. CLAUDE.md
    cm = _claude_md_path()
    if install_lib.has_marker(cm, install_lib.CLAUDE_MD_MARKER):
        print("✓ CLAUDE.md      OK (Symbiosis Brain block present)")
    else:
        print("✗ CLAUDE.md      FAIL (block missing)")
        issues += 1

    # 9. Action-recall matcher — only meaningful once our PreToolUse hook is
    # actually installed. `setup claude-code` widened the matcher to include
    # PowerShell, but merge_settings_json only runs from `setup`; an install
    # that predates that change keeps its old Bash-only matcher forever
    # unless someone re-runs setup, and nothing else told them to.
    if s.exists():
        try:
            pre_tool_use = (json.loads(s.read_text(encoding="utf-8"))
                             .get("hooks", {}).get("PreToolUse", []))
        except Exception:
            pre_tool_use = []
        our_entries = [
            e for e in pre_tool_use
            if isinstance(e, dict)
            and any("brain-pre-action-trigger.sh" in (h.get("command") or "")
                    for h in e.get("hooks", []) if isinstance(h, dict))
        ]
        if our_entries:
            if any("PowerShell" in (e.get("matcher") or "") for e in our_entries):
                print("✓ Action-recall  OK (PreToolUse matcher covers PowerShell)")
            else:
                print("✗ Action-recall  STALE (PreToolUse matcher predates PowerShell support)")
                issues += 1

    # 10. Action rules actually compiled. The check above asks whether the hook
    # is wired; this asks whether it has anything to say. They are different
    # failures and only the first was ever detected, so an install with zero
    # compiled rules printed a green "Action-recall OK" and recall did nothing.
    if vault is not None:
        issues += _report_action_rules(vault)

    # 11. Vector index completeness. On 2026-09-02 every surface reported health
    # while notes_vec was empty and semantic search was dead: nothing compared
    # the two counts outside brain_status, which a person has to think to run.
    # Read-only, and deliberately NOT through Storage — that runs migrations,
    # and an instrument that changes what it inspects is not a diagnostic.
    if vault is not None and (vault / ".index" / "brain.db").exists():
        issues += _report_vector_index(vault)

    # 12. A reindex lock nobody holds. Every search waits on it for
    # _REINDEX_LOCK_WAIT_S before giving up, so a lock left by a killed process
    # is minutes of silence per query with nothing to explain it.
    if vault is not None:
        issues += _report_reindex_lock(vault)

    print()
    if issues:
        print(f"{issues} issue(s) found. Run `symbiosis-brain setup claude-code --repair` to fix.")
        return 1
    print("All OK.")
    return 0


def cmd_uninstall(args) -> int:
    s = _settings_path()
    cm = _claude_md_path()
    skill_dir = _skill_dir()
    hook_dir = _hook_dir()

    # Restore from latest .bak
    for target in (s, cm):
        backups = sorted(target.parent.glob(f"{target.name}.bak.*"))
        if backups:
            shutil.copyfile(backups[-1], target)

    # Remove our skills
    for name in SKILL_NAMES:
        d = skill_dir / name
        if d.exists():
            shutil.rmtree(d)

    # Remove our hooks (not sb-statusline.sh — others might depend on it; but spec says clean)
    for h in HOOK_FILES_SH:
        f = hook_dir / h
        if f.exists():
            f.unlink()

    # Remove our slash commands
    for c in COMMAND_FILES:
        f = _command_dir() / c
        if f.exists():
            f.unlink()

    # Unregister MCP
    try:
        subprocess.run(["claude", "mcp", "remove", "symbiosis-brain"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass

    print("Symbiosis Brain removed. The vault is preserved — delete it by hand "
          "if you want a clean slate.")
    return 0


def cmd_serve(args):
    # Delegate to existing MCP server entry-point
    from symbiosis_brain import server
    sys.argv = ["symbiosis-brain"] + args.passthrough
    server.main()


def cmd_compile_action_rules(args) -> int:
    """Recompile the vault's action rules and report what came out.

    doctor names this command, and before it existed here it lived only behind
    `python -m symbiosis_brain` for the hooks — the advice could not be followed.
    The exit code is doctor's verdict on the result, so a rule that is still
    refused stays visible instead of reading as fixed.
    """
    vault = Path(args.vault).expanduser() if args.vault else _resolve_vault_path()
    if vault is None or not vault.exists():
        print("✗ Vault not found — pass --vault PATH or run "
              "`symbiosis-brain setup claude-code`", file=sys.stderr)
        return 1
    action_rules.compile_action_rules(vault)
    return _report_action_rules(vault)


def _package_version() -> str:
    from importlib.metadata import PackageNotFoundError, version
    try:
        return version("symbiosis-brain")
    except PackageNotFoundError:
        return "unknown"


def _client_command(args, command: str) -> int:
    if args.target == "opencode":
        from importlib import import_module

        backend = import_module("symbiosis_brain.adapters.opencode.install")
        return getattr(backend, f"cmd_{command}")(args)
    return {"setup": cmd_setup, "doctor": cmd_doctor,
            "uninstall": cmd_uninstall}[command](args)


def cmd_setup_client(args) -> int:
    return _client_command(args, "setup")


def cmd_doctor_client(args) -> int:
    return _client_command(args, "doctor")


def cmd_uninstall_client(args) -> int:
    return _client_command(args, "uninstall")


def cmd_codex_hooks(args) -> int:
    """Render hook configuration for review; do not install it."""
    from importlib import import_module

    backend = import_module("symbiosis_brain.adapters.codex.manual")
    return backend.run_cli(["hooks", "--executable", args.executable,
                            "--vault", args.vault])


def cmd_init_vault(args) -> int:
    """Create the shared vault skeleton without installing a client."""
    vault = Path(args.vault).expanduser().resolve()
    install_lib.scaffold_vault(vault)
    print(f"Vault initialized: {vault}")
    return 0


def cmd_resources(args) -> int:
    """Print a packaged resource path without changing a client profile."""
    if args.hermes:
        plugin = Path(__file__).resolve().parent / "adapters" / "hermes" / "plugin"
        if not all((plugin / name).is_file() for name in ("plugin.yaml", "__init__.py")):
            print("Packaged Hermes plugin is missing; reinstall the package.", file=sys.stderr)
            return 1
        print(plugin)
        return 0
    if args.routing:
        routing = Path(__file__).resolve().parent / "data" / "tool-routing.json"
        if not routing.is_file():
            print("Packaged routing catalog is missing; reinstall the package.", file=sys.stderr)
            return 1
        print(routing)
        return 0
    skills = _packaged_skills_dir()
    if not skills.is_dir() or not (skills / "brain-init" / "SKILL.md").is_file():
        print("Packaged skills are missing; reinstall the package.", file=sys.stderr)
        return 1
    print(skills.resolve())
    return 0


def cmd_update_status(args) -> int:
    from dataclasses import asdict
    from importlib.metadata import PackageNotFoundError

    from symbiosis_brain.update import command, release_status

    if args.refresh:
        worker = release_status.start_refresh(force=True)
        if worker is not None:
            worker.join(timeout=8)
    status = release_status.read_release_status(release_status.current_runtime(server=False))
    try:
        editable = command.is_editable_install()
    except (PackageNotFoundError, OSError, ValueError, AttributeError):
        # Unreadable install metadata must not hide the cached release status.
        editable = False
    if args.json:
        result = asdict(status)
        if editable:
            result["update_path"] = "source-checkout"
        print(json.dumps(result))
    else:
        print(f"Brain {status.installed_version}: {status.state}")
        if status.available_version:
            print(f"Latest eligible cached release: {status.available_version}")
        if editable:
            print("Editable installation: update from the source checkout, not with 'symbiosis-brain update'.")
        if status.guide_url:
            print(f"Update guide: {status.guide_url}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="symbiosis-brain")
    parser.add_argument("--version", action="version",
                        version=f"%(prog)s {_package_version()}")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_serve = sub.add_parser("serve", help="Launch MCP server", add_help=False)
    p_serve.add_argument("passthrough", nargs=argparse.REMAINDER,
                         help="Args forwarded to MCP server (e.g. --vault PATH)")
    p_serve.set_defaults(func=cmd_serve)

    p_codex_hooks = sub.add_parser("codex-hooks", help="Print Codex hooks JSON for manual setup")
    p_codex_hooks.add_argument("--executable", required=True,
                               help="Installed symbiosis-brain executable")
    p_codex_hooks.add_argument("--vault", required=True, help="Explicit vault directory")
    p_codex_hooks.set_defaults(func=cmd_codex_hooks)

    p_init = sub.add_parser("init-vault", help="Create a vault without installing a client")
    p_init.add_argument("--vault", required=True, help="Explicit vault directory")
    p_init.set_defaults(func=cmd_init_vault)

    p_resources = sub.add_parser("resources", help="Locate packaged resources")
    resource = p_resources.add_mutually_exclusive_group(required=True)
    resource.add_argument("--hermes", action="store_true",
                          help="Print the manual Hermes plugin directory")
    resource.add_argument("--skills", action="store_true",
                          help="Print the canonical skills directory")
    resource.add_argument("--routing", action="store_true",
                          help="Print the packaged tool-routing catalog")
    p_resources.set_defaults(func=cmd_resources)

    p_status = sub.add_parser("update-status", help="Read cached release status")
    p_status.add_argument("--json", action="store_true", help="Print machine-readable status")
    p_status.add_argument("--refresh", action="store_true", help="Request a bounded check unless disabled")
    p_status.set_defaults(func=cmd_update_status)

    if sys.platform == "win32":
        def open_tray(_args):
            from symbiosis_brain.update.tray_state import start

            return 0 if start() else 1

        sub.add_parser("tray", help="Start or open the Windows tray companion").set_defaults(func=open_tray)

    p_setup = sub.add_parser("setup", help="Install a client integration")
    p_setup.add_argument("target", choices=["claude-code", "opencode"])
    p_setup.add_argument("--repair", action="store_true",
                         help="Fix only broken pieces, skip interactive question")
    p_setup.add_argument("--vault", help="Override vault path (skips prompt)")
    p_setup.add_argument("--config-dir", help="OpenCode configuration directory")
    p_setup.add_argument("--node", help="Node executable for the OpenCode installer")
    p_setup.set_defaults(func=cmd_setup_client)

    p_doctor = sub.add_parser("doctor", help="Health check")
    p_doctor.add_argument("target", nargs="?", default="claude-code",
                          choices=["claude-code", "opencode"])
    p_doctor.add_argument("--deep", action="store_true",
                          help="also run PRAGMA integrity_check on the vault database")
    p_doctor.add_argument("--config-dir", help="OpenCode configuration directory")
    p_doctor.add_argument("--node", help="Node executable for the OpenCode installer")
    p_doctor.set_defaults(func=cmd_doctor_client)

    p_compile = sub.add_parser("compile-action-rules",
                               help="Recompile action rules from tool routing")
    p_compile.add_argument("--vault", help="Vault path (default: the installed one)")
    p_compile.set_defaults(func=cmd_compile_action_rules)

    p_uninstall = sub.add_parser("uninstall", help="Remove a client integration")
    p_uninstall.add_argument("target", nargs="?", default="claude-code",
                             choices=["claude-code", "opencode"])
    p_uninstall.add_argument("--config-dir", help="OpenCode configuration directory")
    p_uninstall.add_argument("--node", help="Node executable for the OpenCode installer")
    p_uninstall.set_defaults(func=cmd_uninstall_client)

    return parser


def main():
    # Hook transports must not parse or reject client-supplied arguments here.
    if len(sys.argv) > 1 and sys.argv[1] == "codex-hook":
        from importlib import import_module

        backend = import_module("symbiosis_brain.adapters.codex.supervisor")
        sys.exit(backend.run_cli(sys.argv[2:]) or 0)
    if len(sys.argv) > 1 and sys.argv[1] == "packaged-sync":
        from importlib import import_module

        backend = import_module("symbiosis_brain.adapters.codex.sync_launcher")
        sys.exit(backend.run_cli(sys.argv[2:]) or 0)

    # Legacy compat: if first arg starts with `--vault`, treat the whole call as `serve <args>`.
    # Old MCP registrations call `symbiosis-brain --vault PATH`; new is `symbiosis-brain serve --vault PATH`.
    if len(sys.argv) > 1 and sys.argv[1].startswith("--vault"):
        sys.argv = [sys.argv[0], "serve", *sys.argv[1:]]

    # Special-case `serve`: pass all remaining args through to server.main()
    # without argparse validation (argparse REMAINDER doesn't capture --options in subparsers).
    if len(sys.argv) > 1 and sys.argv[1] == "serve":

        class _ServeArgs:
            passthrough = sys.argv[2:]
            func = staticmethod(cmd_serve)

        cmd_serve(_ServeArgs())
        return

    parser = build_parser()
    args = parser.parse_args()
    sys.exit(args.func(args) or 0)


if __name__ == "__main__":
    main()
