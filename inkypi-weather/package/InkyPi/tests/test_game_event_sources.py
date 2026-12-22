"""Source documents are the public parsing boundary; fixtures contain no live IO."""
from datetime import date, datetime, timezone
import json
from pathlib import Path
import pytest

from plugins.simple_calendar.game_event_sources import fetch_source, parse_announcement, parse_source_page

NOW = datetime(2026, 9, 2, tzinfo=timezone.utc)


def test_sony_announcement_uses_broadcast_time_not_article_timestamp():
    events = parse_announcement(
        """<html><meta property="article:published_time" content="2026-08-31T12:00:00Z">
        <h1>State of Play returns on September 3</h1><article>
        <p>State of Play returns Thursday, September 3.</p>
        <p>Watch the broadcast live on September 3 starting at 6:00am PT / 9:00am ET.</p>
        </article></html>""",
        url="https://blog.playstation.com/2026/08/31/state-of-play-returns/",
        source_id="playstation",
        now=datetime(2026, 9, 2, tzinfo=timezone.utc),
    )
    assert len(events) == 1
    assert events[0].family == "state_of_play"
    assert events[0].event_date == date(2026, 9, 3)
    assert events[0].starts_at == datetime(2026, 9, 3, 13, tzinfo=timezone.utc)


@pytest.mark.parametrize("title,body,family,expected", [
    ("TGA Returns December 10, 2026", "The Game Awards will take place on Thursday, December 10, 2026.", "the_game_awards", None),
    ("Xbox Games Showcase returns June 7, 2026", "Tune in June 7, 2026 at 10am PT for the Xbox Games Showcase.", "xbox_showcase", datetime(2026, 6, 7, 17, tzinfo=timezone.utc)),
    ("Developer_Direct returns January 22, 2026", "Watch Developer_Direct live January 22, 2026 at 10am PT.", "xbox_showcase", datetime(2026, 1, 22, 18, tzinfo=timezone.utc)),
])
def test_official_articles_preserve_date_only_and_dst(title, body, family, expected):
    item, = parse_announcement(f"<h1>{title}</h1><article>{body}</article>", url="https://news.xbox.com/en-us/2026/01/01/event/", source_id="xbox", now=NOW)
    assert item.family == family
    assert item.starts_at == expected


@pytest.mark.parametrize("machine_day", ["03", "04"])
def test_nintendo_explicit_pacific_time_overrides_mislabeled_json_utc(machine_day):
    data = {"props": {"pageProps": {"initialApolloState": {"NintendoDirect:1": {
        "__typename": "NintendoDirect", "id": "direct-1", "name": "Nintendo Direct",
        "slug": "9-3-2026", "startDate": f"2026-09-{machine_day}T07:00:00.000Z",
        "description": {"text": "Tune in September 3, 2026 at 7am PT for a new Nintendo Direct."},
    }}}}}
    items, _ = parse_source_page("nintendo", '<script id="__NEXT_DATA__" type="application/json">' + json.dumps(data) + '</script>', "https://www.nintendo.com/us/nintendo-direct/", NOW)
    assert len(items) == 1
    assert items[0].starts_at == datetime(2026, 9, 3, 14, tzinfo=timezone.utc)


@pytest.mark.parametrize("body", [
    "Watch State of Play live September 3, 2026 at 6am PT.",
    "Sony has not confirmed State of Play. Watch the broadcast live September 3, 2026 at 6am PT.",
])
def test_media_must_explicitly_report_confirmation_even_with_a_link(body):
    html = '<h1>State of Play September 3 livestream</h1><article>' + body + '<a href="https://blog.playstation.com/2026/08/31/state-of-play/">official page</a></article>'
    assert parse_announcement(html, url="https://www.ign.com/articles/state-of-play", source_id="ign", now=NOW) == []


