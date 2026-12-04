"""The offline AI-topic check used for the general TLDR newsletters."""

import pytest

from app.ingestion.ai_filter import is_ai_related


@pytest.mark.parametrize(
    "text",
    [
        "OpenAI ships a new reasoning model",
        "Why AI agents still fail at long tasks",
        "Nvidia's next GPU roadmap",
        "Fine-tuning small LLMs on a laptop",
        "A practical guide to RAG pipelines",
        "Humanoid robots enter car factories",
        "GPT-5.5 benchmarks",
        "Building with Claude and MCP",
        "Hugging Face releases a dataset tool",
        "What machine learning teams get wrong",
    ],
)
def test_ai_topics_match(text):
    assert is_ai_related(text)


@pytest.mark.parametrize(
    "text",
    [
        "Bitcoin rallies after ETF news",
        "Ten email subject lines that convert",
        "Said the founder: raise less, ship more",
        "HTML forms are better than you think",
        "Kubernetes 1.36 release notes",
        "Email marketing for a mailing list",
        "Rust 2027 edition plans",
        "",
    ],
)
def test_other_topics_do_not_match(text):
    assert not is_ai_related(text)


def test_title_or_description_can_match():
    assert is_ai_related("Weekly roundup", "Includes a new open-source LLM")
    assert not is_ai_related(None, None)
