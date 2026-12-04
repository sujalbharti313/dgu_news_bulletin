"""A cheap, offline check: is a newsletter link about AI?

Used for the general TLDR newsletters (Dev, Data, Hardware, InfoSec, Founders, ...). Their links cover every
topic; only those whose title or blurb names an AI term are staged, so off-topic links (crypto prices,
marketing tactics) never use the free Gemini quota. No AI call is made here: a plain whole-word match.
"""

import re

# Whole-word, case-insensitive. Short acronyms ("AI", "ML", "LLM") match only as words, so "said" or "html" do not.
AI_TERMS = (
    r"AI",
    r"A\.I\.",
    r"AGI",
    r"GenAI",
    r"artificial intelligence",
    r"machine learning",
    r"deep learning",
    r"reinforcement learning",
    r"neural (?:net|nets|network|networks)",
    r"ML",
    r"MLOps",
    r"LLMs?",
    r"SLMs?",
    r"GPT[-\w.]*",
    r"ChatGPT",
    r"OpenAI",
    r"Anthropic",
    r"Claude",
    r"Gemini",
    r"DeepMind",
    r"Copilot",
    r"Llama",
    r"Mistral",
    r"DeepSeek",
    r"Qwen",
    r"Grok",
    r"xAI",
    r"Hugging ?Face",
    r"Perplexity",
    r"chatbots?",
    r"transformers?",
    r"diffusion models?",
    r"generative",
    r"inference",
    r"embeddings?",
    r"RAG",
    r"fine-?tun(?:e|es|ed|ing)",
    r"computer vision",
    r"NLP",
    r"natural language processing",
    r"GPUs?",
    r"TPUs?",
    r"Nvidia",
    r"robots?",
    r"robotics",
    r"humanoids?",
    r"autonomous",
    r"self-driving",
    r"agentic",
    r"AI agents?",
    r"MCP",
)

_PATTERN = re.compile(r"(?<![\w.])(?:" + "|".join(AI_TERMS) + r")(?![\w])", re.IGNORECASE)


def is_ai_related(*texts: str | None) -> bool:
    """True when any of the texts names an AI term as a whole word."""
    return any(text and _PATTERN.search(text) for text in texts)