def test_ics_developer_direct_keeps_same_edition_as_official_article():
    ics = 'BEGIN:VCALENDAR\nVERSION:2.0\nBEGIN:VEVENT\nUID:xbox-direct\nSUMMARY:Xbox Developer_Direct\nDTSTART:20270121T180000Z\nEND:VEVENT\nEND:VCALENDAR'
    item, = parse_source_page("sgf", ics, "https://www.addevent.com/feed/eeidoioaw.ics", NOW)[0]
    assert item.edition == "developer_direct"


@pytest.mark.parametrize("status", ["confirmed", "cancelled"])
def test_gamescom_selects_main_event_across_split_rsc_chunks(status):
    frame = 'a:' + json.dumps({"relatedEvent": [{"id": "onl-2026", "slug": "gamescom-opening-night-live-2026", "title": "gamescom Opening Night Live 2026", "startsAt": "2026-08-25T20:00:00+02:00", "endsAt": "2026-08-25T22:00:00+02:00", "status": status.upper()}], "video": {"title": "Opening Night Live (w. Pre-show)", "startsAt": "2026-08-25T17:30:00Z"}}) + '\n'
    split = len(frame) // 2
    html = ''.join('<script>self.__next_f.push(' + json.dumps([1, part]) + ')</script>' for part in (frame[:split], frame[split:]))
    items, _ = parse_source_page("gamescom", html, "https://www.gamescom.global/en/program", NOW)
    assert len(items) == 1
    assert items[0].starts_at == datetime(2026, 8, 25, 18, tzinfo=timezone.utc)
    assert items[0].status == status


def test_gamescom_rsc_text_length_frame_can_end_immediately_before_event_json():
    raw_text = '<p>多字节文本\nf:[this is text</p>'
    payload = {"relatedEvent": [{"id": "onl-2026", "slug": "gamescom-opening-night-live-2026", "title": "gamescom Opening Night Live 2026", "startsAt": "2026-08-25T18:00:00Z"}]}
    frame = ':HL["/static/main.css","style"]\n' + f'1:T{len(raw_text.encode("utf-8")):x},' + raw_text + '2:' + json.dumps(payload) + '\n'
    html = '<script>self.__next_f.push(' + json.dumps([1, frame]) + ')</script>'
    item, = parse_source_page("gamescom", html, "https://www.gamescom.global/en/program", NOW)[0]
    assert item.starts_at == datetime(2026, 8, 25, 18, tzinfo=timezone.utc)


def test_calendar_revision_wins_over_old_entry_later_in_feed():
    ics = 'BEGIN:VCALENDAR\nVERSION:2.0\n'
    for revision, status in ((2, 'CANCELLED'), (1, 'CONFIRMED')):
        ics += f'BEGIN:VEVENT\nUID:sgf\nSUMMARY:Summer Game Fest Live\nDTSTART:20270604T210000Z\nSEQUENCE:{revision}\nSTATUS:{status}\nLAST-MODIFIED:20260902T120000Z\nEND:VEVENT\n'
    ics += 'END:VCALENDAR'
    item, = parse_source_page("sgf", ics, "https://www.addevent.com/feed/eeidoioaw.ics", NOW)[0]
    assert item.status == "cancelled"
    assert item.published_at == datetime(2026, 9, 2, 12, tzinfo=timezone.utc)


def test_sgf_calendar_keeps_uid_and_cancellation():
    ics = """BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:sgf-2026
SUMMARY:Summer Game Fest Live 2026
DTSTART;TZID=America/Los_Angeles:20260605T140000
END:VEVENT
BEGIN:VEVENT
UID:tga-2026
SUMMARY:The Game Awards 2026
DTSTART;VALUE=DATE:20261210
STATUS:CANCELLED
END:VEVENT
END:VCALENDAR
"""
    items, _ = parse_source_page("sgf", ics, "https://www.addevent.com/feed/eeidoioaw.ics", NOW)
    assert [(i.family, i.external_id, i.status) for i in items] == [("summer_game_fest", "sgf-2026", "confirmed"), ("the_game_awards", "tga-2026", "cancelled")]
    assert items[0].starts_at == datetime(2026, 6, 5, 21, tzinfo=timezone.utc)


