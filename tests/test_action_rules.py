"""Tests for the action-rules compiler (Stage 1 action-recall).

compile_action_rules() merges the default + local tool-routing catalogs,
keeps only class:"action" routes with command_triggers, validates each
regex against its own test_match/test_nomatch vectors via `grep -E`
(the rules are POSIX ERE, not Python `re` — see module docstring), and
writes a flat TSV + a meta.json summary under <vault>/.index/.
"""
from __future__ import annotations

import json
import shutil

from pathlib import Path

import pytest

# health-checked absolute bash; bare "bash" is the WSL stub on Windows CI.
# Package form for imports from the repo root, bare form under pytest prepend mode.
try:
    from tests._bash_resolver import _bash, require_tool
except ImportError:  # pragma: no cover - pytest prepend mode
    from _bash_resolver import _bash, require_tool

from symbiosis_brain import action_rules as ar

# Same resolver the compiler uses (PATH, then Git-for-Windows roots derived
# from bash/git) — a dev box whose PATH lacks Git\usr\bin still runs these.
_GREP = ar._find_grep()


@pytest.fixture(autouse=True)
def _require_grep():
    """A plain skipif here made every test in this file vanish silently when grep did
    not resolve — 31 of them, six added by the action-rule checkpoint. On CI that is a
    failure (the same M3 rule the bash resolver follows); on a dev box it stays a skip."""
    require_tool(
        _GREP, "grep",
        "grep not found — cannot validate ERE rules; probed PATH and the "
        "Git-for-Windows roots. Install Git for Windows.",
    )


def _write_local(vault: Path, routes: list[dict]) -> None:
    (vault / "tool-routing.local.json").write_text(
        json.dumps(routes, ensure_ascii=False), encoding="utf-8"
    )


VALID_RULE = {
    "id": "git-reset-hard-after-fetch",
    "class": "action",
    "priority": 84,
    "command_triggers": {
        "bash": [{"re": "(^|[;&|]+)[[:space:]]*git[[:space:]]+reset[[:space:]]+--hard[[:space:]]+origin/"}],
        "powershell": [{"re": "(^|[;&|]+)[[:space:]]*git[[:space:]]+reset[[:space:]]+--hard[[:space:]]+origin/"}],
    },
    "hint": "Never reset --hard origin/* right after fetch: a failed fetch leaves a stale ref. [[mistakes/x]]",
    "test_match": {
        "bash": ["git reset --hard origin/main"],
        "powershell": ["git reset --hard origin/main"],
    },
    "test_nomatch": {
        "bash": ["git reset --soft HEAD~1"],
        "powershell": ["git reset HEAD README.md"],
    },
}

# Synthetic throughout (id, hint, wikilink target, vectors) — fixtures never mirror
# a real vault or a real tool-routing.local.json; a Cyrillic hint with a newline and
# a wikilink is all the round-trip test needs.
CYRILLIC_RULE = {
    "id": "stop-daemon-by-image-name",
    "class": "action",
    "priority": 88,
    "command_triggers": {
        "bash": [{"re": "(^|[;&|]+)[[:space:]]*[Tt][Aa][Ss][Kk][Kk][Ii][Ll][Ll].*(/|//)+[Ii][Mm][[:space:]]*demo"}],
    },
    "hint": "Останавливай демон по PID, а не по имени образа — под тем же именем живут соседи.\nСмотри [[mistakes/y]].",
    "test_match": {"bash": ["taskkill //IM demo.exe //F"]},
    "test_nomatch": {"bash": ["taskkill //PID 42 //F"]},
}

BAD_VECTOR_RULE = {
    "id": "bad-vector-rule",
    "class": "action",
    "priority": 70,
    "command_triggers": {"bash": [{"re": "^echo hi$"}]},
    "hint": "should be dropped — nomatch vector actually matches",
    "test_match": {"bash": ["echo hi"]},
    "test_nomatch": {"bash": ["echo hi"]},  # matches -> must be excluded
}

BAD_MATCH_RULE = {
    "id": "bad-match-rule",
    "class": "action",
    "priority": 65,
    "command_triggers": {"bash": [{"re": "^this-will-never-match-xyz$"}]},
    "hint": "should be dropped — match vector does not match",
    "test_match": {"bash": ["totally different command"]},
    "test_nomatch": {"bash": ["echo hi"]},
}

TAB_RULE = {
    "id": "tab-in-regex-rule",
    "class": "action",
    "priority": 60,
    "command_triggers": {"bash": [{"re": "^echo\thi$"}]},
    "hint": "should be dropped — tab char would corrupt the TSV",
    "test_match": {"bash": ["echo\thi"]},
    "test_nomatch": {"bash": ["echo hi"]},
}


