"""UFC, ATP/WTA tennis and MotoGP for the sports page's lower panel: their parsers, which card or
weekend each shows, how it ranks against the other leagues, and the cached loader."""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plugins.sports_dashboard import event_ranking, extra_feeds, motogp, tennis, ufc  # noqa: E402

NOW = datetime(2026, 11, 7, 18, 0, tzinfo=timezone.utc)
FLAG = "https://a.espncdn.com/i/teamlogos/countries/500/{}.png"


def _fighter(fid, name, record, country, code, winner=False, order=1):
    return {"id": fid, "order": order, "winner": winner, "records": [{"name": "overall", "summary": record}],
            "athlete": {"fullName": name, "displayName": name, "shortName": name.split()[0][0] + ". " + name.split()[-1],
                        "flag": {"href": FLAG.format(code), "alt": country}}}


def _fight(weight, date, rounds, state, a, b, period=0, clock="-", linescores=False):
    status = {"period": period, "displayClock": clock,
              "type": {"state": state, "completed": state == "post", "detail": "Final" if state == "post" else "Sat"}}
    if linescores:
        for fighter in (a, b):
            fighter["linescores"] = [{"value": 87.0}]
    return {"id": f"{weight}-{date}", "date": date, "type": {"abbreviation": weight}, "format": {"regulation": {"periods": rounds}},
            "status": status, "competitors": [a, b], "broadcasts": [{"market": "national", "names": ["Paramount+"]}]}


UFC = {"events": [
    {"id": "1", "name": "UFC Fight Night: Moicano vs. Nolan", "date": "2026-10-31T21:00Z",
     "venues": [{"fullName": "Meta APEX", "address": {"city": "Las Vegas", "country": "USA"}}],
     "competitions": [
         _fight("Welterweight", "2026-10-31T21:00Z", 3, "post", _fighter("11", "Randy Brown", "19-7-0", "Jamaica", "jam"),
                _fighter("12", "Jacobe Smith", "11-1-0", "USA", "usa", winner=True), 3, "5:00", linescores=True),
         _fight("Lightweight", "2026-11-01T00:00Z", 5, "post", _fighter("13", "Renato Moicano", "20-7-1", "Brazil", "bra"),
                _fighter("14", "Tom Nolan", "9-1-0", "Australia", "aus", winner=True), 3, "1:28")]},
    {"id": "2", "name": "UFC 334: Gane vs. Hokit", "date": "2026-11-14T22:00Z",
     "venues": [{"fullName": "Madison Square Garden", "address": {"city": "New York", "country": "USA"}}],
     "competitions": [
         _fight("W Strawweight", "2026-11-15T01:00Z", 3, "pre", _fighter("21", "Tatiana Suarez", "13-1-0", "USA", "usa"),
                _fighter("22", "Virna Jandiroba", "23-4-0", "Brazil", "bra")),
         _fight("Heavyweight", "2026-11-15T01:00Z", 5, "pre", _fighter("23", "Ciryl Gane", "13-3-0", "France", "fra"),
                _fighter("24", "Josh Hokit", "8-0-0", "USA", "usa"))]}]}


def test_ufc_cards_lead_with_their_main_event_and_read_results():
    events = ufc.parse_scoreboard(UFC)["events"]

    finished, ppv = events
    assert (finished["label"], finished["headline"], finished["numbered"]) == ("UFC Fight Night", "Moicano vs. Nolan", False)
    assert (ppv["label"], ppv["numbered"], ppv["city"]) == ("UFC 334", True, "New York")
    # The main event is the card's last bout; it comes first, with its weight class in Chinese.
    main, co_main = ppv["fights"][:2]
    assert (main["weight"], main["weight_zh"], main["rounds"]) == ("Heavyweight", "重量级", 5)
    assert co_main["weight_zh"] == "女子草量级"
    assert [fighter["name"] for fighter in main["fighters"]] == ["Ciryl Gane", "Josh Hokit"]
    assert main["fighters"][0]["record"] == "13-3-0" and main["fighters"][0]["flag"].endswith("/fra.png")
    assert main["fighters"][0]["headshot"] == "https://a.espncdn.com/i/headshots/mma/players/full/23.png"
    # A finish names its round and time; a bout that went the distance is a decision.
    finish, decision = finished["fights"]
    assert ufc.result_label(finish) == "R3 1:28" and finish["fighters"][1]["winner"]
    assert ufc.result_label(decision) == "判定胜"


def _ended(fight, how, cards=None):
    """A finished bout as ESPN ends it: the ending in its play-by-play details, the judges' totals
    under each fighter's line score (as on the 2026-12-05 card)."""
    fight["details"] = [{"type": {"id": "23", "text": "Results"}}, {"type": {"id": "22", "text": f"Unofficial Winner {how}"}},
                        {"type": {"id": "19", "text": "Fight Over"}}]
    for fighter, scores in zip(fight["competitors"], cards or ((), ())):
        fighter["linescores"] = [{"value": float(sum(scores)), "linescores": [{"value": float(score)} for score in scores]}] \
            if scores else []
    return ufc._fight(fight)


def test_a_finished_ufc_bout_says_how_it_ended():
    def bout(period, clock, first_wins=False):
        return _fight("Welterweight", "2026-12-05T18:00Z", 3, "post", _fighter("31", "Ian Garry", "18-2-0", "Ireland", "irl",
                                                                                winner=first_wins),
                      _fighter("32", "Yaroslav Amosov", "30-2-0", "Ukraine", "ukr", winner=not first_wins, order=2), period, clock)

    knockout = _ended(bout(2, "3:41"), "Kotko")
    assert (knockout["method"], knockout["decision"]) == ("ko", False)
    assert ufc.result_parts(knockout) == ("KO/TKO", "R2 3:41") and ufc.result_label(knockout) == "KO/TKO R2 3:41"
    submission = _ended(bout(4, "3:48"), "Submission")
    assert ufc.result_label(submission) == "\u964d\u670d R4 3:48"
    # A decision counts the judges and lists their cards, the winner's score first whichever corner won.
    split = _ended(bout(3, "5:00"), "Decision", ((28, 28, 29), (29, 29, 28)))
    assert split["fighters"][0]["cards"] == [28, 28, 29] and split["decision"]
    assert ufc.result_parts(split) == ("\u5224\u5b9a 2-1", "29-28 29-28 28-29") and ufc.result_label(split) == "\u5224\u5b9a 2-1"
    unanimous = _ended(bout(3, "5:00", first_wins=True), "Decision", ((30, 30, 30), (27, 26, 27)))
    assert ufc.result_parts(unanimous) == ("\u5224\u5b9a 3-0", "30-27 30-26 30-27")
    majority = _ended(bout(3, "5:00"), "Decision", ((28, 28, 28), (29, 29, 28)))
    assert ufc.result_parts(majority)[0] == "\u5224\u5b9a 2-0"
    # Cards without the detail are still a decision; nothing named keeps the round and time alone;
    # an ending the panel has no word for does too.
    unnamed = bout(3, "5:00")
    for fighter, scores in zip(unnamed["competitors"], ((28, 28, 29), (29, 29, 28))):
        fighter["linescores"] = [{"value": 85.0, "linescores": [{"value": float(score)} for score in scores]}]
    assert ufc.result_label(ufc._fight(unnamed)) == "\u5224\u5b9a 2-1"
    assert ufc.result_parts(ufc._fight(bout(1, "0:44"))) == ("R1 0:44", "")
    assert ufc.result_label(_ended(bout(2, "1:10"), "Disqualification")) == "R2 1:10"
    # A reading kept from before the method was stored reads as it did.
    old = {"state": "post", "decision": True, "period": 3, "clock": "5:00",
           "fighters": [{"name": "A", "winner": True}, {"name": "B", "winner": False}]}
    assert ufc.result_parts(old) == ("\u5224\u5b9a\u80dc", "")
    assert ufc.result_parts({"state": "pre"}) == ("", "") and ufc.result_label({"state": "pre"}) == ""


