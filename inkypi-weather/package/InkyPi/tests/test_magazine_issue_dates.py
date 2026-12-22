"""What a magazine cover says of its issue: the date its archive and title really give."""

from datetime import date
from types import SimpleNamespace

import pytest

from plugins.magazine_covers import cover_info, issue_dates
from plugins.magazine_covers import magazine_covers as magazine_module
from plugins.magazine_covers.historical_catalog import (
    InternetArchiveProvider,
    MagazineHistoricalCatalog,
    MagazineHistoricalCatalogStore,
    MagazineIssueCandidate,
    WikimediaCommonsProvider,
)
from plugins.magazine_covers.magazine_covers import MagazineCovers

TODAY = date(2026, 12, 22)


def candidate(provider="internet_archive", record_id="item-1", **fields):
    cover_url, record_url = {
        "internet_archive": (f"https://archive.org/download/{record_id}/page/n0_w600.jpg",
                             f"https://archive.org/details/{record_id}"),
        "wikimedia_commons": ("https://upload.wikimedia.org/wikipedia/commons/a/ab/cover.jpg",
                              "https://commons.wikimedia.org/wiki/File:Cover.jpg"),
        "gallica": ("https://gallica.bnf.fr/ark:/12148/x/f1.medres", "https://gallica.bnf.fr/ark:/12148/x"),
    }[provider]
    values = {
        "provider": provider, "source": provider, "source_record_id": record_id, "publication": "Vogue", "issue": "",
        "year": None, "issue_title": "Vogue", "issue_date": "", "category": "art_design",
        "temporal_class": "historical", "curation_tier": "discovery", "adult": False, "cover_url": cover_url,
        "fallback_cover_url": "", "record_url": record_url, "rights": "", "rights_uri": "", "attribution": "x",
        "personal_use_only": True}
    return MagazineIssueCandidate(**{**values, **fields})


def label(today=TODAY, **record):
    record = {"provider": "internet_archive", "publication": record.get("title", ""), "temporal_class": "historical",
              **record}
    return cover_info.gallery_label(record, today)


@pytest.mark.parametrize("provider, issue_date, year, title, expected", [
    # Commons: an upload time, and a scan date later than the year the title names.
    ("wikimedia_commons", "2016-08-19 04:15:01", 2016, "Vogue, April 1916", ("", 1916)),
    ("wikimedia_commons", "2020-06-01", 2020, "Cover of Vogue, Jan. 15, 1922", ("", 1922)),
    ("wikimedia_commons", "2013-01-05 20:37:54", 2013, "Feminal número 50", ("", None)),
    ("wikimedia_commons", "1913-10-15", 1913, "Cover of Vogue, Oct. 1913", ("1913-10-15", 1913)),
    # An artist's life dates name no issue.
    ("wikimedia_commons", "1916-04", 1916, "Vogue, by Helen Dryden (1882–1972)", ("1916-04", 1916)),
    # The Internet Archive's search pads "1921" and "2011-08" to a first day.
    ("internet_archive", "1921-01-01T00:00:00Z", 1921, "Revista A Scena Muda", ("1921", 1921)),
    ("internet_archive", "2011-08-01T00:00:00Z", 2011, "Zipper", ("2011-08", 2011)),
    ("internet_archive", "2025-01-16T00:00:00Z", 2025, "2025-01-16-ew", ("2025-01-16T00:00:00Z", 2025)),
    # Without a date the title's year stands, but not a number that only looks like one.
    ("internet_archive", "", None, "domino Winter 2015", ("", 2015)),
    ("internet_archive", "", None, "2000 AD Prog 1950", ("", None)),
    ("internet_archive", "", None, "Weekly No. 1732", ("", None)),
    ("internet_archive", "", None, "Cyberpunk 2077 Special", ("", None)),
    ("internet_archive", "", None, "Program 1974/1975", ("", None)),
    ("publisher_web", "2026-11-07", 2026, "TIME 1999", ("2026-11-07", 2026)),
])
def test_an_archives_date_is_read_for_what_it_is(provider, issue_date, year, title, expected):
    read = issue_dates.issue_dating(provider, issue_date, year, title)
    assert read == expected
    assert issue_dates.issue_dating(provider, *read, title) == read


def test_providers_give_new_records_their_issue_date():
    archive = InternetArchiveProvider(http_client=SimpleNamespace())._normalize_document(
        {"identifier": "domino_Winter_2015", "title": "domino Winter 2015"}, "art_design")
    assert (archive.year, archive.issue_date) == (2015, "")
    commons = WikimediaCommonsProvider(http_client=SimpleNamespace())._normalize_document({
        "pageid": 7, "title": "File:Vogue.jpg", "imageinfo": [{
            "thumburl": "https://upload.wikimedia.org/wikipedia/commons/a/ab/cover.jpg",
            "descriptionurl": "https://commons.wikimedia.org/wiki/File:Vogue.jpg",
            "extmetadata": {"ObjectName": {"value": "Vogue SM"}, "DateTime": {"value": "2016-08-19 04:15:01"}}}]},
        "fashion_culture")
    assert (commons.year, commons.issue_date, commons.temporal_class) == (None, "", "historical")


def test_the_archives_thumbnail_never_replaces_the_page_picture():
    select = InternetArchiveProvider._select_public_cover_file
    thumb = {"name": "__ia_thumb.jpg", "format": "Item Tile", "size": "9000"}
    assert select([thumb]) is None
    assert select([thumb, {"name": "scan_0001.jpg", "format": "JPEG", "size": "90000"}]) == "scan_0001.jpg"


