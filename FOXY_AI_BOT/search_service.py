import asyncio
from ddgs import DDGS
from settings import MAX_SEARCH_RESULTS


def _search(query: str) -> list[dict[str, str]]:
    results = DDGS().text(query, region="wt-wt", safesearch="moderate", max_results=MAX_SEARCH_RESULTS)
    clean: list[dict[str, str]] = []
    for item in results or []:
        clean.append({
            "title": str(item.get("title", "بدون عنوان"))[:180],
            "body": str(item.get("body", ""))[:500],
            "url": str(item.get("href", ""))[:600],
        })
    return clean


async def search(query: str) -> list[dict[str, str]]:
    return await asyncio.to_thread(_search, query)