def test_valid_compilation_writes_tsv_and_meta(tmp_path):
    _write_local(tmp_path, [VALID_RULE, CYRILLIC_RULE])
    out = ar.compile_action_rules(tmp_path)

    assert out == tmp_path / ".index" / "action-rules.tsv"
    assert out.exists()
    rows = [
        line.split("\t")
        for line in out.read_text(encoding="utf-8").splitlines()
        if line
    ]
    # git-reset rule has both bash+powershell triggers -> 2 rows; stop-daemon only bash -> 1 row
    assert len(rows) == 3
    for row in rows:
        assert len(row) == 4
    ids = {row[1] for row in rows}
    assert ids == {"git-reset-hard-after-fetch", "stop-daemon-by-image-name"}
    tools = {row[0] for row in rows}
    assert tools == {"bash", "powershell"}

    meta_path = tmp_path / ".index" / "action-rules.meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["rules_total"] == 2
    assert meta["rules_compiled"] == 2
    assert meta["skipped"] == []
    assert "compiled_at" in meta
    # ISO-8601 parseable
    import datetime as _dt
    _dt.datetime.fromisoformat(meta["compiled_at"])


def test_failing_test_match_vector_excludes_rule(tmp_path):
    _write_local(tmp_path, [VALID_RULE, BAD_MATCH_RULE])
    ar.compile_action_rules(tmp_path)
    meta = json.loads((tmp_path / ".index" / "action-rules.meta.json").read_text(encoding="utf-8"))
    assert meta["rules_total"] == 2
    assert meta["rules_compiled"] == 1
    skipped_ids = {s["id"] for s in meta["skipped"]}
    assert "bad-match-rule" in skipped_ids


def test_failing_test_nomatch_vector_excludes_rule(tmp_path):
    _write_local(tmp_path, [VALID_RULE, BAD_VECTOR_RULE])
    ar.compile_action_rules(tmp_path)
    meta = json.loads((tmp_path / ".index" / "action-rules.meta.json").read_text(encoding="utf-8"))
    assert meta["rules_compiled"] == 1
    skipped_ids = {s["id"] for s in meta["skipped"]}
    assert "bad-vector-rule" in skipped_ids


def test_tab_in_regex_excludes_rule(tmp_path):
    _write_local(tmp_path, [VALID_RULE, TAB_RULE])
    out = ar.compile_action_rules(tmp_path)
    meta = json.loads((tmp_path / ".index" / "action-rules.meta.json").read_text(encoding="utf-8"))
    skipped_ids = {s["id"] for s in meta["skipped"]}
    assert "tab-in-regex-rule" in skipped_ids
    # and no literal tab survived into the TSV (would corrupt column count)
    for line in out.read_text(encoding="utf-8").splitlines():
        cols = line.split("\t")
        assert len(cols) == 4


def test_hint_tsv_roundtrip_and_cyrillic_and_wikilink(tmp_path):
    _write_local(tmp_path, [CYRILLIC_RULE])
    out = ar.compile_action_rules(tmp_path)
    lines = [ln for ln in out.read_text(encoding="utf-8").splitlines() if ln]
    assert len(lines) == 1
    tool, rule_id, regex, hint_field = lines[0].split("\t")
    assert tool == "bash"
    assert rule_id == "stop-daemon-by-image-name"
    # hint_field is ready to be dropped straight into a JSON string literal
    restored = json.loads('"' + hint_field + '"')
    assert restored == (
        "Останавливай демон по PID, а не по имени образа — под тем же именем живут соседи. "
        "Смотри [[mistakes/y]]."
    )
    assert "\n" not in hint_field
    assert "\t" not in hint_field


def test_order_by_priority_desc_then_id_asc(tmp_path):
    low = dict(BAD_MATCH_RULE)  # will be excluded, not part of ordering
    r_a = {
        "id": "zzz-low-priority",
        "class": "action",
        "priority": 10,
        "command_triggers": {"bash": [{"re": "^alpha$"}]},
        "hint": "a",
        "test_match": {"bash": ["alpha"]},
        "test_nomatch": {"bash": ["beta"]},
    }
    r_b = {
        "id": "aaa-high-priority",
        "class": "action",
        "priority": 99,
        "command_triggers": {"bash": [{"re": "^beta$"}]},
        "hint": "b",
        "test_match": {"bash": ["beta"]},
        "test_nomatch": {"bash": ["alpha"]},
    }
    r_c = {
        "id": "bbb-mid-priority",
        "class": "action",
        "priority": 50,
        "command_triggers": {"bash": [{"re": "^gamma$"}]},
        "hint": "c",
        "test_match": {"bash": ["gamma"]},
        "test_nomatch": {"bash": ["delta"]},
    }
    _write_local(tmp_path, [r_a, r_b, r_c])
    out = ar.compile_action_rules(tmp_path)
    ids = [ln.split("\t")[1] for ln in out.read_text(encoding="utf-8").splitlines() if ln]
    assert ids == ["aaa-high-priority", "bbb-mid-priority", "zzz-low-priority"]


def test_grep_unavailable_skips_without_raising(tmp_path, monkeypatch):
    _write_local(tmp_path, [VALID_RULE])
    monkeypatch.setattr(ar, "_find_grep", lambda: None)
    out = ar.compile_action_rules(tmp_path)
    assert out.exists()
    assert out.read_text(encoding="utf-8") == ""
    meta = json.loads((tmp_path / ".index" / "action-rules.meta.json").read_text(encoding="utf-8"))
    assert meta["rules_compiled"] == 0
    assert meta["rules_total"] == 1
    assert meta["skipped"][0]["id"] == "git-reset-hard-after-fetch"
    assert "grep" in meta["skipped"][0]["reason"].lower()


