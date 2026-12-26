from types import SimpleNamespace

import pytest

from app.ai_chat import AIChatUnavailableError, answer_ai_chat
from app.config import settings
from app.schemas import AIChatRequest


def _request() -> AIChatRequest:
    return AIChatRequest.model_validate(
        {
            "message": "何を切る？",
            "conversation": [{"role": "user", "content": "守備も考えて"}],
            "context": {
                "purpose": "discard",
                "tiles": ["1m", "2m", "3m", "E"],
                "round_context": {"round_wind": "E"},
                "analysis": {"discards": [{"discard": "E"}]},
                "situation_tags": ["守備優先"],
            },
        }
    )


def test_answer_ai_chat_sends_brief_conversation_and_question():
    captured = {}

    class Completions:
        def create(self, **kwargs):
            captured.update(kwargs)
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content=" 東を切るのがおすすめです。 ")
                    )
                ]
            )

    client = SimpleNamespace(chat=SimpleNamespace(completions=Completions()))

    answer = answer_ai_chat(_request(), client=client)

    assert answer == "東を切るのがおすすめです。"
    assert captured["model"] == settings.openai_chat_model
    assert "temperature" not in captured
    system, brief, earlier, question = captured["messages"]
    assert system["role"] == "system"
    assert "【手牌】1m 2m 3m 東" in brief["content"]
    assert "守備優先" in brief["content"]
    assert earlier == {"role": "user", "content": "守備も考えて"}
    assert question == {"role": "user", "content": "何を切る？"}


def test_answer_ai_chat_rejects_empty_response():
    client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(
                create=lambda **kwargs: SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content="  "))]
                )
            )
        )
    )

    with pytest.raises(AIChatUnavailableError, match="empty"):
        answer_ai_chat(_request(), client=client)


def test_answer_ai_chat_client_has_a_deadline(monkeypatch):
    built = []

    def build(**kwargs):
        built.append(kwargs)
        message = SimpleNamespace(content="東です。")
        create = lambda **_: SimpleNamespace(choices=[SimpleNamespace(message=message)])
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))

    monkeypatch.setattr("app.ai_chat.OpenAI", build)
    monkeypatch.setattr("app.ai_chat.settings.openai_api_key", "sk-test")

    assert answer_ai_chat(_request()) == "東です。"
    assert built == [{"api_key": "sk-test", "timeout": 30.0, "max_retries": 1}]
