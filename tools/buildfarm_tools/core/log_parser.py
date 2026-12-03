"""Pure console log parser for ROS buildfarm section timings and Debian package versions."""

import re
from datetime import UTC, datetime

from buildfarm_tools.core.models import SectionTiming

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_ISO_PREFIX_RE = re.compile(
    r"^\s*\[?(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)\]?\s+(.*)$"
)
_HMS_PREFIX_RE = re.compile(r"^\s*\[?(\d{1,3}):([0-5]\d):([0-5]\d(?:\.\d+)?)\]?\s+(.*)$")
_BEGIN_SECTION_RE = re.compile(r"^#\s*BEGIN SECTION:\s*(.+?)\s*$")
_END_SECTION_RE = re.compile(r"^#\s*END SECTION\s*$")
_PKG_VERSION_RE = re.compile(r"Package '[^']+' version:\s*(\S+)")
_RESUMED_RE = re.compile(r"Resuming build(?:\s+at\s+.+?)?\s+after Jenkins restart")


def _split_timestamp(
    line: str, prev_raw: float | None, offset: float
) -> tuple[float | None, str, float | None, float]:
    if (iso_m := _ISO_PREFIX_RE.match(line)) is not None:
        dt = datetime.fromisoformat(iso_m.group(1))
        dt = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt
        return dt.timestamp(), iso_m.group(2), prev_raw, offset
    if (hms_m := _HMS_PREFIX_RE.match(line)) is not None:
        raw = int(hms_m.group(1)) * 3600.0 + int(hms_m.group(2)) * 60.0 + float(hms_m.group(3))
        offset += 86400.0 if prev_raw is not None and raw < prev_raw else 0.0
        return raw + offset, hms_m.group(4), raw, offset
    return None, line.strip(), prev_raw, offset


def parse_console_sections(console_text: str) -> tuple[SectionTiming, ...]:
    if not console_text:
        return ()
    sections: list[SectionTiming] = []
    active: tuple[str, float | None] | None = None
    prev_raw: float | None = None
    offset = 0.0
    for raw_line in console_text.splitlines():
        clean_line = _ANSI_RE.sub("", raw_line).rstrip("\r")
        ts, body, prev_raw, offset = _split_timestamp(clean_line, prev_raw, offset)
        if (begin_m := _BEGIN_SECTION_RE.match(body)) is not None:
            active = (begin_m.group(1), ts)
        elif _END_SECTION_RE.match(body) is not None and active is not None:
            sec_name, s_ts = active
            dur = round(max(0.0, ts - s_ts), 6) if s_ts is not None and ts is not None else 0.0
            sections.append(SectionTiming(name=sec_name, duration_seconds=dur))
            active = None
    return tuple(sections)


def extract_package_version(console_text: str) -> str | None:
    if not console_text:
        return None
    matches = _PKG_VERSION_RE.findall(_ANSI_RE.sub("", console_text))
    return matches[-1] if matches else None


def has_resumed_after_restart(console_text: str) -> bool:
    return bool(console_text and _RESUMED_RE.search(_ANSI_RE.sub("", console_text)))
