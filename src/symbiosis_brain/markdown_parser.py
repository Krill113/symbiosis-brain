import re
from datetime import date as _date, datetime as _datetime
from typing import Any

import frontmatter

# `[^\]\n]` — без \n намеренно: незакрытая '[[' иначе жадно матчится через перенос
# строки до ближайшего ']]' и съедает следующую строку (B1, рецидивы 28.07/07.08/10.08).
# Многострочных wiki-ссылок в vault нет — проверено сканом 1449 нот.
WIKILINK_RE = re.compile(r"\[\[([^\]\n]+)\]\]")
HEADING_RE = re.compile(r"^#\s+(.+)$", re.MULTILINE)

_FENCE_CHARS = "`~"


def _fence_marker(stripped: str) -> tuple[str, int] | None:
    """If `stripped` (a leading-whitespace-stripped line) opens/closes a code
    fence, return (fence_char, run_length); else None. A fence is a run of >=3
    of the same char in {`, ~} at the start of the line."""
    if not stripped:
        return None
    ch = stripped[0]
    if ch not in _FENCE_CHARS:
        return None
    n = len(stripped) - len(stripped.lstrip(ch))
    return (ch, n) if n >= 3 else None


def _mask_inline_code(s: str) -> str:
    """Replace inline-code spans in a single line with spaces (length-preserving).

    A backtick run of length N opens a span that closes at the next run of
    EXACTLY N backticks (CommonMark). An unterminated run is literal (left as-is).
    """
    chars = list(s)
    n = len(s)
    i = 0
    while i < n:
        if s[i] != "`":
            i += 1
            continue
        j = i
        while j < n and s[j] == "`":
            j += 1
        run = j - i
        # Search for a closing run of exactly `run` backticks.
        k = j
        closed_at = -1
        while k < n:
            if s[k] == "`":
                m = k
                while m < n and s[m] == "`":
                    m += 1
                if m - k == run:
                    closed_at = m
                    break
                k = m
            else:
                k += 1
        if closed_at == -1:
            # Unterminated: backticks are literal. Skip past the opening run.
            i = j
            continue
        for x in range(i, closed_at):
            chars[x] = " "
        i = closed_at
    return "".join(chars)


def _mask_code_regions(text: str) -> str:
    """Return `text` with every char inside a code region replaced by a space,
    preserving length, line structure, and byte offsets so match positions still
    index into the original text.

    Masked regions: fenced code blocks (``` / ~~~, >=3 chars, info-string allowed
    on the opening fence) and inline-code spans (`...`). Used to keep wiki-link
    extraction from seeing [[...]] tokens that are only code examples.
    """
    out: list[str] = []
    in_fence = False
    fence_char = ""
    fence_len = 0
    segments = text.split("\n")
    for seg in segments:
        cr = ""
        content = seg
        if content.endswith("\r"):
            cr = "\r"
            content = content[:-1]
        stripped = content.lstrip()
        marker = _fence_marker(stripped)
        if in_fence:
            # A closing fence: same char, run >= opening, nothing but whitespace after.
            if (
                marker
                and marker[0] == fence_char
                and marker[1] >= fence_len
                and stripped[marker[1]:].strip() == ""
            ):
                in_fence = False
            out.append(" " * len(content) + cr)
            continue
        if marker:
            in_fence = True
            fence_char, fence_len = marker
            out.append(" " * len(content) + cr)
            continue
        out.append(_mask_inline_code(content) + cr)
    return "\n".join(out)


def _as_iso(v: Any) -> Any:
    """datetime.date / datetime.datetime -> ISO-8601 string; anything else is
    returned untouched.

    YAML parses an unquoted `valid_from: 2026-08-25` into a datetime.date, which
    sqlite3 binds through its default date adapter — deprecated since Python 3.12
    and slated for removal, after which such a write fails with InterfaceError.
    Normalizing here rather than via sqlite3.register_adapter keeps datetime.date
    from leaking out of the parsing layer at all; storage.py stays untouched
    (its columns are already TEXT — storage.py:52).
    """
    if isinstance(v, (_datetime, _date)):
        return v.isoformat()
    return v


