import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import main as main_module
from app.hand_extraction import RecognitionCancelledError
from app.auth import get_current_user
from app.main import app, gcs_feedback_store


@pytest.fixture(autouse=True)
def authenticated_feedback_user():
    app.dependency_overrides[get_current_user] = lambda: {"uid": "test-user"}
    yield
    app.dependency_overrides.pop(get_current_user, None)


client = TestClient(app)


def valid_payload() -> dict:
    return {
        "hand": {
            "closed_tiles": ["1m", "2m", "3m", "4p", "5p", "6p", "7s", "8s", "9s", "E", "E", "E", "2p", "2p"],
            "melds": [],
            "win_tile": "2p",
        },
        "context": {
            "win_type": "ron",
            "is_dealer": False,
            "round_wind": "E",
            "seat_wind": "S",
            "riichi": True,
            "double_riichi": False,
            "ippatsu": False,
            "haitei": False,
            "houtei": False,
            "rinshan": False,
            "chankan": False,
            "chiihou": False,
            "tenhou": False,
            "dora_indicators": ["4m"],
            "ura_dora_indicators": [],
            "aka_dora_count": 2,
            "honba": 0,
            "kyotaku": 0,
        },
        "rules": {
            "aka_ari": True,
            "kuitan_ari": True,
            "double_yakuman_ari": True,
            "kazoe_yakuman_ari": True,
            "renpu_fu": 4,
        },
    }


def sample_image_bytes() -> bytes:
    return (Path(__file__).resolve().parents[1] / "app" / "static" / "tiles" / "Mpu1m.png").read_bytes()


def test_score_ui_available():
    response = client.get("/score-ui")
    assert response.status_code == 200
    assert "麻雀 点数算出モジュール" in response.text


def test_tile_image_available():
    response = client.get("/static/tiles/Mpu1m.png")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"


def test_score_ui_has_feedback_controls():
    response = client.get("/score-ui")
    assert response.status_code == 200
    assert "誤り指摘（GCS保存）" in response.text
    assert "和了形" in response.text
    assert "4面子1雀頭" in response.text
    assert "符内訳" in response.text