@pytest.mark.parametrize("title,body", [
    ("Rumor: Nintendo Direct expected September 3", "Insiders expect Nintendo Direct on September 3 at 7am PT."),
    ("Everything announced at State of Play September 3", "The broadcast has ended. Game launches September 10 at 6am PT."),
    ("Nintendo Direct might air next week", "A game is released September 3, 2026 at 7am PT."),
])
def test_rumors_recaps_and_release_dates_do_not_become_broadcasts(title, body):
    assert parse_announcement(f"<h1>{title}</h1><article>{body}</article>", url="https://www.ign.com/articles/story", source_id="ign", now=NOW) == []


def test_tga_discovers_future_news_and_combines_only_event_faq_answers():
    payload = {"posts": [
        {"slug": "tga-returns-december-10-2026", "title": "TGA Returns December 10, 2026", "date": "2026-08-10T09:00:12"},
        {"slug": "the-game-awards-breaks-viewership-record", "title": "The Game Awards 2025 Breaks Record: 171 Million Livestreams"},
    ]}
    html = '<script>self.__next_f.push(' + json.dumps([1, 'a:' + json.dumps(payload) + '\n']) + ')</script>'
    _, links = parse_source_page("tga", html, "https://thegameawards.com/news", NOW)
    assert links == ["https://thegameawards.com/news/tga-returns-december-10-2026"]
    faq = {"items": [
        {"title": "When is The Game Awards?", "content": "The Game Awards will take place on December 10, 2026.", "category": "The Event"},
        {"title": "How can I watch the show?", "content": "Watch the show live starting at 4:30pm PT.", "category": "The Event"},
        {"title": "When does voting close?", "content": "December 8, 2026 at 6am PT.", "category": "Voting"},
    ]}
    html = '<script>self.__next_f.push(' + json.dumps([1, 'a:' + json.dumps(faq) + '\n']) + ')</script>'
    item, = parse_source_page("tga", html, "https://thegameawards.com/faq", NOW)[0]
    assert item.starts_at == datetime(2026, 12, 11, 0, 30, tzinfo=timezone.utc)


@pytest.mark.parametrize("year", [2026, 2027])
def test_tga_streams_live_faq_supplies_confirmed_time(year):
    faq = {"items": [
        {"title": "When is The Game Awards?", "content": f"The Game Awards streams live on December 10, {year}.", "category": "The Event"},
        {"title": "How can I watch the show?", "content": "The Game Awards will be available to stream, with the opening act starting at 7:30p ET / 4:30p PT.", "category": "The Event"},
    ]}
    html = '<script>self.__next_f.push(' + json.dumps([1, 'a:' + json.dumps(faq) + '\n']) + ')</script>'
    item, = parse_source_page("tga", html, "https://thegameawards.com/faq", NOW)[0]
    assert item.starts_at == datetime(year, 12, 11, 0, 30, tzinfo=timezone.utc)


def test_unrelated_official_store_link_does_not_qualify_single_media_report():
    item, = parse_announcement('<h1>Nintendo Direct confirmed September 3, 2026</h1><article>Nintendo confirmed Nintendo Direct will air September 3, 2026 at 7am PT. <a href="https://www.nintendo.com/us/store/products/some-game/">Buy the game</a></article>', url="https://www.ign.com/articles/direct-announcement", source_id="ign", now=NOW)
    assert item.official_url == ""


def test_reschedule_text_overrides_old_date_in_unchanged_article_title():
    item, = parse_announcement('<h1>State of Play returns September 3, 2026</h1><article>Update: State of Play has been rescheduled to September 4, 2026 at 7am PT.</article>', url="https://blog.playstation.com/2026/08/31/state-of-play/", source_id="playstation", now=NOW)
    assert item.starts_at == datetime(2026, 9, 4, 14, tzinfo=timezone.utc)


