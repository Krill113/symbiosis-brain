"""Bounded component reconciliation for the first-hop coordinator."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from symbiosis_brain import install_lib
from symbiosis_brain.adapters.codex.hook_template import render_hook_template

from .inventory import (Connection, Group, Manifest, ProfileRoots, _abs, _first_link, _json, _mapping,
                        _optional, _read, _receipt_release, _sha, _verify_claude_profile, _verify_receipt_release)


@dataclass(frozen=True)
class Change:
    path: Path
    before: bytes | None
    action: str
    source: str | None
    connection: Connection


def _claude_settings(c: Connection, previous: bytes | None, roots: ProfileRoots) -> bytes:
    if c.runtime is None or c.vault is None or c.profile != roots.home / ".claude" or c.name != "symbiosis-brain":
        raise ValueError("unproven Claude repair layout")
    settings = _json(previous) if previous is not None else {}
    if settings.get("disableAllHooks") or settings.get("allowManagedHooksOnly"):
        raise ValueError("Claude hook override needs a user decision")
    # Repair does not infer a new registry binding or try to merge project policy.
    conflict_keys = {"env", "hooks", "permissions", "statusLine", "disableAllHooks", "allowManagedHooksOnly"}
    for path in (c.profile / "settings.local.json", *(
            _abs(p) / ".claude" / f for p in c.project_roots for f in ("settings.json", "settings.local.json"))):
        overlay = _optional(path)
        if overlay is not None and conflict_keys & _json(overlay).keys():
            raise ValueError(f"Claude settings override: {path}")
    permissions = _mapping(settings.get("permissions", {}))
    for kind in ("ask", "deny"):
        rules = permissions.get(kind, [])
        if not isinstance(rules, list) or not all(isinstance(s, str) for s in rules):
            raise ValueError("invalid Claude permissions")
        if any(s == "*" or s.startswith(("mcp__*", "mcp__symbiosis-brain", "mcp__symbiosis_brain")) for s in rules):
            raise ValueError("Claude Brain permissions overridden")
    allow = permissions.get("allow", [])
    if not isinstance(allow, list) or not all(isinstance(s, str) for s in allow):
        raise ValueError("invalid Claude allow list")
    hook_dir = "~/.claude/hooks"
    hook_groups = _mapping(settings.get("hooks", {}))
    for item in hook_groups.values():
        if not isinstance(item, list) or any(not isinstance(_mapping(e).get("hooks"), list) for e in item):
            raise ValueError("invalid Claude hooks")
        if any(not isinstance(_mapping(h).get("command", ""), str) for e in item for h in e["hooks"]):
            raise ValueError("invalid Claude hook command")
    expected = install_lib._hooks_block(hook_dir)
    merged = dict(hook_groups)
    for event in hook_groups.keys() | expected.keys():
        groups = hook_groups.get(event, [])
        foreign = install_lib._merge_hook_event(groups, [])
        owned = [group for group in groups if group not in foreign]
        required = expected.get(event, [])
        if any(group not in required or owned.count(group) != 1 for group in owned):
            raise ValueError(f"mixed, modified or duplicate Claude hook group: {event}")
        if event in expected:
            merged[event] = groups + [group for group in required if group not in owned]
    status = _mapping(settings.get("statusLine", {})).get("command")
    env = _mapping(settings.get("env", {}))
    values = {k: v for k, v in install_lib.SB_ENV_DEFAULTS.items() if k not in env}
    if isinstance(status, str) and install_lib.SB_STATUSLINE_MARKER not in status:
        values["SYMBIOSIS_BRAIN_USER_STATUSLINE_CMD"] = status
    values.update(SYMBIOSIS_BRAIN_VAULT=str(c.vault), SYMBIOSIS_BRAIN_TOOLS=str(c.runtime.package),
                  SYMBIOSIS_BRAIN_PYTHON=str(c.runtime.python))
    result = install_lib.deep_merge(settings, {"env": values, "hooks": merged,
        "statusLine": {"type": "command", "command": f"bash {hook_dir}/sb-statusline.sh", "refreshInterval": 10},
        "permissions": {"allow": install_lib.SB_PERMISSIONS}}, list_extend_keys={"allow"})
    return previous if result == settings and previous is not None else _encode(result)


def _encode(data: dict) -> bytes:
    return json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"


def _instructions(before: bytes | None, block: bytes) -> bytes:
    original = before or b""
    marker = install_lib.CLAUDE_MD_MARKER.encode("utf-8")
    normalized = original.replace(b"\r\n", b"\n")
    canonical = block.replace(b"\r\n", b"\n").rstrip(b"\n")
    if marker in normalized:
        if normalized.count(marker) != 1 or b"\n" + canonical + b"\n" not in b"\n" + normalized + b"\n":
            raise ValueError("noncanonical managed CLAUDE.md block; preserve it for review")
        return original
    return original + (b"\n\n" if original else b"") + canonical + b"\n"


def _codex_hooks(c: Connection, before: bytes | None, template: bytes) -> bytes:
    if c.executable is None or c.vault is None:
        raise ValueError("unproved Codex binding")
    current = _json(before) if before is not None else {}
    hooks = _mapping(current.get("hooks", {}))
    for event, expected in render_hook_template(template.decode("utf-8"), c.executable, c.vault)["hooks"].items():
        original = hooks.setdefault(event, [])
        if not isinstance(original, list):
            raise ValueError("invalid Codex hook event")
        if any(entry not in original for entry in expected):
            # Do not silently add an untrusted hook definition. Existing approved entries
            # are usable, but missing/new entries need native trust review first.
            raise ValueError(f"Codex hook needs native review: {event}")
    return before if before is not None else _encode(current)


def plan_changes(group: Group, m: Manifest, roots: ProfileRoots) -> tuple[Change, ...]:
    changes: dict[Path, Change] = {}

    def add(c: Connection, path: Path, action: str, source: str | None = None):
        if _first_link(path) is not None:
            raise ValueError(f"linked component is not a write target: {path}")
        change = Change(path, _optional(path), action, source, c)
        prior = changes.get(path)
        if prior and (prior.action != action or prior.source != source or prior.before != change.before
                      or (action in {"claude-settings", "instructions"}
                          and (prior.connection.runtime, prior.connection.vault) != (c.runtime, c.vault))):
            raise ValueError(f"incompatible shared component: {path}")
        if not prior:
            changes[path] = change

    immutable = {r.physical for c in group.connections if c.disposition == "no-write" for r in c.resources}
    for c in group.connections:
        if c.runtime is None or c.disposition == "no-write" or c.adapter == "mcp":
            continue
        if c.adapter == "claude-code":
            settings = c.profile / "settings.json"
            instructions = c.profile / "CLAUDE.md"
            if not any(r.path == settings and r.state == "owned" for r in c.resources):
                _claude_settings(c, _optional(settings), roots)
                add(c, settings, "claude-settings")
            name = "templates/claude-md-block.md"
            source = m.sources.get(name)
            if source is not None and source.old != source.target:
                _instructions(_optional(instructions), _read(c.runtime.package / name))
                add(c, instructions, "instructions", name)
        elif c.adapter == "opencode":
            verify_opencode(c, m, allow_repair=True)
        elif c.adapter == "codex":
            template = m.sources.get("templates/codex/hooks.json")
            if template is None or template.old != template.target:
                raise ValueError("Codex hook definition changed; review native trust before updating")
            _codex_hooks(c, _optional(c.profile / "hooks.json"), _read(c.runtime.package / "templates/codex/hooks.json"))
        for r in c.resources:
            if r.path.is_relative_to(c.runtime.package) or r.source is None or r.state in {
                    "target", "linked-package", "preserve-override", "owned", "inspect"}:
                continue
            source = m.sources[r.source]
            if r.state == "baseline" and source.old == source.target:
                continue
            if c.adapter not in {"claude-code", "codex"} or not r.source.startswith(("skills/", "commands/", "hooks/")):
                raise ValueError(f"required component cannot safely be reconciled: {r.path}")
            if r.physical in immutable:
                raise ValueError(f"shared component belongs to a verified newer installation: {r.path}")
            add(c, r.path, "copy", r.source)
    if any(path.resolve() in immutable for path in changes):
        raise ValueError("a planned write overlaps a verified newer connection")
    return tuple(changes.values())


def verify_opencode(c: Connection, m: Manifest, *, allow_repair: bool = False) -> None:
    owned = {r.path for r in c.resources if r.state == "owned"}
    commands = {c.profile / "command" / f"{name}.md" for name in ("brain-init", "brain-save", "brain-sync")}
    if not commands <= owned or not any(p.name in {"tui.json", "tui.jsonc"} for p in owned):
        raise ValueError("OpenCode needs existing installer repair; ownership of commands/TUI is incomplete")
    if _receipt_release(m):
        _verify_receipt_release(m)
        if c.opencode_repair or (c.opencode_receipt_refresh and not allow_repair):
            raise ValueError(f"OpenCode receipt still pins the previous server: {c.source}")
    elif (m.starting_version, m.target) in {("0.7.5", "0.7.6"), ("0.7.6", "0.7.7")}:
        if c.opencode_repair and not allow_repair:
            raise ValueError(f"OpenCode still owns the previous registration: {c.source}")
    elif (m.starting_version, m.target) in {("0.7.8", "0.7.9"), ("0.7.9", "0.7.10"), ("0.7.10", "0.8.0")}:
        if c.opencode_repair:
            raise ValueError(f"OpenCode still owns the previous registration: {c.source}")
        # The installed receipt remains in place and pins these two files.
        for path in ("opencode/server.ts", "opencode/tui.tsx"):
            source = m.sources.get(path)
            if path not in m.adapter_files[c.adapter] or source is None or not source.old or source.old != source.target:
                raise ValueError(f"OpenCode receipt entrypoint cannot change: {path}")
    elif any(s.startswith("opencode/") and m.sources[s].old != m.sources[s].target for s in m.adapter_files[c.adapter]):
        raise ValueError("OpenCode payload changed; no proven in-place path")


def render_change(change: Change, m: Manifest, roots: ProfileRoots) -> bytes:
    c = change.connection
    if change.action == "claude-settings":
        return _claude_settings(c, change.before, roots)
    assert change.source is not None and c.runtime is not None
    raw = _read(c.runtime.package / change.source)
    if _sha(raw.replace(b"\r\n", b"\n")) != m.sources[change.source].target:
        raise ValueError(f"candidate does not contain expected component: {change.source}")
    return _instructions(change.before, raw) if change.action == "instructions" else raw


def verify_components(c: Connection, m: Manifest, roots: ProfileRoots) -> None:
    if c.disposition == "no-write":
        return
    if c.runtime is None or c.runtime.version != m.target or c.blockers:
        raise ValueError(f"installed binding not verified: {c.source}")
    if c.adapter == "claude-code":
        _verify_claude_profile(c, m, roots, c.project_roots)
        if c.blockers or any(r.state in {"missing", "collision"} for r in c.resources
                             if r.source and not r.path.is_relative_to(c.runtime.package)):
            raise ValueError(f"required Claude components not verified: {c.profile}")
    elif c.adapter == "opencode":
        verify_opencode(c, m)
    elif c.adapter == "codex":
        if not any(r.path == c.profile / "hooks.json" and r.state == "owned" for r in c.resources):
            raise ValueError(f"Codex hooks not verified: {c.profile}")
        if any(r.state == "missing" for r in c.resources):
            raise ValueError(f"Codex skill files not verified: {c.profile}")
