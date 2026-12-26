import json
import re
from pathlib import Path

import pytest

from app.ai_chat_brief import build_ai_chat_brief
from app.schemas import AIChatContext
from scripts.evaluate_ai_chat import build_request, load_cases

CASES = {case["id"]: case for case in load_cases(Path("data/ai_chat_eval_v1.json"))}


def _case(**overrides):
    case = {
        "purpose": "discard",
        "closed_tiles": "2m 3m 4m 6m 7m 3p 4p 5p 5s 6s 7s 8s 8s E".split(),
        "melds": [], "context": {}, "rules": {}, "situation_tags": [],
        "conversation": [], "question": "何を切る？",
    }
    return {**case, **overrides}


def _brief(case, **kwargs):
    request = build_request(case, **kwargs)
    return build_ai_chat_brief(request.context, request.message)


def _line(brief, start):
    return next(line for line in brief.splitlines() if line.startswith(start))


@pytest.mark.parametrize("case_id", CASES)
def test_every_evaluation_case_builds_a_short_brief(case_id):
    for send_melds in (True, False):
        brief = _brief(CASES[case_id], send_melds=send_melds)
        assert len(brief) < 3000
        assert "読み取れなかった" not in brief


@pytest.mark.parametrize(
    "indicator, rules, expected",
    [
        ("9s", {}, "1s（手に0枚）"),
        ("N", {}, "東（手に1枚）"),
        ("C", {}, "白（手に0枚）"),
        ("4s", {}, "5s（手に1枚）"),
        ("1m", {}, "2m（手に1枚）"),
    ],
)
def test_dora_indicator_is_translated_to_the_dora(indicator, rules, expected):
    brief = _brief(_case(context={"dora_indicators": [indicator]}, rules=rules))
    assert expected in _line(brief, "【ドラ】")


def test_sanma_dora_skips_missing_manzu_and_describes_north():
    brief = _brief(
        _case(
            closed_tiles="1s 1s 2s 3s 3s 4s 7s 9s C S S 9m 9m N".split(),
            rules={"variant": "sanma"}, context={"dora_indicators": ["1m"]},
        )
    )
    assert "9m（手に2枚）" in _line(brief, "【ドラ】")
    assert "チー不可" in _line(brief, "【対局】")
    assert "北が手に1枚" in _line(brief, "【抜きドラ】")


def test_already_extracted_north_is_counted_separately():
    request = build_request(_case(closed_tiles="1s 1s 2s 3s 3s 4s 7s 9s C S S 9p 8p 7p".split(), rules={"variant": "sanma"}))
    request.context.round_context["extracted_tiles"] = ["N", "N"]
    brief = build_ai_chat_brief(request.context, request.message)
    assert "【抜いた北】2枚" in brief
    assert "【抜きドラ】" not in brief


def test_red_five_counts_as_dora_and_as_red():
    brief = _brief(_case(closed_tiles="2m 3m 4m 6m 7m 3p 4p 5pr 5s 6s 7s 8s 8s E".split(), context={"dora_indicators": ["4p"]}))
    assert "5p（手に1枚）、赤ドラ1枚" in brief
    assert "赤5p" in _line(brief, "【手牌】")
    # 断么九・平和・ドラ・赤ドラ: the app's own analysis leaves the red five out.
    assert "ロン4翻" in _line(brief, "- 東切り")


def test_red_fives_are_ignored_when_the_rule_is_off():
    brief = _brief(_case(closed_tiles="2m 3m 4m 6m 7m 3p 4p 5pr 5s 6s 7s 8s 8s E".split(), rules={"aka_ari": False}))
    assert "赤ドラなしのルール" in brief


def test_discarding_the_only_five_names_the_red_one():
    brief = _brief(CASES["three_riichi_from_conversation"])
    assert "- 赤5s切り" in brief
    assert "普通の5を先に切る" not in brief
    assert "普通の5を先に切る" in _brief(CASES["red_five"])


def test_open_meld_is_separated_and_rules_out_riichi():
    brief = _brief(CASES["riichi_after_pon"])
    assert "白" not in _line(brief, "【手牌】")
    assert "ポン 白 白 白（門前ではない。リーチ" in brief
    assert "役牌 白" in _line(brief, "- 東切り")


def test_concealed_kan_keeps_the_hand_closed():
    kan = {"type": "ankan", "tiles": ["P"] * 4, "open": False}
    brief = _brief(_case(closed_tiles="2m 3m 4m 6m 7m 3p 4p 5p 8s 8s E".split(), melds=[kan]))
    assert "暗カン 白 白 白 白（門前。リーチできる）" in brief


@pytest.mark.parametrize("win_type", ["ron", "tsumo"])
def test_no_yaku_wait_is_not_reported_as_a_ron(win_type):
    case = {**CASES["no_yaku_dama"], "context": {"win_type": win_type, "seat_wind": "S"}}
    line = _line(_brief(case), "- 東切り")
    assert "リーチなしだと役がなくロン不可。リーチすればロン可" in line
    assert "ツモ1翻 計1100点" in line


