"""Lexical matching shared by the archive index backends."""

from __future__ import annotations

import re
from typing import Any

from hahobot.agent.memory_facts_sqlite import contains_unsegmented_script


def normalize_file(value: str) -> str:
    """Normalize path separators for filtering; preserve every other literal character."""
    return value.strip().replace("\\", "/").lower()


def tokenize_query(query: str) -> list[str]:
    """Normalize a search query into stable tokens."""
    lowered = query.lower().strip()
    if not lowered:
        return []
    if contains_unsegmented_script(lowered):
        return list(dict.fromkeys(lowered.split()))
    seen: set[str] = set()
    tokens: list[str] = []
    for token in re.split(r"[^a-z0-9_./:-]+", lowered):
        cleaned = token.strip()
        if len(cleaned) < 2 or cleaned in seen:
            continue
        seen.add(cleaned)
        tokens.append(cleaned)
    return tokens


def lexical_score(
    entry: dict[str, Any],
    *,
    query_text: str,
    query_tokens: list[str],
) -> int:
    """Rank a content match before applying session preference or recency."""
    if not query_text:
        return 0
    title = str(entry.get("title", "")).lower()
    summary = str(entry.get("summary", "")).lower()
    keywords = [str(item).lower() for item in entry.get("keywords") or []]
    tools = [str(item).lower() for item in entry.get("tools") or []]
    files = [normalize_file(str(item)) for item in entry.get("files") or []]
    concepts = [str(item).lower() for item in entry.get("concepts") or []]
    facts = [str(item).lower() for item in entry.get("facts") or []]
    score = 0
    if query_text in title:
        score += 10
    if query_text in summary:
        score += 6

    for token in query_tokens:
        if token in title:
            score += 8
        if token in summary:
            score += 3
        if any(token == keyword or token in keyword for keyword in keywords):
            score += 6
        if any(token == tool or token in tool for tool in tools):
            score += 5
        if any(token == file or token in file for file in files):
            score += 7
        if any(token == concept or token in concept for concept in concepts):
            score += 4
        if any(token in fact for fact in facts):
            score += 3
    return score