def test_no_action_routes_writes_empty_tsv(tmp_path):
    _write_local(tmp_path, [])
    out = ar.compile_action_rules(tmp_path)
    assert out.exists()
    assert out.read_text(encoding="utf-8") == ""
    meta = json.loads((tmp_path / ".index" / "action-rules.meta.json").read_text(encoding="utf-8"))
    assert meta["rules_total"] == 0
    assert meta["rules_compiled"] == 0


def test_missing_local_override_still_compiles_defaults_only(tmp_path):
    # No tool-routing.local.json at all — merged catalog is just the shipped
    # default (augment/supersede only, no command_triggers) -> empty TSV.
    out = ar.compile_action_rules(tmp_path)
    assert out.exists()
    meta = json.loads((tmp_path / ".index" / "action-rules.meta.json").read_text(encoding="utf-8"))
    assert meta["rules_total"] == 0


def test_hook_bash_block_matches_compiled_rule(tmp_path):
    """End-to-end: compiled TSV + hook script's pure-bash matcher fires
    without invoking uv/python, and records a hit."""
    import os
    import subprocess

    _write_local(tmp_path, [VALID_RULE])
    ar.compile_action_rules(tmp_path)

    repo_root = Path(__file__).resolve().parents[1]
    hook = repo_root / "hooks" / "brain-pre-action-trigger.sh"

    env = dict(os.environ)
    env["SYMBIOSIS_BRAIN_VAULT"] = str(tmp_path)
    env.pop("SYMBIOSIS_BRAIN_TOOLS", None)  # force: must not need uv/python
    env.pop("SYMBIOSIS_BRAIN_PRE_ACTION_DISABLED", None)
    env["TMPDIR"] = str(tmp_path)
    env["TEMP"] = str(tmp_path)

    # Compact JSON (no spaces after ':'/',') — matches the real Claude Code
    # PreToolUse payload shape the fixed grep pattern in the hook expects.
    payload = json.dumps({
        "tool_name": "Bash",
        "tool_input": {"command": "git reset --hard origin/main"},
        "session_id": "hooktest",
    }, separators=(",", ":"))
    result = subprocess.run(
        [_bash(),str(hook)], input=payload, text=True, encoding="utf-8",
        env=env, capture_output=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout.strip())
    ctx = out["hookSpecificOutput"]["additionalContext"]
    assert "[action-rule git-reset-hard-after-fetch]" in ctx
    assert "stale ref" in ctx

    hits_path = tmp_path / ".index" / "action-rule-hits.jsonl"
    assert hits_path.exists()
    hit = json.loads(hits_path.read_text(encoding="utf-8").strip().splitlines()[-1])
    assert hit["rule_id"] == "git-reset-hard-after-fetch"
    assert hit["tool"] == "bash"
    assert hit["session_id"] == "hooktest"


def test_hook_bash_block_no_match_falls_through_silently(tmp_path):
    import os
    import subprocess

    _write_local(tmp_path, [VALID_RULE])
    ar.compile_action_rules(tmp_path)

    repo_root = Path(__file__).resolve().parents[1]
    hook = repo_root / "hooks" / "brain-pre-action-trigger.sh"

    env = dict(os.environ)
    env["SYMBIOSIS_BRAIN_VAULT"] = str(tmp_path)
    env.pop("SYMBIOSIS_BRAIN_TOOLS", None)
    env.pop("SYMBIOSIS_BRAIN_PRE_ACTION_DISABLED", None)
    env["TMPDIR"] = str(tmp_path)
    env["TEMP"] = str(tmp_path)

    payload = json.dumps({
        "tool_name": "Bash",
        "tool_input": {"command": "ls -la"},
        "session_id": "hooktest2",
    }, separators=(",", ":"))
    result = subprocess.run(
        [_bash(),str(hook)], input=payload, text=True, encoding="utf-8",
        env=env, capture_output=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == ""


def test_cli_compile_action_rules_subcommand(tmp_path):
    """`python -m symbiosis_brain compile-action-rules --vault X` writes the
    TSV and exits 0, matching the other subcommands' contract."""
    import subprocess
    import sys

    _write_local(tmp_path, [VALID_RULE])
    repo_root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "-m", "symbiosis_brain", "compile-action-rules", "--vault", str(tmp_path)],
        capture_output=True, text=True, encoding="utf-8", cwd=str(repo_root), timeout=60,
    )
    assert result.returncode == 0, result.stderr
    tsv_path = tmp_path / ".index" / "action-rules.tsv"
    assert tsv_path.exists()
    assert result.stdout.strip() == str(tsv_path)


def test_cli_compile_action_rules_missing_vault_arg_fails_open(tmp_path):
    import subprocess
    import sys

    repo_root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "-m", "symbiosis_brain", "compile-action-rules"],
        capture_output=True, text=True, encoding="utf-8", cwd=str(repo_root), timeout=60,
    )
    assert result.returncode == 0


# ── Compiler-level regression coverage for the adversarial-review fixes ──