def test_entries_kept_by_an_earlier_release_are_repaired_when_read(tmp_path):
    path = tmp_path / "catalog.json"
    MagazineHistoricalCatalogStore(path).save([
        candidate(cover_url="https://archive.org/download/item-1/__ia_thumb.jpg", issue_date="2008-12", year=2008),
        candidate("wikimedia_commons", "2", issue_title="Vogue, April 1916", issue_date="2025-08-19 04:15:01",
                  year=2025, temporal_class="latest"),
        candidate(record_id="item-3", issue_title="Old weekly", issue_date="2019", year=2019, temporal_class="latest"),
        candidate(record_id="item-4", issue_date="1936-05-11", year=1936),
    ])

    thumb, vogue, aged, sound = MagazineHistoricalCatalogStore(path).load()

    assert thumb.cover_url == "https://archive.org/download/item-1/page/n0_w600.jpg"
    assert thumb.cover_id == candidate().cover_id
    assert (vogue.year, vogue.issue_date, vogue.temporal_class) == (1916, "", "historical")
    assert aged.temporal_class == "historical"
    assert sound == candidate(record_id="item-4", issue_date="1936-05-11", year=1936)


def test_only_a_recent_issue_is_called_the_newest():
    def age(issue_date, year, **fields):
        return label(title="Eugene Weekly", issue_date=issue_date, year=year, temporal_class="latest", **fields).lines[0]

    assert age("2026-12-03", 2026) == age("2026-11", 2026) == age("2027-01", 2027) == "最新"
    assert age("2026-04-02", 2026) == age("2026", 2026) == "今年"
    assert age("2025-01-16", 2025) == "去年"
    assert age("2023-01-05", 2023) == "3 年前"
    # The day after New Year last month's issue is still the newest one.
    assert age("2026-12-03", 2026, today=date(2027, 1, 1)) == "最新"
    # A publisher's own page shows its current issue.
    assert label(title="TIME", provider="publisher_web", temporal_class="latest").chip == "最新"


def test_the_date_in_a_title_moves_to_the_chip():
    dated = {title: (shown.title, shown.chip) for title, year in (
        ("Country Music News International - October 2025", 2025), ("Cover of Vogue, Jan. 15, 1922", 1922),
        ("Elle Decor 2015", 2015), ("Garden & Gun Jun Jul 2019", 2019), ("Domino October/November 2015", 2015),
        ("Domino May and June 2020", 2020), ("Punch 15 January 1922", 1922), ("NME 15th January 1977", 1977),
        ("Amazing Stories #5 May 1951", 1951), ("Marie Claire December 2019 - January 2020", None))
        for shown in [label(title=title, year=year)]}
    assert dated == {
        "Country Music News International - October 2025": ("Country Music News International", "2025 年 10 月"),
        "Cover of Vogue, Jan. 15, 1922": ("Cover of Vogue", "1922.01.15"),
        # "Decor" is no month, and an issue of two months keeps them in its title.
        "Elle Decor 2015": ("Elle Decor", "2015 年"),
        "Garden & Gun Jun Jul 2019": ("Garden & Gun Jun Jul", "2019 年"),
        "Domino October/November 2015": ("Domino October/November", "2015 年"),
        "Domino May and June 2020": ("Domino May and June", "2020 年"),
        # The day before a month stays too, unlike an issue's number.
        "Punch 15 January 1922": ("Punch 15 January", "1922 年 1 月"),
        "NME 15th January 1977": ("NME 15th January", "1977 年 1 月"),
        "Amazing Stories #5 May 1951": ("Amazing Stories", "1951 年 5 月"),
        # With no date on the chip the title keeps its own.
        "Marie Claire December 2019 - January 2020": ("Marie Claire December 2019 - January 2020", "往期"),
    }


def test_an_issue_of_the_first_of_a_month_keeps_its_day():
    """The Internet Archive's search gives 2011-08-01 for "2011-08" too; the title tells them apart."""
    def chip(issue_date, title):
        issue_date, year = issue_dates.issue_dating("internet_archive", issue_date, 2011, title)
        return label(title=title, issue_date=issue_date, year=year).chip

    assert chip("2011-08-01T00:00:00Z", "Eugene Weekly 2011-08-01") == "2011.08.01"
    assert chip("2011-01-01T00:00:00Z", "Eugene Weekly January 1, 2011") == "2011.01.01"
    assert chip("2011-08-01T00:00:00Z", "Eugene Weekly August 2011") == "2011 年 8 月"
    assert chip("2011-08-04T00:00:00Z", "Eugene Weekly August 2011") == "2011.08.04"


def test_gallica_is_neither_asked_nor_picked(tmp_path, monkeypatch):
    names = [provider.provider for provider in MagazineHistoricalCatalog(tmp_path / "c.json").providers]
    assert names == ["internet_archive", "wikimedia_commons", "library_of_congress"]

    plugin = MagazineCovers({"id": "magazine_covers"})
    monkeypatch.setattr(plugin, "_cache_dir", lambda: tmp_path)
    kept = (candidate("gallica", "ark:/12148/x"), candidate(year=1936))
    monkeypatch.setattr(magazine_module, "MagazineHistoricalCatalog", lambda *_a, **_k: SimpleNamespace(load=lambda: kept))
    monkeypatch.setattr(plugin, "_historical_catalog_due", lambda *_a, **_k: False)
    sources = plugin._comprehensive_data_sources(
        {"contentMode": "comprehensive"}, [], deadline=plugin._monotonic() + 75, force_refresh=False)
    assert [source["historical_candidate"]["provider"] for source in sources] == ["internet_archive"]