@pytest.mark.parametrize("verb", ["rescheduled", "moved"])
def test_rescheduled_from_old_date_to_new_date_binds_each_date_correctly(verb):
    item, = parse_announcement(f'<h1>State of Play {verb}</h1><article>The State of Play broadcast has been {verb} from September 3, 2026 to September 4, 2026 at 7am PT.</article>', url="https://blog.playstation.com/2026/09/02/state-of-play-update/", source_id="playstation", now=NOW)
    assert item.starts_at == datetime(2026, 9, 4, 14, tzinfo=timezone.utc)
    assert item.previous_date == date(2026, 9, 3)


def test_negated_cancellation_keeps_confirmed_broadcast():
    item, = parse_announcement('<h1>State of Play September 3, 2026</h1><article>State of Play will air September 3, 2026 at 6am PT. The broadcast has not been cancelled.</article>', url="https://blog.playstation.com/2026/09/02/state-of-play/", source_id="playstation", now=NOW)
    assert item.status == "confirmed"


def test_nintendo_description_can_explicitly_cancel_a_known_direct():
    payload = {"event": {"__typename": "NintendoDirect", "id": "direct", "slug": "9-3-2026", "name": "Nintendo Direct", "startDate": "2026-09-03T07:00:00Z", "description": {"text": "The Nintendo Direct scheduled for September 3, 2026 at 7am PT has been cancelled."}}}
    html = '<script id="__NEXT_DATA__">' + json.dumps(payload) + '</script>'
    item, = parse_source_page("nintendo", html, "https://www.nintendo.com/us/nintendo-direct/", NOW)[0]
    assert item.status == "cancelled"


def test_relative_following_show_does_not_get_made_up_time():
    item, = parse_announcement('<h1>State of Play Japan returns September 3, 2026</h1><article>State of Play Japan will air immediately following State of Play. The first broadcast starts at 6am PT.</article>', url="https://blog.playstation.com/2026/08/31/state-of-play-japan/", source_id="playstation", now=NOW)
    assert item.starts_at is None


def test_explicit_new_year_date_does_not_get_inferred_from_article_date():
    item, = parse_announcement('<h1>State of Play returns January 4, 2027</h1><article>Watch State of Play live January 4, 2027 at 8pm PT.</article>', url="https://blog.playstation.com/2026/12/28/state-of-play/", source_id="playstation", now=NOW)
    assert item.starts_at == datetime(2027, 1, 5, 4, tzinfo=timezone.utc)


def test_media_body_selector_avoids_main_publication_date_and_supports_day_first():
    html = '<main><p>Updated August 31, 2026</p><h1>Sony confirms next State of Play</h1><article><div class="article_body_content"><p>Sony announced State of Play will air Thursday, 3rd September, 2026 at 6am PT.</p></div></article></main>'
    item, = parse_announcement(html, url="https://www.eurogamer.net/sony-playstation-state-of-play-september-date-time", source_id="eurogamer", now=NOW)
    assert item.starts_at == datetime(2026, 9, 3, 13, tzinfo=timezone.utc)


@pytest.mark.parametrize("title,body", [
    ("State of Play June 2026: all the announcements", "The new game will be released October 2, 2026. Watch its trailer live."),
    ("Marvel game at State of Play", "We announced a new game at State of Play. It returns on September 15, 2026."),
])
def test_game_news_mentioning_show_cannot_create_release_date_event(title, body):
    assert parse_announcement(f'<h1>{title}</h1><article>{body}</article>', url="https://blog.playstation.com/2026/06/02/game/", source_id="playstation", now=NOW) == []


