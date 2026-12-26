import json
import random
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app import history_store as module
from app.auth import get_current_user
from app.history_store import HistoryDetailsTooLargeError, HistoryStore, details_json, pack_details
from app.main import MAX_HISTORY_DETAILS_CHARS, app, history_store
from app.schemas import HistoryListResponse


client = TestClient(app)
ITEM_ID = "f326bb37-6e89-46db-a95b-fb763ac8936a"
OLD_ID = "0b0c4b0e-55a5-4d8c-9a0f-1b1a3c0d9e11"


class FakeFirestore:
    """The few calls HistoryStore makes, keeping one account's documents."""

    def __init__(self):
        self.documents = {}
        self.key = None

    def collection(self, _name):
        return self

    def document(self, key):
        self.key = key
        return self

    def set(self, data):
        self.documents[self.key] = data

    def order_by(self, _field, direction):
        assert direction == "DESCENDING"
        return self

    def limit(self, count):
        self.count = count
        return self

    def stream(self):
        newest = sorted(self.documents.values(), key=lambda item: item["updated_at"], reverse=True)
        return [type("Snapshot", (), {"to_dict": lambda _self, item=item: item})() for item in newest[: self.count]]


@pytest.fixture
def firestore(monkeypatch):
    fake = FakeFirestore()
    monkeypatch.setattr(history_store, "_client", fake)
    app.dependency_overrides[get_current_user] = lambda: {"uid": "user-1"}
    yield fake
    app.dependency_overrides.clear()


def _payload(details):
    return {
        "created_at": "2026-12-27T00:00:00Z",
        "purpose": "call_advice",
        "title": "鳴き判断",
        "summary": "白ポン",
        "details": details,
    }


def _large_call_analysis():
    response = client.post(
        "/api/v1/calls/analyze",
        json={"closed_tiles": "1m 3m 3p 4p 5m 6m 6p 6p 7m 7p 8m 8p 9m".split(), "melds": []},
    )
    assert response.status_code == 200
    return response.json()


def test_large_call_analysis_survives_a_round_trip(firestore):
    details = {"tiles": ["1m", "5pr"], "result": _large_call_analysis(), "note": "鳴き😀\n\"引用\""}
    assert len(json.dumps(details, ensure_ascii=False)) > 150_000

    saved = client.put(f"/api/v1/history/{ITEM_ID}", json=_payload(details))
    assert saved.status_code == 200
    assert saved.json()["details"] == details
    assert len(firestore.documents[ITEM_ID]["details"]) < 20_000

    listed = client.get("/api/v1/history")
    assert listed.status_code == 200
    assert listed.json() == {"items": [saved.json()]}


def test_list_mixes_entries_saved_before_and_after_compression(firestore):
    client.put(f"/api/v1/history/{ITEM_ID}", json=_payload({"new": [1, None, 2.5, True]}))
    old = {**_payload({"old": {"han": 3}}), "id": OLD_ID, "account_uid": "user-1", "variant": "sanma"}
    firestore.documents[OLD_ID] = {**old, "updated_at": "2026-09-22T00:00:01+00:00"}
    without_details = {key: value for key, value in firestore.documents[OLD_ID].items() if key != "details"}
    firestore.documents["bare"] = {**without_details, "updated_at": "2026-09-21T00:00:01+00:00"}

    items = client.get("/api/v1/history").json()["items"]
    assert [item["details"] for item in items] == [{"new": [1, None, 2.5, True]}, {"old": {"han": 3}}, {}]
    assert items[1]["variant"] == "sanma"
    assert "account_uid" not in items[1]


@pytest.mark.parametrize("encoding", ["gzip", "identity"])
def test_list_has_the_declared_shape_with_and_without_gzip(firestore, encoding):
    client.put(f"/api/v1/history/{ITEM_ID}", json=_payload({"a": "鳴き"}))
    client.put(f"/api/v1/history/{OLD_ID}", json=_payload({"b": 1}))

    response = client.get("/api/v1/history", headers={"Accept-Encoding": encoding})
    assert response.headers.get("content-encoding") == ("gzip" if encoding == "gzip" else None)
    assert response.headers["content-type"] == "application/json"
    body = response.json()
    assert HistoryListResponse.model_validate(body).model_dump(mode="json") == body
    assert len(body["items"]) == 2
    assert datetime.fromisoformat(body["items"][0]["updated_at"]).tzinfo is not None


def test_empty_history_is_an_empty_list(firestore):
    assert client.get("/api/v1/history").json() == {"items": []}


@pytest.mark.parametrize("broken", [b"not gzip", pack_details({"a": 1})[:-4], "text"])
def test_an_unreadable_entry_is_a_503_and_not_a_partial_response(firestore, broken):
    client.put(f"/api/v1/history/{ITEM_ID}", json=_payload({"a": 1}))
    firestore.documents[ITEM_ID]["details"] = broken
    assert client.get("/api/v1/history").status_code == 503


def test_details_over_the_limit_are_rejected(firestore):
    frame = len(json.dumps({"text": ""}))
    fits = client.put(f"/api/v1/history/{ITEM_ID}", json=_payload({"text": "a" * (MAX_HISTORY_DETAILS_CHARS - frame)}))
    assert fits.status_code == 200
    over = client.put(f"/api/v1/history/{OLD_ID}", json=_payload({"text": "a" * (MAX_HISTORY_DETAILS_CHARS - frame + 1)}))
    assert over.status_code == 422
    assert OLD_ID not in firestore.documents


def test_details_too_large_to_store_after_compression_are_rejected(firestore):
    generator = random.Random(1)
    noise = "".join(chr(generator.randrange(0x4E00, 0x9FFF)) for _ in range(900_000))
    with pytest.raises(HistoryDetailsTooLargeError):
        pack_details({"text": noise})
    response = client.put(f"/api/v1/history/{ITEM_ID}", json=_payload({"text": noise}))
    assert response.status_code == 422
    assert firestore.documents == {}


def test_upsert_returns_the_details_it_was_given(monkeypatch):
    store = HistoryStore()
    monkeypatch.setattr(store, "_client", FakeFirestore())
    stored = store.upsert("user-1", ITEM_ID, {"title": "t", "details": {"a": 1}})
    assert stored["details"] == {"a": 1}
    assert details_json(store.list("user-1")[0]["details"]) == b'{"a":1}'
    assert module.MAX_STORED_DETAILS_BYTES < 1_048_576
