import re
from dataclasses import dataclass
from typing import TypedDict

from symbiosis_brain.markdown_parser import _fence_marker, _mask_code_regions

# Matches any ATX heading h1-h6 (`#`..`######`). Single capture group = the
# heading text. SC1: append targets any level (not just h2).
SECTION_HEADING_RE = re.compile(r"^#{1,6}\s+(.+?)\s*$", re.MULTILINE)


def _heading_matches(body: str) -> list[re.Match]:
    """Return heading matches OUTSIDE fenced code blocks, in document order.

    Fence detection reuses markdown_parser._mask_code_regions (length-preserving),
    so a `#`-prefixed line inside a ``` / ~~~ block (e.g. a shell comment) is NOT
    mistaken for a section heading. Match offsets index into the ORIGINAL body;
    slice heading names from the original too (a heading line may contain inline
    code that the mask blanked)."""
    masked = _mask_code_regions(body)
    return list(SECTION_HEADING_RE.finditer(masked))


class SplitResult(TypedDict):
    preamble: str
    sections: dict[str, str]


def split_sections(body: str) -> SplitResult:
    """Split a markdown body into a preamble and an ordered dict of heading sections.

    A section is any ATX heading (`#`..`######`) that is NOT inside a fenced code
    block. Section content includes its heading line and everything up to (but not
    including) the next heading of any level or EOF. Preamble is everything before
    the first heading.

    Cross-level name collisions (`# Foo` and `## Foo`) collapse to one dict key
    (last-wins) in this view — `append_to_section` handles them safely (refuses
    rather than corrupts; see there).
    """
    matches = _heading_matches(body)
    if not matches:
        return {"preamble": body, "sections": {}}

    preamble = body[: matches[0].start()]
    sections: dict[str, str] = {}
    for i, m in enumerate(matches):
        name = body[m.start(1):m.end(1)].strip()
        start = m.start()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        sections[name] = body[start:end]
    return {"preamble": preamble, "sections": sections}


class SectionNotFoundError(LookupError):
    """Raised when a named section is not found in the body."""


class SectionAmbiguousError(LookupError):
    """Raised when the target section name matches more than one heading
    (e.g. a `# Foo` title and a `## Foo` subsection). Refusing to append is
    safer than guessing — appending to the wrong one is silent data loss."""


def append_to_section(
    body: str,
    section: str,
    content: str,
    *,
    create_if_missing: bool = False,
) -> str:
    """Append `content` to the end of section `<section>` in `body`, returning new body.

    `<section>` matches a heading of any level (h1-h6) by its text.

    Whitespace normalization: the section's trailing blank lines are collapsed to zero,
    then `content` is added with exactly one `\\n` between existing content and the
    new content, and exactly one trailing `\\n`. Section boundaries (heading line and
    spacing before the next heading) are preserved.

    Line endings are normalized to `\\n` for matching; the original line-ending style
    of `body` is restored on return. `content` is normalized the same way before insertion.

    Case-sensitive on `section`. If the section is missing:
      - `create_if_missing=False` (default): raise `SectionNotFoundError` with the
        list of available section names.
      - `create_if_missing=True`: append a new `## <section>` at the end of the body.
    """
    original_uses_crlf = "\r\n" in body
    normalized_body = body.replace("\r\n", "\n")
    normalized_content = content.replace("\r\n", "\n")

    # Work from the ordered list of heading matches (not the dict view), so a
    # rebuild never drops or reorders same-named sections.
    matches = _heading_matches(normalized_body)
    names = [normalized_body[m.start(1):m.end(1)].strip() for m in matches]
    target_idxs = [i for i, n in enumerate(names) if n == section]

    if not target_idxs:
        if create_if_missing:
            # Newly created sections are always h2 (the conventional default),
            # independent of the heading levels already present in the note.
            new_section = f"## {section}\n\n{normalized_content.rstrip()}\n"
            result = normalized_body
            if result and not result.endswith("\n"):
                result += "\n"
            if result and not result.endswith("\n\n"):
                result += "\n"
            result = result + new_section
            if original_uses_crlf:
                result = result.replace("\n", "\r\n")
            return result
        available = ", ".join(f"'{s}'" for s in dict.fromkeys(names)) or "(none)"
        raise SectionNotFoundError(
            f"Section '{section}' not found. Available sections: {available}."
        )

    if len(target_idxs) > 1:
        raise SectionAmbiguousError(
            f"Section '{section}' matches {len(target_idxs)} headings — "
            f"rename one or target a unique section name."
        )

    # Rebuild from the ordered segments, modifying only the target.
    ti = target_idxs[0]
    preamble = normalized_body[: matches[0].start()]
    segments: list[str] = []
    for i, m in enumerate(matches):
        start = m.start()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(normalized_body)
        segments.append(normalized_body[start:end])

    chunk = segments[ti]
    trailing_newlines = len(chunk) - len(chunk.rstrip("\n"))
    content_stripped = normalized_content.rstrip("\n")
    chunk_content = chunk.rstrip("\n")
    segments[ti] = f"{chunk_content}\n{content_stripped}\n" + "\n" * (trailing_newlines - 1)

    rebuilt = preamble + "".join(segments)
    result = rebuilt.rstrip("\n") + "\n"
    if original_uses_crlf:
        result = result.replace("\n", "\r\n")
    return result


