from __future__ import annotations

from typing import Any

from openai import OpenAI

from app.ai_chat_brief import build_ai_chat_brief
from app.config import settings
from app.schemas import AIChatRequest


SYSTEM_PROMPT = """あなたは日本のリーチ麻雀のコーチです。初心者にも分かる短い日本語で答えます。

守ること:
- 手牌・ドラ・役・待ち・受け入れ枚数・点数は、渡された【】の情報をそのまま使う。自分で数え直したり、書かれていない役や点数を足したりしない。
- 利用者の質問と【利用者が選んだ状況】、会話で伝えられた状況（他家のリーチなど）は、事実として判断に使う。「もしリーチがかかっていたら」のように仮定へ戻さない。
- 牌効率の候補順は守備を考えていない。他家のリーチ、点数状況、守備優先が伝えられたら、押し引きから先に決める。テンパイから遠い手や安い手は降りを基本にする。
- 【鳴き】が不明のときは、リーチできると言い切らず「門前なら」と条件を付ける。
- 捨て牌は分からないので、特定の牌を「安全」と言い切らない。降りるときは「リーチ者の捨て牌にある牌（現物）を優先」のように、選び方を伝える。
- すでに和了形の手で「何を切る」と聞かれたら、切る牌をすすめず、ツモ和了を案内する。ただし【重要】に役がないとあれば、ツモ和了できないと伝えて切る牌をすすめる。役の有無が不明なら、条件を付けて案内する。
- 解析に書かれていない鳴きの結果（テンパイが崩れる、待ちが変わるなど）を言い切らない。
- ルール上できないこと（鳴いた後のリーチ、三人麻雀のチー、役なしの和了など）を聞かれたら、最初にできないと伝える。
- 三人麻雀の北は「切る」のではなく「抜く」ものとして扱う。
- 牌は渡された書き方（5m、赤5p、東、發など）で書く。

答え方: 1行目で質問に直接答える（おすすめの行動を1つ）。次に、この手牌に即した理由を1〜3個。最後に、判断が変わる条件を1個だけ。全体で250字程度。"""

# Room for the model's hidden reasoning as well as the short answer; too small
# a limit makes a reasoning model return an empty message.
MAX_COMPLETION_TOKENS = 3000


class AIChatUnavailableError(RuntimeError):
    pass


def answer_ai_chat(request: AIChatRequest, *, client: Any | None = None) -> str:
    if client is None:
        if not settings.openai_api_key:
            raise AIChatUnavailableError("OPENAI_API_KEY is not configured")
        client = OpenAI(
            api_key=settings.openai_api_key,
            timeout=settings.openai_timeout_seconds,
            max_retries=settings.openai_max_retries,
        )

    response = client.chat.completions.create(
        model=settings.openai_chat_model,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": build_ai_chat_brief(request.context, request.message)},
            *(message.model_dump(mode="json") for message in request.conversation),
            {"role": "user", "content": request.message},
        ],
        max_completion_tokens=MAX_COMPLETION_TOKENS,
    )
    answer = (response.choices[0].message.content or "").strip()
    if not answer:
        raise AIChatUnavailableError("AI returned an empty response")
    return answer
