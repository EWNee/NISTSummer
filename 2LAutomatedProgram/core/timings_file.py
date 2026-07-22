"""Rewrites individual values in config/timings.yaml on disk, in place --
preserving every comment, blank line, and ordering exactly as-is.

A full yaml.safe_dump() round-trip would silently drop every comment (units,
"5 minutes" notes, the "not final" warning at the top) -- those comments are
just as valuable as the values themselves for someone who "doesn't know the
context of the procedure 100%", so this patches only the specific lines whose
value actually changed instead.

Only handles this file's actual shape: unindented `section:` headers and
indented `key: value  # optional comment` lines, values always bare numbers
(no YAML strings/quoting needed here). Not a general-purpose YAML editor.
"""

from __future__ import annotations

import re
from pathlib import Path

_SECTION_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*):\s*(#.*)?$")
_KEY_RE = re.compile(r"^(\s+)([A-Za-z_][A-Za-z0-9_]*):\s*([^\s#][^#]*?)\s*(#.*)?$")


def update_timings_file(path: Path, changes: dict) -> None:
    """changes: {(section, key): new_value}. Rewrites `path` in place.
    Keys not present in `changes` are left completely untouched."""
    if not changes:
        return

    lines = path.read_text(encoding="utf-8").split("\n")
    current_section = None
    out_lines = []

    for line in lines:
        sec_match = _SECTION_RE.match(line) if not line[:1].isspace() else None
        if sec_match:
            current_section = sec_match.group(1)
            out_lines.append(line)
            continue

        key_match = _KEY_RE.match(line)
        if key_match and current_section is not None:
            indent, key, _old_value, comment = key_match.groups()
            if (current_section, key) in changes:
                new_value = changes[(current_section, key)]
                suffix = f"  {comment}" if comment else ""
                out_lines.append(f"{indent}{key}: {new_value}{suffix}")
                continue

        out_lines.append(line)

    path.write_text("\n".join(out_lines), encoding="utf-8")
