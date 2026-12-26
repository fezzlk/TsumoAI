"""Turn an AI chat request into a short Japanese briefing for the model.

The model used to receive the app's raw JSON and misread it: tile codes,
dora indicators and missing calls all led to wrong advice. Everything it
should treat as fact is therefore worked out here, by the scoring engine
where possible, and anything the app did not send is named as unknown.
"""

from __future__ import annotations

from collections import Counter
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from app.call_outlook import BONUS_NAMES, NO_YAKU_ERROR
from app.domain.tiles import is_tile_code, normalize_tile, tile_to_index
from app.hand_analysis import analyze_tenpai
from app.hand_scoring import score_hand_shape
from app.hand_validation import validate_winning_hand
from app.schemas import (
    AIChatContext,
    CallAnalysisResponse,
    CallAnalysisResult,
    ContextInput,
    DiscardAnalysisResponse,
    DiscardAnalysisResult,
    HandInput,
    Meld,
    RuleSet,
    ScoreResult,
    TenpaiAnalysisRequest,
)
from app.scoring.dora import next_dora

MAX_BEST_DISCARDS = 6
MAX_OTHER_DISCARDS = 4
MAX_CALLS = 8
MAX_LISTED_TILES = 10

_HONOR_NAMES = {"E": "東", "S": "南", "W": "西", "N": "北", "P": "白", "F": "發", "C": "中"}
_MELD_NAMES = {"chi": "チー", "pon": "ポン", "kan": "カン", "ankan": "暗カン", "kakan": "加カン"}
_CALL_STATUS = {
    "available": "役あり",
    "conditional": "役は条件つき",
    "no_yaku": "役なしで和了できない",
    "unknown": "役の見込みは不明",
}
_RON_STATUS = {"available": "ロン可", "no_yaku": "役なしでロン不可", "unknown": "ロンできるかは不明"}
# Yaku that a self-draw can have while a ron on the same tile does not.
_TSUMO_ONLY_YAKU = {"門前清自摸和", "海底摸月", "嶺上開花", "天和", "地和"}
_TSUMO_DEPENDENT_YAKU = {"三暗刻", "四暗刻", "四暗刻単騎"}

ModelT = TypeVar("ModelT", bound=BaseModel)


def build_ai_chat_brief(context: AIChatContext, question: str) -> str:
    return "\n".join(_Brief(context, question).lines())


def _parse(model: type[ModelT], value: Any) -> ModelT | None:
    """Read app or saved-history data, which may predate the current schema."""
    try:
        return model.model_validate(value)
    except ValidationError:
        return None


def _tile(code: str) -> str:
    if code in _HONOR_NAMES:
        return _HONOR_NAMES[code]
    return f"赤{code[:2]}" if code.endswith("r") else code


def _tiles(codes: list[str]) -> str:
    return " ".join(_tile(code) for code in codes)


def _shanten(value: int) -> str:
    if value < 0:
        return "和了形"
    return "テンパイ" if value == 0 else f"{value}シャンテン"


def _yaku_names(score: ScoreResult) -> list[str]:
    return [item.name for item in score.yaku] + score.yakuman


def _closed_tiles(tiles: list[str], melds: list[Meld]) -> list[str] | None:
    """Remove meld tiles from the app's flat list; None if they do not fit."""
    remaining = list(tiles)
    for meld in melds:
        for tile in meld.tiles:
            if tile not in remaining:
                return None
            remaining.remove(tile)
    return remaining