def test_the_ufc_card_shows_the_fight_night_in_progress_then_the_result_then_the_next_card():
    events = ufc.parse_scoreboard(UFC)["events"]

    night = datetime(2026, 11, 1, 0, 30, tzinfo=timezone.utc)
    events_live = ufc.parse_scoreboard(UFC)["events"]
    events_live[0]["fights"][0]["state"] = "in"
    assert ufc.build_card(events_live, night)["status"] == "LIVE"
    after = ufc.build_card(events, datetime(2026, 11, 1, 6, 0, tzinfo=timezone.utc))
    assert (after["status"], after["main"]["label"]) == ("RECENT", "UFC Fight Night")
    later = ufc.build_card(events, NOW)
    assert (later["status"], later["main"]["label"]) == ("NEXT", "UFC 334")
    assert ufc.build_card([], NOW) is None


def test_a_kept_reading_does_not_leave_a_fight_or_a_match_in_play_for_ever(monkeypatch):
    fights = ufc.parse_scoreboard(UFC)
    fights["events"][0]["fights"][0]["state"] = "in"
    boards = {"ATP": tennis.parse_scoreboard(ATP, "ATP")}
    data = {"ufc": fights, "tennis": boards}
    state = {}
    monkeypatch.setattr(extra_feeds, "load", lambda _plugin, _settings, name, *_args, label: (data[name], f"{label} {state['now']}"))

    def shown(name, feed, now):
        state["now"] = name
        card, _state = feed.load_card(None, {}, now)
        return card["status"], [match["state"] for column in tennis.card_columns(card) for match in column["shown"]]

    # The bout under way is of a card whose main event was due at 0:00; the match began at 22:10.
    midway, over = datetime(2026, 11, 1, 1, 0, tzinfo=timezone.utc), datetime(2026, 11, 1, 5, 0, tzinfo=timezone.utc)
    assert [shown("STALE", ufc, midway)[0], shown("STALE", ufc, over)[0], shown("LIVE", ufc, over)[0]] == ["LIVE", "NEXT", "LIVE"]
    midway, over = datetime(2026, 11, 7, 1, 0, tzinfo=timezone.utc), datetime(2026, 11, 7, 5, 0, tzinfo=timezone.utc)
    assert shown("STALE", tennis, midway)[1] == ["in", "pre", "post"] == shown("LIVE", tennis, over)[1]
    assert shown("STALE", tennis, over)[1] == ["pre", "post"]


def test_a_numbered_ufc_card_takes_the_panel_on_fight_night_over_a_regular_game():
    events = ufc.parse_scoreboard(UFC)["events"]
    fight_day = datetime(2026, 11, 14, 22, 0, tzinfo=timezone.utc)
    card = ufc.build_card(events, fight_day)
    candidate = ufc.candidate(card, fight_day)

    assert candidate["kind"] == "extra" and candidate["key"] == "UFC"
    regular = event_ranking.score("scheduled", fight_day + timedelta(hours=2), fight_day, "C")
    assert candidate["score"] > regular
    # A week out it is a token entry, not a rival to tonight's games.
    week_out = ufc.candidate(ufc.build_card(events, NOW - timedelta(days=6)), NOW - timedelta(days=6))
    assert week_out["score"] < event_ranking.score("scheduled", NOW, NOW - timedelta(hours=6), "C")


def _player(pid, name, country, code, sets=(), seed=None, winner=False, order=1):
    return {"id": pid, "order": order, "winner": winner, "curatedRank": {"current": seed} if seed else None,
            "linescores": [{"value": float(games), **({"tiebreak": tb} if tb else {})} for games, tb in sets],
            "athlete": {"displayName": name, "shortName": name.split()[0][0] + ". " + name.split()[-1],
                        "flag": {"href": FLAG.format(code), "alt": country}}}


def _match(round_name, date, state, a, b, detail="", note=""):
    return {"id": f"{round_name}-{a['id']}", "date": date, "round": {"displayName": round_name},
            "status": {"type": {"state": state, "detail": detail or ("Final" if state == "post" else "Sat")}},
            "notes": [{"text": note, "type": "event"}] if note else [], "competitors": [a, b]}


ATP = {"events": [{"id": "13-2026", "name": "Rolex Paris Masters", "date": "2026-10-31T04:00Z", "endDate": "2026-11-09T04:59Z",
                   "major": False, "venue": {"displayName": "Paris, France"},
                   "groupings": [{"grouping": {"displayName": "Men's Singles"}, "competitions": [
                       _match("Qualifying Final", "2026-11-01T10:00Z", "post", _player("1", "Q One", "Spain", "esp"),
                              _player("2", "Q Two", "Italy", "ita")),
                       _match("Quarterfinal", "2026-11-06T22:10Z", "in", _player("3", "Nuno Borges", "Portugal", "por", [(5, None)]),
                              _player("4", "Casper Ruud", "Norway", "nor", [(6, None)]), "1st Set"),
                       _match("Quarterfinal", "2026-11-06T18:00Z", "post",
                              _player("5", "Carlos Alcaraz", "Spain", "esp", [(6, None), (7, 7)], seed=2, winner=True),
                              _player("6", "Ugo Humbert", "France", "fra", [(3, None), (6, 4)])),
                       _match("Semifinal", "2026-11-07T13:30Z", "pre", _player("7", "Ben Shelton", "USA", "usa", seed=3),
                              _player("8", "Luca Van Assche", "France", "fra"))]},
                                 {"grouping": {"displayName": "Men's Doubles"}, "competitions": []}]}]}


