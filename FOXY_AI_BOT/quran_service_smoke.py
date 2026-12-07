"""Offline smoke tests for Quran lookup, pagination and topic matching."""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import quran_service as quran


assert len(quran.SURAH_NAMES) == 114
assert len(quran.SURAH_AYAH_COUNTS) == 114
assert sum(quran.SURAH_AYAH_COUNTS) == 6236
assert quran.resolve_surah("بقره") == 2
assert quran.resolve_surah("سوره یوسف") == 12
assert quran.resolve_surah("الفاتحه") == 1
assert quran.parse_surah_request("سوره بقره صفحه ۲") == (2, 2, None)
assert quran.parse_ayah_reference("آیه ۲:۲۵۵") == (2, 255)
assert quran.parse_ayah_reference("2:999") == (None, None)
assert quran.resolve_topic("برای آرامش") == "آرامش"
assert quran.resolve_topic("استرس") == "استرس"
assert quran.resolve_topic("امتحانات") == "امتحان"
assert quran.resolve_topic("سلامتی") == "سلامتی"
assert quran.resolve_topic("ناموضوع") is None


def fake_record(surah: int, ayah: int) -> dict:
    return {
        "id": str(ayah),
        "sura": str(surah),
        "aya": str(ayah),
        "arabic_text": f"نص آزمایشی {surah}:{ayah}",
        "translation": f"معنی آزمایشی {surah}:{ayah}",
        "footnotes": "",
    }


async def main() -> None:
    with patch("quran_service._api_get", new=AsyncMock(return_value={"result": fake_record(2, 255)})) as api:
        record = await quran.get_ayah(2, 255)
        assert record["translation"] == "معنی آزمایشی 2:255"
        assert api.await_args.args[0].endswith("/2/255")

    first_surah = [fake_record(1, number) for number in range(1, 8)]
    quran._SURAH_CACHE.pop(1, None)
    with patch("quran_service._api_get", new=AsyncMock(return_value={"result": first_surah})):
        page_one = await quran.render_surah_request("فاتحه صفحه ۱")
        page_two = await quran.render_surah_request("سوره ۱ صفحه ۲")
        assert "صفحهٔ ۱ از ۲" in page_one
        assert "معنی آزمایشی 1:1" in page_one
        assert "سورهٔ الفاتحه" in page_one
        assert "صفحهٔ ۲ از ۲" in page_two
        assert "معنی آزمایشی 1:5" in page_two
        assert "پایان سوره" in page_two

    topical = fake_record(13, 28)
    with patch("quran_service.random.choice", side_effect=lambda values: values[0]):
        with patch("quran_service._api_get", new=AsyncMock(return_value={"result": topical})) as api:
            dua = await quran.prayer_ayah("آرامش", "quran-smoke-topic")
            assert "آیهٔ مرتبط با «آرامش»" in dua
            assert "سورهٔ الرعد" in dua
            assert "آیهٔ ۲۸" in dua
            assert "معنی آزمایشی 13:28" in dua
            assert api.await_args.args[0].endswith("/13/28")

    random_record = fake_record(2, 1)
    with patch("quran_service.random.randrange", return_value=7):
        with patch("quran_service._api_get", new=AsyncMock(return_value={"result": random_record})) as api:
            random_text = await quran.prayer_ayah("", "quran-smoke-random")
            assert "آیهٔ تصادفی از کل قرآن" in random_text
            assert "سورهٔ البقره" in random_text
            assert "معنی آزمایشی 2:1" in random_text
            assert api.await_args.args[0].endswith("/2/1")

    surah_list = quran.render_surah_list()
    assert "فهرست ۱۱۴ سوره" in surah_list
    assert "۱. الفاتحه" in surah_list
    assert "۱۱۴. الناس" in surah_list
    assert "QuranEnc.com" in surah_list

    print("Quran lookup: 114 surahs, 6,236 verses, Persian ayah reference, pagination, random and topic mapping passed")


if __name__ == "__main__":
    asyncio.run(main())
