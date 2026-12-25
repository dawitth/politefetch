"""A small, atomic, TTL disk cache for GET responses."""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Callable

from .models import Response, decode_body


class DiskCache:
    """Store response bodies and metadata on disk, keyed by SHA-256 of the URL.

    Each entry is a pair of files: ``<key>.json`` (metadata) and ``<key>.body``
    (raw bytes). Writes go through a temp file and ``os.replace`` so a crashed
    process can never leave a half-written entry behind as a valid one.
    """

    def __init__(
        self,
        directory: str | os.PathLike,
        *,
        ttl: float = 3600.0,
        clock: Callable[[], float] = time.time,
    ):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.ttl = float(ttl)
        self.clock = clock
        self._lock = threading.Lock()

    @staticmethod
    def key_for(url: str) -> str:
        return hashlib.sha256(url.encode("utf-8")).hexdigest()

    def _meta_path(self, key: str) -> Path:
        return self.directory / f"{key}.json"

    def _body_path(self, key: str) -> Path:
        return self.directory / f"{key}.body"

    def get(self, url: str) -> Response | None:
        key = self.key_for(url)
        meta_path = self._meta_path(key)
        body_path = self._body_path(key)
        try:
            meta = json.loads(meta_path.read_text("utf-8"))
            body = body_path.read_bytes()
            status = int(meta["status"])
            fetched_at = float(meta["fetched_at"])
            headers = dict(meta.get("headers") or {})
            stored_url = str(meta.get("url") or url)
        except (OSError, ValueError, KeyError, TypeError):
            return None

        age = self.clock() - fetched_at
        if age < 0 or age > self.ttl:
            return None

        return Response(
            url=stored_url,
            status=status,
            headers=headers,
            text=decode_body(body, headers),
            fetched_at=fetched_at,
            sha256=hashlib.sha256(body).hexdigest(),
            from_cache=True,
        )

    def put(
        self,
        url: str,
        *,
        status: int,
        headers: dict[str, str],
        body: bytes,
        fetched_at: float | None = None,
    ) -> None:
        key = self.key_for(url)
        fetched_at = self.clock() if fetched_at is None else float(fetched_at)
        meta = {
            "url": url,
            "status": int(status),
            "headers": dict(headers),
            "fetched_at": fetched_at,
            "sha256": hashlib.sha256(body).hexdigest(),
        }
        with self._lock:
            self.directory.mkdir(parents=True, exist_ok=True)
            self._atomic_write(self._body_path(key), body)
            self._atomic_write(
                self._meta_path(key),
                json.dumps(meta, ensure_ascii=False, sort_keys=True).encode("utf-8"),
            )

    def _atomic_write(self, target: Path, data: bytes) -> None:
        tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
        try:
            with open(tmp, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, target)
        finally:
            try:
                tmp.unlink()
            except FileNotFoundError:
                pass

    def clear(self) -> int:
        """Delete every cached entry; return how many metadata files were removed."""
        removed = 0
        with self._lock:
            for path in list(self.directory.glob("*")):
                if path.is_file() and path.suffix in (".json", ".body", ".tmp"):
                    try:
                        path.unlink()
                        if path.suffix == ".json":
                            removed += 1
                    except FileNotFoundError:
                        pass
        return removed
