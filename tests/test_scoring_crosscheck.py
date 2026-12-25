"""Cross-check our scoring against the independent `mahjong` package (MIT, test-only).

Random winning hands are scored by both engines and must agree on the payments and
yakuman, and below mangan also on han, fu and yaku. From mangan up, several readings of
one hand can pay the same, and the engines may name different ones.

The seed is fixed, so a failure is reproducible. To search wider:

    TSUMOAI_CROSSCHECK_HANDS=200000 TSUMOAI_CROSSCHECK_SEED=7 \
        venv/bin/python -m pytest -q tests/test_scoring_crosscheck.py

Known rule differences that the generator avoids, because the engines differ on purpose:
- honba on a three-player ron (300 here, 200 in the package), so honba is always 0
- renpu_fu=2 (the package always gives a double-wind pair 4 fu)
"""

from __future__ import annotations

import os
import random
from collections import Counter
from dataclasses import dataclass

import pytest

from app.domain.tiles import index_to_tile
from app.hand_validation import validate_winning_hand
from app.schemas import ContextInput, HandInput, Meld, RuleSet
from app.scoring.calculator import score_hand_shape

# Installed by requirements-dev.txt. CI has it; the Cloud Build test step does not and skips this file.
pytest.importorskip("mahjong")

from mahjong.hand_calculating.hand import HandCalculator  # noqa: E402
from mahjong.hand_calculating.hand_config import HandConfig, HandConstants, OptionalRules  # noqa: E402
from mahjong.meld import Meld as RefMeld  # noqa: E402

HANDS = int(os.environ.get("TSUMOAI_CROSSCHECK_HANDS", "4000"))
SEED = int(os.environ.get("TSUMOAI_CROSSCHECK_SEED", "20261226"))

EAST = 27
WINDS = "ESWN"
RED_FIVES = {4: 16, 13: 52, 22: 88}  # tile kind -> the red copy's id in the package
TERMINALS_AND_HONORS = [0, 8, 9, 17, 18, 26, *range(27, 34)]
GREENS = [19, 20, 21, 23, 25, 32]

YAKU_NAMES = {
    "Menzen Tsumo": "門前清自摸和", "Riichi": "立直", "Double Riichi": "ダブル立直", "Ippatsu": "一発",
    "Chankan": "槍槓", "Rinshan Kaihou": "嶺上開花", "Haitei Raoyue": "海底摸月", "Houtei Raoyui": "河底撈魚",
    "Pinfu": "平和", "Tanyao": "断么九", "Iipeiko": "一盃口", "Ryanpeikou": "二盃口",
    "Yakuhai (haku)": "役牌 白", "Yakuhai (hatsu)": "役牌 發", "Yakuhai (chun)": "役牌 中",
    **{f"Yakuhai (seat wind {en})": f"自風 {ja}" for en, ja in zip(("east", "south", "west", "north"), "東南西北")},
    **{f"Yakuhai (round wind {en})": f"場風 {ja}" for en, ja in zip(("east", "south", "west", "north"), "東南西北")},
    "Sanshoku Doujun": "三色同順", "Sanshoku Doukou": "三色同刻", "Ittsu": "一気通貫",
    "Chantai": "混全帯么九", "Junchan": "純全帯么九", "Honroutou": "混老頭", "Toitoi": "対々和",
    "San Ankou": "三暗刻", "San Kantsu": "三槓子", "Chiitoitsu": "七対子", "Shou Sangen": "小三元",
    "Honitsu": "混一色", "Chinitsu": "清一色",
    "Kokushi Musou": "国士無双", "Kokushi Musou Juusanmen Matchi": "国士無双十三面待ち",
    "Chuuren Poutou": "九蓮宝燈", "Daburu Chuuren Poutou": "純正九蓮宝燈",
    "Suu Ankou": "四暗刻", "Suu Ankou Tanki": "四暗刻単騎", "Daisangen": "大三元", "Shousuushii": "小四喜",
    "Dai Suushii": "大四喜", "Ryuuiisou": "緑一色", "Suu Kantsu": "四槓子", "Tsuu Iisou": "字一色",
    "Chinroutou": "清老頭", "Tenhou": "天和", "Chiihou": "地和",
}
DORA_NAMES = {"Dora", "Aka Dora", "Ura Dora"}


