#!/usr/bin/env python3
"""Ask the AI chat every evaluation question and print answers beside the expected point.

Calls the paid OpenAI API, so it does nothing without --allow-paid. A person
judges the answers; there is no automatic score.
"""
from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from openai import OpenAI  # noqa: E402

from app.ai_chat import answer_ai_chat  # noqa: E402
from app.ai_chat_brief import build_ai_chat_brief  # noqa: E402
from app.config import settings  # noqa: E402
from app.hand_analysis import analyze_call_options, analyze_discard_options  # noqa: E402
from app.schemas import AIChatRequest, CallAnalysisRequest, DiscardAnalysisRequest, RuleSet  # noqa: E402

# What the app sends when the user changes nothing on the round settings.
DEFAULT_CONTEXT = {
    "win_type": "tsumo", "is_dealer": False, "round_wind": "E", "seat_wind": "S",
    "riichi": False, "ippatsu": False, "haitei": False, "houtei": False,
    "rinshan": False, "chankan": False, "dora_indicators": [],
}


def load_cases(path: Path) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema_version") != 1:
        raise ValueError(f"unsupported schema_version: {data.get('schema_version')}")
    return data["cases"]


def build_request(case: dict[str, Any], *, send_melds: bool = True) -> AIChatRequest:
    """Build the request the app would send, including the engine's analysis."""
    context = {**DEFAULT_CONTEXT, **case["context"]}
    hand = {
        "closed_tiles": case["closed_tiles"], "melds": case["melds"],
        "context": context, "rules": case["rules"],
    }
    if case["purpose"] == "discard":
        analysis = analyze_discard_options(DiscardAnalysisRequest.model_validate(hand))
    else:
        analysis = analyze_call_options(CallAnalysisRequest.model_validate(hand))
    chat_context = {
        "purpose": case["purpose"],
        "tiles": [*case["closed_tiles"], *(tile for meld in case["melds"] for tile in meld["tiles"])],
        "round_context": {**context, "rules": RuleSet(**case["rules"]).model_dump(), "extracted_tiles": []},
        "analysis": analysis.model_dump(mode="json"),
        "situation_tags": case["situation_tags"],
    }
    if send_melds:
        chat_context["melds"] = case["melds"]
    return AIChatRequest.model_validate(
        {"message": case["question"], "conversation": case["conversation"], "context": chat_context}
    )


class UsageRecorder:
    """Pass requests through to OpenAI and add up the tokens they used."""

    def __init__(self, client: OpenAI) -> None:
        self.usages: list[Any] = []
        self._client = client
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs: Any) -> Any:
        response = self._client.chat.completions.create(**kwargs)
        self.usages.append(response.usage)
        return response


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=ROOT / "data/ai_chat_eval_v1.json")
    parser.add_argument("--case", action="append", help="case id to run; repeatable")
    parser.add_argument("--repeat", type=int, default=1, help="answers per question")
    parser.add_argument("--without-melds", action="store_true", help="imitate app versions that do not send calls")
    parser.add_argument("--show-brief", action="store_true", help="print what the model is told, without calling it")
    parser.add_argument("--allow-paid", action="store_true", help="required to call the paid OpenAI API")
    args = parser.parse_args()

    cases = [case for case in load_cases(args.input) if not args.case or case["id"] in args.case]
    requests = [build_request(case, send_melds=not args.without_melds) for case in cases]
    if args.show_brief:
        for case, request in zip(cases, requests):
            print(f"\n## {case['id']}\n{build_ai_chat_brief(request.context, request.message)}")
        return 0
    if not args.allow_paid:
        print("This calls the paid OpenAI API. Pass --allow-paid to run it, or --show-brief to check the input.")
        return 2
    if not settings.openai_api_key:
        print("OPENAI_API_KEY is not configured")
        return 2

    client = UsageRecorder(
        OpenAI(api_key=settings.openai_api_key, timeout=settings.openai_timeout_seconds, max_retries=1)
    )

    def ask(request: AIChatRequest) -> str:
        try:
            return answer_ai_chat(request, client=client)
        except Exception as exc:
            return f"[ERROR] {type(exc).__name__}: {exc}"

    with ThreadPoolExecutor(8) as pool:
        answers = list(pool.map(ask, [request for request in requests for _ in range(args.repeat)]))
    for index, case in enumerate(cases):
        print(f"\n## {case['id']}\n質問: {case['question']}\n期待: {case['expected']}")
        for answer in answers[index * args.repeat : (index + 1) * args.repeat]:
            print(f"--\n{answer}")
    errors = sum(answer.startswith("[ERROR]") for answer in answers)
    print(
        f"\nmodel={settings.openai_chat_model} answers={len(answers)} errors={errors} "
        f"input_tokens={sum(usage.prompt_tokens for usage in client.usages)} "
        f"output_tokens={sum(usage.completion_tokens for usage in client.usages)}"
    )
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
