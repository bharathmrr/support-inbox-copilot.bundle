"""Data loading: read raw inbox and ticket exports from disk.

Loading is deliberately separated from validation. Loaders only answer
"can this file be read, and where is the list of records?" and return the raw
records untouched; the validation stage decides what each record means.
Unreadable files raise ``DataLoadError`` so the caller fails fast with a clear
message instead of silently producing an empty report.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

INBOX_LIST_KEYS = ("messages", "emails", "items", "records")
TICKET_LIST_KEYS = ("tickets", "records", "items", "data")


class DataLoadError(Exception):
    """Raised when an input file cannot be read or has no usable structure."""


@dataclass
class RawDataset:
    path: Path
    records: list[Any]
    metadata: dict[str, Any] = field(default_factory=dict)
    sha256: str = ""


def _read_bytes(path: Path) -> bytes:
    if not path.exists():
        raise DataLoadError(f"Input file not found: {path}")
    if not path.is_file():
        raise DataLoadError(f"Input path is not a file: {path}")
    data = path.read_bytes()
    if not data.strip():
        raise DataLoadError(f"Input file is empty: {path}")
    return data


def _decode(data: bytes, path: Path) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise DataLoadError(f"{path} is not valid UTF-8 text: {exc}") from exc


def _extract_list(payload: Any, keys: tuple[str, ...], path: Path) -> tuple[list[Any], dict]:
    if isinstance(payload, list):
        return payload, {}
    if isinstance(payload, dict):
        for key in keys:
            if isinstance(payload.get(key), list):
                metadata = {k: v for k, v in payload.items() if k != key}
                return payload[key], metadata
        raise DataLoadError(
            f"{path}: JSON object has no record list (expected one of: {', '.join(keys)})"
        )
    raise DataLoadError(f"{path}: expected a JSON array or object, got {type(payload).__name__}")


def load_inbox(path: str | Path) -> RawDataset:
    path = Path(path)
    data = _read_bytes(path)
    try:
        payload = json.loads(_decode(data, path))
    except json.JSONDecodeError as exc:
        raise DataLoadError(f"{path} is not valid JSON: {exc}") from exc
    records, metadata = _extract_list(payload, INBOX_LIST_KEYS, path)
    return RawDataset(path, records, metadata, hashlib.sha256(data).hexdigest())


def load_tickets(path: str | Path) -> RawDataset:
    """Load a service-ticket export. Format is chosen by file extension (.csv or .json)."""
    path = Path(path)
    data = _read_bytes(path)
    text = _decode(data, path)
    suffix = path.suffix.lower()
    if suffix == ".csv":
        reader = csv.DictReader(io.StringIO(text, newline=""))
        if not reader.fieldnames or "ticket_id" not in [f.strip() for f in reader.fieldnames]:
            raise DataLoadError(f"{path}: CSV header must include a 'ticket_id' column")
        records = [
            {(k or "").strip(): (v.strip() if isinstance(v, str) else v) for k, v in row.items()}
            for row in reader
        ]
        metadata: dict[str, Any] = {"format": "csv", "columns": reader.fieldnames}
    elif suffix == ".json":
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise DataLoadError(f"{path} is not valid JSON: {exc}") from exc
        records, metadata = _extract_list(payload, TICKET_LIST_KEYS, path)
        metadata["format"] = "json"
    else:
        raise DataLoadError(
            f"{path}: unsupported ticket export format '{suffix}' (use .csv or .json)"
        )
    return RawDataset(path, records, metadata, hashlib.sha256(data).hexdigest())