def test_a_tennis_tournament_keeps_its_main_draw_singles_with_sets_and_seeds():
    data = tennis.parse_scoreboard(ATP, "ATP")
    event = data["tournaments"][0]

    assert (event["name"], event["name_zh"], event["city"], event["tier"]) == ("Rolex Paris Masters", "巴黎大师赛", "Paris", "B")
    rounds = [match["round"] for match in event["matches"]]
    assert "Qualifying Final" not in rounds and rounds[0] == "Quarterfinal"
    alcaraz = next(match for match in event["matches"] if match["players"][0]["name"] == "Carlos Alcaraz")
    assert alcaraz["round_zh"] == "1/4决赛" and alcaraz["players"][0]["seed"] == 2
    assert alcaraz["players"][0]["sets"] == [[6, None], [7, 7]] and alcaraz["players"][0]["winner"]
    assert tennis.tournament_tier({"name": "Australian Open", "major": True}) == "A"
    assert tennis.tournament_tier({"name": "Nitto ATP Finals"}) == "A"
    assert tennis.tournament_tier({"name": "Chennai Open"}) == "C"


def test_tennis_leads_with_live_play_then_the_next_start_and_a_result():
    card = tennis.build_card({"ATP": tennis.parse_scoreboard(ATP, "ATP")}, NOW)

    assert card["status"] == "LIVE"
    shown = card["tours"]["ATP"]["shown"]
    assert [match["state"] for match in shown] == ["in", "pre", "post"]
    assert tennis.build_card({"ATP": {"tournaments": []}}, NOW) is None


def _brisbane():
    """A combined event as both tours' boards carry it: the women's draw and the men's."""
    def draw(tour, first, second):
        return {"grouping": {"displayName": f"{tour} Singles"}, "competitions": [
            _match("Round 1", "2026-11-07T19:00Z", "pre", _player("61", first, "", ""), _player("62", second, "", ""))]}

    return {"id": "1-2027", "name": "Brisbane International presented by ANZ", "venue": {"displayName": "Brisbane, Australia"},
            "previousWinners": [{"displayName": "Jiri Lehecka", "type": {"slug": "mens-singles"}},
                                {"displayName": "Aryna Sabalenka", "type": {"slug": "womens-singles"}}],
            "groupings": [draw("Women's", "Kimberly Birrell", "Olga Danilovic"),
                          draw("Men's", "James Duckworth", "Alex Michelsen")]}


def test_each_tour_keeps_its_own_draw_and_champion_of_a_combined_event():
    week = {tour: tennis.parse_scoreboard({"events": [_brisbane()]}, tour) for tour in tennis.TOURS}
    card = tennis.build_card(week, NOW)

    names = {column["tour"]: [match["players"][0]["name"] for match in column["shown"]] for column in card["columns"]}
    assert names == {"ATP": ["James Duckworth"], "WTA": ["Kimberly Birrell"]}
    assert {tour: board["tournaments"][0]["champion"] for tour, board in week.items()} == {
        "ATP": "Jiri Lehecka", "WTA": "Aryna Sabalenka"}


def test_a_grand_slams_board_is_read_whole(tmp_path, monkeypatch):
    import contextlib
    from types import SimpleNamespace

    from utils.http_client import ResponseTooLarge

    size = 2_073_027  # ESPN's WTA board of 2026-07-06, during Wimbledon.

    class Client:
        def request_json(self, method, url, *, max_bytes, timeout):
            if size > max_bytes:
                raise ResponseTooLarge(max_bytes)
            return SimpleNamespace(data={"events": [_brisbane()]})

    monkeypatch.setattr(extra_feeds, "create_single_attempt_http_client", lambda: contextlib.nullcontext(Client()))
    card, state = tennis.load_card(_Plugin(tmp_path), {}, NOW)
    assert state == "ESPN TENNIS LIVE" and set(card["tours"]) == {"ATP", "WTA"}


def test_an_event_ranks_by_its_own_tours_level():
    # 1000s for the women, 500s for the men.
    for name in ("Dubai Duty Free Tennis Championships", "Qatar ExxonMobil Open", "China Open"):
        levels = {tour: (tennis.tournament_category({"name": name, "tour": tour}), tennis.tournament_tier({"name": name, "tour": tour}))
                  for tour in tennis.TOURS}
        assert levels == {"ATP": ("500", "C"), "WTA": ("1000", "B")}, name
    for name in ("BNP Paribas Open", "Miami Open presented by Itau", "Rolex Monte-Carlo Masters", "Mutua Madrid Open",
                 "Internazionali BNL d'Italia", "National Bank Open", "Cincinnati Open", "Rolex Shanghai Masters",
                 "Rolex Paris Masters"):
        assert tennis.tournament_category({"name": name, "tour": "ATP"}) == "1000", name
        assert tennis.tournament_tier({"name": name, "tour": "ATP"}) == "B", name


def test_an_early_round_at_a_small_event_is_not_a_live_game():
    small = tennis.parse_scoreboard(ATP, "ATP")
    small["tournaments"][0]["name"] = "Chennai Open"
    small["tournaments"][0]["tier"] = "C"
    for match in small["tournaments"][0]["matches"]:
        match["round"] = "Round 1"
    card = tennis.build_card({"ATP": small}, NOW)
    candidate = tennis.candidate(card, NOW)

    assert candidate["score"] < event_ranking.LIVE_POINTS
    paris = tennis.candidate(tennis.build_card({"ATP": tennis.parse_scoreboard(ATP, "ATP")}, NOW), NOW)
    assert paris["score"] >= event_ranking.LIVE_POINTS


def _on_court(match, court, serving=None):
    match["venue"] = {"fullName": "Angers, France", "court": court}
    for player in match["competitors"]:
        if serving is not None:
            player["possession"] = player["id"] == serving
    return match


def _wta_event(event_id, name, place, matches):
    return {"id": event_id, "name": name, "date": "2026-11-30T05:00Z", "endDate": "2026-12-07T04:59Z", "major": False,
            "venue": {"displayName": place},
            "previousWinners": [{"displayName": "A / B", "type": {"slug": "womens-doubles"}},
                                {"displayName": "Kamilla Rakhimova", "type": {"slug": "womens-singles"}}],
            "groupings": [{"grouping": {"displayName": "Women's Singles"}, "competitions": matches}]}


