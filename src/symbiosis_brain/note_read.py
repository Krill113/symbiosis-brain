"""Bounded MCP read pages over an exact managed-note snapshot."""
import json
import re
from pathlib import Path
from typing import Any

from mcp.types import CallToolResult, TextContent

from symbiosis_brain.note_io import managed_note_path, note_revision
from symbiosis_brain.sections import (
    SectionAmbiguousError,
    SectionNotFoundError,
    frontmatter_span,
    scan_headings,
    select_heading,
)

READ_RESULT_LIMIT = 32 * 1024
READ_TOO_LARGE = 'Error: READ_TOO_LARGE: note exists; use view=outline, view=section, or view=raw.'


def fits_result(result: CallToolResult) -> bool:
    return len(result.model_dump_json(by_alias=True, exclude_none=True).encode('utf-8')) <= READ_RESULT_LIMIT


def fits_text(text: str) -> bool:
    return fits_result(CallToolResult(content=[TextContent(type='text', text=text)]))


def _encode(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(',', ':'))


def _page(binding: dict, start: int, end: int, whole_start: int, field: str,
          values: str | list) -> str:
    def candidate(count: int) -> str:
        data = values[:count]
        size = len(data.encode('utf-8')) if isinstance(data, str) else count
        complete = start + size == end
        page = {key: binding[key] for key in ('view', 'revision')}
        page.update(complete=complete, whole=complete and start == whole_start)
        if not complete:
            page['next_position'] = {**binding, 'offset': start + size}
        page[field] = data
        return _encode(page)

    # Test the final-page form first: dropping the cursor can make it smaller.
    # There is no need to encode a candidate larger than the wire cap in units.
    upper = min(len(values), READ_RESULT_LIMIT if isinstance(values, str) else 256)
    if upper == len(values) and fits_text(text := candidate(upper)):
        return text
    low, high = 1, min(upper, len(values) - 1)
    best = None
    while low <= high:
        mid = (low + high) // 2
        text = candidate(mid)
        if fits_text(text):
            best = text
            low = mid + 1
        else:
            high = mid - 1
    if best is None:
        raise ReadError('read page cannot fit the response limit')
    return best


class ReadError(ValueError):
    pass


def read_page(vault: Path, arguments: dict[str, Any]) -> tuple[str, str]:
    """Return serialized page and canonical path, or a bounded input/read error."""
    view = arguments.get('view')
    name = 'section' in arguments
    offset = 'heading_offset' in arguments
    revision_arg = 'expected_revision' in arguments
    if view == 'section' and 'position' in arguments and not (name or offset or revision_arg):
        raise ReadError('repeat the original section selector: section or heading_offset + expected_revision')
    if (view not in ('outline', 'section', 'raw')
            or (view == 'section' and (name == offset or offset != revision_arg))
            or (view != 'section' and (name or offset or revision_arg))):
        raise ReadError('invalid read view or selector')
    section = arguments.get('section')
    heading_offset = arguments.get('heading_offset')
    expected = arguments.get('expected_revision')
    if offset and (type(heading_offset) is not int or heading_offset < 0
                   or not isinstance(expected, str) or not re.fullmatch(r'[0-9a-f]{64}', expected)):
        raise ReadError('heading offset requires a valid expected_revision')
    path = arguments['path']
    if not isinstance(path, str) or len(path.encode('utf-8')) > 1024:
        raise ReadError('invalid managed note path')
    try:
        canonical, file = managed_note_path(vault, path)
        raw = file.read_bytes()
        raw.decode('utf-8')
    except (OSError, ValueError):
        raise ReadError('managed note not readable') from None
    revision = note_revision(raw)
    if offset and expected != revision:
        raise ReadError('note revision changed')
    cursor = arguments.get('position')
    binding = dict(path=canonical, view=view, revision=revision)
    if 'position' in arguments and (not isinstance(cursor, dict)
                                    or any(cursor.get(k) != v for k, v in binding.items())):
        raise ReadError('invalid or stale read position')
    start, end = 0, len(raw)
    if view != 'raw':
        try:
            span = frontmatter_span(raw)
            headings = scan_headings(raw, body_offset=span[2] if span else 0)
            if view == 'section':
                heading = select_heading(headings, section=section, heading_offset=heading_offset)
                binding['heading_offset'] = heading.heading_offset
                start, end = heading.heading_offset, heading.end_offset
            else:
                end = len(headings)
        except (ValueError, SectionNotFoundError, SectionAmbiguousError) as exc:
            raise ReadError(str(exc)) from None
    position = start
    if cursor is not None:
        position = cursor.get('offset')
        if (cursor.keys() != binding.keys() | {'offset'} or any(cursor.get(k) != v for k, v in binding.items())
                or type(position) is not int or not start < position < end):
            raise ReadError('invalid read position')
    if view == 'outline':
        entries = [dict(level=h.level, heading_offset=h.heading_offset,
                        name=h.name[:256], name_truncated=len(h.name) > 256)
                   for h in headings[position:]]
        return _page(binding, position, end, start, 'entries', entries), canonical
    try:
        text = raw[position:end].decode('utf-8')
    except UnicodeDecodeError:
        raise ReadError('read position is not on a UTF-8 boundary') from None
    return _page(binding, position, end, start, 'text', text), canonical
