from __future__ import annotations

import gzip
import json
from datetime import datetime, timezone
from typing import Any

from app.config import resolve_gcp_project


# A Firestore document may hold 1 MiB; leave room for the other fields.
MAX_STORED_DETAILS_BYTES = 900_000


class HistoryDetailsTooLargeError(ValueError):
    pass


def pack_details(details: dict[str, Any]) -> bytes:
    """Compress details. Analyses repeat themselves, so 200 KB becomes about 5 KB."""
    text = json.dumps(details, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    packed = gzip.compress(text.encode(), compresslevel=6)
    if len(packed) > MAX_STORED_DETAILS_BYTES:
        raise HistoryDetailsTooLargeError("History details are too large")
    return packed


def details_json(stored: Any) -> bytes:
    """Return stored details as JSON text, without parsing compressed ones.

    Entries saved before compression hold a plain map, or nothing at all.
    """
    if isinstance(stored, bytes):
        return gzip.decompress(stored)
    if stored is None:
        return b"{}"
    if not isinstance(stored, dict):
        raise ValueError("History details are unreadable")
    return json.dumps(stored, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


class HistoryStore:
    """Firestore-backed per-account result summaries.

    Images and in-progress match state are intentionally excluded. The client
    owns an offline copy and treats this store as best-effort synchronization.
    """

    def __init__(self) -> None:
        self._client = None

    def _firestore(self):
        if self._client is None:
            from google.cloud import firestore

            self._client = firestore.Client(project=resolve_gcp_project())
        return self._client

    def _collection(self, uid: str):
        return self._firestore().collection("users").document(uid).collection("history")

    def list(self, uid: str, limit: int = 200) -> list[dict[str, Any]]:
        """Return entries as stored: read their details with `details_json`."""
        documents = self._collection(uid).order_by(
            "updated_at", direction="DESCENDING"
        ).limit(limit).stream()
        return [document.to_dict() for document in documents]

    def upsert(self, uid: str, item_id: str, data: dict[str, Any]) -> dict[str, Any]:
        stored = {
            **data,
            "id": item_id,
            "account_uid": uid,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        self._collection(uid).document(item_id).set(
            {**stored, "details": pack_details(data.get("details") or {})}
        )
        return stored

    def delete_all(self, uid: str) -> int:
        documents = list(self._collection(uid).stream())
        for document in documents:
            document.reference.delete()
        return len(documents)