def _angers():
    return _wta_event("801-2026", "Open Angers Loire Trelaze", "Central, Angers, France", [
        _on_court(_match("Round 2", "2026-11-07T15:00Z", "in", _player("31", "Sonay Kartal", "Great Britain", "gbr", [(4, None)], seed=1),
                         _player("32", "Greet Minnen", "Belgium", "bel", [(5, None)]), "1st Set"), "Central", serving="32"),
        _on_court(_match("Round 2", "2026-11-07T12:00Z", "post", _player("33", "Jessika Ponchet", "France", "fra", [(6, None), (3, None)]),
                         _player("34", "Teodora Kostovic", "Serbia", "srb", [(7, None), (6, None)], seed=7, winner=True)), "Court 3"),
        _match("Round 2", "2026-11-07T19:00Z", "pre", _player("35", "Sarah Iliev", "France", "fra"),
               _player("36", "Zhang Shuai", "China", "chn", seed=2)),
        _match("Round 2", "2026-11-07T20:00Z", "pre", _player("37", "Elsa Jacquemot", "France", "fra"),
               _player("38", "Anna Blinkova", "Russia", "rus", seed=4)),
        _match("Semifinal", "2026-11-09T12:00Z", "pre", _player("", "TBD", "", ""), _player("", "TBD", "", "")),
        _match("Round 1", "2026-11-06T12:00Z", "post", _player("39", "Lois Boisson", "France", "fra", [(6, None), (6, None)], winner=True),
               _player("40", "Mona Barthel", "Germany", "ger", [(2, None), (4, None)]))])


def _quito():
    return _wta_event("1038-2026", "Quito Open", "Quito, Ecuador", [
        _match("Round 2", "2026-11-07T17:15Z", "in", _player("41", "Julia Riera", "Argentina", "arg", [(6, None), (3, None)], seed=3),
               _player("42", "Carolina Alves", "Brazil", "bra", [(4, None), (1, None)]), "2nd Set")])


def test_a_match_names_its_court_and_its_server_and_a_tournament_its_city_and_champion():
    event = tennis.parse_scoreboard({"events": [_angers()]}, "WTA")["tournaments"][0]

    # ESPN's place line leads with the centre court; the tournament is in Angers.
    assert (event["city"], event["place"], event["champion"]) == ("Angers", "Central, Angers, France", "Kamilla Rakhimova")
    live = next(match for match in event["matches"] if match["state"] == "in")
    assert (live["court"], live["court_zh"]) == ("Central", "中央球场")
    assert [player["serving"] for player in live["players"]] == [False, True]
    assert next(match for match in event["matches"] if match["court"] == "Court 3")["court_zh"] == "3号场"
    assert tennis.court_zh("Rod Laver Arena") == "Rod Laver Arena" and tennis.court_zh("Center Court") == "中央球场"
    assert tennis.court_zh("") == "" and tennis.court_zh(None) == ""


def test_a_tour_playing_alone_fills_the_second_column_with_its_other_tournament():
    week = tennis.parse_scoreboard({"events": [_angers(), _quito()]}, "WTA")
    card = tennis.build_card({"WTA": week}, NOW)

    first, second = card["columns"]
    assert (first["tour"], second["tour"]) == ("WTA", "WTA")
    assert {first["tournament"]["name"], second["tournament"]["name"]} == {"Open Angers Loire Trelaze", "Quito Open"}
    assert "continued" not in first and "continued" not in second
    # The tour's main tournament stays the card's own; the columns are what the panel draws.
    assert card["tours"]["WTA"]["tournament"] is first["tournament"] and card["status"] == "LIVE"
    assert tennis.card_columns(card) == card["columns"]
    assert tennis.card_columns({"tours": card["tours"]}) == [dict(card["tours"]["WTA"], tour="WTA")]


def test_a_single_tournament_carries_on_in_the_second_column():
    card = tennis.build_card({"WTA": tennis.parse_scoreboard({"events": [_angers()]}, "WTA")}, NOW)

    first, second = card["columns"]
    assert [match["state"] for match in first["shown"]] == ["in", "pre", "post"]
    assert second["continued"] and second["tournament"] is first["tournament"]
    # The next matches in the same order; a later round without its players yet is left out.
    names = [[player["name"] for player in match["players"]] for match in second["shown"]]
    assert names == [["Elsa Jacquemot", "Anna Blinkova"], ["Lois Boisson", "Mona Barthel"]]
    # Two tours each keep their own column, and three matches leave nothing to carry on.
    both = tennis.build_card({"ATP": tennis.parse_scoreboard(ATP, "ATP"),
                              "WTA": tennis.parse_scoreboard({"events": [_angers()]}, "WTA")}, NOW)
    assert [column["tour"] for column in both["columns"]] == ["ATP", "WTA"]
    assert len(tennis.build_card({"ATP": tennis.parse_scoreboard(ATP, "ATP")}, NOW)["columns"]) == 1


def test_canceled_draw_slots_do_not_occupy_the_tennis_cache_or_either_column():
    event = _angers()
    matches = event["groupings"][0]["competitions"]
    placeholder = _player("-3", "TBD", "", "")
    matches.extend(_match("Final", "2026-11-10T05:00Z", "post", placeholder, placeholder, "Canceled")
                   for _ in range(tennis.MATCHES_KEPT))
    week = tennis.parse_scoreboard({"events": [event]}, "WTA")

    assert len(week["tournaments"][0]["matches"]) == 5
    card = tennis.build_card({"WTA": week}, NOW)
    assert [m["state"] for m in card["columns"][0]["shown"]] == ["in", "pre", "post"]
    assert [m["players"][0]["name"] for c in card["columns"] for m in c["shown"]] == [
        "Sonay Kartal", "Sarah Iliev", "Jessika Ponchet", "Elsa Jacquemot", "Lois Boisson"]