@dataclass(frozen=True)
class Case:
    closed: tuple[int, ...]  # tile kinds 0-33, winning tile included
    melds: tuple[tuple[str, tuple[int, ...]], ...]
    win: int
    context: dict
    rules: dict
    nuki: int = 0


def _random_shape(rng: random.Random, sanma: bool) -> tuple[list[int], list[tuple[str, tuple[int, ...]]]] | None:
    """Return the closed tiles and declared melds of a random winning hand."""
    roll = rng.random()
    usable = [kind for kind in range(34) if not (sanma and 1 <= kind <= 7)]
    if roll < 0.03:
        return [*TERMINALS_AND_HONORS, rng.choice(TERMINALS_AND_HONORS)], []
    if roll < 0.06:
        base = 9 * rng.choice([1, 2] if sanma else [0, 1, 2])
        return [base + n for n in (0, 0, 0, 1, 2, 3, 4, 5, 6, 7, 8, 8, 8, rng.randrange(9))], []

    # Narrow pools make overlapping melds, flushes and rare yaku common.
    suit = 9 * rng.choice([1, 2] if sanma else [0, 1, 2])
    pool = rng.choice([
        usable, usable,
        list(range(suit, suit + 9)),
        [*range(suit, suit + 9), *range(27, 34)],
        [kind for kind in usable if kind < 27 and kind % 9 in range(rng.randrange(5), 9)][:18],
        list(range(suit + rng.randrange(4), suit + 9))[:6],
        TERMINALS_AND_HONORS,
        [0, 8, 9, 17, 18, 26],
        list(range(27, 34)),
        GREENS,
        [*range(31, 34), *range(suit, suit + 9)],
        [kind for kind in usable if kind < 27 and kind % 9 in {0, 1, 2, 6, 7, 8}],
        [kind for kind in usable if kind < 27 and kind % 9 in set(rng.sample(range(9), 4))] or usable,
    ])
    if roll < 0.11:
        if len(pool) < 7:
            return None
        return [kind for kind in rng.sample(pool, 7) for _ in range(2)], []

    chi_starts = [k for k in pool if k < 27 and k % 9 <= 6 and k + 1 in usable and k + 2 in usable]
    chi_rate = rng.choice([0.0, 0.35, 0.7, 1.0])
    call_rate = rng.choice([0.0, 0.0, 0.3, 0.7])
    kan_rate = rng.choice([0.0, 0.2, 0.9])
    closed = [rng.choice(pool)] * 2
    melds: list[tuple[str, tuple[int, ...]]] = []
    for _ in range(4):
        if chi_starts and rng.random() < chi_rate:
            start = rng.choice(chi_starts)
            tiles = (start, start + 1, start + 2)
            if not sanma and rng.random() < call_rate:
                melds.append(("chi", tiles))
            else:
                closed.extend(tiles)
            continue
        kind = rng.choice(pool)
        if rng.random() < kan_rate:
            melds.append((rng.choice(["kan", "ankan", "kakan"]) if call_rate else "ankan", (kind,) * 4))
        elif rng.random() < call_rate:
            melds.append(("pon", (kind,) * 3))
        else:
            closed.extend([kind] * 3)
    return closed, melds