class AnchorNotFoundError(LookupError):
    """Raised when the anchor substring is not found."""


class AnchorAmbiguousError(LookupError):
    """Raised when the anchor substring occurs more than once."""


def replace_anchor(body: str, anchor: str, replacement: str) -> str:
    """Replace the unique occurrence of `anchor` in `body` with `replacement`.

    Line endings are normalized to `\\n` for matching; the original line-ending style
    of `body` is restored on return. Raises `AnchorNotFoundError` if the anchor does
    not appear, `AnchorAmbiguousError` if it appears more than once.
    """
    original_uses_crlf = "\r\n" in body
    normalized_body = body.replace("\r\n", "\n")
    normalized_anchor = anchor.replace("\r\n", "\n")

    count = normalized_body.count(normalized_anchor)
    if count == 0:
        raise AnchorNotFoundError(f"Anchor not found: {anchor!r}")
    if count > 1:
        raise AnchorAmbiguousError(
            f"Anchor matches {count} locations. Extend the anchor to make it unique."
        )

    new_body = normalized_body.replace(normalized_anchor, replacement, 1)
    if original_uses_crlf:
        new_body = new_body.replace("\n", "\r\n")
    return new_body


_ATX = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+([^\r\n]*))?$")
_FRONTMATTER_LINE = re.compile(rb"(?m)^-{3,}[ \t]*(?:\r?\n|$)")


@dataclass(frozen=True)
class Heading:
    level: int
    name: str
    heading_offset: int
    end_offset: int


def frontmatter_span(raw: bytes) -> tuple[int, int, int] | None:
    """Return YAML start, YAML end and body start in the original bytes."""
    if raw.startswith(b'\xef\xbb\xbf'):
        stripped = raw[3:] if _FRONTMATTER_LINE.match(raw[3:]) else raw
    else:
        stripped = raw.lstrip()
    opening = _FRONTMATTER_LINE.match(stripped)
    if opening is None:
        return None
    start = len(raw) - len(stripped) + opening.end()
    closing = _FRONTMATTER_LINE.search(raw, start)
    if closing is None:
        raise ValueError("unclosed frontmatter")
    return start, closing.start(), closing.end()


def reject_nested_bom_header(raw: bytes) -> None:
    """Refuse ambiguous legacy double headers instead of rewriting their data."""
    try:
        span = frontmatter_span(raw)
    except ValueError:
        return
    if span:
        body = raw[span[2]:].lstrip(b' \t\r\n')
        if body.startswith(b'\xef\xbb\xbf') and _FRONTMATTER_LINE.match(body[3:]):
            raise ValueError('ambiguous nested BOM frontmatter; manual recovery required')