def test_no_test_match_vectors_drops_the_rule(tmp_path):
    """A tool side with no test_match vectors must NOT compile 'trusted by
    default' — an unvalidated pattern could be overbroad and, because the
    hook exits on its first hit, would silently swallow every rule (and the
    normal python recall) behind it."""
    rule = {
        "id": "overbroad-no-vectors",
        "class": "action",
        "priority": 99,
        "command_triggers": {"bash": [{"re": ".*"}]},
        "hint": "fires on literally everything",
        # no test_match at all
        "test_nomatch": {"bash": ["echo hi"]},
    }
    _write_local(tmp_path, [rule])
    out = ar.compile_action_rules(tmp_path)
    assert out.read_text(encoding="utf-8") == ""
    meta = json.loads((tmp_path / ".index" / "action-rules.meta.json").read_text(encoding="utf-8"))
    assert meta["rules_compiled"] == 0
    skipped = {s["id"]: s["reason"] for s in meta["skipped"]}
    assert "overbroad-no-vectors" in skipped
    assert "test_match" in skipped["overbroad-no-vectors"]


def test_newline_in_regex_excludes_rule(tmp_path):
    """Only `\\t` was guarded before; a `\\n`/`\\r` in the pattern would
    corrupt the TSV (extra line) just as badly as a tab."""
    rule = dict(VALID_RULE)
    rule = {
        "id": "newline-in-regex-rule",
        "class": "action",
        "priority": 60,
        "command_triggers": {"bash": [{"re": "^foo$\n^bar$"}]},
        "hint": "should be dropped — embedded newline would corrupt the TSV",
        "test_match": {"bash": ["foo"]},
        "test_nomatch": {"bash": ["baz"]},
    }
    _write_local(tmp_path, [VALID_RULE, rule])
    out = ar.compile_action_rules(tmp_path)
    meta = json.loads((tmp_path / ".index" / "action-rules.meta.json").read_text(encoding="utf-8"))
    skipped_ids = {s["id"] for s in meta["skipped"]}
    assert "newline-in-regex-rule" in skipped_ids
    for line in out.read_text(encoding="utf-8").splitlines():
        assert len(line.split("\t")) == 4


def test_invalid_id_chars_excludes_rule(tmp_path):
    rule = {
        "id": 'evil"id',
        "class": "action",
        "priority": 60,
        "command_triggers": {"bash": [{"re": "^echo hi$"}]},
        "hint": "should be dropped — id has a quote in it",
        "test_match": {"bash": ["echo hi"]},
        "test_nomatch": {"bash": ["echo bye"]},
    }
    _write_local(tmp_path, [rule])
    out = ar.compile_action_rules(tmp_path)
    assert out.read_text(encoding="utf-8") == ""
    meta = json.loads((tmp_path / ".index" / "action-rules.meta.json").read_text(encoding="utf-8"))
    assert meta["rules_compiled"] == 0
    reasons = " ".join(s["reason"] for s in meta["skipped"])
    assert "id" in reasons


def test_fast_reject_files_written_per_toolkey(tmp_path):
    _write_local(tmp_path, [VALID_RULE, CYRILLIC_RULE])
    ar.compile_action_rules(tmp_path)
    bash_re = (tmp_path / ".index" / "action-rules.bash.re").read_text(encoding="utf-8")
    ps_re = (tmp_path / ".index" / "action-rules.powershell.re").read_text(encoding="utf-8")
    # both bash rows land in the bash fast-reject file (git-reset + taskkill)
    assert bash_re.count("\n") == 2
    assert "git" in bash_re and "askkill" in bash_re.lower() or "Tt" in bash_re
    # only the git-reset rule has a powershell side
    assert ps_re.count("\n") == 1


# ── Hook-level regression coverage (bash matcher) ──

def _run_hook(tmp_path, command, tool_name="Bash", session_id="hooktest",
              config=None, extra_env=None):
    import os
    import subprocess

    repo_root = Path(__file__).resolve().parents[1]
    hook = repo_root / "hooks" / "brain-pre-action-trigger.sh"

    env = dict(os.environ)
    env["SYMBIOSIS_BRAIN_VAULT"] = str(tmp_path)
    env.pop("SYMBIOSIS_BRAIN_TOOLS", None)
    env.pop("SYMBIOSIS_BRAIN_PRE_ACTION_DISABLED", None)
    env["TMPDIR"] = str(tmp_path)
    env["TEMP"] = str(tmp_path)
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    if config is not None:
        (home / ".claude" / "symbiosis-brain-pre-action.json").write_text(
            json.dumps(config), encoding="utf-8"
        )
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    if extra_env:
        env.update(extra_env)

    payload = json.dumps({
        "tool_name": tool_name,
        "tool_input": {"command": command},
        "session_id": session_id,
    })
    result = subprocess.run(
        [_bash(),str(hook)], input=payload, text=True, encoding="utf-8",
        env=env, capture_output=True, timeout=15,
    )
    return result


def test_hook_matches_multiline_command(tmp_path):
    """A risky command on line 2 of a multi-step script must still be caught
    — the JSON-escaped `\\n` needs decoding to a real newline before grep
    sees it, or every anchored rule only ever looks at line 1."""
    _write_local(tmp_path, [VALID_RULE])
    ar.compile_action_rules(tmp_path)
    result = _run_hook(tmp_path, "cd /repo\ngit reset --hard origin/main")
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout.strip())
    assert "[action-rule git-reset-hard-after-fetch]" in out["hookSpecificOutput"]["additionalContext"]


