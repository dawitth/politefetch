"""Row-level provenance logging.

Every extracted row gets one JSON line recording where it came from (URL and
CSS selector), when it was extracted, and a SHA-256 content hash of the row
itself. Re-hashing a row later proves the stored fields were not edited.
"""

from __future__ import annotations

import hashlib
import json
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

SCHEMA = "politefetch.provenance.v1"
REQUIRED_KEYS = ("schema", "timestamp", "url", "selector", "fields", "content_hash")


def canonical_json(obj: Any) -> str:
    """Stable JSON: sorted keys, no incidental whitespace, real UTF-8."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def content_hash(fields: Mapping[str, Any]) -> str:
    """SHA-256 of the canonical row fields, prefixed with the algorithm name."""
    payload = canonical_json(dict(fields)).encode("utf-8")
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def iso_utc(epoch: float | None) -> str | None:
    if epoch is None:
        return None
    return (
        datetime.fromtimestamp(float(epoch), tz=timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


class ProvenanceLog:
    """Append-only JSONL provenance log, safe to share between threads."""

    def __init__(self, path: str | Path, *, run_id: str | None = None):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.run_id = run_id or uuid.uuid4().hex[:12]
        self._lock = threading.Lock()

    def log(
        self,
        *,
        url: str,
        selector: str,
        field_selectors: Mapping[str, str],
        rows: list[dict[str, Any]],
        page_sha256: str | None = None,
        fetched_at: str | None = None,
        timestamp: str | None = None,
    ) -> list[dict[str, Any]]:
        """Append one record per row and return the records written."""
        ts = timestamp or utc_now_iso()
        records: list[dict[str, Any]] = []
        for index, row in enumerate(rows):
            record = {
                "schema": SCHEMA,
                "run_id": self.run_id,
                "timestamp": ts,
                "url": url,
                "selector": selector,
                "field_selectors": dict(field_selectors),
                "row_index": index,
                "fields": row,
                "content_hash": content_hash(row),
                "page_sha256": page_sha256,
                "fetched_at": fetched_at,
            }
            records.append(record)

        if records:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as fh:
                    for record in records:
                        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
                    fh.flush()
        return records

    def verify(self) -> dict[str, Any]:
        """Re-hash every row and report any missing keys or tampered content."""
        errors: list[dict[str, Any]] = []
        total = 0
        try:
            lines = self.path.read_text("utf-8").splitlines()
        except OSError as exc:
            return {"ok": False, "rows": 0, "errors": [{"line": 0, "error": f"cannot read log: {exc}"}]}

        for line_no, line in enumerate(lines, start=1):
            if not line.strip():
                continue
            total += 1
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                errors.append({"line": line_no, "error": f"invalid JSON: {exc.msg}"})
                continue
            if not isinstance(record, dict):
                errors.append({"line": line_no, "error": "record is not a JSON object"})
                continue
            missing = [key for key in REQUIRED_KEYS if key not in record]
            if missing:
                errors.append({"line": line_no, "error": f"missing keys: {', '.join(missing)}"})
                continue
            if record.get("schema") != SCHEMA:
                errors.append({"line": line_no, "error": f"unexpected schema: {record.get('schema')!r}"})
                continue
            fields = record.get("fields")
            if not isinstance(fields, dict):
                errors.append({"line": line_no, "error": "fields is not an object"})
                continue
            expected = content_hash(fields)
            if record.get("content_hash") != expected:
                errors.append(
                    {
                        "line": line_no,
                        "error": "content_hash mismatch",
                        "expected": expected,
                        "recorded": record.get("content_hash"),
                    }
                )

        return {"ok": not errors, "rows": total, "errors": errors}