def _scan(raw: bytes, start: int):
    headings = []
    fence = None
    offset = start
    for chunk in raw[start:].split(b"\n"):
        line = chunk.decode("utf-8").removesuffix("\r")
        stripped = line.lstrip(" ")
        marker = _fence_marker(stripped) if len(line) - len(stripped) <= 3 else None
        if fence:
            if (marker and marker[0] == fence[0] and marker[1] >= fence[1]
                    and not stripped[marker[1]:].strip()):
                fence = None
        elif marker:
            fence = marker
        else:
            match = _ATX.fullmatch(line)
            if match:
                name = (match[2] or "").strip()
                headings.append((len(match[1]), name, offset))
        offset += len(chunk) + 1
    return headings, fence is not None


def scan_headings(raw: bytes, *, body_offset: int) -> list[Heading]:
    """Ordered headings with absolute UTF-8 offsets, outside fenced code."""
    entries, _ = _scan(raw, body_offset)
    ends = [offset for _, _, offset in entries[1:]] + [len(raw)]
    return [Heading(level, name, offset, end)
            for (level, name, offset), end in zip(entries, ends)]


def _shorthand(section: str) -> str:
    value = section.strip(" \t")
    return re.sub(r"^#{1,6}[ \t]+", "", value, count=1)


def select_heading(headings: list[Heading], *, section: str | None,
                   heading_offset: int | None) -> Heading:
    if heading_offset is not None:
        if section is not None or type(heading_offset) is not int or heading_offset < 0:
            raise ValueError("invalid heading selector")
        matches = [heading for heading in headings if heading.heading_offset == heading_offset]
    else:
        if (not isinstance(section, str) or not section.strip()
                or len(section.splitlines()) != 1 or section.splitlines()[0] != section):
            raise ValueError("section must be a nonblank single line")
        matches = [heading for heading in headings if heading.name == section]
        if not matches:
            shorthand = _shorthand(section)
            matches = [heading for heading in headings if heading.name == shorthand]
    if len(matches) > 1:
        raise SectionAmbiguousError("section is ambiguous; choose its heading offset from the outline")
    if not matches:
        raise SectionNotFoundError("section not found; see the note outline")
    return matches[0]


def insert_section_block(raw: bytes, *, body_offset: int, section: str | None,
                         heading_offset: int | None, eof: bool, create_if_missing: bool,
                         content: str) -> tuple[bytes, str | None]:
    heading = None
    new_name = None
    if not eof:
        headings = scan_headings(raw, body_offset=body_offset)
        try:
            heading = select_heading(headings, section=section, heading_offset=heading_offset)
        except SectionNotFoundError:
            if not create_if_missing or section is None:
                raise
            new_name = _shorthand(section)
            header = f"## {new_name}\n".encode("utf-8")
            choices = scan_headings(header, body_offset=0)
            if (len(choices) != 1 or choices[0].name != new_name
                    or any(h.name == new_name for h in headings)):
                raise ValueError("section cannot be created as one selectable heading")
    offset = heading.end_offset if heading else len(raw)
    if offset == len(raw) and _scan(raw, body_offset)[1]:
        raise ValueError("cannot append inside an open fence")
    if _scan(content.encode("utf-8"), 0)[1]:
        raise ValueError("append content leaves an open fence")
    before, after = raw[:offset], raw[offset:]
    last_lf = before.rfind(b"\n")
    eol = b"\r\n" if last_lf > 0 and before[last_lf - 1:last_lf] == b"\r" else b"\n"
    sep = eol if before and not before.endswith(bytes([10])) else b""
    if before[body_offset:]:
        stripped = before.removesuffix(eol)
        sep = eol * (not before.endswith(b"\n"))
        if not (stripped.endswith(b"\n") and before.endswith(eol)):
            sep += eol
    block = content.replace("\r\n", "\n").encode("utf-8").replace(b"\n", eol)
    if new_name is not None:
        block = f"## {new_name}".encode("utf-8") + eol * 2 + block
    return before + sep + block + eol * (2 if after else 1) + after, (
        heading.name if heading else new_name
    )