def test_xbox_follow_on_direct_is_still_xbox_and_short_meridiem_is_supported():
    item, = parse_announcement('<h1>Xbox Games Showcase 2026 Followed by Gears of War: E-Day Direct Airs June 7</h1><article>Xbox Games Showcase will air June 7, 2026 at 10a Pacific.</article>', url="https://news.xbox.com/en-us/2026/03/30/showcase/", source_id="xbox", now=NOW)
    assert item.family == "xbox_showcase"
    assert item.starts_at == datetime(2026, 6, 7, 17, tzinfo=timezone.utc)


def test_xbox_wire_kick_off_with_dotted_meridiem_keeps_its_time():
    item, = parse_announcement('<h1>ID@Xbox Showcase returns October 20</h1><article><p>The ID@Xbox Showcase will kick off on Tuesday, October 20 at 10 a.m. PT / 1 p.m. ET.</p></article>', url="https://news.xbox.com/en-us/2026/10/13/id-xbox-showcase-october-2026/", source_id="xbox", now=NOW)
    assert (item.family, item.edition, item.title) == ("xbox_showcase", "id_xbox", "ID@Xbox Showcase")
    assert item.starts_at == datetime(2026, 10, 20, 17, tzinfo=timezone.utc)


def test_media_time_sentence_naming_the_show_date_supplies_the_start():
    html = ('<meta property="article:published_time" content="2026-10-13T17:00:00.000Z">'
            '<h1>ID@Xbox Showcase Returns in October With 18 Games</h1><main>'
            '<p>IGN and Xbox announced a brand-new edition of the ID@Xbox showcase. On October 20, we will be presenting exclusive reveals.</p>'
            '<p>The October edition of the ID@Xbox Showcase Presented by IGN is on Tuesday, October 20 at 10am PT / 1pm ET / 6pm BST.</p>'
            '<p>Be sure to tune in October 20 to see what this month’s show has to offer.</p></main>')
    item, = parse_announcement(html, url="https://www.ign.com/articles/id-xbox-showcase-october-2026-how-to-watch", source_id="ign", now=NOW)
    assert item.title == "ID@Xbox Showcase" and item.event_date == date(2026, 10, 20)
    assert item.starts_at == datetime(2026, 10, 20, 17, tzinfo=timezone.utc)


def test_other_schedules_on_the_show_date_do_not_become_its_start():
    item, = parse_announcement('<h1>Xbox Partner Preview returns November 12</h1><article><p>Tune in November 12 for the Xbox Partner Preview.</p><p>Pre-orders open November 12 at 9am PT.</p></article>', url="https://news.xbox.com/en-us/2026/11/05/xbox-partner-preview/", source_id="xbox", now=NOW)
    assert (item.family, item.title, item.event_date) == ("xbox_showcase", "Xbox Partner Preview", date(2026, 11, 12))
    assert item.starts_at is None


def test_html_challenge_is_failure_not_successful_empty_calendar():
    from plugins.simple_calendar.game_event_sources import fetch_source
    for source in ("nintendo", "gamescom", "tga"):
        batch = fetch_source(source, lambda _: '<html><title>Please wait</title><body>Checking your browser</body></html>', [], NOW)
        assert batch.announcements == []
        assert batch.errors


# Trimmed copies of the October 2026 Next.js redesign: news and homepage cards
# replaced the embedded posts list, and /faq now redirects to the homepage.
TGA_FIXTURES = Path(__file__).parent / "fixtures" / "tga_2026"
TGA_NOW = datetime(2026, 10, 11, 0, 15, tzinfo=timezone.utc)
TGA_NOTICE = "https://thegameawards.com/news/tga-returns-december-10-2026"
TGA_PAGES = {
    "https://thegameawards.com/news": "news.html",
    "https://thegameawards.com/": "home.html",
    "https://thegameawards.com/faq": "home.html",
    TGA_NOTICE: "tga-returns-december-10-2026.html",
    "https://thegameawards.com/news/public-tickets-on-october-29": "public-tickets-on-october-29.html",
}


