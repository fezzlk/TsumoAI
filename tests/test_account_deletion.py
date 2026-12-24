"""Deleting a user's data and account across every store that keeps a uid."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app import auth, main
from app.ai_usage_store import AIUsageStore
from app.auth import get_current_user

client = TestClient(main.app)

COUNT_FIELDS = {
    "deleted_training_data",
    "deleted_score_feedback",
    "deleted_recognition_feedback",
    "deleted_dataset_uploads",
    "deleted_scan_diagnostics",
    "deleted_history",
    "deleted_question_templates",
    "deleted_settings",
    "deleted_ai_usage",
}


class _Document:
    def __init__(self, documents: dict, path: str):
        self._documents = documents
        self._path = path

    def collection(self, name: str) -> "_Collection":
        return _Collection(self._documents, f"{self._path}/{name}")

    def set(self, data: dict) -> None:
        self._documents[self._path] = data

    def get(self) -> "_Document":
        return self

    @property
    def exists(self) -> bool:
        return self._path in self._documents

    @property
    def reference(self) -> "_Document":
        return self

    def to_dict(self) -> dict | None:
        return self._documents.get(self._path)

    def delete(self) -> None:
        self._documents.pop(self._path, None)


class _Collection:
    def __init__(self, documents: dict, path: str):
        self._documents = documents
        self._path = path

    def document(self, name: str) -> _Document:
        return _Document(self._documents, f"{self._path}/{name}")

    def stream(self):
        prefix = f"{self._path}/"
        return iter(
            [
                _Document(self._documents, path)
                for path in self._documents
                if path.startswith(prefix) and "/" not in path[len(prefix):]
            ]
        )


class _Firestore:
    def __init__(self):
        self.documents: dict[str, dict] = {}

    def collection(self, name: str) -> _Collection:
        return _Collection(self.documents, name)


@pytest.fixture
def firestore(monkeypatch) -> _Firestore:
    """Two members with data in every Firestore store; the other stores are counted."""
    fake = _Firestore()
    usage = AIUsageStore(client=fake, now=lambda: datetime(2027, 1, 15, tzinfo=timezone.utc))
    monkeypatch.setattr(main, "ai_usage_store", usage)
    for store in (main.history_store, main.question_template_store, main.user_settings_store):
        monkeypatch.setattr(store, "_client", fake)
    for uid in ("member-1", "member-2"):
        main.history_store.upsert(uid, "h1", {})
        main.history_store.upsert(uid, "h2", {})
        fake.collection("users").document(uid).collection("question_templates").document("q1").set({})
        main.user_settings_store.upsert(uid, "mahjong_rules", {})
        for period in ("2026-10", "2026-12", "2027-01"):
            usage._document(f"user:{uid}", period).set({"included_used": 3})
    for name, count in {
        "training_data_store": 2,
        "gcs_feedback_store": 1,
        "recognition_feedback_store": 3,
        "gcs_dataset_store": 0,
        "scan_diagnostics_store": 4,
    }.items():
        monkeypatch.setattr(
            getattr(main, name), "delete_by_uid", lambda uid, count=count: count if uid == "member-1" else 0
        )
    main.app.dependency_overrides[get_current_user] = lambda: {"uid": "member-1"}
    yield fake
    main.app.dependency_overrides.clear()


@pytest.fixture
def deleted_logins(monkeypatch) -> list[str]:
    deleted: list[str] = []
    monkeypatch.setattr(main, "delete_login", deleted.append)
    return deleted


def _owned_by(fake: _Firestore, uid: str) -> set[str]:
    usage_ids = {main.ai_usage_store._document(f"user:{uid}", p)._path for p in ("2026-10", "2026-12", "2027-01")}
    return {path for path in fake.documents if path.startswith(f"users/{uid}/") or path in usage_ids}


def test_delete_my_data_keeps_the_login_and_this_months_ai_usage(firestore, deleted_logins):
    others = _owned_by(firestore, "member-2")

    response = client.delete("/api/v1/me/data")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "deleted_training_data": 2,
        "deleted_score_feedback": 1,
        "deleted_recognition_feedback": 3,
        "deleted_dataset_uploads": 0,
        "deleted_scan_diagnostics": 4,
        "deleted_history": 2,
        "deleted_question_templates": 1,
        "deleted_settings": 1,
        "deleted_ai_usage": 2,
    }
    this_month = main.ai_usage_store._document("user:member-1")._path
    assert _owned_by(firestore, "member-1") == {this_month}
    assert firestore.documents[this_month] == {"included_used": 3}
    assert _owned_by(firestore, "member-2") == others
    assert deleted_logins == []


def test_delete_my_account_removes_everything_then_the_login(firestore, monkeypatch):
    others = _owned_by(firestore, "member-2")
    left_when_login_was_deleted = []
    monkeypatch.setattr(
        main, "delete_login", lambda uid: left_when_login_was_deleted.append((uid, _owned_by(firestore, uid)))
    )

    response = client.delete("/api/v1/me/account")

    assert response.status_code == 200
    assert response.json()["deleted_ai_usage"] == 3
    assert set(response.json()) == {"status", *COUNT_FIELDS}
    assert left_when_login_was_deleted == [("member-1", set())]
    assert _owned_by(firestore, "member-2") == others


@pytest.mark.parametrize(
    "store,method",
    [
        ("training_data_store", "delete_by_uid"),
        ("gcs_feedback_store", "delete_by_uid"),
        ("recognition_feedback_store", "delete_by_uid"),
        ("gcs_dataset_store", "delete_by_uid"),
        ("scan_diagnostics_store", "delete_by_uid"),
        ("history_store", "delete_all"),
        ("question_template_store", "delete_all"),
        ("user_settings_store", "delete_all"),
        ("ai_usage_store", "delete_all"),
    ],
)
def test_account_survives_a_failed_store_and_can_be_retried(firestore, deleted_logins, monkeypatch, store, method):
    def fail(*args, **kwargs):
        raise RuntimeError("storage unavailable")

    with monkeypatch.context() as broken:
        broken.setattr(getattr(main, store), method, fail)
        assert client.delete("/api/v1/me/data").status_code == 503
        failed = client.delete("/api/v1/me/account")

    assert failed.status_code == 503
    assert "retry" in failed.json()["detail"]
    assert "storage unavailable" not in failed.text
    assert deleted_logins == []

    assert client.delete("/api/v1/me/account").status_code == 200
    assert _owned_by(firestore, "member-1") == set()
    assert deleted_logins == ["member-1"]


def test_failed_login_deletion_is_not_reported_as_success(firestore, monkeypatch):
    def fail(uid):
        raise RuntimeError("identity service unavailable")

    monkeypatch.setattr(main, "delete_login", fail)
    assert client.delete("/api/v1/me/account").status_code == 503


@pytest.mark.parametrize("path", ["/api/v1/me/data", "/api/v1/me/account"])
def test_deletion_requires_an_identified_user(path):
    assert client.delete(path).status_code == 401
    main.app.dependency_overrides[get_current_user] = lambda: {}
    try:
        assert client.delete(path).status_code == 400
    finally:
        main.app.dependency_overrides.clear()


def test_delete_login_accepts_an_already_deleted_user(monkeypatch):
    from firebase_admin import auth as firebase_auth

    calls = []

    def missing(uid):
        calls.append(uid)
        raise firebase_auth.UserNotFoundError("no such user")

    monkeypatch.setattr("firebase_admin.get_app", lambda: object())
    monkeypatch.setattr("firebase_admin.auth.delete_user", missing)
    auth.delete_login("member-1")
    assert calls == ["member-1"]


def test_delete_login_reports_other_failures(monkeypatch):
    def fail(uid):
        raise RuntimeError("unavailable")

    monkeypatch.setattr("firebase_admin.get_app", lambda: object())
    monkeypatch.setattr("firebase_admin.auth.delete_user", fail)
    with pytest.raises(RuntimeError):
        auth.delete_login("member-1")


def test_account_deletion_page_is_public():
    page = client.get("/account-deletion")
    assert page.status_code == 200
    for text in ("TsumoAI", "アカウントを削除", "削除されるもの", "最大7日間", "アプリを使えない場合"):
        assert text in page.text


def test_privacy_policy_covers_ai_chat_and_account_deletion():
    text = client.get("/privacy").text
    for expected in ("AI相談", "OpenAI API", "質問テンプレート", "ルール設定", "利用回数", 'href="/account-deletion"'):
        assert expected in text


def test_top_page_links_only_to_pages_for_users():
    text = client.get("/").text
    for path in ("/app/", "/score-ui", "/terms", "/privacy"):
        assert f'href="{path}"' in text
    for path in ("/training-data", "/score-dataset", "/docs", "/health"):
        assert f'href="{path}"' not in text
        assert client.get(path).status_code == 200