def random_case(rng: random.Random) -> Case:
    while True:
        sanma = rng.random() < 0.25
        shape = _random_shape(rng, sanma)
        if shape is None:
            continue
        closed, melds = shape
        counts = Counter([*closed, *(tile for _, tiles in melds for tile in tiles)])
        if max(counts.values()) > 4:
            continue
        nuki = rng.randint(0, 4 - counts[30]) if sanma and rng.random() < 0.4 else 0
        closed_hand = all(kind == "ankan" for kind, _ in melds)
        tsumo = rng.random() < 0.5
        has_kan = any(kind in {"kan", "ankan", "kakan"} for kind, _ in melds)
        first_turn = tsumo and not melds and not nuki and rng.random() < 0.03
        seat = rng.choice("ESW" if sanma else WINDS)
        riichi = rng.choice(["riichi", "double_riichi", None]) if closed_hand and not first_turn else None
        rinshan = tsumo and has_kan and rng.random() < 0.1
        chankan = not tsumo and rng.random() < 0.05
        last_tile = not first_turn and not rinshan and not chankan and rng.random() < 0.05
        usable = [kind for kind in range(34) if not (sanma and 1 <= kind <= 7)]
        aka_ari = rng.random() < 0.5
        # A hand holding all four fives always includes the red one.
        reds = sum(1 for kind in RED_FIVES if counts[kind] and (counts[kind] == 4 or (counts[kind] + kind) % 2))
        return Case(
            closed=tuple(sorted(closed)),
            melds=tuple(melds),
            win=rng.choice(closed),
            nuki=nuki,
            context={
                "win_type": "tsumo" if tsumo else "ron",
                "is_dealer": seat == "E",
                "round_wind": rng.choice("ES" if rng.random() < 0.9 else "WN"),
                "seat_wind": seat,
                "riichi": riichi == "riichi",
                "double_riichi": riichi == "double_riichi",
                "ippatsu": bool(riichi) and not rinshan and rng.random() < 0.2,
                "haitei": last_tile and tsumo,
                "houtei": last_tile and not tsumo,
                "rinshan": rinshan,
                "chankan": chankan,
                "tenhou": first_turn and seat == "E",
                "chiihou": first_turn and seat != "E",
                "dora_indicators": [index_to_tile(k) for k in rng.sample(usable, rng.randint(0, 2))],
                "ura_dora_indicators": [index_to_tile(k) for k in rng.sample(usable, rng.randint(0, 2))] if riichi else [],
                "aka_dora_count": reds if aka_ari else 0,
            },
            rules={
                "variant": "sanma" if sanma else "yonma",
                "aka_ari": aka_ari,
                "kuitan_ari": rng.random() < 0.7,
                "double_yakuman_ari": rng.random() < 0.7,
                "kazoe_yakuman_ari": rng.random() < 0.7,
            },
        )


def score_ours(case: Case) -> dict:
    hand = HandInput(
        closed_tiles=[index_to_tile(kind) for kind in case.closed],
        melds=[
            Meld(type=kind, tiles=[index_to_tile(tile) for tile in tiles], open=kind != "ankan")
            for kind, tiles in case.melds
        ],
        win_tile=index_to_tile(case.win),
        extracted_tiles=["N"] * case.nuki,
    )
    context = ContextInput.model_validate(case.context)
    validate_winning_hand(hand, context)
    try:
        result = score_hand_shape(hand, context, RuleSet(**case.rules))
    except ValueError as error:
        if "No yaku" not in str(error):
            raise
        return {"error": "no_yaku"}
    points = result.points
    scored = {
        "ron": points.ron,
        "dealer_pays": points.tsumo_dealer_pay,
        "others_pay": points.tsumo_non_dealer_pay,
        "received": result.payments.hand_points_received,
        "yakuman": sorted(result.yakuman),
    }
    if not result.yakuman:
        dora = {"ドラ", "赤ドラ", "裏ドラ", "抜きドラ"}
        scored |= {
            "han": result.han,
            "fu": result.fu,
            "yaku": sorted((item.name, item.han) for item in result.yaku if item.name not in dora),
        }
    return scored