def _json_safe(v: Any) -> Any:
    """Dates and datetimes anywhere inside a frontmatter value — nested dicts
    and lists, dict KEYS included — become ISO-8601 strings; everything else
    is returned as-is.

    SafeLoader types an unquoted `reviewed: 2026-09-10` as datetime.date, and
    everything parse_note does not pop lands in `extra`, which upsert_note
    stores through json.dumps — so one person-typed date raised TypeError and
    aborted the whole vault's sync (recurrence 2026-09-10). Values no string can
    stand for (bytes from !!binary, a set from !!set) are left alone on purpose:
    sync_all reports that one note by name instead of guessing a meaning.
    """
    if isinstance(v, dict):
        return {_as_iso(k): _json_safe(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_json_safe(x) for x in v]
    return _as_iso(v)


def load_frontmatter(content: str):
    """Recognize a UTF-8 BOM only immediately before an opening delimiter."""
    if content.startswith(chr(0xfeff)):
        opening = re.match(r"^-{3,}[ \t]*\r?\n", content[1:])
        if opening and re.search(r"(?m)^-{3,}[ \t]*\r?$", content[1 + opening.end():]):
            content = content[1:]
    return frontmatter.loads(content)


def parse_note(content: str) -> dict[str, Any]:
    """Parse markdown with optional YAML frontmatter into structured dict."""
    post = load_frontmatter(content)
    meta = dict(post.metadata)
    body = post.content

    title = _as_iso(meta.pop("title", None))
    if not title:
        match = HEADING_RE.search(body)
        title = match.group(1).strip() if match else "Untitled"

    return {
        "title": title,
        "body": body,
        "type": meta.pop("type", "wiki"),
        "scope": meta.pop("scope", "global"),
        "tags": _json_safe(meta.pop("tags", [])),
        "valid_from": _as_iso(meta.pop("valid_from", None)),
        "valid_to": _as_iso(meta.pop("valid_to", None)),
        "created_at": _as_iso(meta.pop("created_at", None)),
        "extra": _json_safe(meta),
    }


def extract_wikilinks(text: str) -> list[dict]:
    """Extract wiki-links from text.

    Returns list of dicts with keys:
        raw    — original text between [[ ]], preserving escapes
        target — left side of |, unescaped, stripped; canonical lookup key
        alias  — right side of |, stripped, or None if no pipe

    Deduplicates by `raw`, preserves order of first occurrence.
    Empty/whitespace-only links are skipped.

    Wiki-links inside inline-code spans (`...`) and fenced code blocks (``` / ~~~)
    are skipped, so documenting [[...]] syntax in a code example neither creates
    nor validates a link.
    """
    seen_raw: set[str] = set()
    result: list[dict] = []
    # Mask code regions before scanning. The mask is length-preserving, so match
    # offsets still index into `text` — slice `raw` from the original, not the mask.
    scan_text = _mask_code_regions(text)
    for match in WIKILINK_RE.finditer(scan_text):
        raw = text[match.start(1):match.end(1)]
        if raw in seen_raw:
            continue
        seen_raw.add(raw)

        unescaped = raw.replace(r"\|", "|")
        parts = unescaped.split("|", 1)
        target = parts[0].strip()
        alias = parts[1].strip() if len(parts) == 2 else None

        if not target:
            continue

        result.append({"raw": raw, "target": target, "alias": alias})
    return result


def merge_frontmatter(existing: dict, incoming: dict) -> dict:
    """Keys of `existing` that are NOT in `incoming` — the ones a rewrite must carry
    over (I-13, §3.5).

    Pure: renames nothing, substitutes no defaults, mutates neither argument. Both
    dicts are keyed by FRONTMATTER names (`type`), never by tool-argument names
    (`note_type`) — the caller does that mapping (server.ARG_TO_FM).

    `written_by` is never returned: the stamp is rewritten by the server on every
    write (§3.1, I-12), so carrying the old one over would resurrect a stale
    signature under a fresh record.
    """
    return {k: v for k, v in existing.items()
            if k not in incoming and k != "written_by"}


def render_note(title: str, body: str, note_type: str = "wiki", scope: str = "global",
                tags: list[str] | None = None, extra_frontmatter: dict | None = None,
                *, preserved: dict | None = None) -> str:
    """Render a note dict back to markdown with YAML frontmatter.

    `preserved` — frontmatter keys carried over from the file being overwritten
    (I-13). Three ordering rules, and each of them is load-bearing:

    * `preserved` is merged AFTER the `type`/`scope` defaults, so a rewrite that
      did not pass `note_type`/`scope` keeps the values the file already had
      instead of resetting the note to wiki/global (defect B4);
    * `preserved` is merged BEFORE `extra_frontmatter`, so an explicit argument of
      the call always wins over the old file — that ordering IS the mechanism that
      overwrites the previous `written_by` (I-12, §3.5). There is deliberately no
      `written_by` parameter here: the stamp travels as an ordinary
      `extra_frontmatter` key, exactly like it does in brain_append/brain_patch;
    * `title` is re-asserted last of the three own keys: it is a required parameter
      here and `required` in the tool schema (server.py:370), so a `preserved`
      mapping must never be able to bring an old title back.

    `tags=None` means "not passed" — a preserved `tags` survives. `tags=[]` means
    "clear" — the key is not written and a preserved one is dropped (I-13).
    Until now `if tags:` (markdown_parser.py:198) could not tell the two apart.
    """
    meta: dict[str, Any] = {
        "title": title,
        "type": note_type,
        "scope": scope,
    }
    if preserved:
        meta.update(preserved)
        meta["title"] = title
    if tags is not None:
        if tags:
            meta["tags"] = tags
        else:
            meta.pop("tags", None)
    if extra_frontmatter:
        meta.update(extra_frontmatter)

    # Not frontmatter.Post(body, **meta): `Post.__init__(self, content, handler=None,
    # **metadata)` treats a `content`/`handler` KEY as ITS OWN parameter, not as a
    # frontmatter field — a preserved third-party `content:` key raises TypeError
    # ("multiple values for argument 'content'") and a preserved `handler:` key
    # silently swaps the serializer instead of becoming a frontmatter line (A2).
    # Setting `.metadata` after construction keeps every key an ordinary field,
    # whatever it is named.
    post = frontmatter.Post(body)
    post.metadata = meta
    return frontmatter.dumps(post) + "\n"