def tga_site(calls=None):
    """Serve the redesigned site offline; any other request is a test failure."""
    def fetch(url):
        if calls is not None:
            calls.append(url)
        if url not in TGA_PAGES:
            raise OSError("unexpected request")
        return (TGA_FIXTURES / TGA_PAGES[url]).read_text(encoding="utf-8")
    return fetch


@pytest.mark.parametrize("url", ["https://thegameawards.com/news", "https://thegameawards.com/"])
def test_tga_redesigned_cards_link_only_the_current_show_notice(url):
    _, links = parse_source_page("tga", tga_site()(url), url, TGA_NOW)
    # Ticket news lacks the series name and the 2025 viewership story is a past show.
    assert links == [TGA_NOTICE]


def test_tga_notice_page_parses_show_date_without_linking_to_itself():
    items, links = parse_source_page("tga", tga_site()(TGA_NOTICE), TGA_NOTICE, TGA_NOW)
    assert [(item.event_date, item.starts_at, item.authority) for item in items] == [(date(2026, 12, 10), None, 3)]
    # "#main-content" resolves to the notice; related cards are tickets and a past show.
    assert links == []


def test_tga_redesign_and_retired_faq_refresh_without_source_errors():
    calls = []
    batch = fetch_source("tga", tga_site(calls), ["https://thegameawards.com/faq", TGA_NOTICE], TGA_NOW)
    assert batch.errors == []
    assert [(item.family, item.event_date, item.authority, item.source_url) for item in batch.announcements] == [
        ("the_game_awards", date(2026, 12, 10), 3, TGA_NOTICE),
    ]
    assert calls[:2] == ["https://thegameawards.com/news", "https://thegameawards.com/"]
    assert sorted(calls[2:]) == ["https://thegameawards.com/faq", TGA_NOTICE]


def test_tga_cards_without_any_structure_on_index_pages_still_fail():
    def fetch(url):
        if url in ("https://thegameawards.com/news", "https://thegameawards.com/"):
            # Navigation, skip links and other hosts' story paths are not story cards.
            return ('<html><a href="#main-content">Skip</a><nav><a href="/">Home</a><a href="/news">News</a></nav>'
                    '<main id="main-content"><h1>News</h1><p>Stories are loading.</p>'
                    '<a href="https://example.com/news/the-game-awards-2026">Elsewhere</a></main></html>')
        return tga_site()(url)
    batch = fetch_source("tga", fetch, [TGA_NOTICE], TGA_NOW)
    assert batch.errors == ["thegameawards.com: ValueError", "thegameawards.com: ValueError"]
    assert [item.source_url for item in batch.announcements] == [TGA_NOTICE]


def tga_cards_page(*cards):
    """Render index cards in the redesign's markup from (slug, heading) pairs."""
    items = "".join(f'<div class="home-news-rail__item"><a class="tga-card tga-card--rail" href="/news/{slug}">'
                    f'<div class="tga-card__body"><span class="tga-card__heading">{heading}</span></div></a></div>'
                    for slug, heading in cards)
    return (f'<!DOCTYPE html><html><body><a href="#main-content">Skip</a><nav><a href="/">Home</a><a href="/news">News</a></nav>'
            f'<main id="main-content"><section class="home-news"><div class="home-news-rail__track">{items}</div></section></main></body></html>')


def test_tga_index_cards_that_skip_the_show_are_structure_not_failure():
    # The homepage rail shows only the latest three stories, which need not name the show.
    off_topic = tga_cards_page(("public-tickets-on-october-29", "Public Tickets on October 29"),
                               ("future-class-2026", "Future Class 2026"),
                               ("2026-nominees-revealed", "2026 Nominees Revealed"))
    calls = []
    def fetch(url):
        calls.append(url)
        return off_topic if url in ("https://thegameawards.com/news", "https://thegameawards.com/") else tga_site()(url)
    assert parse_source_page("tga", off_topic, "https://thegameawards.com/", TGA_NOW) == ([], [])
    batch = fetch_source("tga", fetch, [TGA_NOTICE], TGA_NOW)
    assert batch.errors == []
    assert calls == ["https://thegameawards.com/news", "https://thegameawards.com/", TGA_NOTICE]
    assert [(item.event_date, item.source_url) for item in batch.announcements] == [(date(2026, 12, 10), TGA_NOTICE)]


