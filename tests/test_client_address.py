"""Rate limits must count each caller separately and resist forged headers.

Addresses come from the documentation ranges (RFC 5737 / RFC 3849), apart from
CLOUDFLARE, which is inside a published Cloudflare range.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from app import main as main_module
from app.client_address import client_rate_limit_key

CLOUDFLARE = "172.70.1.2"
VISITOR = "203.0.113.10"
OTHER_VISITOR = "203.0.113.20"
PROXY = "169.254.1.1"

client = TestClient(main_module.app)


@pytest.fixture(autouse=True)
def _isolate_windows():
    main_module._recognition_rate_windows.clear()
    yield
    main_module._recognition_rate_windows.clear()


def _request(*headers: tuple[str, str], peer: str | None = PROXY) -> Request:
    return Request(
        {
            "type": "http",
            "headers": [(name.lower().encode(), value.encode()) for name, value in headers],
            "client": (peer, 1234) if peer else None,
        }
    )


@pytest.mark.parametrize(
    "headers,expected",
    [
        pytest.param([], PROXY, id="no-headers"),
        pytest.param([("X-Forwarded-For", VISITOR)], VISITOR, id="direct"),
        pytest.param([("X-Forwarded-For", f"198.51.100.1, {VISITOR}")], VISITOR, id="forged-left-entry"),
        pytest.param(
            [("X-Forwarded-For", "198.51.100.1"), ("X-Forwarded-For", VISITOR)], VISITOR, id="repeated-header"
        ),
        pytest.param(
            [("X-Forwarded-For", VISITOR), ("CF-Connecting-IP", "198.51.100.1")],
            VISITOR,
            id="forged-cloudflare-header-on-direct-call",
        ),
        pytest.param(
            [("X-Forwarded-For", f"{CLOUDFLARE}, {VISITOR}"), ("CF-Connecting-IP", "198.51.100.1")],
            VISITOR,
            id="forged-cloudflare-hop",
        ),
        pytest.param(
            [("X-Forwarded-For", f"{VISITOR}, {CLOUDFLARE}"), ("CF-Connecting-IP", VISITOR)],
            VISITOR,
            id="through-cloudflare",
        ),
        pytest.param([("X-Forwarded-For", CLOUDFLARE)], CLOUDFLARE, id="cloudflare-without-visitor"),
        pytest.param(
            [("X-Forwarded-For", CLOUDFLARE), ("CF-Connecting-IP", "nonsense")], CLOUDFLARE, id="invalid-visitor"
        ),
        pytest.param([("X-Forwarded-For", f"{VISITOR}, nonsense")], PROXY, id="invalid-peer"),
        pytest.param([("X-Forwarded-For", "")], PROXY, id="empty"),
        pytest.param([("X-Forwarded-For", f"::ffff:{VISITOR}")], VISITOR, id="ipv4-mapped"),
        pytest.param([("X-Forwarded-For", "2001:db8:1:2:aaaa::1")], "2001:db8:1:2::/64", id="ipv6-network"),
    ],
)
def test_client_rate_limit_key(headers, expected):
    assert client_rate_limit_key(_request(*headers)) == expected


def test_client_rate_limit_key_without_a_peer():
    assert client_rate_limit_key(_request(peer=None)) == "unknown"


def _recognize(monkeypatch, headers: dict[str, str]) -> int:
    monkeypatch.setattr(main_module.settings, "anonymous_recognition_requests_per_minute", 1)
    monkeypatch.setattr(
        main_module,
        "extract_hand_from_image",
        lambda image_bytes, should_cancel=None: {"tiles_count": 0, "slots": [], "warnings": []},
    )
    image = Path(main_module.STATIC_DIR, "tiles", "Mpu1m.png").read_bytes()
    files = {"image": ("hand.png", image, "image/png")}
    return client.post("/api/v1/recognize", files=files, headers=headers).status_code


def _through_cloudflare(visitor: str) -> dict[str, str]:
    return {"X-Forwarded-For": f"{visitor}, {CLOUDFLARE}", "CF-Connecting-IP": visitor}


def test_one_visitor_does_not_use_up_anothers_limit(monkeypatch):
    assert _recognize(monkeypatch, _through_cloudflare(VISITOR)) == 200
    assert _recognize(monkeypatch, _through_cloudflare(VISITOR)) == 429
    assert _recognize(monkeypatch, _through_cloudflare(OTHER_VISITOR)) == 200


def test_changing_forged_headers_does_not_reset_the_limit(monkeypatch):
    statuses = [
        _recognize(
            monkeypatch,
            {"X-Forwarded-For": f"198.51.100.{n}, {VISITOR}", "CF-Connecting-IP": f"198.51.100.{n}"},
        )
        for n in range(1, 4)
    ]
    assert statuses == [200, 429, 429]


def test_callers_are_forgotten_after_a_minute(monkeypatch):
    clock = {"t": 0.0}
    monkeypatch.setattr(main_module.time, "monotonic", lambda: clock["t"])
    _recognize(monkeypatch, {"X-Forwarded-For": VISITOR})
    clock["t"] = 60.0
    _recognize(monkeypatch, {"X-Forwarded-For": OTHER_VISITOR})
    assert set(main_module._recognition_rate_windows) == {OTHER_VISITOR}