def test_hook_matches_pretty_printed_payload(tmp_path):
    """`"command": "..."` (space after the colon) must match just like the
    compact `"command":"..."` shape — the extraction regex used to be
    stricter than the tool_name/session_id ones right above it."""
    import subprocess

    _write_local(tmp_path, [VALID_RULE])
    ar.compile_action_rules(tmp_path)

    repo_root = Path(__file__).resolve().parents[1]
    hook = repo_root / "hooks" / "brain-pre-action-trigger.sh"
    import os
    env = dict(os.environ)
    env["SYMBIOSIS_BRAIN_VAULT"] = str(tmp_path)
    env.pop("SYMBIOSIS_BRAIN_TOOLS", None)
    env.pop("SYMBIOSIS_BRAIN_PRE_ACTION_DISABLED", None)
    env["TMPDIR"] = str(tmp_path)
    env["TEMP"] = str(tmp_path)
    payload = json.dumps({
        "tool_name": "Bash",
        "tool_input": {"command": "git reset --hard origin/main"},
        "session_id": "pretty",
    }, indent=2)
    result = subprocess.run(
        [_bash(),str(hook)], input=payload, text=True, encoding="utf-8",
        env=env, capture_output=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout.strip())
    assert "[action-rule git-reset-hard-after-fetch]" in out["hookSpecificOutput"]["additionalContext"]


def test_hook_honors_config_enabled_false(tmp_path):
    _write_local(tmp_path, [VALID_RULE])
    ar.compile_action_rules(tmp_path)
    result = _run_hook(tmp_path, "git reset --hard origin/main",
                        config={"enabled": False})
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == ""


def test_hook_honors_config_matchers_excluding_bash(tmp_path):
    _write_local(tmp_path, [VALID_RULE])
    ar.compile_action_rules(tmp_path)
    result = _run_hook(tmp_path, "git reset --hard origin/main",
                        config={"matchers": ["Task", "Edit"]})
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == ""


def test_hook_config_matchers_including_bash_still_fires(tmp_path):
    _write_local(tmp_path, [VALID_RULE])
    ar.compile_action_rules(tmp_path)
    result = _run_hook(tmp_path, "git reset --hard origin/main",
                        config={"matchers": ["Task", "Bash"]})
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout.strip())
    assert "[action-rule git-reset-hard-after-fetch]" in out["hookSpecificOutput"]["additionalContext"]


def test_find_grep_derives_from_git_on_windows(tmp_path):
    # Only git on PATH (Git\cmd), grep lives under Git\usr\bin -> must be found.
    root = tmp_path / "Git"
    grep_exe = root / "usr" / "bin" / "grep.exe"
    grep_exe.parent.mkdir(parents=True)
    grep_exe.write_text("", encoding="utf-8")
    git_exe = root / "cmd" / "git.exe"
    git_exe.parent.mkdir(parents=True)
    git_exe.write_text("", encoding="utf-8")

    def fake_which(name):
        return str(git_exe) if name in ("git", "git.exe") else None

    found = ar._find_grep(which=fake_which, environ={}, windows=True)
    assert found is not None
    assert Path(found) == grep_exe


def test_find_grep_none_when_nothing_on_path(tmp_path):
    found = ar._find_grep(which=lambda name: None, environ={}, windows=True)
    assert found is None
    # non-Windows: PATH only, no root probing
    assert ar._find_grep(which=lambda name: None, environ={}, windows=False) is None


def test_compile_keeps_previous_artifacts_when_grep_unavailable(tmp_path, monkeypatch):
    _write_local(tmp_path, [VALID_RULE])
    ar.compile_action_rules(tmp_path)
    tsv = tmp_path / ".index" / "action-rules.tsv"
    re_bash = tmp_path / ".index" / "action-rules.bash.re"
    before_tsv = tsv.read_text(encoding="utf-8")
    before_re = re_bash.read_text(encoding="utf-8")
    assert before_tsv.strip() and before_re.strip()

    monkeypatch.setattr(ar, "_find_grep", lambda *a, **k: None)
    ar.compile_action_rules(tmp_path)

    # previous compiled artifacts survive an unvalidatable run
    assert tsv.read_text(encoding="utf-8") == before_tsv
    assert re_bash.read_text(encoding="utf-8") == before_re
    meta = json.loads((tmp_path / ".index" / "action-rules.meta.json").read_text(encoding="utf-8"))
    assert meta["validation"] == "unavailable"
    assert meta["kept_previous"] is True
    assert meta["rules_total"] == 1


# ── CP-4 / C1: rule-level (union) validation of a tool side ──────────────────
#
# The compiler used to validate EACH pattern against ALL of its side's
# test_match vectors, so a rule written as two honest triggers was dropped and
# the only way to ship it was hand-fusing an alternation (which forces the
# author to duplicate the command anchor into every branch — exactly where
# silent coverage holes are born). `grep -Ef` already gives union semantics at
# runtime: the hook matches when ANY row of the rule matches. These fixtures
# pin that the compiler now agrees.
#
# Fully synthetic: nonsense verbs, no vault content, no real rule ids.

_UNION_P1 = "(^|[;&|]+)[[:space:]]*foo[[:space:]]+bar\\b"
_UNION_P2 = "(^|[;&|]+)[[:space:]]*baz[[:space:]]+qux\\b"
_DEAD_RE = "^never-matches-any-vector-xyz$"