def test_unknown_melds_are_stated_and_never_assumed_closed():
    brief = _brief(CASES["riichi_after_pon"], send_melds=False)
    assert "【鳴き】有無は不明" in brief
    assert "門前。リーチできる" not in brief
    line = _line(_brief(CASES["no_yaku_dama"], send_melds=False), "- 東切り")
    assert "ロン不可。門前ならリーチすればロン可" in line


def test_melds_that_do_not_match_the_tiles_are_treated_as_unknown():
    request = build_request(CASES["riichi_after_pon"])
    request.context.melds[0].tiles = ["F", "F", "F"]
    assert "【鳴き】有無は不明" in build_ai_chat_brief(request.context, request.message)


def test_complete_hand_is_announced():
    assert "すでに和了形" in _brief(CASES["already_win"])
    assert "すでに和了形" not in _brief(CASES["tenpai_basic"])


_CHI = {"type": "chi", "tiles": ["1m", "2m", "3m"], "open": True}
_PON = {"type": "pon", "tiles": ["P", "P", "P"], "open": True}


@pytest.mark.parametrize(
    "meld, send_melds, expected, forbidden",
    [
        (_CHI, True, "役がないのでツモ和了できない", "ツモ和了できる"),
        (_PON, True, "役があるので、最後の牌を自分でツモったのなら、何も切らずにツモ和了できる", "役がない"),
        (_CHI, False, "鳴いているなら役が必要", "門前なので"),
    ],
)
def test_open_complete_hand_needs_a_yaku_to_win(meld, send_melds, expected, forbidden):
    case = _case(closed_tiles="7m 8m 9m 2p 3p 4p 6s 7s 8s N N".split(), melds=[meld])
    line = _line(_brief(case, send_melds=send_melds), "【重要】")
    assert expected in line
    assert forbidden not in line


def test_open_complete_hand_is_unknown_when_the_round_cannot_be_read():
    request = build_request(_case(closed_tiles="7m 8m 9m 2p 3p 4p 6s 7s 8s N N".split(), melds=[_PON]))
    del request.context.round_context["round_wind"]
    line = _line(build_ai_chat_brief(request.context, request.message), "【重要】")
    assert "この情報では分からない" in line


def test_waits_on_the_discarded_tile_count_it_as_used():
    seven_pairs = "1m 1m 2m 2m 3m 3m 4p 4p 5p 5p 6s 6s 7s 7s".split()
    line = _line(_brief(_case(closed_tiles=seven_pairs)), "- 1m切り")
    assert "受け入れ2枚（1m残り2枚" in line


@pytest.mark.parametrize("case_id", [key for key, case in CASES.items() if case["purpose"] == "discard"])
def test_wait_counts_add_up_to_the_stated_total(case_id):
    for line in _brief(CASES[case_id]).splitlines():
        if "→テンパイ、受け入れ" in line:
            total = int(re.search(r"受け入れ(\d+)枚", line).group(1))
            assert sum(map(int, re.findall(r"残り(\d+)枚", line))) == total


def test_calls_are_limited_and_the_asked_tile_comes_first():
    case = CASES["call_general"]
    brief = _brief({**case, "question": "3pをチーしていい？"})
    calls = [line for line in brief.splitlines() if line.startswith("- ")]
    assert len(calls) == 8
    assert calls[0].startswith("- 3pを")
    assert "ほかに" in brief


def test_call_wait_without_yaku_is_marked():
    line = _line(_brief(CASES["call_general"]), "- 2mをチー")
    assert "役あり（役牌 發）" in line
    assert "6pでは役なしで和了できない" in line


def test_selected_call_is_shown():
    request = build_request(CASES["call_general"])
    request.context.analysis["selected_call"] = request.context.analysis["calls"][0]
    brief = build_ai_chat_brief(request.context, request.message)
    assert "利用者が選んだ鳴き:" in brief


@pytest.mark.parametrize("purpose", ["discard", "call_advice"])
@pytest.mark.parametrize(
    "analysis",
    [{}, {"discards": "x"}, {"discards": [{"discard": "E"}]}, {"calls": [None], "current_shanten": 1}, {"selected_call": 3}],
)
@pytest.mark.parametrize(
    "round_context",
    [{}, {"round_wind": "E"}, {"rules": "x", "extracted_tiles": 5}, {"rules": {"variant": "sanma"}, "extracted_tiles": [None]}],
)
def test_malformed_saved_data_still_builds_a_brief(purpose, analysis, round_context):
    context = AIChatContext(purpose=purpose, tiles=["1m", "??", "E"], round_context=round_context, analysis=analysis)
    brief = build_ai_chat_brief(context, "何を切る？")
    assert "【手牌】1m 東" in brief
    assert "読み取れなかった" in brief
    assert "場風・自風は不明" in brief


def test_evaluation_ids_are_unique():
    cases = json.loads(Path("data/ai_chat_eval_v1.json").read_text(encoding="utf-8"))["cases"]
    assert len(CASES) == len(cases)