class _Brief:
    def __init__(self, context: AIChatContext, question: str) -> None:
        raw_round = context.round_context
        self.request = context
        self.question = question
        self.round = _parse(ContextInput, raw_round)
        self.rules = _parse(RuleSet, raw_round.get("rules") or {}) or RuleSet()
        self.sanma = self.rules.variant == "sanma"
        self.tiles = [tile for tile in context.tiles if is_tile_code(tile)]
        extracted = raw_round.get("extracted_tiles")
        self.extracted = [tile for tile in extracted if tile == "N"] if isinstance(extracted, list) else []

        self.melds = context.melds
        self.closed = self.tiles
        if self.melds is not None:
            closed = _closed_tiles(self.tiles, self.melds)
            if closed is None:
                self.melds = None
            else:
                self.closed = closed
        # None means the app did not say whether the hand has been opened.
        self.menzen = None if self.melds is None else not any(meld.open for meld in self.melds)
        self.reds = sum(tile.endswith("r") for tile in self.tiles) if self.rules.aka_ari else 0

    def lines(self) -> list[str]:
        analysis = self._discard_lines() if self.request.purpose == "discard" else self._call_lines()
        return [*self._table_lines(), *self._hand_lines(), *analysis]

    def _table_lines(self) -> list[str]:
        game = "三人麻雀（チー不可、2〜8萬なし、北は抜きドラ）" if self.sanma else "四人麻雀"
        kuitan = f"喰いタン{'あり' if self.rules.kuitan_ari else 'なし'}"
        if self.round is None:
            return [f"【対局】{game}／場風・自風は不明／{kuitan}", "【役牌】白・發・中（場風・自風は不明）"]
        round_wind, seat_wind = (_HONOR_NAMES[wind] for wind in (self.round.round_wind, self.round.seat_wind))
        seat = "親" if self.round.is_dealer else "子"
        lines = [f"【対局】{game}／{round_wind}場・自風{seat_wind}（{seat}）／{kuitan}"]
        if self.round.honba or self.round.kyotaku:
            lines.append(f"【供託】{self.round.honba}本場・リーチ棒{self.round.kyotaku}本")
        lines.append("【役牌】" + "・".join(dict.fromkeys(["白", "發", "中", round_wind, seat_wind])))
        return lines

    def _hand_lines(self) -> list[str]:
        ordered = sorted(self.closed, key=lambda tile: (tile_to_index(tile), tile))
        lines = []
        if self.melds is None:
            lines.append(f"【手牌】{_tiles(ordered)}（計{len(ordered)}枚。鳴いた牌を含む可能性がある）")
            lines.append("【鳴き】有無は不明。鳴いていなければ（門前なら）リーチできる")
        else:
            lines.append(f"【手牌】{_tiles(ordered)}（手の内{len(ordered)}枚）")
            called = "、".join(f"{_MELD_NAMES[meld.type.value]} {_tiles(meld.tiles)}" for meld in self.melds)
            state = "門前。リーチできる" if self.menzen else "門前ではない。リーチ・門前ツモ・平和・一盃口は不可"
            lines.append(f"【鳴き】{called or 'なし'}（{state}）")
        if self.round is not None:
            declared = self.round.riichi or self.round.double_riichi
            lines.append("【リーチ】" + ("自分はリーチ済み" if declared else "自分はリーチしていない"))
        lines.append(self._dora_line())
        lines.extend(self._north_lines())
        lines.append("【利用者が選んだ状況】" + ("、".join(self.request.situation_tags) or "なし"))
        lines.append("【未入力の情報】捨て牌（河）、巡目、各家の点数、他家のリーチの有無。安全牌・現物は特定できない")
        return lines

    def _dora_line(self) -> str:
        reds = f"赤ドラ{self.reds}枚" if self.rules.aka_ari else "赤ドラなしのルール"
        indicators = [tile for tile in self.round.dora_indicators if is_tile_code(tile)] if self.round else []
        if not indicators:
            return f"【ドラ】表示牌は未入力でドラは不明。{reds}"
        counts = Counter(normalize_tile(tile) for tile in self.tiles)
        dora = [next_dora(indicator, self.rules) for indicator in indicators]
        return "【ドラ】" + "、".join(f"{_tile(tile)}（手に{counts[tile]}枚）" for tile in dora) + f"、{reds}"

    def _north_lines(self) -> list[str]:
        if not self.sanma:
            return []
        lines = []
        if self.extracted:
            lines.append(f"【抜いた北】{len(self.extracted)}枚（1枚につき1翻。役にはならない）")
        in_hand = self.closed.count("N")
        if in_hand:
            lines.append(
                f"【抜きドラ】北が手に{in_hand}枚。切らずに抜けば1枚につき1翻増え、"
                "嶺上から1枚補充し、門前も崩れない"
            )
        return lines

    def _discard_lines(self) -> list[str]:
        analysis = _parse(DiscardAnalysisResponse, self.request.analysis)
        if analysis is None or not analysis.discards:
            return ["【解析】解析結果は読み取れなかった。待ち・受け入れ・点数は不明"]
        lines = []
        if analysis.hand_shanten is not None:
            lines.append(f"【解析】現在の手: {_shanten(analysis.hand_shanten)}")
        else:
            lines.append("【解析】")
        if analysis.hand_shanten == -1:
            lines.append(f"【重要】この手牌はすでに和了形。{self._complete_hand_text()}。どの質問でも、最初にこれを伝える")
        lines.append("この解析は切る牌だけを調べたもの。他家の牌を鳴いた後の形は調べていない")

        best = min(item.shanten for item in analysis.discards)
        top = [item for item in analysis.discards if item.shanten == best]
        rest = [item for item in analysis.discards if item.shanten > best]
        shown = top[:MAX_BEST_DISCARDS] + rest[:MAX_OTHER_DISCARDS]
        lines.append("切る牌の候補（牌効率順。受け入れが同数なら優劣なし。放銃の危険は含まない）:")
        lines.extend(self._discard_line(item) for item in shown)
        if any(tile.endswith("r") and tile[:2] in self.closed for tile in self.closed):
            lines.append("赤5と普通の5は受け入れが同じ。切るなら普通の5を先に切る")
        if len(shown) < len(analysis.discards):
            lines.append("この一覧にない牌を切っても、一覧の先頭より良くはならない")
        return lines

    def _complete_hand_text(self) -> str:
        win = "最後の牌を自分でツモったのなら、何も切らずにツモ和了できる"
        if self.menzen:
            return f"門前なので門前清自摸和が付き、{win}"
        by_yaku = "ツモ和了できるかは、この情報では分からない"
        if self.menzen is None:
            return f"鳴いていなければ門前清自摸和が付き、{win}。鳴いているなら役が必要で、{by_yaku}"
        results = self._tsumo_results()
        if results and all(results):
            return f"役があるので、{win}"
        if results and not any(results):
            return "ただし役がないのでツモ和了できない。切る牌を選ぶ必要がある"
        return by_yaku

    def _tsumo_results(self) -> list[bool]:
        """Whether an open complete hand has a yaku, for each tile it may have drawn last."""
        if self.melds is None or self.round is None:
            return []
        context = self.round.model_copy(
            update={"win_type": "tsumo", "houtei": False, "chankan": False, "aka_dora_count": 0}
        )
        results = []
        for tile in dict.fromkeys(self.closed):
            hand = HandInput(
                closed_tiles=self.closed, melds=self.melds, win_tile=tile, extracted_tiles=self.extracted
            )
            try:
                validate_winning_hand(hand, context)
                score_hand_shape(hand, context, self.rules)
            except ValueError as error:
                if str(error) != NO_YAKU_ERROR:
                    return []
                results.append(False)
            else:
                results.append(True)
        return results

    def _discard_line(self, item: DiscardAnalysisResult) -> str:
        if item.shanten == 0:
            waits = "、".join(self._wait_texts(item))
        else:
            waits = "、".join(_tile(wait.tile) for wait in item.improving_tiles[:MAX_LISTED_TILES])
        # The analysis calls every five "5s"; say so when the only one is red.
        red = f"{item.discard}r"
        discard = red if item.discard not in self.closed and red in self.closed else item.discard
        return f"- {_tile(discard)}切り→{_shanten(item.shanten)}、受け入れ{item.total_remaining}枚（{waits}）"

    def _wait_texts(self, item: DiscardAnalysisResult) -> list[str]:
        return self._engine_wait_texts(item) or [
            f"{_tile(wait.tile)}残り{wait.remaining}枚{self._sent_score_text(wait.score, wait.score_error)}"
            for wait in item.improving_tiles
        ]

    def _engine_wait_texts(self, item: DiscardAnalysisResult) -> list[str]:
        """Score ron and tsumo separately; needs to know the hand's calls.

        The app's own analysis scores only the win type selected on screen
        (tsumo by default), which says nothing about whether ron is possible.
        """
        if self.melds is None or self.round is None:
            return []
        closed = list(self.closed)
        held = next((tile for tile in (item.discard, f"{item.discard}r") if tile in closed), None)
        if held is None:
            return []
        closed.remove(held)
        kept = [*closed, *(tile for meld in self.melds for tile in meld.tiles)]
        reds = sum(tile.endswith("r") for tile in kept) if self.rules.aka_ari else 0
        try:
            result = analyze_tenpai(
                TenpaiAnalysisRequest(
                    closed_tiles=closed,
                    melds=self.melds,
                    extracted_tiles=self.extracted,
                    context=self.round.model_copy(update={"aka_dora_count": reds}),
                    rules=self.rules,
                )
            )
        except ValueError:
            return []
        if result.shanten != 0:
            return []
        # Only the app's analysis knows that the discarded tile is used up too.
        remaining = {wait.tile: wait.remaining for wait in item.improving_tiles}
        if remaining.keys() != {wait.tile for wait in result.improving_tiles}:
            return []
        texts = []
        for wait in result.improving_tiles:
            text = f"{_tile(wait.tile)}残り{remaining[wait.tile]}枚"
            if wait.ron_score is not None:
                score = wait.ron_score
                text += f"・{self._riichi_label()}ロン{score.han}翻{score.points.ron}点（{'、'.join(_yaku_names(score))}）"
            elif wait.ron_score_error == NO_YAKU_ERROR:
                text += "・" + self._no_ron_text()
            if wait.tsumo_score is not None:
                payments = wait.tsumo_score.payments
                text += f"・ツモ{wait.tsumo_score.han}翻 計{payments.hand_points_received}点"
            texts.append(text)
        return texts

    def _sent_score_text(self, score: ScoreResult | None, error: str | None) -> str:
        # Points are left out: the app's request does not count red fives.
        if score is None:
            return "・" + self._no_ron_text() if error == NO_YAKU_ERROR else ""
        yaku = [name for name in _yaku_names(score) if name not in BONUS_NAMES]
        ron_yaku = [name for name in yaku if name not in _TSUMO_ONLY_YAKU]
        if not ron_yaku:
            return "・" + self._no_ron_text()
        if all(name in _TSUMO_DEPENDENT_YAKU for name in ron_yaku):
            return f"・ツモなら役あり（{'、'.join(yaku)}）、ロンできるかは不明"
        return f"・ロンでも役あり（{'、'.join(ron_yaku)}）"

    def _riichi_label(self) -> str:
        declared = self.round is not None and (self.round.riichi or self.round.double_riichi)
        return "リーチ込み" if declared else "リーチなし"

    def _no_ron_text(self) -> str:
        riichi = {True: "。リーチすればロン可", False: "", None: "。門前ならリーチすればロン可"}[self.menzen]
        return f"リーチなしだと役がなくロン不可{riichi}"

    def _call_lines(self) -> list[str]:
        analysis = _parse(CallAnalysisResponse, self.request.analysis)
        if analysis is None:
            return ["【解析】解析結果は読み取れなかった。鳴いた後の形・待ち・役は不明"]
        lines = [f"【解析】現在の手: {_shanten(analysis.current_shanten)}（鳴く前の状態）"]
        if analysis.current_waits:
            lines.append(
                "現在の待ち: "
                + "、".join(
                    f"{_tile(wait.tile)}残り{wait.remaining}枚・{_RON_STATUS[wait.ron_status]}"
                    for wait in analysis.current_waits
                )
            )
        selected = _parse(CallAnalysisResult, self.request.analysis.get("selected_call"))
        if selected is not None:
            lines += ["利用者が選んだ鳴き:", self._call_line(selected)]
        if not analysis.calls:
            return [*lines, "鳴ける牌の候補はない"]

        ranks = list(_CALL_STATUS)
        ordered = sorted(
            analysis.calls,
            key=lambda call: (call.shanten_after_call, ranks.index(self._call_status(call))),
        )
        # sorted() is stable, so calls the user asked about keep their order.
        ordered.sort(key=lambda call: not self._is_asked_about(call.call_tile))
        shown = ordered[:MAX_CALLS]
        lines.append("鳴きの候補（質問に出た牌を先頭に、シャンテン数が進み役がある順）:")
        lines.extend(self._call_line(call) for call in shown)
        if len(shown) < len(ordered):
            lines.append(f"ほかに{len(ordered) - len(shown)}件の候補があるが、上の候補より優先度は低い")
        lines.append("鳴くとリーチ・門前ツモ・平和・一盃口は使えなくなる")
        return lines

    def _is_asked_about(self, tile: str) -> bool:
        return _tile(tile) in self.question or (len(tile) > 1 and tile in self.question)

    @staticmethod
    def _call_status(call: CallAnalysisResult) -> str:
        return call.outlook.status if call.outlook is not None else "unknown"

    def _call_line(self, call: CallAnalysisResult) -> str:
        text = (
            f"- {_tile(call.call_tile)}を{_MELD_NAMES[call.call_type]}（{_tiles(call.consumed_tiles)}を使う）"
            f"→{_shanten(call.shanten_after_call)}、{_CALL_STATUS[self._call_status(call)]}"
        )
        if call.outlook is not None and call.outlook.yaku:
            text += f"（{'、'.join(dict.fromkeys(item.name for item in call.outlook.yaku))}）"
        if call.discards:
            best = call.discards[0]
            waits = "、".join(_tile(wait.tile) for wait in best.improving_tiles[:MAX_LISTED_TILES])
            text += f"、{_tile(best.discard)}切りで受け入れ{best.total_remaining}枚（{waits}）"
            outlook = best.call_outlook
            if outlook is not None and outlook.no_yaku_tiles and outlook.status != "no_yaku":
                text += f"。{_tiles(outlook.no_yaku_tiles)}では役なしで和了できない"
        return text