def test_old_tennis_cache_cannot_promote_a_ghost_final_or_hide_a_real_event():
    week = tennis.parse_scoreboard({"events": [_angers()]}, "WTA")
    event = week["tournaments"][0]
    real = list(event["matches"])
    played = next(m for m in real if m["state"] == "post")
    unknown = {"name": " tBd "}
    bad = [dict(played, state="in", players=[unknown, unknown]),
           dict(played, state="pre", players=[played["players"][0], unknown]),
           dict(played, round="Final", detail="Canceled", players=[unknown, unknown]),
           dict(played, detail="Cancelled"),
           dict(played, date="2026-11-10T05:00Z"),
           dict(played, players=[{"name": "Player A"}, {"name": "Player B"}])]
    empty = dict(event, tier="A", name="WTA Finals", matches=bad)
    assert tennis.build_card({"WTA": {"tournaments": [empty]}}, NOW) is None
    event["matches"] = bad + real
    week["tournaments"].insert(0, empty)
    card = tennis.build_card({"WTA": week}, NOW)

    assert card["columns"][1]["continued"]
    assert all(m in real for c in card["columns"] for m in c["shown"])
    assert card["tours"]["WTA"]["tournament"]["matches"] == real
    assert event["matches"] == bad + real  # Building a card does not rewrite the cache.


def test_large_tennis_draw_keeps_live_and_nearest_matches_before_distant_rounds():
    event = _angers()
    matches = event["groupings"][0]["competitions"]
    matches.extend(_match("Round 3", "2026-11-08T19:00Z", "pre",
                          _player(str(i), f"Player {i}", "", ""), _player(str(i + 1), f"Player {i + 1}", "", ""))
                   for i in range(100, 150, 2))
    week = tennis.parse_scoreboard({"events": [event]}, "WTA")
    assert len(week["tournaments"][0]["matches"]) == tennis.MATCHES_KEPT
    card = tennis.build_card({"WTA": week}, NOW)
    assert [m["players"][0]["name"] for m in card["columns"][0]["shown"]] == [
        "Sonay Kartal", "Sarah Iliev", "Jessika Ponchet"]


def test_tennis_does_not_promote_an_unconfirmed_start_over_a_timed_match():
    event = _angers()
    matches = event["groupings"][0]["competitions"]
    matches.append(_match("Quarterfinal", "2026-11-07T18:30Z", "pre",
                          _player("1", "Player A", "", ""), _player("2", "Player B", "", ""), "M/d - 'TBD'"))
    matches.append(_match("Round 1", "2026-11-04T18:30Z", "pre",
                          _player("3", "Player C", "", ""), _player("4", "Player D", "", "")))
    card = tennis.build_card({"WTA": tennis.parse_scoreboard({"events": [event]}, "WTA")}, NOW)
    assert card["columns"][0]["shown"][1]["players"][0]["name"] == "Sarah Iliev"
    assert tennis.candidate(card, NOW)["score"] == event_ranking.score("scheduled", NOW + timedelta(hours=1), NOW)


def test_tennis_keeps_real_walkovers_and_labels_a_completed_draw_as_results():
    event = _angers()
    event["groupings"][0]["competitions"] = [
        _match("Final", "2026-11-04T10:00Z", "post", _player("5", "Player A", "", "", winner=True),
               _player("6", "Player B", "", ""), "Walkover")]
    card = tennis.build_card({"WTA": tennis.parse_scoreboard({"events": [event]}, "WTA")}, NOW)
    assert card["status"] == "RECENT"
    assert card["columns"][0]["shown"][0]["detail"] == "Walkover"


SEASONS = [{"id": "s25", "year": 2025, "current": False}, {"id": "s26", "year": 2026, "current": True}]
EVENTS = [
    {"id": "mal", "name": "GRAND PRIX OF MALAYSIA", "sponsored_name": "PETRONAS GRAND PRIX OF MALAYSIA", "short_name": "MAL",
     "date_start": "2026-10-30", "date_end": "2026-11-01", "status": "FINISHED", "test": False,
     "circuit": {"name": "Petronas Sepang International Circuit"}, "country": {"iso": "MY", "name": "Malaysia"}},
    {"id": "qat", "name": "GRAND PRIX OF QATAR", "sponsored_name": "QATAR AIRWAYS GRAND PRIX OF QATAR", "short_name": "QAT",
     "date_start": "2026-11-06", "date_end": "2026-11-08", "status": "CURRENT", "test": False,
     "circuit": {"name": "Lusail International Circuit"}, "country": {"iso": "QA", "name": "Qatar"}},
    {"id": "test", "name": "VALENCIA TEST", "short_name": "VA1", "date_start": "2026-12-01", "date_end": "2026-12-01",
     "status": "NOT-STARTED", "test": True, "circuit": {"name": "Ricardo Tormo"}, "country": {"iso": "ES"}}]
SESSIONS = [{"id": f"q-{kind}{number or ''}", "type": kind, "number": number, "date": date, "status": status}
            for kind, number, date, status in (
                ("FP", 1, "2026-11-06T13:45:00+00:00", "FINISHED"), ("PR", None, "2026-11-06T18:00:00+00:00", "FINISHED"),
                ("Q", 2, "2026-11-07T14:15:00+00:00", "FINISHED"), ("SPR", None, "2026-11-07T18:30:00+00:00", "NOT-STARTED"),
                ("RAC", None, "2026-11-08T17:00:00+00:00", "NOT-STARTED"))]


def _rider(pos, number, name, iso, team, constructor, points, time=None, gap=None):
    row = {"position": pos, "points": points, "rider": {"full_name": name, "number": number, "country": {"iso": iso}},
           "team": {"name": team}, "constructor": {"name": constructor}}
    if time is not None:
        row.update(time=time, gap={"first": gap or "0.000"}, status="INSTND")
    return row


CLASSIFICATION = {"classification": [
    _rider(1, 93, "Marc Marquez", "ES", "Ducati Lenovo Team", "Ducati", 25, "40:14.236"),
    _rider(2, 37, "Pedro Acosta", "ES", "Red Bull KTM Factory Racing", "KTM", 20, "40:15.101", "0.865"),
    _rider(3, 73, "Alex Marquez", "ES", "BK8 Gresini Racing MotoGP", "Ducati", 16, "40:17.002", "2.766")]}
STANDINGS = {"classification": [_rider(1, 93, "Marc Marquez", "ES", "Ducati Lenovo Team", "Ducati", 399),
                                _rider(2, 89, "Jorge Martin", "ES", "Aprilia Racing", "Aprilia", 301)]}


