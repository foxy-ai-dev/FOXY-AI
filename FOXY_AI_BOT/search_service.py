"""Resilient public web search shared by the FOXY adapters.

Only explicit general-web engines are used.  The DDGS automatic backend can
select encyclopedia engines whose regional hostnames are not resolvable from
some hosting networks; a failed provider must not take down every search.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from ddgs import DDGS
from settings import MAX_SEARCH_RESULTS

logger = logging.getLogger("foxy_ai.search")

# Do not use DDGS' "auto" list: it currently includes encyclopedia providers
# (for example Wikipedia) that have unreliable regional DNS aliases.
_PRIMARY_BACKENDS = "bing,brave,duckduckgo"
_FALLBACK_BACKENDS = "google,startpage,yahoo,mojeek"
_REGION = "us-en"
_TIMEOUT_SECONDS = 10


def _clean_results(items: Any, limit: int) -> list[dict[str, str]]:
    cleaned: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in items or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("href") or item.get("url") or "").strip()
        if not url.startswith(("https://", "http://")) or url in seen:
            continue
        seen.add(url)
        title = str(item.get("title") or "بدون عنوان").strip()[:180]
        body = str(item.get("body") or item.get("snippet") or "").strip()[:500]
        cleaned.append({"title": title or "بدون عنوان", "body": body, "url": url[:600]})
        if len(cleaned) >= limit:
            break
    return cleaned


def _run_backend(query: str, backend: str, limit: int) -> list[dict[str, str]]:
    # Materialize the iterator inside the try boundary: DDGS may raise while
    # yielding results, not only while creating the iterator.
    client = DDGS(timeout=_TIMEOUT_SECONDS)
    items = list(client.text(
        query,
        region=_REGION,
        safesearch="moderate",
        backend=backend,
        max_results=limit,
    ))
    return _clean_results(items, limit)


def _search(query: str) -> list[dict[str, str]]:
    query = " ".join(str(query or "").split()).strip()
    if not query:
        return []
    if len(query) > 240:
        query = query[:240].rstrip()
    limit = max(1, min(6, int(MAX_SEARCH_RESULTS)))

    failures: list[str] = []
    for backend in (_PRIMARY_BACKENDS, _FALLBACK_BACKENDS):
        try:
            results = _run_backend(query, backend, limit)
            if results:
                logger.info("Web search completed: backend_group=%s results=%s", backend, len(results))
                return results
        except Exception as exc:
            failures.append(type(exc).__name__)
            logger.warning(
                "Web search backend group failed: backend_group=%s error_type=%s",
                backend,
                type(exc).__name__,
            )
    if failures:
        raise RuntimeError("SEARCH_UNAVAILABLE") from None
    return []


async def search(query: str) -> list[dict[str, str]]:
    """Run web search outside the event loop for all messenger adapters."""
    return await asyncio.to_thread(_search, query)