def _two_trigger_rule(**over):
    """Base two-trigger rule: vector A is caught ONLY by _UNION_P1, vector B
    ONLY by _UNION_P2 — so the rule compiles if and only if the side is
    validated as the union of its patterns."""
    rule = {
        "id": "two-trigger-union-demo",
        "class": "action",
        "priority": 55,
        "command_triggers": {"bash": [{"re": _UNION_P1}, {"re": _UNION_P2}]},
        "hint": "synthetic: two honest triggers on one side",
        "test_match": {"bash": ["foo bar --now", "baz qux -f"]},
        "test_nomatch": {"bash": ["echo hello"]},
    }
    rule.update(over)
    return rule


def _meta(vault: Path) -> dict:
    return json.loads(
        (vault / ".index" / "action-rules.meta.json").read_text(encoding="utf-8")
    )


def _tsv_rows(out: Path) -> list[list[str]]:
    return [ln.split("\t") for ln in out.read_text(encoding="utf-8").splitlines() if ln]


def test_two_patterns_per_side_validate_as_union(tmp_path):
    _write_local(tmp_path, [_two_trigger_rule()])
    out = ar.compile_action_rules(tmp_path)
    meta = _meta(tmp_path)

    assert meta["skipped"] == []
    assert meta["rules_total"] == 1
    assert meta["rules_compiled"] == 1

    rows = _tsv_rows(out)
    # one TSV row per trigger, both carrying the SAME rule id — the hook takes
    # the first matching row and prints its id, so matching is already
    # rule-level; only validation was not.
    assert len(rows) == 2
    assert {r[0] for r in rows} == {"bash"}
    assert {r[1] for r in rows} == {"two-trigger-union-demo"}
    assert {r[2] for r in rows} == {_UNION_P1, _UNION_P2}

    bash_re = (tmp_path / ".index" / "action-rules.bash.re").read_text(encoding="utf-8")
    assert bash_re.splitlines() == [_UNION_P1, _UNION_P2]


def test_nomatch_checked_against_union(tmp_path):
    """A negative vector must be rejected when ANY pattern of the side catches
    it — otherwise a second trigger could quietly re-open the hole the first
    one was written to close."""
    rule = _two_trigger_rule(
        id="union-nomatch-demo",
        test_match={"bash": ["foo bar --now"]},
        test_nomatch={"bash": ["baz qux -f"]},  # caught by _UNION_P2
    )
    _write_local(tmp_path, [rule])
    out = ar.compile_action_rules(tmp_path)
    meta = _meta(tmp_path)

    assert meta["rules_compiled"] == 0
    assert out.read_text(encoding="utf-8") == ""
    reasons = {s["id"]: s["reason"] for s in meta["skipped"]}
    assert "union-nomatch-demo" in reasons
    # The REASON is the point: before the union fix this rule was dropped too,
    # but for the wrong cause ("test_match did not match" on the other pattern).
    assert "test_nomatch unexpectedly matched" in reasons["union-nomatch-demo"]


def test_dead_pattern_reported_not_dropped(tmp_path):
    """Union validation can hide a typo in the second trigger behind a working
    first one. That is a WARNING in meta.json, never a drop — dropping stays
    reserved for real test_match/test_nomatch failures."""
    rule = _two_trigger_rule(
        id="dead-pattern-demo",
        command_triggers={"bash": [{"re": _UNION_P1}, {"re": _DEAD_RE}]},
        test_match={"bash": ["foo bar --now"]},
    )
    _write_local(tmp_path, [rule])
    out = ar.compile_action_rules(tmp_path)
    meta = _meta(tmp_path)

    assert meta["skipped"] == []
    assert meta["rules_compiled"] == 1
    assert len(_tsv_rows(out)) == 2  # the dead pattern still ships as a row
    assert meta["unmatched_patterns"] == [
        {"id": "dead-pattern-demo", "tool": "bash", "re": _DEAD_RE}
    ]


def test_meta_unmatched_patterns_empty_when_all_used(tmp_path):
    """The key is ALWAYS present (empty list when every pattern pulled its
    weight), so a reader never has to tell 'no dead patterns' apart from
    'compiled by an older build'. Key ORDER is part of the artifact contract."""
    _write_local(tmp_path, [_two_trigger_rule()])
    ar.compile_action_rules(tmp_path)
    meta = _meta(tmp_path)

    assert meta["unmatched_patterns"] == []
    assert list(meta) == [
        "compiled_at",
        "rules_total",
        "rules_compiled",
        "skipped",
        "unmatched_patterns",
        "prompt_route_warnings",  # CP-7 / I-31: appended, key always present
    ]


def test_no_test_match_vectors_still_skips_rule(tmp_path):
    """Regression: union validation must not turn an unvalidated side into a
    vacuous pass. A side with no test_match vectors is still dropped — an
    unreviewed, possibly overbroad pattern in the hook's grep -f would silently
    swallow every rule below it (the hook exits on its first hit)."""
    rule = _two_trigger_rule(id="two-trigger-no-vectors", test_match={})
    _write_local(tmp_path, [rule])
    out = ar.compile_action_rules(tmp_path)
    meta = _meta(tmp_path)

    assert meta["rules_compiled"] == 0
    assert out.read_text(encoding="utf-8") == ""
    reasons = {s["id"]: s["reason"] for s in meta["skipped"]}
    assert "test_match" in reasons["two-trigger-no-vectors"]


