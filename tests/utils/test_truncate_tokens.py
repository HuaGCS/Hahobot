"""Tests for truncate_text_to_tokens (token-budget history cap).

A character cap silently lets a section blow past its intended size on CJK /
code-heavy content; a token cap holds regardless of content. Ported from
nanobot 973a5ee5.
"""

import subprocess
import sys

from hahobot.utils.helpers import estimate_text_tokens, truncate_text_to_tokens


def test_short_text_unchanged() -> None:
    assert truncate_text_to_tokens("hello world", 1000) == "hello world"


def test_empty_text_unchanged() -> None:
    assert truncate_text_to_tokens("", 1000) == ""


def test_zero_budget_returns_input() -> None:
    assert truncate_text_to_tokens("hello", 0) == "hello"


def test_truncates_long_text_to_token_budget() -> None:
    text = "word " * 5000
    out = truncate_text_to_tokens(text, 100)
    assert out != text
    assert out.endswith("... (truncated)")
    # The decoded prefix must not exceed the budget.
    body = out[: -len("\n... (truncated)")]
    assert estimate_text_tokens(body) <= 100


def test_cjk_text_capped_by_tokens_not_chars() -> None:
    # CJK content: a char cap would allow far more tokens than intended.
    text = "你好世界" * 4000
    out = truncate_text_to_tokens(text, 200)
    assert out.endswith("... (truncated)")
    body = out[: -len("\n... (truncated)")]
    assert estimate_text_tokens(body) <= 200


def test_import_defers_encoder_until_first_token_count():
    script = """
from unittest.mock import patch
with patch('tiktoken.get_encoding') as load:
    from hahobot.utils.helpers import estimate_text_tokens
    load.assert_not_called()
    estimate_text_tokens('one')
    estimate_text_tokens('two')
    load.assert_called_once_with('cl100k_base')
"""
    subprocess.run([sys.executable, "-c", script], check=True)
