"""Stage-4 tool-routing engine (C3). Fail-open everywhere.

Loads a package-default routing catalog (``data/tool-routing.json``, a BARE
top-level JSON array) merged with an optional per-vault override
(``tool-routing.local.json``) by ``id``, compiles each route's regex triggers,
evaluates a ``when``-gate (platform / skill / catalog / scope / MCP-roster), and
matches a prompt against the routes — capping the result to the top-K by
priority. Augment-class matches are session-deduped via a prefixed ``SeenStore``.
Tier-0 ``route_fired`` telemetry is appended as JSONL.

Every step is fail-open: a bad regex skips only THAT route, a missing/corrupt
catalog yields no routes, and any error in match/dedup/append degrades to a
silent no-op — nothing here ever raises into the hook path.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from symbiosis_brain.pre_action_config import _debug_log, _tmp_dir

_DEFAULT_JSON = Path(__file__).with_name("data") / "tool-routing.json"
_LOCAL_BASENAME = "tool-routing.local.json"
ROUTE_SEEN_PREFIX = "brain-route-seen-"
ROUTE_EVENTS_PREFIX = "brain-route-events-"
ROUTING_CAP = 2
_SNIPPET_MAX = 60
_OBSERVABLE_TOOLS = {"Task", "Agent", "Edit", "Write", "MultiEdit", "NotebookEdit", "Bash"}


@dataclass
class Route:
    id: str
    cls: str
    triggers: list[re.Pattern]
    hint: str
    priority: int = 50
    when: Optional[str] = None
    expected_tool: Optional[str] = None
    observable: bool = False
    chain: list[str] = field(default_factory=list)
    trial: bool = False
    # Stage-1 action-recall (C1/C2 schema extension): raw {"bash":[{"re":...}],
    # "powershell":[...]} for class:"action" routes. Stored UNCOMPILED — these
    # are POSIX ERE (grep -E), not Python `re` (see action_rules.py docstring
    # for why: [[:space:]] silently misparses under Python's re module).
    # Consumed by action_rules.compile_action_rules(), not by match_routes().
    command_triggers: dict = field(default_factory=dict)


def _compile_flags(flags: str) -> int:
    out = 0
    if "i" in (flags or ""):
        out |= re.IGNORECASE
    if "s" in (flags or ""):
        out |= re.DOTALL
    if "m" in (flags or ""):
        out |= re.MULTILINE
    return out


def _note_route_problem(problems: list | None, source: str, entry: int, reason: str) -> None:
    """Locate rejected input without exposing its contents."""
    _debug_log(f"tool_routing: {source} entry {entry}: {reason}")
    if problems is not None:
        problems.append({"source": source, "entry": entry, "reason": reason})


def _compile_route(raw: dict[str, Any], *, problems: list | None = None,
                   source: str = "catalog", entry: int = 1) -> Optional[Route]:
    def problem(reason: str) -> None:
        _note_route_problem(problems, source, entry, reason)

    rid = raw.get("id")
    if not isinstance(rid, str) or not rid.strip():
        problem("invalid_id")
        return None
    try:
        priority = int(raw.get("priority", 50))
    except (ValueError, TypeError, OverflowError):
        problem("invalid_priority")
        return None
    triggers = raw.get("triggers")
    chain = raw.get("chain")
    if (triggers is not None and not isinstance(triggers, list)
            or chain is not None and not isinstance(chain, list)
            or raw.get("when") is not None and not isinstance(raw["when"], str)
            or raw.get("expected_tool") is not None and not isinstance(raw["expected_tool"], str)):
        problem("invalid_fields")
        return None
    pats: list[re.Pattern] = []
    for t in raw.get("triggers") or []:
        try:
            pats.append(re.compile(t["re"], _compile_flags(t.get("flags", ""))))
        except (re.error, KeyError, TypeError, AttributeError, ValueError, OverflowError, RecursionError):
            # Fail-open: a single bad regex skips THIS route only, others work.
            problem("bad_regex")
            return None
    cmd_triggers = raw.get("command_triggers")
    if cmd_triggers is not None and not isinstance(cmd_triggers, dict):
        problem("invalid_fields")
        return None
    cmd_triggers = cmd_triggers or {}
    # A route is valid with EITHER prompt triggers OR command_triggers (Stage-1
    # action-recall routes carry only the latter — see Route.command_triggers).
    if not pats and not cmd_triggers:
        problem("missing_triggers")
        return None
    cls = raw.get("class", "augment")
    if cls not in ("augment", "supersede", "action"):
        cls = "augment"
    return Route(
        id=rid,
        cls=cls,
        triggers=pats,
        hint=str(raw.get("hint", "")),
        priority=priority,
        when=raw.get("when") or None,
        expected_tool=raw.get("expected_tool") or None,
        observable=bool(raw.get("observable", False)),
        chain=list(raw.get("chain") or []),
        trial=bool(raw.get("trial", False)),
        command_triggers=cmd_triggers,
    )


def _read_json(path: Path, *, role: str, problems: list | None = None,
               optional: bool = False) -> Any:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        if optional:
            return None
        reason = "unreadable"
    except OSError:
        reason = "unreadable"
    except UnicodeDecodeError:
        reason = "bad_encoding"
    except (ValueError, RecursionError):
        reason = "invalid_json"
    else:
        if isinstance(data, list) or (isinstance(data, dict) and isinstance(data.get("routes"), list)):
            return data
        reason = "invalid_shape"
    _debug_log(f"tool_routing: {role} catalog: {reason}")
    if problems is not None:
        problems.append({"source": role, "reason": reason})
    return None


def _as_route_list(data: Any) -> list:
    """Accept BOTH a bare top-level array (canonical) and a {"routes":[...]}
    wrapper so the shipped data file, local overrides, and the /brain-tools
    skill output are all tolerated (Shared contracts)."""
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and isinstance(data.get("routes"), list):
        return data["routes"]
    return []


# Raw entries retain the source and one-based index of the last contributing
# entry, for diagnostics after a shallow override.
_RawEntry = tuple[dict, str, int]


def _merge_raw(default: Any, local: Any, *, problems: list | None = None) -> list[_RawEntry]:
    """Merge default/local by ID in insertion order; local can disable a route."""
    by_id: dict[str, _RawEntry] = {}
    for source, data in (("default", default), ("local", local)):
        for entry, raw in enumerate(_as_route_list(data), 1):
            if not isinstance(raw, dict):
                _note_route_problem(problems, source, entry, "invalid_entry")
                continue
            rid = raw.get("id")
            if not isinstance(rid, str) or not rid.strip():
                _note_route_problem(problems, source, entry, "invalid_id")
                continue
            if source == "local" and raw.get("disabled") is True:
                by_id.pop(rid, None)
                continue
            if "priority" in raw:
                try:
                    int(raw["priority"])
                except (ValueError, TypeError, OverflowError):
                    _note_route_problem(problems, source, entry, "invalid_priority")
                    continue
            if source == "local" and rid in by_id:
                candidate = by_id[rid][0] | raw
                if _compile_route(candidate, problems=problems, source=source, entry=entry) is None:
                    continue
            else:
                candidate = raw
            by_id[rid] = (candidate, source, entry)
    return list(by_id.values())


def _load_merged_raw(vault: Optional[Path], default_path: Path,
                     *, problems: list | None = None) -> list[_RawEntry]:
    default = _read_json(default_path, role="default", problems=problems)
    local = None if vault is None else _read_json(
        Path(vault) / _LOCAL_BASENAME, role="local", problems=problems, optional=True,
    )
    return _merge_raw(default, local, problems=problems)


def load_routes(
    vault: Optional[Path] = None, default_path: Path = _DEFAULT_JSON,
    *, problems: list | None = None,
) -> list[Route]:
    return _compile_routes(_load_merged_raw(vault, default_path, problems=problems), problems=problems)


def _compile_routes(merged: list[_RawEntry], *, problems: list | None) -> list[Route]:
    routes: list[Route] = []
    for raw, source, entry in merged:
        r = _compile_route(raw, problems=problems, source=source, entry=entry)
        if r is None:
            continue
        if r.observable and r.expected_tool and r.expected_tool not in _OBSERVABLE_TOOLS:
            _debug_log(
                f"tool_routing: {source} entry {entry}: observable_tool_not_in_matcher"
            )
        routes.append(r)
    return routes


def _roster_set(session_id: str) -> Optional[set[str]]:
    if not session_id:
        return None
    p = _tmp_dir() / f"brain-mcp-roster-{session_id}"
    try:
        txt = p.read_text(encoding="utf-8")
    except OSError:
        return None
    # `claude mcp list` prints "Checking MCP server health…" and a blank line before
    # the servers; a server line is always "<name>: <command> - <status>". Keeping the
    # banner made `<word>-present` gates pass on words that appear in it.
    names = {ln.strip().lower() for ln in txt.splitlines() if ": " in ln}
    return names or None


def _gate_token(token, *, roster, scope, vault) -> Optional[bool]:
    token = token.strip()
    if token == "platform:windows":
        return os.name == "nt" or "win" in os.environ.get("OSTYPE", "").lower()
    if token == "catalog-present":
        return Path(".claude/docs/catalog").is_dir()
    if token.startswith("scope:"):
        return (scope or "") == token.split(":", 1)[1]
    if token.startswith("skill:") and token.endswith("-present"):
        name = token[len("skill:") : -len("-present")]
        return (Path.home() / ".claude" / "skills" / name).is_dir()
    if token.endswith("-present"):
        name = token[: -len("-present")].split(":", 1)[0].lower()
        if roster is None:
            return None
        return any(name in r for r in roster)
    _debug_log(f"tool_routing: unknown when-token {token!r}")
    return None


def _when_ok(when, *, roster, scope, vault) -> bool:
    if not when:
        return True
    for tok in when.split("&"):
        res = _gate_token(tok, roster=roster, scope=scope, vault=vault)
        if res is None:
            # Undeterminable (e.g. cold MCP roster) → fail-closed for this route,
            # so a gated route stays silent rather than firing without its tool.
            _debug_log(f"tool_routing: gate undeterminable for {tok!r}")
            return False
        if res is False:
            return False
    return True


def match_routes(prompt, routes, *, roster=None, scope=None, vault=None, cap=ROUTING_CAP):
    if not prompt:
        return []
    fired = []
    for idx, r in enumerate(routes):
        if not any(p.search(prompt) for p in r.triggers):
            continue
        if not _when_ok(r.when, roster=roster, scope=scope, vault=vault):
            continue
        fired.append((idx, r))
    # Cap top-K: priority DESC, deterministic tie-break by catalog order (idx ASC).
    fired.sort(key=lambda t: (-t[1].priority, t[0]))
    return [r for _, r in fired[:cap]]


def route_hints(matched):
    return [{"id": r.id, "class": r.cls, "hint": r.hint} for r in matched]


def dedup_augment(matched, session_id, *, ttl_seconds=10 ** 9):
    aug = [r for r in matched if r.cls == "augment"]
    sup = [r for r in matched if r.cls == "supersede"]
    if not aug or not session_id:
        return matched
    try:
        from symbiosis_brain.recall_dedup import SeenStore

        seen = SeenStore(session_id, ttl_seconds=ttl_seconds, prefix=ROUTE_SEEN_PREFIX)
        fresh = [r for r in aug if not seen.is_seen(r.id)]
        seen.record(r.id for r in fresh)
    except Exception:
        # Fail-open: dedup is best-effort — on any error, keep all matches.
        return matched
    keep = {r.id for r in fresh} | {r.id for r in sup}
    return [r for r in matched if r.id in keep]


def append_route_fired(
    session_id, matched, *, monotonic_turn, routing_mode, rules_emitted, prompt
):
    if not matched or not session_id:
        return
    path = _tmp_dir() / f"{ROUTE_EVENTS_PREFIX}{session_id}.jsonl"
    snippet = (prompt or "")[:_SNIPPET_MAX]
    # Timezone-aware ISO-8601 — matches __main__._append_route_events so the
    # single brain-route-events log has ONE ts format (human-scannable Tier-0).
    ts = datetime.now(timezone.utc).isoformat()
    try:
        with path.open("a", encoding="utf-8") as f:
            for r in matched:
                f.write(
                    json.dumps(
                        {
                            "session_id": session_id,
                            "ts": ts,
                            "monotonic_turn": monotonic_turn,
                            "event": "route_fired",
                            "route_id": r.id,
                            "expected_tool": r.expected_tool,
                            "observable": r.observable,
                            "routing_mode": routing_mode,
                            "rules_emitted": rules_emitted,
                            "prompt_snippet": snippet,
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )
    except OSError:
        pass