def test_structural_error_still_drops_rule(tmp_path):
    """Regression: structural checks stay PER PATTERN and still drop the whole
    rule. A tab in the SECOND trigger would corrupt the TSV no matter what the
    first one matches, so it must be caught BEFORE any grep runs — and the
    reported reason must name it, not the unrelated vector that used to fail
    first under per-pattern validation."""
    rule = _two_trigger_rule(
        id="two-trigger-tab-demo",
        command_triggers={"bash": [{"re": _UNION_P1}, {"re": "^echo\thi$"}]},
    )
    _write_local(tmp_path, [rule])
    out = ar.compile_action_rules(tmp_path)
    meta = _meta(tmp_path)

    assert meta["rules_compiled"] == 0
    assert out.read_text(encoding="utf-8") == ""
    reasons = {s["id"]: s["reason"] for s in meta["skipped"]}
    assert "tab/newline/CR" in reasons["two-trigger-tab-demo"]


# ================== CP-7: предупреждения компилятора роутов (I-31, §8.1) ==================

from symbiosis_brain import tool_routing as tr  # noqa: E402

# Промптовый роут со СТРОКОВЫМИ триггерами вместо объектов {"re": ...} — ровно
# та форма, которой brain-autolearn 26.08 уронил маршрут молча (§8.1).
BROKEN_PROMPT_ROUTE = {
    "id": "broken-prompt-route",
    "class": "augment",
    "priority": 50,
    "hint": "Подсказка, которая никогда не доезжала.",
    "triggers": ["строка вместо объекта"],
}


def test_compile_route_reports_bad_regex_reason():
    problems: list = []
    assert tr._compile_route(BROKEN_PROMPT_ROUTE, problems=problems) is None
    assert problems == [{"source": "catalog", "entry": 1, "reason": "bad_regex"}]


def test_compile_route_reports_missing_id():
    """Достижимо только прямым вызовом: `_merge_raw` отбрасывает записи без id
    раньше (`tool_routing.py:130-139`). Причина всё равно записывается — функция
    публична внутри пакета и вызывается не только из load_routes."""
    problems: list = []
    assert tr._compile_route({"class": "augment"}, problems=problems) is None
    assert problems == [{"source": "catalog", "entry": 1, "reason": "invalid_id"}]


def test_compile_route_reports_empty_route():
    problems: list = []
    assert tr._compile_route({"id": "empty-route", "hint": "x"}, problems=problems) is None
    assert problems == [{"source": "catalog", "entry": 1, "reason": "missing_triggers"}]


def test_load_routes_collects_problems(tmp_path):
    _write_local(tmp_path, [BROKEN_PROMPT_ROUTE])
    problems: list = []
    routes = tr.load_routes(vault=tmp_path, problems=problems)
    assert all(r.id != "broken-prompt-route" for r in routes)
    assert problems == [{"source": "local", "entry": 1, "reason": "bad_regex"}]


def test_load_routes_without_problems_arg_is_unchanged(tmp_path):
    """Обратная совместимость: параметр опционален, поведение прежнее."""
    _write_local(tmp_path, [BROKEN_PROMPT_ROUTE])
    assert all(r.id != "broken-prompt-route" for r in tr.load_routes(vault=tmp_path))


def test_meta_carries_prompt_route_warnings(tmp_path):
    _write_local(tmp_path, [VALID_RULE, BROKEN_PROMPT_ROUTE])
    ar.compile_action_rules(tmp_path)
    meta = json.loads(
        (tmp_path / ".index" / "action-rules.meta.json").read_text(encoding="utf-8")
    )
    assert meta["prompt_route_warnings"] == [{"source": "local", "entry": 2, "reason": "bad_regex"}]
    # сломанный промптовый роут не влияет на action-половину
    assert meta["rules_total"] == 1
    assert meta["rules_compiled"] == 1


def test_meta_prompt_route_warnings_empty_on_a_healthy_catalog(tmp_path):
    """Ключ есть ВСЕГДА: читатель не должен отличать «предупреждений нет» от
    «собрано сборкой, которая ключа не знала» (Р3 каркаса)."""
    _write_local(tmp_path, [VALID_RULE])
    ar.compile_action_rules(tmp_path)
    meta = json.loads(
        (tmp_path / ".index" / "action-rules.meta.json").read_text(encoding="utf-8")
    )
    assert meta["prompt_route_warnings"] == []



def test_action_catalog_bom_and_load_warnings(tmp_path):
    local = tmp_path / 'tool-routing.local.json'
    rule = dict(VALID_RULE, id='synthetic-bom-action')
    local.write_text(json.dumps([rule]), encoding='utf-8-sig')
    tsv = ar.compile_action_rules(tmp_path)
    assert 'synthetic-bom-action' in tsv.read_text(encoding='utf-8')
    raw = b'{private_canary'
    local.write_bytes(raw)
    ar.compile_action_rules(tmp_path)
    meta = (tmp_path / '.index' / 'action-rules.meta.json').read_text(encoding='utf-8')
    assert json.loads(meta)['prompt_route_warnings'] == [{'source': 'local', 'reason': 'invalid_json'}]
    assert 'private_canary' not in meta and local.read_bytes() == raw