def test_recognize_only_endpoint_success(monkeypatch):
    slots = [
        {"index": idx, "top": tile, "candidates": [{"tile": tile, "confidence": 0.9}], "ambiguous": False}
        for idx, tile in enumerate(["1m", "2m", "3m", "4p", "5p", "6p", "7s", "8s", "9s", "E", "E", "E", "2p", "2p"])
    ]

    def fake_extract(_image_bytes):
        return {"tiles_count": 14, "slots": slots, "warnings": ["recognizer warning"]}

    monkeypatch.setattr(main_module, "extract_hand_from_image", fake_extract)

    response = client.post(
        "/api/v1/recognize-only",
        files={"image": ("hand.png", sample_image_bytes(), "image/png")},
        data={"game_id": "game-1"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["hand_estimate"]["tiles_count"] == 14
    assert body["hand_estimate"]["slots"][0]["top"] == "1m"
    assert "recognizer warning" in body["warnings"]
    # The paid fallback reports whichever model is configured.
    assert body["model"] == {"name": main_module.settings.openai_model, "version": "api-current"}


def test_recognize_only_heic_returns_guidance_when_heif_not_enabled(monkeypatch):
    monkeypatch.setattr(main_module, "HEIC_ENABLED", False)
    response = client.post(
        "/api/v1/recognize-only",
        files={"image": ("hand.heic", b"not-a-real-heic", "image/heic")},
    )
    assert response.status_code == 400
    assert "HEIC/HEIF is not enabled" in response.text


def test_recognize_job_lifecycle_completed(monkeypatch):
    slots = [
        {"index": idx, "top": tile, "candidates": [{"tile": tile, "confidence": 0.9}], "ambiguous": False}
        for idx, tile in enumerate(["1m", "2m", "3m", "4p", "5p", "6p", "7s", "8s", "9s", "E", "E", "E", "2p", "2p"])
    ]

    def fake_extract(_image_bytes, should_cancel=None):
        if should_cancel and should_cancel():
            raise RuntimeError("canceled")
        return {"tiles_count": 14, "slots": slots, "warnings": []}

    monkeypatch.setattr("app.recognition_job_manager.extract_hand_from_image", fake_extract)

    create_res = client.post(
        "/api/v1/recognize-only/jobs",
        files={"image": ("hand.png", sample_image_bytes(), "image/png")},
        data={"game_id": "job-game"},
    )
    assert create_res.status_code == 200
    job_id = create_res.json()["job_id"]

    final = None
    for _ in range(20):
        poll = client.get(f"/api/v1/recognize-only/jobs/{job_id}")
        assert poll.status_code == 200
        body = poll.json()
        if body["status"] == "completed":
            final = body
            break
        time.sleep(0.05)
    assert final is not None
    assert final["result"]["status"] == "ok"
    assert final["result"]["hand_estimate"]["tiles_count"] == 14


def test_recognize_job_can_be_canceled(monkeypatch):
    slots = [
        {"index": idx, "top": tile, "candidates": [{"tile": tile, "confidence": 0.9}], "ambiguous": False}
        for idx, tile in enumerate(["1m", "2m", "3m", "4p", "5p", "6p", "7s", "8s", "9s", "E", "E", "E", "2p", "2p"])
    ]

    def fake_extract(_image_bytes, should_cancel=None):
        for _ in range(30):
            if should_cancel and should_cancel():
                raise RecognitionCancelledError("canceled")
            time.sleep(0.01)
        return {"tiles_count": 14, "slots": slots, "warnings": []}

    monkeypatch.setattr("app.recognition_job_manager.extract_hand_from_image", fake_extract)

    create_res = client.post(
        "/api/v1/recognize-only/jobs",
        files={"image": ("hand.png", sample_image_bytes(), "image/png")},
    )
    assert create_res.status_code == 200
    job_id = create_res.json()["job_id"]

    cancel_res = client.post(f"/api/v1/recognize-only/jobs/{job_id}/cancel")
    assert cancel_res.status_code == 200
    assert cancel_res.json()["cancel_requested"] is True

    final_status = None
    for _ in range(30):
        poll = client.get(f"/api/v1/recognize-only/jobs/{job_id}")
        assert poll.status_code == 200
        body = poll.json()
        if body["status"] == "canceled":
            final_status = body["status"]
            break
        time.sleep(0.05)
    assert final_status == "canceled"


def test_recognition_feedback_saved_locally(tmp_path, monkeypatch):
    feedback_path = tmp_path / "recognition_feedback.jsonl"
    monkeypatch.setattr(main_module.recognition_feedback_store, "path", feedback_path)

    recognition_response = {
        "recognition_id": "00000000-0000-0000-0000-000000000001",
        "status": "ok",
        "image": {"width": 800, "height": 600, "expires_at": "2099-01-01T00:00:00+00:00"},
        "hand_estimate": {
            "tiles_count": 14,
            "slots": [
                {"index": idx, "top": tile, "candidates": [{"tile": tile, "confidence": 0.9}], "ambiguous": False}
                for idx, tile in enumerate(["1m", "2m", "3m", "4p", "5p", "6p", "7s", "8s", "9s", "E", "E", "E", "2p", "2p"])
            ],
        },
        "model": {"name": "gpt-6-luna", "version": "api-current"},
        "warnings": [],
    }

    res = client.post(
        "/api/v1/recognition/feedback",
        json={
            "recognition_response": recognition_response,
            "corrected_tiles": ["1m", "2m", "3m", "4p", "5p", "6p", "7s", "8s", "9s", "E", "E", "E", "2p", "2p"],
            "comment": "test",
        },
    )
    assert res.status_code == 200
    assert feedback_path.exists()


def test_score_endpoint_success():
    response = client.post("/api/v1/score", json=valid_payload())
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["result"]["han"] == 4
    assert body["result"]["points"]["ron"] == 8000
    assert body["result"]["fu_breakdown"] == [{"name": "副底", "fu": 20}, {"name": "門前ロン", "fu": 10}, {"name": "待ち", "fu": 2}, {"name": "面子", "fu": 8}]
    assert body["result"]["payments"]["hand_points_received"] == 8000
    assert body["result"]["payments"]["hand_points_with_honba"] == 8000


def test_score_endpoint_validation_error():
    payload = valid_payload()
    payload["hand"]["closed_tiles"] = payload["hand"]["closed_tiles"][:-1]
    response = client.post("/api/v1/score", json=payload)
    assert response.status_code == 422
    assert "14 + number of kans" in response.text


def test_score_endpoint_rejects_chankan_on_tsumo():
    payload = valid_payload()
    payload["context"]["win_type"] = "tsumo"
    payload["context"]["chankan"] = True
    response = client.post("/api/v1/score", json=payload)
    assert response.status_code == 422
    assert "chankan cannot be true on tsumo" in response.text


def test_score_endpoint_rejects_rinshan_on_ron():
    payload = valid_payload()
    payload["context"]["win_type"] = "ron"
    payload["context"]["rinshan"] = True
    response = client.post("/api/v1/score", json=payload)
    assert response.status_code == 422
    assert "rinshan cannot be true on ron" in response.text


def test_score_endpoint_rejects_invalid_ura_dora_indicator():
    payload = valid_payload()
    payload["context"]["ura_dora_indicators"] = ["10m"]
    response = client.post("/api/v1/score", json=payload)
    assert response.status_code == 422
    assert "Invalid tile code" in response.text


def test_score_endpoint_rejects_chi_with_wrong_tile_count():
    payload = valid_payload()
    payload["hand"] = {
        "closed_tiles": ["4m", "5m", "6m", "7p", "8p", "9p", "2s", "2s"],
        "melds": [{"type": "chi", "tiles": ["1m", "2m", "3m", "4m"], "open": True}],
        "win_tile": "2s",
    }
    payload["context"]["riichi"] = False
    payload["context"]["double_riichi"] = False
    response = client.post("/api/v1/score", json=payload)
    assert response.status_code == 422
    assert "chi must contain exactly 3 tiles" in response.text


def test_score_endpoint_rejects_kan_with_wrong_tile_count():
    payload = valid_payload()
    payload["hand"] = {
        "closed_tiles": ["1m", "2m", "3m", "4p", "5p", "6p", "7s", "8s", "9s", "2p"],
        "melds": [{"type": "kan", "tiles": ["E", "E", "E"], "open": True}],
        "win_tile": "2p",
    }
    payload["context"]["riichi"] = False
    payload["context"]["double_riichi"] = False
    response = client.post("/api/v1/score", json=payload)
    assert response.status_code == 422
    assert "kan must contain exactly 4 tiles" in response.text


def test_score_endpoint_rejects_pon_with_non_identical_tiles():
    payload = valid_payload()
    payload["hand"] = {
        "closed_tiles": ["4m", "5m", "6m", "7p", "8p", "9p", "2s", "2s"],
        "melds": [{"type": "pon", "tiles": ["1m", "2m", "3m"], "open": True}],
        "win_tile": "2s",
    }
    payload["context"]["riichi"] = False
    payload["context"]["double_riichi"] = False
    response = client.post("/api/v1/score", json=payload)
    assert response.status_code == 422
    assert "pon tiles must all be the same tile" in response.text


def test_score_endpoint_rejects_riichi_and_double_riichi_together():
    payload = valid_payload()
    payload["context"]["riichi"] = True
    payload["context"]["double_riichi"] = True
    response = client.post("/api/v1/score", json=payload)
    assert response.status_code == 422
    assert "riichi and double_riichi cannot both be true" in response.text


def test_score_endpoint_rejects_ippatsu_without_riichi():
    payload = valid_payload()
    payload["context"]["riichi"] = False
    payload["context"]["double_riichi"] = False
    payload["context"]["ippatsu"] = True
    response = client.post("/api/v1/score", json=payload)
    assert response.status_code == 422
    assert "ippatsu cannot be true when riichi/double_riichi is false" in response.text


def test_score_endpoint_rejects_haitei_on_ron():
    payload = valid_payload()
    payload["context"]["win_type"] = "ron"
    payload["context"]["haitei"] = True
    response = client.post("/api/v1/score", json=payload)
    assert response.status_code == 422
    assert "haitei cannot be true on ron" in response.text


def test_score_endpoint_rejects_houtei_on_tsumo():
    payload = valid_payload()
    payload["context"]["win_type"] = "tsumo"
    payload["context"]["riichi"] = False
    payload["context"]["houtei"] = True
    response = client.post("/api/v1/score", json=payload)
    assert response.status_code == 422
    assert "houtei cannot be true on tsumo" in response.text


def test_score_endpoint_rejects_chiihou_and_tenhou_together():
    payload = valid_payload()
    payload["context"]["win_type"] = "tsumo"
    payload["context"]["riichi"] = False
    payload["context"]["chiihou"] = True
    payload["context"]["tenhou"] = True
    response = client.post("/api/v1/score", json=payload)
    assert response.status_code == 422
    assert "chiihou and tenhou cannot both be true" in response.text


def test_score_endpoint_rejects_tenhou_on_ron():
    payload = valid_payload()
    payload["context"]["win_type"] = "ron"
    payload["context"]["tenhou"] = True
    response = client.post("/api/v1/score", json=payload)
    assert response.status_code == 422
    assert "chiihou/tenhou require tsumo" in response.text


def test_score_endpoint_rejects_tenhou_for_non_dealer():
    payload = valid_payload()
    payload["context"]["win_type"] = "tsumo"
    payload["context"]["riichi"] = False
    payload["context"]["seat_wind"] = "S"  # non-dealer
    payload["context"]["tenhou"] = True
    response = client.post("/api/v1/score", json=payload)
    assert response.status_code == 422
    assert "tenhou requires dealer" in response.text


def test_score_endpoint_rejects_chiihou_for_dealer():
    payload = valid_payload()
    payload["context"]["win_type"] = "tsumo"
    payload["context"]["riichi"] = False
    payload["context"]["seat_wind"] = "E"  # dealer
    payload["context"]["chiihou"] = True
    response = client.post("/api/v1/score", json=payload)
    assert response.status_code == 422
    assert "chiihou requires non-dealer" in response.text


def test_score_endpoint_includes_payment_breakdown():
    payload = valid_payload()
    payload["context"]["honba"] = 2
    payload["context"]["kyotaku"] = 1
    response = client.post("/api/v1/score", json=payload)
    assert response.status_code == 200
    payments = response.json()["result"]["payments"]
    assert payments["hand_points_received"] == 8000
    assert payments["honba_bonus"] == 600
    assert payments["hand_points_with_honba"] == 8600
    assert payments["kyotaku_bonus"] == 1000
    assert payments["total_received"] == 9600


def test_score_endpoint_accepts_kan_hand():
    payload = valid_payload()
    payload["hand"] = {
        "closed_tiles": ["1m", "2m", "3m", "4p", "5p", "6p", "7s", "8s", "9s", "2p", "2p"],
        "melds": [
            {
                "type": "kan",
                "tiles": ["E", "E", "E", "E"],
                "open": True,
            }
        ],
        "win_tile": "2p",
    }
    payload["context"]["riichi"] = False
    payload["context"]["double_riichi"] = False
    response = client.post("/api/v1/score", json=payload)
    assert response.status_code == 200
    body = response.json()
    assert any(y["name"] == "場風 東" for y in body["result"]["yaku"])


def test_score_endpoint_accepts_two_kans_hand():
    payload = valid_payload()
    payload["hand"] = {
        "closed_tiles": ["1m", "2m", "3m", "4p", "5p", "6p", "2p", "2p"],
        "melds": [
            {"type": "kan", "tiles": ["E", "E", "E", "E"], "open": True},
            {"type": "kan", "tiles": ["S", "S", "S", "S"], "open": True},
        ],
        "win_tile": "2p",
    }
    payload["context"]["riichi"] = False
    payload["context"]["double_riichi"] = False
    response = client.post("/api/v1/score", json=payload)
    assert response.status_code == 200
    body = response.json()
    assert any(y["name"] == "場風 東" for y in body["result"]["yaku"])
    assert any(y["name"] == "自風 南" for y in body["result"]["yaku"])


def test_score_endpoint_accepts_three_kans_hand():
    payload = valid_payload()
    payload["hand"] = {
        "closed_tiles": ["1m", "2m", "3m", "2p", "2p"],
        "melds": [
            {"type": "kan", "tiles": ["E", "E", "E", "E"], "open": True},
            {"type": "kan", "tiles": ["S", "S", "S", "S"], "open": True},
            {"type": "kan", "tiles": ["W", "W", "W", "W"], "open": True},
        ],
        "win_tile": "2p",
    }
    payload["context"]["riichi"] = False
    payload["context"]["double_riichi"] = False
    response = client.post("/api/v1/score", json=payload)
    assert response.status_code == 200
    body = response.json()
    assert any(y["name"] == "三槓子" and y["han"] == 2 for y in body["result"]["yaku"])


def test_score_endpoint_accepts_four_kans_hand():
    payload = valid_payload()
    payload["hand"] = {
        "closed_tiles": ["2p", "2p"],
        "melds": [
            {"type": "kan", "tiles": ["E", "E", "E", "E"], "open": True},
            {"type": "kan", "tiles": ["S", "S", "S", "S"], "open": True},
            {"type": "kan", "tiles": ["W", "W", "W", "W"], "open": True},
            {"type": "kan", "tiles": ["N", "N", "N", "N"], "open": True},
        ],
        "win_tile": "2p",
    }
    payload["context"]["riichi"] = False
    payload["context"]["double_riichi"] = False
    response = client.post("/api/v1/score", json=payload)
    assert response.status_code == 200
    body = response.json()
    assert "四槓子" in body["result"]["yakuman"]
    assert "大四喜" in body["result"]["yakuman"]
    assert body["result"]["point_label"] == "3倍役満"


def test_score_endpoint_rejects_riichi_with_open_melds():
    payload = valid_payload()
    payload["hand"] = {
        "closed_tiles": ["1m", "2m", "3m", "4p", "5p", "6p", "7s", "8s", "9s", "2p", "2p"],
        "melds": [{"type": "pon", "tiles": ["W", "W", "W"], "open": True}],
        "win_tile": "2p",
    }
    payload["context"]["riichi"] = True
    response = client.post("/api/v1/score", json=payload)
    assert response.status_code == 422
    assert "riichi/double_riichi require a closed hand" in response.text


def test_score_endpoint_rejects_five_of_same_tile_including_red_five():
    payload = valid_payload()
    payload["hand"]["closed_tiles"] = [
        "5m",
        "5m",
        "5m",
        "5m",
        "5mr",
        "6m",
        "7m",
        "2p",
        "2p",
        "3p",
        "3p",
        "4p",
        "4p",
        "4p",
    ]
    payload["hand"]["win_tile"] = "4p"

    response = client.post("/api/v1/score", json=payload)

    assert response.status_code == 422
    assert "Tile appears 5+ times in hand: 5m" in response.text


def test_score_endpoint_rejects_non_winning_shape():
    payload = valid_payload()
    payload["hand"]["closed_tiles"] = ["1m", "2m", "3m", "4p", "5p", "6p", "7s", "8s", "9s", "E", "E", "E", "5mr", "5pr"]
    payload["hand"]["win_tile"] = "5pr"
    response = client.post("/api/v1/score", json=payload)
    assert response.status_code == 422
    assert "valid winning shape" in response.text


def test_score_endpoint_adds_ittsuu():
    payload = valid_payload()
    payload["hand"] = {
        "closed_tiles": ["1m", "2m", "3m", "4m", "5m", "6m", "7m", "8m", "9m", "2p", "2p", "2p", "5s", "5s"],
        "melds": [],
        "win_tile": "5s",
    }
    payload["context"]["round_wind"] = "W"
    payload["context"]["riichi"] = False
    payload["context"]["double_riichi"] = False
    payload["context"]["dora_indicators"] = []
    payload["context"]["aka_dora_count"] = 0
    response = client.post("/api/v1/score", json=payload)
    assert response.status_code == 200
    body = response.json()
    assert body["result"]["han"] == 2
    assert any(y["name"] == "一気通貫" and y["han"] == 2 for y in body["result"]["yaku"])


def test_score_endpoint_adds_toitoi_and_sanshoku_doukou():
    payload = valid_payload()
    payload["hand"] = {
        "closed_tiles": ["1p", "1p", "1p", "1s", "1s", "1s", "9m", "9m", "9m", "5p", "5p"],
        "melds": [{"type": "pon", "tiles": ["1m", "1m", "1m"], "open": True}],
        "win_tile": "5p",
    }
    payload["context"]["round_wind"] = "W"
    payload["context"]["riichi"] = False
    payload["context"]["double_riichi"] = False
    payload["context"]["dora_indicators"] = []
    payload["context"]["aka_dora_count"] = 0
    response = client.post("/api/v1/score", json=payload)
    assert response.status_code == 200
    body = response.json()
    assert body["result"]["han"] == 6
    assert any(y["name"] == "対々和" and y["han"] == 2 for y in body["result"]["yaku"])
    assert any(y["name"] == "三色同刻" and y["han"] == 2 for y in body["result"]["yaku"])
    assert any(y["name"] == "三暗刻" and y["han"] == 2 for y in body["result"]["yaku"])


def test_score_endpoint_adds_chiitoitsu_and_honroutou():
    payload = valid_payload()
    payload["hand"] = {
        "closed_tiles": ["1m", "1m", "9m", "9m", "1p", "1p", "9p", "9p", "1s", "1s", "9s", "9s", "E", "E"],
        "melds": [],
        "win_tile": "E",
    }
    payload["context"]["round_wind"] = "W"
    payload["context"]["riichi"] = False
    payload["context"]["double_riichi"] = False
    payload["context"]["dora_indicators"] = []
    payload["context"]["aka_dora_count"] = 0
    response = client.post("/api/v1/score", json=payload)
    assert response.status_code == 200
    body = response.json()
    assert body["result"]["han"] == 4
    assert any(y["name"] == "七対子" and y["han"] == 2 for y in body["result"]["yaku"])
    assert any(y["name"] == "混老頭" and y["han"] == 2 for y in body["result"]["yaku"])


def test_score_endpoint_adds_kokushi():
    payload = valid_payload()
    payload["hand"] = {
        "closed_tiles": ["1m", "1m", "9m", "1p", "9p", "1s", "9s", "E", "S", "W", "N", "P", "F", "C"],
        "melds": [],
        "win_tile": "9m",
    }
    payload["context"]["round_wind"] = "W"
    payload["context"]["riichi"] = False
    payload["context"]["double_riichi"] = False
    payload["context"]["dora_indicators"] = []
    payload["context"]["aka_dora_count"] = 0
    response = client.post("/api/v1/score", json=payload)
    assert response.status_code == 200
    body = response.json()
    assert body["result"]["point_label"] == "役満"
    assert body["result"]["points"]["ron"] == 32000
    assert body["result"]["yakuman"] == ["国士無双"]


def test_score_endpoint_adds_kokushi_13_wait_double_yakuman():
    payload = valid_payload()
    payload["hand"] = {
        "closed_tiles": ["1m", "9m", "9m", "1p", "9p", "1s", "9s", "E", "S", "W", "N", "P", "F", "C"],
        "melds": [],
        "win_tile": "9m",
    }
    payload["context"]["round_wind"] = "W"
    payload["context"]["riichi"] = False
    payload["context"]["double_riichi"] = False
    payload["context"]["dora_indicators"] = []
    payload["context"]["aka_dora_count"] = 0
    payload["rules"]["double_yakuman_ari"] = True
    response = client.post("/api/v1/score", json=payload)
    assert response.status_code == 200
    body = response.json()
    assert body["result"]["point_label"] == "ダブル役満"
    assert body["result"]["points"]["ron"] == 64000
    assert body["result"]["yakuman"] == ["国士無双十三面待ち"]


def test_score_endpoint_adds_daisangen():
    payload = valid_payload()
    payload["hand"] = {
        "closed_tiles": ["P", "P", "P", "F", "F", "F", "C", "C", "C", "1m", "1m", "1m", "9p", "9p"],
        "melds": [],
        "win_tile": "9p",
    }
    payload["context"]["round_wind"] = "W"
    payload["context"]["riichi"] = False
    payload["context"]["double_riichi"] = False
    payload["context"]["dora_indicators"] = []
    payload["context"]["aka_dora_count"] = 0
    response = client.post("/api/v1/score", json=payload)
    assert response.status_code == 200
    body = response.json()
    assert "大三元" in body["result"]["yakuman"]
    assert "四暗刻単騎" in body["result"]["yakuman"]
    assert body["result"]["point_label"] == "3倍役満"


def test_score_endpoint_adds_chuuren():
    payload = valid_payload()
    payload["hand"] = {
        "closed_tiles": ["1m", "1m", "1m", "2m", "3m", "4m", "5m", "6m", "7m", "8m", "9m", "9m", "9m", "5m"],
        "melds": [],
        "win_tile": "5m",
    }
    payload["context"]["round_wind"] = "W"
    payload["context"]["riichi"] = False
    payload["context"]["double_riichi"] = False
    payload["context"]["dora_indicators"] = []
    payload["context"]["aka_dora_count"] = 0
    payload["rules"]["double_yakuman_ari"] = True
    response = client.post("/api/v1/score", json=payload)
    assert response.status_code == 200
    body = response.json()
    assert "純正九蓮宝燈" in body["result"]["yakuman"]
    assert body["result"]["point_label"] == "ダブル役満"


def test_score_endpoint_adds_tanyao_chanta_junchan_sanshoku_doujun():
    # Tanyao
    tanyao = valid_payload()
    tanyao["hand"] = {
        "closed_tiles": ["2m", "3m", "4m", "3p", "4p", "5p", "4s", "5s", "6s", "6m", "7m", "8m", "6p", "6p"],
        "melds": [],
        "win_tile": "6p",
    }
    tanyao["context"]["round_wind"] = "W"
    tanyao["context"]["riichi"] = False
    tanyao["context"]["double_riichi"] = False
    tanyao["context"]["dora_indicators"] = []
    tanyao["context"]["aka_dora_count"] = 0
    res = client.post("/api/v1/score", json=tanyao)
    assert res.status_code == 200
    assert any(y["name"] == "断么九" for y in res.json()["result"]["yaku"])

    # Sanshoku doujun
    sanshoku = valid_payload()
    sanshoku["hand"] = {
        "closed_tiles": ["1m", "2m", "3m", "1p", "2p", "3p", "1s", "2s", "3s", "7m", "8m", "9m", "5p", "5p"],
        "melds": [],
        "win_tile": "5p",
    }
    sanshoku["context"]["round_wind"] = "W"
    sanshoku["context"]["riichi"] = False
    sanshoku["context"]["double_riichi"] = False
    sanshoku["context"]["dora_indicators"] = []
    sanshoku["context"]["aka_dora_count"] = 0
    res = client.post("/api/v1/score", json=sanshoku)
    assert res.status_code == 200
    assert any(y["name"] == "三色同順" for y in res.json()["result"]["yaku"])

    # Chanta
    chanta = valid_payload()
    chanta["hand"] = {
        "closed_tiles": ["1m", "2m", "3m", "7p", "8p", "9p", "E", "E", "E", "9s", "9s", "9s", "1p", "1p"],
        "melds": [],
        "win_tile": "1p",
    }
    chanta["context"]["round_wind"] = "W"
    chanta["context"]["riichi"] = False
    chanta["context"]["double_riichi"] = False
    chanta["context"]["dora_indicators"] = []
    chanta["context"]["aka_dora_count"] = 0
    res = client.post("/api/v1/score", json=chanta)
    assert res.status_code == 200
    assert any(y["name"] == "混全帯么九" for y in res.json()["result"]["yaku"])

    # Junchan
    junchan = valid_payload()
    junchan["hand"] = {
        "closed_tiles": ["1m", "2m", "3m", "7p", "8p", "9p", "1s", "2s", "3s", "9m", "9m", "9m", "1p", "1p"],
        "melds": [],
        "win_tile": "1p",
    }
    junchan["context"]["round_wind"] = "W"
    junchan["context"]["riichi"] = False
    junchan["context"]["double_riichi"] = False
    junchan["context"]["dora_indicators"] = []
    junchan["context"]["aka_dora_count"] = 0
    res = client.post("/api/v1/score", json=junchan)
    assert res.status_code == 200
    yaku_names = [y["name"] for y in res.json()["result"]["yaku"]]
    assert "純全帯么九" in yaku_names
    assert "混全帯么九" not in yaku_names


def test_score_endpoint_does_not_add_fake_dora_and_adds_menzen_tsumo():
    payload = valid_payload()
    payload["hand"] = {
        "closed_tiles": ["2p", "2p", "1m", "2m", "3m", "4p", "5p", "6p", "7s", "8s", "9s", "E", "E", "E"],
        "melds": [],
        "win_tile": "E",
    }
    payload["context"]["win_type"] = "tsumo"
    payload["context"]["round_wind"] = "E"
    payload["context"]["seat_wind"] = "S"
    payload["context"]["riichi"] = False
    payload["context"]["double_riichi"] = False
    payload["context"]["aka_dora_count"] = 0
    payload["context"]["dora_indicators"] = ["4m"]
    payload["context"]["ura_dora_indicators"] = []
    response = client.post("/api/v1/score", json=payload)
    assert response.status_code == 200
    body = response.json()
    names = [y["name"] for y in body["result"]["yaku"]]
    assert "門前清自摸和" in names
    assert "ドラ" not in names
    assert body["result"]["dora"]["dora"] == 0


def test_score_endpoint_adds_pinfu():
    payload = valid_payload()
    payload["hand"] = {
        "closed_tiles": ["1m", "2m", "3m", "4m", "5m", "6m", "2p", "3p", "4p", "6s", "7s", "8s", "5p", "5p"],
        "melds": [],
        "win_tile": "2p",
    }
    payload["context"]["round_wind"] = "E"
    payload["context"]["seat_wind"] = "S"
    payload["context"]["riichi"] = False
    payload["context"]["double_riichi"] = False
    payload["context"]["dora_indicators"] = []
    payload["context"]["aka_dora_count"] = 0
    response = client.post("/api/v1/score", json=payload)
    assert response.status_code == 200
    body = response.json()
    assert any(y["name"] == "平和" and y["han"] == 1 for y in body["result"]["yaku"])


def test_score_endpoint_rejects_dora_only_hand():
    payload = valid_payload()
    payload["context"]["round_wind"] = "W"
    payload["context"]["riichi"] = False
    payload["context"]["double_riichi"] = False
    payload["context"]["dora_indicators"] = ["4m"]
    payload["context"]["aka_dora_count"] = 0
    response = client.post("/api/v1/score", json=payload)
    assert response.status_code == 422
    assert "No yaku" in response.text


def test_score_feedback_success(monkeypatch):
    def fake_save(payload):
        assert "score_request" in payload
        assert "score_response" in payload
        assert "comment" in payload
        assert isinstance(payload["score_response"]["score_id"], str)
        return {"bucket": "test-bucket", "object_name": "score-feedback/test.json"}

    monkeypatch.setattr(gcs_feedback_store, "save", fake_save)
    score_res = client.post("/api/v1/score", json=valid_payload())
    assert score_res.status_code == 200

    feedback_res = client.post(
        "/api/v1/score/feedback",
        json={
            "score_request": valid_payload(),
            "score_response": score_res.json(),
            "comment": "manual fix",
        },
    )
    assert feedback_res.status_code == 200
    body = feedback_res.json()
    assert body["status"] == "ok"
    assert body["storage"]["bucket"] == "test-bucket"


def test_score_feedback_accepts_comment_without_score(monkeypatch):
    def fake_save(payload):
        assert payload["score_request"] is None
        assert payload["score_response"] is None
        assert payload["comment"] == "manual comment only"
        return {"bucket": "test-bucket", "object_name": "score-feedback/comment-only.json"}

    monkeypatch.setattr(gcs_feedback_store, "save", fake_save)
    feedback_res = client.post(
        "/api/v1/score/feedback",
        json={
            "comment": "manual comment only",
        },
    )
    assert feedback_res.status_code == 200
    body = feedback_res.json()
    assert body["status"] == "ok"


def test_score_feedback_accepts_error_response_payload(monkeypatch):
    def fake_save(payload):
        assert payload["score_request"] is not None
        assert payload["score_response"]["detail"] == "No yaku: dora-only hands cannot win"
        return {"bucket": "test-bucket", "object_name": "score-feedback/error-response.json"}

    monkeypatch.setattr(gcs_feedback_store, "save", fake_save)
    payload = valid_payload()
    payload["context"]["round_wind"] = "W"
    payload["context"]["riichi"] = False
    payload["context"]["double_riichi"] = False
    payload["context"]["dora_indicators"] = ["4m"]
    payload["context"]["aka_dora_count"] = 0
    score_res = client.post("/api/v1/score", json=payload)
    assert score_res.status_code == 422

    feedback_res = client.post(
        "/api/v1/score/feedback",
        json={
            "score_request": payload,
            "score_response": score_res.json(),
            "comment": "役なし判定の確認依頼",
        },
    )
    assert feedback_res.status_code == 200


def test_recognize_and_score_adjusts_from_candidates(monkeypatch):
    payload = valid_payload()
    winning_tiles = payload["hand"]["closed_tiles"]
    top_tiles = winning_tiles[:-2] + ["5mr", "5pr"]

    slots = []
    for idx, tile in enumerate(top_tiles):
        candidates = [{"tile": tile, "confidence": 0.90}]
        if idx in {12, 13}:
            candidates.append({"tile": "2p", "confidence": 0.89})
        slots.append({"index": idx, "top": tile, "candidates": candidates, "ambiguous": idx in {12, 13}})

    def fake_extract(_image_bytes):
        return {"tiles_count": 14, "slots": slots, "warnings": ["recognizer warning"]}

    monkeypatch.setattr(main_module, "extract_hand_from_image", fake_extract)

    response = client.post(
        "/api/v1/recognize-and-score",
        files={"image": ("hand.png", sample_image_bytes(), "image/png")},
        data={
            "context_json": json.dumps(payload["context"]),
            "rules_json": json.dumps(payload["rules"]),
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["score"]["status"] == "ok"
    assert body["score"]["result"]["points"]["ron"] == 8000
    assert "recognizer warning" in body["score"]["warnings"]
    assert any("adjusted from top-1" in w for w in body["score"]["warnings"])