def score_reference(case: Case) -> dict:
    counts = Counter([*case.closed, *(tile for _, tiles in case.melds for tile in tiles)])
    copies: dict[int, list[int]] = {}
    for kind, count in counts.items():
        ids = [kind * 4 + offset for offset in range(4)]
        if kind in RED_FIVES:
            uses_red = count == 4 or (count + kind) % 2
            ids = ids if uses_red else ids[1:]
        copies[kind] = ids[:count]
    tiles = [tile for ids in copies.values() for tile in ids]
    win_tile = copies[case.win][-1]

    unused = {kind: list(ids) for kind, ids in copies.items()}
    melds = [
        RefMeld(
            meld_type={"chi": RefMeld.CHI, "pon": RefMeld.PON, "kakan": RefMeld.SHOUMINKAN}.get(kind, RefMeld.KAN),
            tiles=[unused[tile].pop(0) for tile in meld_tiles],
            opened=kind != "ankan",
        )
        for kind, meld_tiles in case.melds
    ]
    context, rules = case.context, case.rules
    tsumo = context["win_type"] == "tsumo"
    config = HandConfig(
        is_tsumo=tsumo,
        is_riichi=context["riichi"],
        is_daburu_riichi=context["double_riichi"],
        is_ippatsu=context["ippatsu"],
        is_rinshan=context["rinshan"],
        is_chankan=context["chankan"],
        is_haitei=context["haitei"],
        is_houtei=context["houtei"],
        is_tenhou=context["tenhou"],
        is_chiihou=context["chiihou"],
        player_wind=EAST + WINDS.index(context["seat_wind"]),
        round_wind=EAST + WINDS.index(context["round_wind"]),
        num_nuki_dora=case.nuki,
        options=OptionalRules(
            has_open_tanyao=rules["kuitan_ari"],
            has_aka_dora=rules["aka_ari"],
            has_double_yakuman=rules["double_yakuman_ari"],
            kazoe_limit=HandConstants.KAZOE_LIMITED if rules["kazoe_yakuman_ari"] else HandConstants.KAZOE_SANBAIMAN,
            limit_to_sextuple_yakuman=False,
            is_three_player=rules["variant"] == "sanma",
        ),
    )
    names = [index_to_tile(kind) for kind in range(34)]
    result = HandCalculator.estimate_hand_value(
        tiles,
        win_tile,
        melds=melds,
        dora_indicators=[names.index(tile) * 4 for tile in context["dora_indicators"]],
        ura_dora_indicators=[names.index(tile) * 4 for tile in context["ura_dora_indicators"]],
        config=config,
    )
    if result.error:
        return {"error": result.error}

    main, additional = result.cost["main"], result.cost["additional"]
    scored = {
        "ron": 0 if tsumo else main,
        "dealer_pays": main if tsumo else 0,
        "others_pay": additional if tsumo else 0,
        "received": result.cost["total"],
        "yakuman": sorted(YAKU_NAMES[item.name] for item in result.yaku if item.is_yakuman),
    }
    if not scored["yakuman"]:
        closed = all(kind == "ankan" for kind, _ in case.melds)
        scored |= {
            "han": result.han,
            "fu": result.fu,
            "yaku": sorted(
                (YAKU_NAMES[item.name], item.han_closed if closed else item.han_open)
                for item in result.yaku if item.name not in DORA_NAMES
            ),
        }
    return scored


def _is_limit_hand(score: dict) -> bool:
    return score["han"] >= 5 or score["fu"] * 2 ** (score["han"] + 2) >= 2000


def differences(ours: dict, reference: dict) -> list[str]:
    keys = ours.keys() | reference.keys()
    if "han" in ours and "han" in reference and _is_limit_hand(ours) and _is_limit_hand(reference):
        keys -= {"han", "fu", "yaku"}
    return sorted(key for key in keys if ours.get(key) != reference.get(key))


def test_random_hands_match_reference_engine():
    rng = random.Random(SEED)
    for _ in range(HANDS):
        case = random_case(rng)
        ours, reference = score_ours(case), score_reference(case)
        assert not differences(ours, reference), f"{case}\n ours: {ours}\n reference: {reference}"
