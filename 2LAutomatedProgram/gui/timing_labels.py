"""Human-readable labels for timings.yaml entries, generated from the data
itself -- never hand-maintained -- so a future V3 that adds, renames, or
reorganizes timing keys gets labeled Recipe Builder fields automatically, with
no code changes needed here.
"""

from __future__ import annotations

_UNIT_SUFFIXES = [
    ("_torr_per_min", "Torr/min"),
    ("_torr", "Torr"),
    ("_ms", "ms"),
    ("_sec", "sec"),
]

_ACRONYMS = {"daq", "vrv", "mvv", "mpiv", "giv", "sptv", "spt", "n2iv", "n2",
            "hvps", "vp", "mp", "pvv", "lipv", "mv1", "mv2", "mev", "dp"}

_SECTION_TITLE_OVERRIDES = {
    "global": "Global / Watchdog",
    "ignition_post_ignition": "Ignition / Post-Ignition (Master Phase)",
}


def humanize_key(key: str) -> str:
    """'flush_duration_sec' -> 'Flush Duration (sec)'."""
    base = key
    unit = ""
    for suffix, label in _UNIT_SUFFIXES:
        if base.endswith(suffix):
            unit = label
            base = base[: -len(suffix)]
            break
    words = [w.upper() if w.lower() in _ACRONYMS else w.capitalize()
            for w in base.split("_") if w]
    label = " ".join(words)
    return f"{label} ({unit})" if unit else label


def section_titles() -> dict:
    """timings.yaml section name -> human title, e.g.
    'air_flush_chamber' -> 'Appendix A: Air Flush Chamber'. Sections that
    aren't an appendix module (e.g. 'global') fall back to a title-cased name."""
    from procedures.appendix_map import APPENDIX_MAP

    titles = dict(_SECTION_TITLE_OVERRIDES)
    for entry in APPENDIX_MAP.values():
        module_name = entry.module.__name__.rsplit(".", 1)[-1]
        titles[module_name] = f"Appendix {entry.letter}: {entry.name}"
    return titles


def section_title(section: str) -> str:
    return section_titles().get(section, section.replace("_", " ").title())