def test_motogp_reads_the_weekend_its_sessions_the_last_race_and_the_standings():
    weekend = motogp.pick_events(EVENTS, NOW)
    assert (weekend["current"]["short"], weekend["current"]["name_zh"], weekend["last"]["short"]) == ("QAT", "卡塔尔大奖赛", "MAL")
    sessions = motogp.normalize_sessions(SESSIONS)
    assert [session["label"] for session in sessions] == ["FP1", "练习", "Q2", "冲刺赛", "正赛"]
    result = motogp.normalize_classification(CLASSIFICATION)
    assert [(row["pos"], row["number"], row["gap"]) for row in result] == [(1, 93, ""), (2, 37, "+0.865"), (3, 73, "+2.766")]
    standings = motogp.normalize_standings(STANDINGS)
    assert standings[0] == {"pos": 1, "number": 93, "name": "Marc Marquez", "uuid": "", "iso": "ES",
                            "team": "Ducati Lenovo Team", "constructor": "Ducati", "points": 399, "wins": 0, "podiums": 0,
                            "sprint_wins": 0}
    # A rider's id for their profile, and their wins and podiums of the season, come with their row.
    row = dict(STANDINGS["classification"][0], race_wins=7, podiums=8, sprint_wins=10)
    row["rider"] = dict(row["rider"], riders_api_uuid="23e50438-a657-4fb0-a190-3262b5472f29")
    ranked = motogp.normalize_standings({"classification": [row]})[0]
    assert (ranked["uuid"], ranked["wins"], ranked["podiums"], ranked["sprint_wins"]) == (
        "23e50438-a657-4fb0-a190-3262b5472f29", 7, 8, 10)


def test_every_grand_prix_name_of_the_feed_has_its_chinese_name():
    assert motogp.grand_prix_zh("GRAND PRIX OF THE UNITED STATES") == "美国大奖赛"
    assert motogp.grand_prix_zh("GRAND PRIX DE FRANCE") == "法国大奖赛"
    assert motogp.grand_prix_zh("GRAND PRIX OF THE AMERICAS") == "美洲大奖赛"
    assert motogp.grand_prix_zh("GRAND PRIX OF NOWHERE") == ""


# Two rows of the 2026 table as /v2/results/world-standings answers it (trimmed to the fields read).
WORLD_STANDINGS = {"classification": {"rider": [
    {"position": 2, "rider": {"full_name": "Marco Bezzecchi", "country": {"iso": "IT", "name": "Italy"}, "number": 72,
                              "riders_id": "e622ec5b-5ccf-457c-a67f-ec028f0ddf6e",
                              "riders_api_uuid": "e622ec5b-5ccf-457c-a67f-ec028f0ddf6e"},
     "constructor": {"name": "Aprilia"}, "team_name": "Aprilia Racing", "session": "RAC", "points": 419,
     "race_wins": 7, "podiums": 13, "sprint_wins": 2, "sprint_podiums": 9, "position_change": 0},
    {"position": 1, "rider": {"full_name": "Marc Marquez", "country": {"iso": "ES", "name": "Spain"}, "number": 93,
                              "riders_id": "23e50438-a657-4fb0-a190-3262b5472f29",
                              "riders_api_uuid": "23e50438-a657-4fb0-a190-3262b5472f29"},
     "constructor": {"name": "Ducati"}, "team_name": "Ducati Lenovo Team", "session": "RAC", "points": 459,
     "race_wins": 7, "podiums": 9, "sprint_wins": 10, "sprint_podiums": 14, "position_change": 0}],
    "constructor": None, "team": None}, "official": True}


def test_motogp_reads_the_world_standings_that_replaced_the_retired_table():
    rows = motogp.normalize_standings(WORLD_STANDINGS)
    assert rows[0] == {"pos": 1, "number": 93, "name": "Marc Marquez", "uuid": "23e50438-a657-4fb0-a190-3262b5472f29",
                       "iso": "ES", "team": "Ducati Lenovo Team", "constructor": "Ducati", "points": 459, "wins": 7,
                       "podiums": 9, "sprint_wins": 10}
    assert [(row["pos"], row["name"], row["team"]) for row in rows] == [
        (1, "Marc Marquez", "Ducati Lenovo Team"), (2, "Marco Bezzecchi", "Aprilia Racing")]
    assert motogp.normalize_standings({"classification": {"rider": None}}) == []
    assert motogp.normalize_standings({"error": "deprecated"}) == []


class _MotoGPClient:
    """The results API with a race weekend on; the standings answer as ``standings`` says."""

    def __init__(self, standings):
        self.standings, self.asked = standings, []

    def request_json(self, method, url, params=None, **kwargs):
        from utils.http_client import HttpStatusError

        self.asked.append((url, dict(params or {})))
        assert kwargs.get("max_bytes") and kwargs.get("timeout")
        if url == motogp.STANDINGS_API:
            if isinstance(self.standings, int):
                raise HttpStatusError(method, url, self.standings)
            return _Response(self.standings)
        name = url.rsplit("/", 1)[-1]
        if name == "classification":
            return _Response(CLASSIFICATION)
        if name == "sessions":
            finished = [dict(session, status="FINISHED") for session in SESSIONS]
            return _Response(finished if params["eventUuid"] == "mal" else SESSIONS)
        return _Response({"seasons": SEASONS, "events": EVENTS, "categories": [{"id": "gp", "name": "MotoGP\u2122"}]}[name])


def test_motogp_asks_the_new_standings_address_and_keeps_the_weekend_when_it_fails():
    import time

    deadline = time.monotonic() + 30
    client = _MotoGPClient(WORLD_STANDINGS)
    data = motogp.fetch(client, deadline, NOW)
    assert client.asked[-1] == (motogp.STANDINGS_API, {"season": "s26", "category": "gp", "type": "rider"})
    assert not any(url.endswith("/v1/results/standings") for url, _ in client.asked)
    assert [row["name"] for row in data["standings"]] == ["Marc Marquez", "Marco Bezzecchi"]

    # A retired or missing table (410, or 404 before a season's first race) leaves the weekend, its
    # sessions and the last result as they are.
    for status in (410, 404):
        broken = motogp.fetch(_MotoGPClient(status), deadline, NOW)
        assert broken["standings"] == [] and broken["current"]["short"] == "QAT"
        assert len(broken["sessions"]) == 5 and [row["number"] for row in broken["result"]["rows"]] == [93, 37, 73]
        card = motogp.build_card(broken, NOW)
        assert card["status"] == "NEXT" and card["standings"] == [] and card["result"]["event"] == "MAL"
    # The table of the last reading of the same season stays up through a failure; another season's does not.
    kept = motogp.fetch(_MotoGPClient(500), deadline, NOW, {"season": 2026, "standings": data["standings"]})
    assert kept["standings"] == data["standings"]
    assert motogp.fetch(_MotoGPClient(500), deadline, NOW, {"season": 2025, "standings": data["standings"]})["standings"] == []


