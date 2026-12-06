"""Smoke tests for the resilient DDGS search wrapper."""
from __future__ import annotations

import search_service as search


def main() -> None:
    calls: list[dict] = []

    class FakeDDGS:
        def __init__(self, timeout: int):
            assert timeout == search._TIMEOUT_SECONDS

        def text(self, query, *, region, safesearch, backend, max_results):
            calls.append({
                "query": query, "region": region, "safesearch": safesearch,
                "backend": backend, "max_results": max_results,
            })
            if backend == search._PRIMARY_BACKENDS:
                return [
                    {"title": "عنوان نمونه", "body": "خلاصه", "href": "https://example.com/a"},
                    {"title": "duplicate", "body": "duplicate", "href": "https://example.com/a"},
                    {"title": "bad URL", "body": "ignored", "href": "javascript:alert(1)"},
                ]
            raise AssertionError("unexpected backend")

    original = search.DDGS
    try:
        search.DDGS = FakeDDGS
        results = search._search("  اخبار   فناوری  ")
    finally:
        search.DDGS = original

    assert len(calls) == 1
    assert calls[0]["query"] == "اخبار فناوری"
    assert calls[0]["region"] == "us-en"
    assert calls[0]["safesearch"] == "moderate"
    assert "wikipedia" not in calls[0]["backend"].casefold()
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
            if backend == search._PRIMARY_BACKENDS:
                return []
            return [{"title": "fallback", "body": "ok", "href": "https://fallback.example/"}]

    try:
        search.DDGS = FallbackDDGS
        fallback = search._search("fallback test")
    finally:
        search.DDGS = original

    assert fallback_calls == [search._PRIMARY_BACKENDS, search._FALLBACK_BACKENDS]
    assert fallback and fallback[0]["title"] == "fallback"
    assert search._clean_results([{"title": "no url"}], 5) == []
    print("Resilient DDGS search checks: passed")


if __name__ == "__main__":
    main()
