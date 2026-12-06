"""Smoke tests for resilient DDGS search and provider fallback."""
from __future__ import annotations

import search_service as search


def main() -> None:
    calls: list[dict] = []

    class PrimaryDDGS:
        def __init__(self, timeout: int):
            assert timeout == search._TIMEOUT_SECONDS

        def text(self, query, *, region, safesearch, backend, max_results):
            calls.append({
                "query": query, "region": region, "safesearch": safesearch,
                "backend": backend, "max_results": max_results,
            })
            if backend == search._BACKEND_GROUPS[0]:
                return [
                    {"title": "عنوان نمونه", "body": "خلاصه", "href": "https://example.com/a"},
                    {"title": "تکراری", "body": "تکراری", "href": "https://example.com/a"},
                    {"title": "نشانی نامعتبر", "body": "نادیده", "href": "javascript:alert(1)"},
                ]
            raise AssertionError("unexpected backend")

    original = search.DDGS
    try:
        search.DDGS = PrimaryDDGS
        results = search._search("  اخبار   فناوری  ")
    finally:
        search.DDGS = original

    assert len(calls) == 1
    assert calls[0]["query"] == "اخبار فناوری"
    assert calls[0]["region"] == "wt-wt"
    assert calls[0]["safesearch"] == "moderate"
    assert all("wikipedia" not in group.casefold() for group in search._BACKEND_GROUPS)
    assert "auto" not in search._BACKEND_GROUPS
    assert len(results) == 1
    assert results[0] == {
        "title": "عنوان نمونه", "body": "خلاصه", "url": "https://example.com/a"
    }

    fallback_calls: list[str] = []

    class FallbackDDGS:
        def __init__(self, timeout: int):
            pass

        def text(self, query, *, region, safesearch, backend, max_results):
            fallback_calls.append(backend)
            if backend == search._BACKEND_GROUPS[0]:
                return []
            if backend == search._BACKEND_GROUPS[1]:
                return [{"title": "جایگزین", "body": "نتیجه پیدا شد", "href": "https://fallback.example/"}]
            raise AssertionError("the second group should already return results")

    try:
        search.DDGS = FallbackDDGS
        fallback = search._search("fallback test")
    finally:
        search.DDGS = original

    assert fallback_calls == list(search._BACKEND_GROUPS[:2])
    assert fallback and fallback[0]["title"] == "جایگزین"

    class BrokenDDGS:
        def __init__(self, timeout: int):
            pass

        def text(self, query, *, region, safesearch, backend, max_results):
            raise OSError("simulated provider DNS outage")

    try:
        search.DDGS = BrokenDDGS
        try:
            search._search("provider outage test")
        except RuntimeError as exc:
            assert str(exc) == "SEARCH_UNAVAILABLE"
        else:
            raise AssertionError("all provider failures must be surfaced")
    finally:
        search.DDGS = original

    assert search._clean_results([{"title": "بدون نشانی"}], 5) == []
    assert search._search("   ") == []
    print("Resilient DDGS search and fallback checks: passed")


if __name__ == "__main__":
    main()