def test_the_motogp_weekend_ranks_its_race_above_its_practice():
    data = {"current": motogp.pick_events(EVENTS, NOW)["current"], "sessions": motogp.normalize_sessions(SESSIONS),
            "result": {"session": "RAC", "event": "MAL", "rows": motogp.normalize_classification(CLASSIFICATION)},
            "standings": motogp.normalize_standings(STANDINGS)}
    card = motogp.build_card(data, NOW)
    assert card["status"] == "NEXT" and card["next_session"]["label"] == "冲刺赛"

    during_race = datetime(2026, 11, 8, 17, 20, tzinfo=timezone.utc)
    live = motogp.build_card(data, during_race)
    assert live["status"] == "LIVE" and live["live_session"]["label"] == "正赛"
    assert motogp.candidate(live, during_race)["score"] == event_ranking.score("live", None, during_race, "A")
    assert motogp.build_card({}, NOW) is None


class _Plugin:
    def __init__(self, tmp_path):
        self.tmp_path = tmp_path

    def _sports_dashboard_cache_dir(self):
        return self.tmp_path

    @staticmethod
    def _read_json_file(path):
        import json
        try:
            return json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    @staticmethod
    def _write_json_file(path, payload):
        import json
        Path(path).write_text(json.dumps(payload), encoding="utf-8")

    @staticmethod
    def _provider_cache_only(settings):
        return bool((settings or {}).get("_theme_render_only"))

    @staticmethod
    def _force_refresh_requested(settings):
        return False

    @staticmethod
    def _cache_is_fresh_seconds(cache, seconds, now):
        fetched = cache.get("fetched_at")
        return bool(fetched) and now - datetime.fromisoformat(fetched) <= timedelta(seconds=seconds)


def test_the_loader_keeps_a_fresh_reading_and_falls_back_to_it_when_the_feed_fails(tmp_path, monkeypatch):
    import contextlib

    monkeypatch.setattr(extra_feeds, "create_single_attempt_http_client", lambda: contextlib.nullcontext(None))
    plugin = _Plugin(tmp_path)
    calls = []

    def fetch(client, deadline):
        calls.append(1)
        return {"value": len(calls)}

    data, state = extra_feeds.load(plugin, {}, "demo", "v1", fetch, 600, NOW, label="DEMO")
    assert (data, state) == ({"value": 1}, "DEMO LIVE")
    assert extra_feeds.load(plugin, {}, "demo", "v1", fetch, 600, NOW, label="DEMO") == ({"value": 1}, "DEMO CACHE")

    def broken(client, deadline):
        raise RuntimeError("down")

    later = NOW + timedelta(hours=1)
    assert extra_feeds.load(plugin, {}, "demo", "v1", broken, 600, later, label="DEMO") == ({"value": 1}, "DEMO STALE")
    assert extra_feeds.load(plugin, {"_theme_render_only": True}, "other", "v1", fetch, 600, NOW, label="DEMO") == (
        {}, "DEMO NO DATA")
    # With nothing kept, a failing feed gives no data and the panel stays out.
    assert extra_feeds.load(plugin, {}, "third", "v1", broken, 600, NOW, label="DEMO") == ({}, "DEMO NO DATA")


class _Response:
    def __init__(self, data):
        self.data = data


class _TourClient:
    """ATP's site search, WTA's player search and a WTA player page, as the tours answer them."""

    def __init__(self):
        self.asked = []

    def request_json(self, method, url, **kwargs):
        self.asked.append(url)
        if "atptour.com" in url:
            return _Response({"Players": [{"FirstName": "Luca", "LastName": "Van Assche",
                                           "PlayerHeadshotUrl": "https://www.atptour.com/-/media/alias/player-headshot/V0DZ"}]})
        return _Response({"content": [{"id": 330332, "fullName": "Alexandra Eala"}]})

    def request_text(self, method, url, **kwargs):
        self.asked.append(url)
        return _Response('<img src="https://photoresources.wtatennis.com/photo-resources/2026/04/08/c67/Eala-Torso_330332.png'
                         '?width=790&height=740">')

    def request_bytes(self, method, url, **kwargs):
        assert method == "HEAD" and url.startswith("https://wtafiles.blob.core.windows.net/images/headshots/")
        return _Response(b"")


def test_a_player_without_an_espn_photo_gets_the_tours_official_one(tmp_path, monkeypatch):
    from plugins.sports_dashboard import tennis_photos

    client = _TourClient()
    import contextlib

    monkeypatch.setattr(extra_feeds, "create_single_attempt_http_client", lambda: contextlib.nullcontext(client))
    plugin = _Plugin(tmp_path)
    players = [{"name": "Luca Van Assche", "tour": "ATP"}, {"name": "Alexandra Eala", "tour": "WTA"},
               {"name": "Nobody Known", "tour": "ATP"}]

    found = tennis_photos.official_photos(plugin, {}, players, NOW)

    assert found["ATP:luca van assche"] == "https://www.atptour.com/-/media/alias/player-headshot/V0DZ"
    assert found["WTA:alexandra eala"].startswith("https://photoresources.wtatennis.com/") \
        and found["WTA:alexandra eala"].endswith("Eala-Torso_330332.png?width=480&height=450")
    assert found["ATP:nobody known"] == ""
    # Kept: the next refresh asks nothing; a cache-only redraw reads the same answers.
    client.asked.clear()
    assert tennis_photos.official_photos(plugin, {"_theme_render_only": True}, players, NOW) == found
    assert tennis_photos.official_photos(plugin, {}, players, NOW) == found and client.asked == []


def test_a_wta_player_without_a_cut_out_gets_the_tours_plain_headshot(tmp_path, monkeypatch):
    from plugins.sports_dashboard import tennis_photos
    import contextlib

    class Client(_TourClient):
        def request_json(self, method, url, **kwargs):
            self.asked.append((url, kwargs.get("params")))
            return _Response({"content": [{"id": 323966, "fullName": "Claire Liu"}]})

        def request_text(self, method, url, **kwargs):
            return _Response('<img src="https://wtafiles.blob.core.windows.net/images/headshots/323966.jpg">')

    client = Client()
    monkeypatch.setattr(extra_feeds, "create_single_attempt_http_client", lambda: contextlib.nullcontext(client))

    found = tennis_photos.official_photos(_Plugin(tmp_path), {}, [{"name": "Claire Liu", "tour": "WTA"}], NOW)

    assert found == {"WTA:claire liu": "https://wtafiles.blob.core.windows.net/images/headshots/323966.jpg"}
    # The tour's search matches any part of a name: it is asked for the full name.
    assert client.asked[0][1]["name"] == "Claire Liu"