def test_tga_index_listing_only_last_years_show_is_not_a_failure_in_january():
    # Until the next edition is announced, the newest show stories name a past year.
    january = datetime(2027, 1, 5, 18, tzinfo=timezone.utc)
    for url in ("https://thegameawards.com/news", "https://thegameawards.com/"):
        assert parse_source_page("tga", tga_site()(url), url, january)[1] == []
    calls = []
    batch = fetch_source("tga", tga_site(calls), [], january)
    assert batch.errors == []
    assert calls == ["https://thegameawards.com/news", "https://thegameawards.com/"]


def test_tga_legacy_posts_list_without_a_show_notice_is_not_a_failure():
    payload = {"posts": [{"slug": "public-tickets-on-october-29", "title": "Public Tickets on October 29"}]}
    html = '<html><script>self.__next_f.push(' + json.dumps([1, 'a:' + json.dumps(payload) + '\n']) + ')</script></html>'
    batch = fetch_source("tga", lambda _: html, [], TGA_NOW)
    assert batch.errors == [] and batch.announcements == []


def test_followed_or_rechecked_tga_article_without_schedule_is_not_a_failure():
    voting = "https://thegameawards.com/news/the-game-awards-voting-is-open"
    tickets = "https://thegameawards.com/news/public-tickets-on-october-29"
    calls = []
    def fetch(url):
        calls.append(url)
        if url in ("https://thegameawards.com/news", "https://thegameawards.com/"):
            return ('<html><main><a class="tga-card" href="/news/the-game-awards-voting-is-open">'
                    '<span class="tga-card__heading">The Game Awards Voting Is Open</span></a></main></html>')
        if url == tickets:
            return tga_site()(url)
        return '<html><h1>The Game Awards voting is open</h1><article>Cast your votes for every category now.</article></html>'
    batch = fetch_source("tga", fetch, [tickets], TGA_NOW)
    assert voting in calls and tickets in calls
    assert batch.errors == [] and batch.announcements == []


@pytest.mark.parametrize("source,index,detail", [
    ("nintendo",
     '<script id="__NEXT_DATA__">' + json.dumps({"event": {"__typename": "NintendoDirect", "id": "direct", "slug": "9-10-2026", "name": "Nintendo Direct", "startDate": "2026-09-10T07:00:00Z", "description": {"text": "Watch the Nintendo Direct on September 10, 2026 at 7am PT."}}}) + '</script>',
     "https://www.nintendo.com/us/nintendo-direct/9-10-2026/"),
    ("gamescom",
     '<script>self.__next_f.push(' + json.dumps([1, 'a:' + json.dumps({"event": {"id": "onl-2026", "slug": "gamescom-opening-night-live-2026", "title": "gamescom Opening Night Live 2026", "startsAt": "2026-09-25T18:00:00Z"}}) + '\n']) + ')</script>',
     "https://www.gamescom.global/en/event/gamescom-opening-night-live-2026"),
], ids=["nintendo", "gamescom"])
def test_structured_index_with_plain_detail_page_is_healthy(source, index, detail):
    calls = []
    def fetch(url):
        calls.append(url)
        return '<html><h1>Event</h1><main>Details are coming soon.</main></html>' if url == detail else index
    batch = fetch_source(source, fetch, [], NOW)
    assert detail in calls
    assert batch.errors == []
    assert [item.source_url for item in batch.announcements] == [detail]


