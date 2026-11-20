"""Atomic JSON, JSONL, CSV, and Markdown persistence adapter with secret scrubbing."""

import csv
import dataclasses
import io
import json
import os
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from buildfarm_tools.adapters.logging_redactor import RedactingFilter

type StrPath = Path | str
type Redactor = RedactingFilter | None
type FieldNames = Sequence[str] | None


def _to_serializable(obj: Any) -> Any:
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return _to_serializable(dataclasses.asdict(obj))
    if isinstance(obj, Mapping):
        return {str(k): _to_serializable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_to_serializable(item) for item in obj]
    return str(obj) if isinstance(obj, Path) else obj


def _atomic_write_text(target: Path, content: str) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=target.parent, prefix=f".{target.name}.", delete=False
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except BaseException:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise
    return target


@runtime_checkable
class ArtifactStorePort(Protocol):
    def write_json(self, path: StrPath, payload: Any, *, redactor: Redactor = None) -> Path: ...
    def read_json(self, path: StrPath) -> dict[str, Any] | None: ...
    def append_jsonl(self, path: StrPath, record: Any, *, redactor: Redactor = None) -> Path: ...
    def read_jsonl(self, path: StrPath) -> list[dict[str, Any]]: ...
    def write_csv(
        self,
        path: StrPath,
        rows: Sequence[Any],
        *,
        fieldnames: FieldNames = None,
        redactor: Redactor = None,
    ) -> Path: ...
    def write_markdown(self, path: StrPath, content: str, *, redactor: Redactor = None) -> Path: ...


class FilesystemArtifactStore:
    def __init__(self, base_dir: StrPath, *, redactor: Redactor = None) -> None:
        self.base_dir, self._redactor = Path(base_dir), redactor

    def _write(self, path: StrPath, content: str, redactor: Redactor) -> Path:
        active = redactor if redactor is not None else self._redactor
        text = active.scrub(content) if active is not None else content
        ref = next((p for p in (self.base_dir, *self.base_dir.parents) if p.exists()), None)
        ref_stat = ref.stat() if ref is not None and os.geteuid() == 0 else None
        written = _atomic_write_text(self.base_dir / Path(path), text)
        written.chmod(0o644)
        if ref_stat is not None:
            for item in (written, written.parent, self.base_dir):
                if item.exists():
                    os.chown(item, ref_stat.st_uid, ref_stat.st_gid)
        return written

    def write_json(self, path: StrPath, payload: Any, *, redactor: Redactor = None) -> Path:
        text = json.dumps(_to_serializable(payload), indent=2, sort_keys=True)
        return self._write(path, f"{text}\n", redactor)

    def read_json(self, path: StrPath) -> dict[str, Any] | None:
        if not (target := self.base_dir / Path(path)).is_file():
            return None
        if not isinstance(loaded := json.loads(target.read_text(encoding="utf-8")), dict):
            raise TypeError(f"Expected JSON object in {target}")
        return loaded

    def append_jsonl(self, path: StrPath, record: Any, *, redactor: Redactor = None) -> Path:
        target = self.base_dir / Path(path)
        existing = target.read_text(encoding="utf-8") if target.is_file() else ""
        prefix = existing if not existing or existing.endswith("\n") else f"{existing}\n"
        line = json.dumps(_to_serializable(record), sort_keys=True)
        return self._write(path, f"{prefix}{line}\n", redactor)

    def read_jsonl(self, path: StrPath) -> list[dict[str, Any]]:
        if not (target := self.base_dir / Path(path)).is_file():
            return []
        lines = target.read_text(encoding="utf-8").splitlines()
        return [json.loads(s) for r in lines if (s := r.strip())]

    def write_csv(
        self,
        path: StrPath,
        rows: Sequence[Any],
        *,
        fieldnames: FieldNames = None,
        redactor: Redactor = None,
    ) -> Path:
        dict_rows = [_to_serializable(row) for row in rows]
        if any(not isinstance(r, dict) for r in dict_rows):
            raise TypeError("Each CSV row must serialize to a mapping")
        cols = list(fieldnames if fieldnames is not None else (dict_rows[0] if dict_rows else ()))
        buf = io.StringIO()
        if cols:
            writer = csv.DictWriter(buf, fieldnames=cols, lineterminator="\n")
            writer.writeheader()
            writer.writerows(dict_rows)
        return self._write(path, buf.getvalue(), redactor)

    def write_markdown(self, path: StrPath, content: str, *, redactor: Redactor = None) -> Path:
        return self._write(path, content, redactor)