def test_a_player_the_tours_refuse_takes_their_wikidata_photo(tmp_path, monkeypatch):
    """ATP's site answers the frame 403 (a desktop passes): Wikidata's photo of the player stands in."""
    from plugins.sports_dashboard import tennis_photos
    import contextlib

    class Client:
        def __init__(self):
            self.asked = []

        def request_json(self, method, url, **kwargs):
            self.asked.append(url)
            params = kwargs.get("params") or {}
            if "atptour.com" in url:
                raise RuntimeError("GET atptour.com returned HTTP 403")
            if params.get("action") == "wbsearchentities":
                hits = {"Ben Shelton": [{"id": "Q99", "label": "Ben Shelton", "description": "American football player"},
                                        {"id": "Q108532383", "label": "Ben Shelton",
                                         "description": "American tennis player (born 2002)"}]}
                return _Response({"search": hits.get(params["search"], [])})
            assert kwargs["headers"]["User-Agent"].startswith("InkyPi/")
            if "wikipedia.org" in url:
                return _Response({"query": {"pages": [{"ns": 0, "title": params["titles"], "missing": True}]}})
            claim = {"mainsnak": {"datavalue": {"value": "Shelton MCM23 (27) (52883150181).jpg"}}}
            return _Response({"entities": {params["ids"]: {"claims": {"P18": [claim]}}}})

    client = Client()
    monkeypatch.setattr(extra_feeds, "create_single_attempt_http_client", lambda: contextlib.nullcontext(client))
    players = [{"name": "Ben Shelton", "tour": "ATP"}, {"name": "Nobody Known", "tour": "ATP"}]

    found = tennis_photos.official_photos(_Plugin(tmp_path), {}, players, NOW)

    # Commons' own thumbnail path (the file name's MD5) for a 250 px wide copy; the football player
    # of the same name is passed over.
    assert found["ATP:ben shelton"] == ("https://upload.wikimedia.org/wikipedia/commons/thumb/d/da/"
                                        "Shelton_MCM23_%2827%29_%2852883150181%29.jpg/"
                                        "250px-Shelton_MCM23_%2827%29_%2852883150181%29.jpg")
    assert found["ATP:nobody known"] == ""
    assert tennis_photos.commons_thumb("Crest.svg") == ""


def test_a_player_espn_spells_without_accents_takes_the_photo_of_the_article_their_name_leads_to(tmp_path, monkeypatch):
    """Wikidata's search finds nothing for "Joel Schwaerzler"; English Wikipedia redirects the
    spelling to the player's article, whose lead photo is taken only when the article is a tennis
    player's."""
    from plugins.sports_dashboard import tennis_photos
    import contextlib

    thumb = ("https://thumb.wikimedia.org/wikipedia/commons/thumb/1/1c/Joel_Schw%C3%A4rzler_%282026_US_Open%29_01_"
             "%28cropped%29.jpg/250px-Joel_Schw%C3%A4rzler_%282026_US_Open%29_01_%28cropped%29.jpg"
             "?utm_source=en.wikipedia.org&utm_campaign=api&utm_content=thumbnail")
    pages = {
        # As en.wikipedia.org answered on 2026-12-10 (formatversion 2).
        "Joel Schwaerzler": {"pageid": 74773312, "ns": 0, "title": "Joel Schw" + chr(228) + "rzler",
                             "thumbnail": {"source": thumb, "width": 250, "height": 345},
                             "description": "Austrian tennis player (born 2006)", "descriptionsource": "local"},
        # A tennis player without a lead photo, another person of the same name, a non-free local file.
        "Martin Landaluce": {"pageid": 71724998, "ns": 0, "title": "Mart" + chr(237) + "n Landaluce",
                             "description": "Spanish tennis player (born 2006)"},
        "John Smith": {"pageid": 1, "ns": 0, "title": "John Smith (explorer)", "description": "English explorer (1580-1631)",
                       "thumbnail": {"source": thumb}},
        "Local File": {"pageid": 2, "ns": 0, "title": "Local File", "description": "American tennis player",
                       "thumbnail": {"source": "https://upload.wikimedia.org/wikipedia/en/thumb/a/ab/Logo.png/250px-Logo.png"}}}

    class Client:
        def __init__(self):
            self.asked, self.down = [], False

        def request_json(self, method, url, **kwargs):
            params = kwargs.get("params") or {}
            self.asked.append((url, params))
            assert kwargs.get("max_bytes") and kwargs.get("timeout")
            if "atptour.com" in url:
                raise RuntimeError("GET atptour.com returned HTTP 403")
            assert kwargs["headers"]["User-Agent"].startswith("InkyPi/")
            if "wikidata.org" in url:
                return _Response({"search": []})
            if self.down:
                raise RuntimeError("GET en.wikipedia.org returned HTTP 429")
            assert (params["redirects"], params["prop"], params["pithumbsize"]) == (1, "pageimages|description", 250)
            return _Response({"batchcomplete": True, "query": {"pages": [
                pages.get(params["titles"], {"ns": 0, "title": params["titles"], "missing": True})]}})

    client = Client()
    monkeypatch.setattr(extra_feeds, "create_single_attempt_http_client", lambda: contextlib.nullcontext(client))
    plugin = _Plugin(tmp_path)
    players = [{"name": name, "tour": "ATP"} for name in ("Joel Schwaerzler", "Martin Landaluce", "John Smith", "Local File",
                                                          "Nobody Known")]

    found = tennis_photos.official_photos(plugin, {}, players, NOW)

    # The plain Commons address (the panel's round head crop knows it), without the campaign query.
    assert found["ATP:joel schwaerzler"] == (
        "https://upload.wikimedia.org/wikipedia/commons/thumb/1/1c/Joel_Schw%C3%A4rzler_%282026_US_Open%29_01_"
        "%28cropped%29.jpg/250px-Joel_Schw%C3%A4rzler_%282026_US_Open%29_01_%28cropped%29.jpg")
    assert [found[f"ATP:{name}"] for name in ("martin landaluce", "john smith", "local file", "nobody known")] == [""] * 4
    # Every answer is kept, the misses too: nobody is asked about again.
    client.asked.clear()
    assert tennis_photos.official_photos(plugin, {}, players, NOW) == found and client.asked == []
    # A lookup that failed is not a miss: the player is asked about again on the next refresh.
    client.down = True
    again = [{"name": "Later Player", "tour": "ATP"}]
    assert tennis_photos.official_photos(plugin, {}, again, NOW) == {}
    client.down = False
    assert tennis_photos.official_photos(plugin, {}, again, NOW) == {"ATP:later player": ""}