def test_source_error_detail_keeps_short_message_without_query_strings():
    def fetch(url):
        raise OSError("404 Client Error: Not Found for url: https://www.ign.com/rss/articles/feed?tags=games&session=secret " + "x" * 300)
    batch = fetch_source("ign", fetch, [], NOW)
    assert batch.errors == ["www.ign.com: OSError"]
    detail, = batch.details
    assert detail.startswith("www.ign.com: OSError: 404 Client Error: Not Found for url: https://www.ign.com/rss/articles/feed")
    assert "?" not in detail and "session" not in detail
    assert len(detail) <= len("www.ign.com: OSError: ") + 120


@pytest.mark.parametrize("published,url", [
    ("2026-12-22T17:00:00Z", "https://news.xbox.com/en-us/developer-direct/"),
    ("Tue, 22 Dec 2026 17:00:00 GMT", "https://news.xbox.com/en-us/developer-direct/"),
    ("", "https://news.xbox.com/en-us/2026/12/22/developer-direct/"),
])
def test_december_notice_of_a_january_show_means_the_coming_january(published, url):
    item, = parse_announcement(
        f'<meta property="article:published_time" content="{published}"><h1>Developer_Direct Returns in January</h1>'
        "<article><p>Tune in to Developer_Direct on Thursday, January 21 at 10am PT.</p></article>",
        url=url, source_id="xbox", now=datetime(2026, 12, 23, tzinfo=timezone.utc))
    assert item.event_date == date(2027, 1, 21)
    assert item.starts_at == datetime(2027, 1, 21, 18, tzinfo=timezone.utc)


@pytest.mark.parametrize("body", [
    "Microsoft has announced Developer_Direct returns January 21 at 10am PT.",
    "Developer_Direct goes live on January 21 and will last about 45 minutes.",
    "New games will be revealed during the Developer_Direct broadcast, scheduled for January 21.",
])
def test_words_about_the_coming_show_are_not_taken_for_a_look_back(body):
    item, = parse_announcement(f"<h1>Developer_Direct returns</h1><article><p>{body}</p></article>",
                               url="https://news.xbox.com/en-us/2026/12/22/developer-direct/", source_id="xbox",
                               now=datetime(2026, 12, 23, tzinfo=timezone.utc))
    assert item.event_date == date(2027, 1, 21)


@pytest.mark.parametrize("body,expected", [
    # A stated year, a look back and a day only weeks old all stay in the article's year.
    ("Tune in to Developer_Direct on January 21, 2026 at 10am PT.", date(2026, 1, 21)),
    ("Watch Developer_Direct again: the show aired live on January 21.", date(2026, 1, 21)),
    ("Watch the Developer_Direct broadcast live on December 3.", date(2026, 12, 3)),
    # Half a year ahead is no announcement: more likely a past show named in passing.
    ("Tune in to the Developer_Direct show on June 7.", date(2026, 6, 7)),
])
def test_a_december_article_keeps_other_days_in_its_own_year(body, expected):
    item, = parse_announcement(f"<h1>Developer_Direct news</h1><article><p>{body}</p></article>",
                               url="https://news.xbox.com/en-us/2026/12/22/developer-direct/", source_id="xbox",
                               now=datetime(2026, 12, 23, tzinfo=timezone.utc))
    assert item.event_date == expected


@pytest.mark.parametrize("start,text,expected", [
    ("2026-12-30T07:00:00Z", "Tune in January 14 at 7am PT.", date(2027, 1, 14)),
    ("2026-12-30T07:00:00Z", "Tune in December 30 at 7am PT.", date(2026, 12, 30)),
])
def test_nintendo_description_without_a_year_may_cross_new_year(start, text, expected):
    data = {"event": {"__typename": "NintendoDirect", "id": "d", "slug": "d", "name": "Nintendo Direct",
                      "startDate": start, "description": {"text": text}}}
    items, _ = parse_source_page(
        "nintendo", '<script id="__NEXT_DATA__" type="application/json">' + json.dumps(data) + "</script>",
        "https://www.nintendo.com/us/nintendo-direct/", datetime(2026, 12, 23, tzinfo=timezone.utc))
    assert [item.event_date for item in items] == [expected]