def test_malformed_entries_preserve_other_routes(tmp_path, monkeypatch):
    default = tmp_path / 'default.json'
    local = tmp_path / 'tool-routing.local.json'
    monkeypatch.setattr(tr, '_DEFAULT_JSON', default)
    prompt = dict(id='synthetic-prompt', triggers=[{'re': '^anchor$'}])
    action = dict(VALID_RULE, id='synthetic-action')
    for source in ('default', 'local'):
        for bad, reason in [({'id': ['private_canary']}, 'invalid_id'),
                            (dict(prompt, id='bad-priority', priority='private_canary'), 'invalid_priority')]:
            for role, file in [('default', default), ('local', local)]:
                entries = [bad, dict(prompt, id=f'sibling-{role}')] if role == source else [prompt, action]
                file.write_text(json.dumps(entries), encoding='utf-8')
            problems = []
            routes = tr.load_routes(tmp_path, default, problems=problems)
            assert {r.id for r in tr.match_routes('anchor', routes)} == {'synthetic-prompt', f'sibling-{source}'}
            assert problems == [{'source': source, 'entry': 1, 'reason': reason}]
            assert 'synthetic-action' in ar.compile_action_rules(tmp_path).read_text(encoding='utf-8')
            meta = (tmp_path / '.index/action-rules.meta.json').read_text(encoding='utf-8')
            assert json.loads(meta)['prompt_route_warnings'] == problems


def test_entry_diagnostics_redact_private_catalog_data(tmp_path, monkeypatch):
    default = tmp_path / 'default.json'
    default.write_text('[]', encoding='utf-8')
    monkeypatch.setattr(tr, '_DEFAULT_JSON', default)
    messages = []
    monkeypatch.setattr(tr, '_debug_log', messages.append)
    monkeypatch.setattr(ar, '_debug_log', messages.append)
    sentinel = 'private_canary_7'
    bad = dict(VALID_RULE, id=f'/synthetic/{sentinel}/note.md', triggers=[{'re': '['}])
    _write_local(tmp_path, [bad, dict(VALID_RULE, id='good-sibling')])
    assert 'good-sibling' in ar.compile_action_rules(tmp_path).read_text(encoding='utf-8')
    meta = (tmp_path / '.index/action-rules.meta.json').read_text(encoding='utf-8')
    assert sentinel not in meta and all(sentinel not in msg for msg in messages)
    assert json.loads(meta)['prompt_route_warnings'] == [{'source': 'local', 'entry': 1, 'reason': 'bad_regex'}]
    assert any('bad_regex' in msg and 'local' in msg for msg in messages)


def test_bad_same_id_override_preserves_default(tmp_path, monkeypatch):
    default = tmp_path / "default.json"
    monkeypatch.setattr(tr, "_DEFAULT_JSON", default)
    base = dict(VALID_RULE, id="base", triggers=[{"re": "^anchor$"}], hint="Original")
    default.write_text(json.dumps([base]), encoding="utf-8")
    for override, hint, reason in [
        ({"triggers": {"bad": True}}, "Original", "invalid_fields"),
        ({"triggers": [{"re": "["}]}, "Original", "bad_regex"),
        ({"hint": "Changed"}, "Changed", None),
        ({"disabled": True}, None, None),
    ]:
        _write_local(tmp_path, [dict(override, id="base")])
        problems = []
        routes = tr.load_routes(tmp_path, default, problems=problems)
        assert [r.hint for r in tr.match_routes("anchor", routes)] == ([] if hint is None else [hint])
        assert problems == ([] if reason is None else [{"source": "local", "entry": 1, "reason": reason}])
        tsv = ar.compile_action_rules(tmp_path).read_text(encoding="utf-8")
        assert ("base" in tsv) == (hint is not None)
        if hint is not None:
            assert hint in tsv


def test_action_temp_creation_failure_is_redacted(tmp_path, monkeypatch):
    import tempfile
    base = tmp_path / "default.json"
    base.write_text("[]", encoding="utf-8")
    monkeypatch.setattr(tr, "_DEFAULT_JSON", base)
    _write_local(tmp_path, [dict(VALID_RULE, id="fails"), dict(VALID_RULE, id="survives")])
    original = tempfile.mkstemp
    calls = []
    messages = []
    monkeypatch.setattr(ar, "_debug_log", messages.append)
    def mkstemp(*args, **kwargs):
        if kwargs.get("suffix") == ".re" and not calls:
            calls.append(True)
            raise OSError("synthetic /private/REDACT_CANARY_87/route.re")
        return original(*args, **kwargs)
    monkeypatch.setattr(tempfile, "mkstemp", mkstemp)
    assert "survives" in ar.compile_action_rules(tmp_path).read_text(encoding="utf-8")
    assert calls == [True]
    meta = (tmp_path / ".index/action-rules.meta.json").read_text(encoding="utf-8")
    assert "REDACT_CANARY_87" not in (meta + "".join(messages))
    assert json.loads(meta)["skipped"] == [{"id": "fails", "reason": "unexpected_action_compile_error"}]
