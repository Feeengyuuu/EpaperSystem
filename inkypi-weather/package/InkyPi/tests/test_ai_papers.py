import json
import os
import sys
import threading
import time
from datetime import datetime
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plugins.ai_papers import render, sources, translate  # noqa: E402
from runtime.refresh_contracts import TaskContext  # noqa: E402


def test_cancelled_translation_closes_every_thumbnail(monkeypatch):
    from plugins.ai_papers.ai_papers import AiPapers
    from runtime.refresh_contracts import TaskCancelled

    plugin = AiPapers({"id": "ai_papers"})
    pictures = {key: Image.new("RGB", (8, 8)) for key in ("lead", "avatar")}
    monkeypatch.setattr(plugin, "_payload", lambda *a, **kw: {"papers": []})
    monkeypatch.setattr(plugin, "_images", lambda *a, **kw: pictures)

    def cancel(*_args, **_kwargs):
        raise TaskCancelled("stop")

    monkeypatch.setattr(plugin, "_translations", cancel)
    with pytest.raises(TaskCancelled):
        plugin.generate_image({"_inkypi_theme": {"mode": "day"}, "_theme_render_only": True}, {})
    for picture in pictures.values():
        with pytest.raises(ValueError, match="closed"):
            picture.load()


NOW = datetime(2026, 10, 29, 23, 30, tzinfo=sources.PACIFIC)
AVATAR = "https://cdn-avatars.huggingface.co/v1/production/uploads/a/logo.png"


def _raw(paper_id, title, upvotes, **paper):
    return {"paper": {"id": paper_id, "title": title, "upvotes": upvotes, "authors": [{"name": "Ada Lovelace"}],
                      "ai_summary": f"{title} in one sentence.", "ai_keywords": ["agents", "benchmarks"], **paper},
            "numComments": 2}


def _context():
    return TaskContext(threading.Event(), time.monotonic() + 30, time.monotonic)


def test_a_paper_keeps_its_stills_organisation_and_summary():
    paper = sources.normalize_paper(_raw(
        "2610.32749", "Efficient  Streaming\nTSE", 152, githubStars=20,
        mediaUrls=["https://cdn-uploads.huggingface.co/production/uploads/x/demo.mp4",
                   "https://cdn-uploads.huggingface.co/production/uploads/x/teaser.png"],
        organization={"fullname": "Tsinghua Machine Learning Group", "avatar": AVATAR}), "2026-10-30")

    assert paper["title"] == "Efficient Streaming TSE"
    assert paper["image"].endswith("/teaser.png")  # the video is not a still
    assert (paper["organization"], paper["org_avatar"]) == ("Tsinghua Machine Learning Group", AVATAR)
    assert (paper["upvotes"], paper["comments"], paper["stars"]) == (152, 2, 20)
    assert paper["summary"] == "Efficient Streaming\nTSE in one sentence.".replace("\n", " ").replace("  ", " ")


def test_a_listing_without_an_arxiv_id_or_a_title_is_dropped_and_a_foreign_image_ignored():
    assert sources.normalize_paper(_raw("not-an-id", "Title", 3), "2026-10-30") is None
    assert sources.normalize_paper(_raw("2610.00001", " ", 3), "2026-10-30") is None
    paper = sources.normalize_paper(_raw("2610.00002", "T", 1, mediaUrls=["https://evil.example/x.png"],
                                         organization={"name": "lab", "avatar": "http://cdn-avatars.huggingface.co/a.png"}),
                                    "2026-10-30")
    assert paper["image"] is None and paper["org_avatar"] is None and paper["organization"] == "lab"


def test_two_days_rank_once_each_by_upvotes():
    today = {"papers": [sources.normalize_paper(_raw("2610.00001", "A", 5), "2026-10-30"),
                        sources.normalize_paper(_raw("2610.00002", "B", 40), "2026-10-30")]}
    yesterday = {"papers": [sources.normalize_paper(_raw("2610.00002", "B", 39), "2026-10-29"),
                            sources.normalize_paper(_raw("2610.00003", "C", 152), "2026-10-29")]}

    papers = sources.ranked([today, yesterday])

    assert [(paper["id"], paper["upvotes"]) for paper in papers] == [
        ("2610.00003", 152), ("2610.00002", 40), ("2610.00001", 5)]
    assert sources.list_days(NOW)[:2] == ["2026-10-30", "2026-10-29"]
    assert len(sources.list_days(NOW)) == sources.LOOKBACK_DAYS


def test_over_a_weekend_the_page_ranks_the_last_two_days_with_papers(monkeypatch, tmp_path):
    from plugins.ai_papers.ai_papers import AiPapers

    monkeypatch.setenv("AI_PAPERS_CACHE_DIR", str(tmp_path))
    sunday = datetime(2026, 11, 1, 9, 20, tzinfo=sources.PACIFIC)
    listed = {"2026-10-30": [_raw("2610.00001", "Friday", 50)], "2026-10-29": [_raw("2610.00002", "Thursday", 70)],
              "2026-10-28": [_raw("2610.00003", "Wednesday", 99)]}
    asked = []

    def fetch_day(day, context):
        asked.append(day)
        return {"day": day, "papers": [sources.normalize_paper(raw, day) for raw in listed.get(day, [])]}

    monkeypatch.setattr(sources, "fetch_day", fetch_day)
    monkeypatch.setattr(sources, "fetch_arxiv_figure", lambda paper_id, context: {"urls": []})
    payload = AiPapers({"id": "ai_papers"})._payload({}, sunday, allow_network=True, context=_context())

    # Saturday's and Sunday's lists are empty: Friday's and Thursday's papers rank, Wednesday's is not asked.
    assert asked == ["2026-11-01", "2026-10-31", "2026-10-30", "2026-10-29"]
    assert [paper["title"] for paper in payload["papers"]] == ["Thursday", "Friday"]
    assert payload["days"] == ["2026-10-30", "2026-10-29"]
    assert render.days_label(payload["days"], sunday) == "10.30、10.29 两日"
    assert render.days_label(["2026-10-30", "2026-10-29"], NOW) == "今昨两日"
    assert render.render_page((800, 480), payload, {}, sunday, {}).size == (800, 480)


def test_a_day_hugging_face_has_not_opened_yet_has_no_papers(monkeypatch):
    from utils.http_client import HttpStatusError

    class Client:
        def request_json(self, method, url, **kwargs):
            if kwargs["params"]["date"] == "2026-11-07":
                # Just past midnight UTC Hugging Face still calls the day before "today".
                raise HttpStatusError("GET", url, 400)
            raise HttpStatusError("GET", url, 503)

    monkeypatch.setattr(sources, "get_http_client", Client)

    assert sources.fetch_day("2026-11-07", _context()) == {"day": "2026-11-07", "papers": []}
    # Any other failure still fails, so the cache stands in for it.
    with pytest.raises(HttpStatusError):
        sources.fetch_day("2026-11-06", _context())


def test_an_arxiv_figure_comes_from_the_numbered_figures_not_the_title_block(monkeypatch):
    html = ('<div class="ltx_authors"><img src="2610.38568v1/trento-university-official.png" class="ltx_graphics"></div>'
            '<figure id="S1.F1" class="ltx_figure"><img src="2610.38568v1/figures/hf-logo.png" class="ltx_graphics">'
            '<img src="2610.38568v1/x1.png" class="ltx_graphics"></figure>'
            '<figure class="ltx_figure ltx_align_center"><img src="2610.38568v1/teaser.jpg"></figure>')
    seen = {}

    class Client:
        def request_text_head(self, method, url, **kwargs):
            seen["url"] = url
            return SimpleNamespace(data=html)

    monkeypatch.setattr(sources, "get_http_client", Client)

    figure = sources.fetch_arxiv_figure("2610.38568", _context())

    assert seen["url"] == "https://arxiv.org/html/2610.38568v1"
    assert figure == {"urls": ["https://arxiv.org/html/2610.38568v1/x1.png",
                               "https://arxiv.org/html/2610.38568v1/teaser.jpg"]}
    assert sources.valid_figure(figure) and not sources.valid_figure({"url": None})
    with pytest.raises(ValueError):
        sources.fetch_arxiv_figure("../etc", _context())


class _Responses:
    def __init__(self, replies):
        self.replies, self.models = list(replies), []

    def create(self, **kwargs):
        self.models.append(kwargs["model"])
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return SimpleNamespace(output_text=json.dumps(reply, ensure_ascii=False))


def test_titles_are_translated_once_and_kept(tmp_path):
    papers = [sources.normalize_paper(_raw("2610.00001", "Look Only When Needed", 5), "2026-10-30"),
              sources.normalize_paper(_raw("2610.00002", "RealCLI", 3), "2026-10-30")]
    responses = _Responses([{"papers": [
        {"id": "2610.00001", "title": "只在需要时看图", "summary": "预测一致时跳过图像。"},
        {"id": "9999.99999", "title": "未请求", "summary": ""}]}])

    entries = translate.translate(papers, "sk-test", client_factory=lambda key: SimpleNamespace(responses=responses))
    kept = translate.Translations(tmp_path / "translations.json")
    kept.add(entries)

    assert [entry["id"] for entry in entries] == ["2610.00001"]
    reopened = translate.Translations(tmp_path / "translations.json")
    assert reopened.get("2610.00001")["title"] == "只在需要时看图"
    assert [paper["id"] for paper in reopened.missing(papers)] == ["2610.00002"]
    assert translate.translate(papers, "", client_factory=lambda key: None) == []


def test_a_refused_model_asks_the_previous_one():
    class Refused(Exception):
        status_code = 404

    papers = [sources.normalize_paper(_raw("2610.00001", "A", 5), "2026-10-30")]
    responses = _Responses([Refused("model_not_found"), {"papers": [{"id": "2610.00001", "title": "甲", "summary": "乙"}]}])

    entries = translate.translate(papers, "sk-test", client_factory=lambda key: SimpleNamespace(responses=responses))

    assert responses.models == [translate.DEFAULT_MODEL, translate.PREVIOUS_MODEL]
    assert entries == [{"id": "2610.00001", "title": "甲", "summary": "乙"}]


def _papers(count):
    papers = []
    for index in range(count):
        paper = sources.normalize_paper(_raw(f"2610.{index:05d}", f"Paper number {index} on agents and benchmarks",
                                             200 - index, githubStars=index * 7,
                                             organization={"fullname": f"Lab {index}", "avatar": AVATAR}), "2026-10-30")
        paper["image"] = f"https://cdn-uploads.huggingface.co/production/uploads/x/{index}.png"
        papers.append(paper)
    return papers


@pytest.mark.parametrize("mode", ["day", "night"])
def test_the_page_draws_the_lead_cards_and_ranking(mode):
    papers = _papers(13)
    images = {paper["image"]: Image.new("RGB", (400, 300), (40, 120, 200)) for paper in papers[:5]}
    images[AVATAR] = Image.new("RGBA", (96, 96), (255, 157, 0, 255))
    chinese = {papers[0]["id"]: {"title": "首篇论文的中文标题", "summary": "一句话说明它做了什么。"}}

    page = render.render_page((800, 480), {"papers": papers, "chinese": chinese}, {"themeMode": mode}, NOW, images)

    assert page.size == (800, 480)
    # The lead's photo fills the card's full height down its left side, and each card's its left side.
    left, top, _right, bottom = render.LEAD
    lead_figure = page.crop((left + 40, top, left + render.LEAD_FIGURE_WIDTH[0] - 8, bottom + 1)).convert("RGB")
    assert set(lead_figure.get_flattened_data()) == {(40, 120, 200)}
    # Ranks occupy only the small upper-left corner; the rest of each figure remains clear.
    assert len(set(page.crop((left + 3, top + 3, left + 18, top + 18)).get_flattened_data())) > 1
    grid_left, grid_top = render.GRID[:2]
    card_figure = page.crop((grid_left + 32, grid_top + 8, grid_left + render.CARD_FIGURE_WIDTH - 6, grid_top + 84))
    assert set(card_figure.convert("RGB").get_flattened_data()) == {(40, 120, 200)}
    assert len(set(page.crop((grid_left + 4, grid_top + 4, grid_left + 18, grid_top + 18)).get_flattened_data())) > 1
    assert render.shown_text(papers[0], chinese)[:2] == ("首篇论文的中文标题", "一句话说明它做了什么。")
    assert render.shown_text(papers[1], chinese)[0] == papers[1]["title"]
    # The ranking rows carry the organisations' avatars (orange here).
    ranking = page.crop(render.RANKING).convert("RGB")
    assert sum(1 for pixel in ranking.get_flattened_data() if pixel == (255, 157, 0)) > 200


def test_a_wide_diagram_leads_large_its_white_margins_gone():
    papers = _papers(6)
    papers[0]["image"] = None
    papers[0]["figures"] = ["https://arxiv.org/html/2610.00000v1/x1.png"]
    figure = Image.new("RGB", (800, 400), (255, 255, 255))
    ImageDraw.Draw(figure).rectangle((200, 100, 599, 299), fill=(0, 0, 255))

    page = render.render_page((800, 480), {"papers": papers}, {"themeMode": "day"}, NOW,
                              {papers[0]["figures"][0]: figure})

    left, top, _right, bottom = render.LEAD
    lead = page.crop((left, top, left + render.LEAD_FIGURE_WIDTH[1], bottom)).convert("RGB")
    blue = sum(1 for red, green, blue in lead.get_flattened_data() if blue > 150 and red < 40 and green < 40)
    # Whole and with its margins it showed 96 x 48 px of blue before; now cut to three quarters of its width.
    assert blue > 40_000


def test_a_large_arxiv_figure_loads_and_each_paper_stops_at_its_first(monkeypatch, tmp_path):
    from plugins.ai_papers import ai_papers

    large = BytesIO()
    Image.frombytes("RGB", (700, 700), os.urandom(700 * 700 * 3)).save(large, format="PNG")
    assert large.tell() > 1024 * 1024  # over the thumbnail loader's usual cap
    calls = []

    class Http:
        def request_bytes(self, _method, url, **_kwargs):
            calls.append(url)
            if url.endswith("x1.png"):
                raise OSError("not found")
            return SimpleNamespace(data=large.getvalue())

    def subdir(name):
        (tmp_path / name).mkdir(exist_ok=True)
        return tmp_path / name

    monkeypatch.setattr(ai_papers, "get_http_client", Http)
    figures = [f"https://arxiv.org/html/2610.00001v1/x{index}.png" for index in (1, 2, 3)]
    papers = [{"id": "2610.00001", "image": None, "figures": figures, "org_avatar": None}]

    images = ai_papers.AiPapers._images(SimpleNamespace(_cache_subdir=subdir), {"papers": papers},
                                        allow_network=True, context=_context())

    assert calls == figures[:2]  # the third is never fetched
    assert list(images) == [figures[1]] and images[figures[1]].size == (360, 360)


def test_a_wordmark_shows_wide_without_its_name_and_turns_light_by_night():
    avatar = Image.new("RGBA", (96, 96), (255, 255, 255, 255))
    draw = ImageDraw.Draw(avatar)
    draw.rectangle((8, 40, 87, 55), fill=(20, 40, 90, 255))  # a navy wordmark, 80 x 16
    for x, y in ((0, 0), (93, 0), (0, 93), (93, 93)):  # the dark corners of a rounded tile's square copy
        draw.rectangle((x, y, x + 2, y + 2), fill=(20, 20, 20, 255))

    day = render.avatar_mark(render.PageCanvas(render._palette({"themeMode": "day"})), avatar, 14)
    night = render.avatar_mark(render.PageCanvas(render._palette({"themeMode": "night"})), avatar, 14)

    assert day.size == (56, 11) and render.spells_name(day)
    assert day.getpixel((28, 5))[:3] == (20, 40, 90)  # its own colour by day
    red, green, blue, _alpha = night.getpixel((28, 5))
    assert min(red, green, blue) > 120 and blue > red  # light by night, still blue


def test_a_paper_without_an_upload_shows_its_first_arxiv_figure_that_loaded():
    paper = {"image": None, "figures": ["https://arxiv.org/html/1/x1.png", "https://arxiv.org/html/1/x2.png"]}
    second = Image.new("RGB", (8, 8))

    assert render.picture_urls(paper) == paper["figures"]
    assert render._picture(paper, {"https://arxiv.org/html/1/x2.png": second}) is second


def test_without_papers_the_page_says_so():
    page = render.render_page((800, 480), {"papers": []}, {}, NOW, {})
    assert page.size == (800, 480)


def test_counts_read_short():
    assert (render.count_text(75), render.count_text(1520)) == ("75", "1.5k")


def test_a_paper_says_whether_its_authors_link_code_and_a_project_page():
    linked = sources.normalize_paper(_raw("2610.00001", "Linked", 3, githubRepo="https://github.com/a/b",
                                          projectPage="https://a.github.io/b/"), "2026-10-30")
    bare = sources.normalize_paper(_raw("2610.00002", "Bare", 3, githubRepo="", projectPage=None), "2026-10-30")

    assert (linked["code"], linked["project"]) == (True, True)
    assert (bare["code"], bare["project"]) == (False, False)


def test_the_hub_repos_name_the_most_liked_model_and_count_the_rest():
    hub = sources.normalize_repos({
        "models": [{"id": "fan/quant-4bit", "likes": 19, "downloads": 1788},
                   {"id": "moonshotai/Kimi-Linear-48B-A3B-Instruct", "likes": 613, "downloads": 81441},
                   {"likes": 999}],
        "datasets": [{"id": "d/one"}], "spaces": []})

    assert hub == {"models": 2, "datasets": 1, "spaces": 0,
                   "model": {"id": "moonshotai/Kimi-Linear-48B-A3B-Instruct", "likes": 613, "downloads": 81441}}
    assert sources.normalize_repos({"models": []})["model"] is None
    assert sources.valid_repos(hub) and not sources.valid_repos({"models": "2"})


def test_only_the_lead_paper_asks_the_hub_for_its_models(monkeypatch, tmp_path):
    from plugins.ai_papers.ai_papers import AiPapers

    monkeypatch.setenv("AI_PAPERS_CACHE_DIR", str(tmp_path))
    asked = []
    monkeypatch.setattr(sources, "fetch_day", lambda day, context: {
        "day": day, "papers": [sources.normalize_paper(_raw(f"2610.0000{n}", f"P{n}", 10 * n), day) for n in (1, 2, 3)]})
    monkeypatch.setattr(sources, "fetch_arxiv_figure", lambda paper_id, context: {"urls": []})

    def fetch_repos(paper_id, context):
        asked.append(paper_id)
        return {"models": 1, "datasets": 0, "spaces": 0, "model": {"id": "lab/model", "likes": 5, "downloads": 9}}

    monkeypatch.setattr(sources, "fetch_repos", fetch_repos)
    plugin = AiPapers({"id": "ai_papers"})
    payload = plugin._payload({}, NOW, allow_network=True, context=_context())
    again = plugin._payload({}, NOW, allow_network=True, context=_context())

    assert asked == ["2610.00003"]  # the lead, once: the second refresh reads the cached answer
    assert payload["papers"][0]["hub"]["model"]["id"] == "lab/model"
    assert again["papers"][0]["hub"] == payload["papers"][0]["hub"]
    assert "hub" not in payload["papers"][1]


@pytest.mark.parametrize("mode", ["day", "night"])
def test_link_chips_and_the_hub_model_are_drawn_in_their_colours(mode):
    papers = _papers(11)
    for paper in papers:
        paper["code"], paper["project"] = True, True
    papers[0]["hub"] = {"models": 15, "model": {"id": "moonshotai/Kimi-Linear-48B-A3B-Instruct", "likes": 613}}
    palette = render.NIGHT if mode == "night" else render.DAY

    page = render.render_page((800, 480), {"papers": papers}, {"themeMode": mode}, NOW, {}).convert("RGB")

    for box in (render.LEAD, render.GRID, render.RANKING):
        pixels = page.crop(box).get_flattened_data()
        assert sum(1 for pixel in pixels if pixel == render._rgb(palette["project"])) > 40
    # Only the on-picture chips keep a blue plate; ordinary code links use GitHub's mark.
    assert sum(1 for pixel in page.crop(render.GRID).get_flattened_data() if pixel == render._rgb(palette["code"])) > 40
    # The lead's Hugging Face mark sits on the line above its standing.
    lead_text = page.crop((render.LEAD[0] + render.LEAD_FIGURE_WIDTH[0], render.LEAD[3] - 70,
                           render.LEAD[2], render.LEAD[3] - 40))
    assert any(pixel[0] > 240 and 150 < pixel[1] < 230 and pixel[2] < 90 for pixel in lead_text.get_flattened_data())


@pytest.mark.parametrize("mode", ["day", "night"])
def test_github_marks_keep_the_star_count_and_link_labels_with_text_fallback(monkeypatch, mode):
    canvas = render.PageCanvas(render._palette({"themeMode": mode}))
    paper = dict(_papers(1)[0], stars=24, code=True, project=True)
    texts = []
    original = canvas.text
    monkeypatch.setattr(canvas, "text", lambda xy, text, *a, **k: (
        texts.append(str(text)), original(xy, text, *a, **k))[1])
    assert render._logo(canvas, "github", 12) is not None
    assert render._code_logo(canvas, 11) is not None
    render._standing(canvas, paper, 12, 500, (20, 40))
    render._links(canvas, paper, 500, 60)
    assert {"24", "有代码", "项目页"} <= set(texts)
    assert not any("GitHub" in text for text in texts)
    monkeypatch.setattr(render, "load_source_logo", lambda *a, **k: None)
    texts.clear()
    render._standing(canvas, paper, 12, 500, (20, 40))
    render._links(canvas, paper, 500, 60)
    assert {"24 GitHub 星", "有代码", "项目页"} <= set(texts)


def _status_error(status):
    from utils.http_client import HttpStatusError

    return HttpStatusError("GET", "https://arxiv.org/html/2610.00001v1", status)


def _one_paper_day(monkeypatch, tmp_path):
    monkeypatch.setenv("AI_PAPERS_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(sources, "fetch_day", lambda day, context: {
        "day": day, "papers": [sources.normalize_paper(_raw("2610.00001", "Paper", 10), day)]})
    monkeypatch.setattr(sources, "fetch_repos", lambda paper_id, context: {
        "models": 0, "datasets": 0, "spaces": 0, "model": None})


def test_a_paper_without_an_html_version_is_not_asked_for_again_for_a_day(monkeypatch, tmp_path):
    from datetime import timedelta

    from plugins.ai_papers.ai_papers import AiPapers

    _one_paper_day(monkeypatch, tmp_path)
    asked, errors = [], [_status_error(503), _status_error(404)]

    def fetch_arxiv_figure(paper_id, context):
        asked.append(paper_id)
        raise errors.pop(0) if errors else _status_error(404)

    monkeypatch.setattr(sources, "fetch_arxiv_figure", fetch_arxiv_figure)
    plugin = AiPapers({"id": "ai_papers"})

    def refresh(now):
        return plugin._payload({}, now, allow_network=True, context=_context(), misses=plugin._misses(now))

    refresh(NOW)                         # a server error: asked again at the next refresh
    refresh(NOW + timedelta(hours=1))    # no such page: kept
    payload = refresh(NOW + timedelta(hours=2))
    refresh(NOW + timedelta(hours=24))
    assert asked == ["2610.00001"] * 2
    assert payload["papers"][0]["figures"] == []

    refresh(NOW + timedelta(hours=26))   # a day after the 404 it is asked again
    assert asked == ["2610.00001"] * 3
    assert list(json.loads((tmp_path / "misses.json").read_text(encoding="utf-8"))) == ["page:2610.00001"]


def test_a_page_without_figures_is_logged_and_read_again_after_two_days(monkeypatch, tmp_path, caplog):
    from datetime import timedelta

    from plugins.ai_papers.ai_papers import AiPapers

    _one_paper_day(monkeypatch, tmp_path)
    pages = ["<html><p>no figure here</p></html>",
             '<figure class="ltx_figure"><img src="2610.00001v1/x1.png" class="ltx_graphics"></figure>']
    asked = []

    class Http:
        def request_text_head(self, _method, url, **_kwargs):
            asked.append(url)
            return SimpleNamespace(data=pages[min(len(asked), len(pages)) - 1])

    monkeypatch.setattr(sources, "get_http_client", Http)
    plugin = AiPapers({"id": "ai_papers"})

    def figures(now):
        return plugin._payload({}, now, allow_network=True, context=_context())["papers"][0]["figures"]

    with caplog.at_level("INFO", logger=sources.logger.name):
        assert figures(NOW) == []
        assert figures(NOW + timedelta(days=1)) == []
    assert len(asked) == 1
    assert [record.getMessage() for record in caplog.records if "names no figure" in record.getMessage()] == [
        "arXiv HTML page of 2610.00001 names no figure"]

    found = figures(NOW + timedelta(days=2, hours=1))
    assert len(asked) == 2 and found == ["https://arxiv.org/html/2610.00001v1/x1.png"]
    # A page's figures do not change: they are kept for thirty days.
    assert figures(NOW + timedelta(days=20)) == found and len(asked) == 2


def test_slow_optional_figure_lookups_leave_the_ranked_papers_and_time_to_draw(monkeypatch, tmp_path):
    from plugins.ai_papers import ai_papers

    clock = [0.0]
    context = TaskContext.never_cancelled(deadline_monotonic=55, clock=lambda: clock[0])
    monkeypatch.setenv("AI_PAPERS_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(sources, "fetch_day", lambda day, context: {
        "day": day, "papers": [sources.normalize_paper(_raw(f"2610.0000{n}", f"P{n}", n), day)
                               for n in range(1, 6)]})

    def late(_paper_id, child):
        clock[0] = child.deadline_monotonic
        child.raise_if_cancelled()

    monkeypatch.setattr(sources, "fetch_arxiv_figure", late)
    monkeypatch.setattr(sources, "fetch_repos", late)
    plugin = ai_papers.AiPapers({"id": "ai_papers"})
    result = plugin._payload({}, NOW, allow_network=True, context=context)
    assert len(result["papers"]) == 5
    assert context.remaining_seconds() >= 11


def test_cancelled_avatar_closes_the_previous_figure_even_when_two_papers_share_it(monkeypatch, tmp_path):
    from plugins.ai_papers import ai_papers
    from runtime.refresh_contracts import TaskCancelled

    monkeypatch.setenv("AI_PAPERS_CACHE_DIR", str(tmp_path))
    picture = Image.new("RGB", (8, 8))
    calls = []

    def download(urls, *args, **kwargs):
        calls.append(urls)
        if AVATAR in urls:
            raise TaskCancelled("stop")
        return {urls[0]: picture}

    monkeypatch.setattr(ai_papers, "load_thumbnails", download)
    papers = [{"image": "shared", "org_avatar": AVATAR}, {"image": "shared"}]
    with pytest.raises(TaskCancelled):
        ai_papers.AiPapers({"id": "ai_papers"})._images(
            {"papers": papers}, allow_network=True, context=_context())
    with pytest.raises(ValueError, match="closed"):
        picture.load()
    assert calls == [["shared"], [AVATAR]]


def test_a_late_figure_leaves_render_time_and_is_not_blacklisted_as_a_bad_image(monkeypatch, tmp_path):
    from plugins.ai_papers import ai_papers
    from plugins.ai_papers.misses import Misses

    monkeypatch.setenv("AI_PAPERS_CACHE_DIR", str(tmp_path))
    plugin = ai_papers.AiPapers({"id": "ai_papers"})
    clock = [0.0]
    context = TaskContext.never_cancelled(deadline_monotonic=55, clock=lambda: clock[0])
    url = "https://arxiv.org/html/2610.00001v1/x1.png"
    payload = {"papers": [{"image": url}]}
    content = BytesIO()
    Image.new("RGB", (32, 32)).save(content, format="PNG")

    def late(_method, _url, **kwargs):
        clock[0] = kwargs["context"].deadline_monotonic
        return SimpleNamespace(data=content.getvalue())

    monkeypatch.setattr(ai_papers, "get_http_client", lambda: SimpleNamespace(request_bytes=late))
    misses = Misses(tmp_path / "misses.json", NOW)
    assert plugin._images(payload, allow_network=True, context=context, misses=misses) == {}
    assert not misses.blocked(url)
    assert context.remaining_seconds() == 4


def test_a_picture_that_cannot_be_used_is_not_downloaded_again_for_a_day(monkeypatch, tmp_path):
    from datetime import timedelta

    from plugins.ai_papers import ai_papers
    from plugins.ai_papers.misses import Misses
    from utils.http_client import ResponseTooLarge

    good = BytesIO()
    Image.new("RGB", (64, 64), (10, 120, 200)).save(good, format="PNG")
    figures = [f"https://arxiv.org/html/2610.00001v1/x{index}.png" for index in (1, 2, 3, 4, 5)]
    replies = {figures[0]: ResponseTooLarge(8), figures[1]: _status_error(404), figures[2]: b"not a picture",
               figures[3]: _status_error(503), figures[4]: OSError("timed out")}
    calls = []

    class Http:
        def request_bytes(self, _method, url, **_kwargs):
            calls.append(url)
            reply = replies[url]
            if isinstance(reply, Exception):
                raise reply
            return SimpleNamespace(data=reply)

    def subdir(name):
        (tmp_path / name).mkdir(exist_ok=True)
        return tmp_path / name

    monkeypatch.setattr(ai_papers, "get_http_client", Http)
    payload = {"papers": [{"id": "2610.00001", "image": None, "figures": figures, "org_avatar": None}]}

    def refresh(now):
        return ai_papers.AiPapers._images(SimpleNamespace(_cache_subdir=subdir), payload, allow_network=True,
                                          context=_context(), misses=Misses(tmp_path / "misses.json", now))

    assert refresh(NOW) == {}
    assert calls == figures
    # Too large, gone and not a picture are kept; the server error and the timeout are asked again.
    assert set(json.loads((tmp_path / "misses.json").read_text(encoding="utf-8"))) == set(figures[:3])
    del calls[:]
    replies[figures[4]] = good.getvalue()
    images = refresh(NOW + timedelta(hours=1))
    assert calls == figures[3:] and list(images) == [figures[4]]

    # A day later the refused ones may be tried again.
    del calls[:]
    refresh(NOW + timedelta(hours=25))
    assert calls == figures[:4]


def test_the_kept_misses_stay_bounded_and_drop_what_has_passed(monkeypatch, tmp_path):
    from datetime import timedelta

    from plugins.ai_papers import misses

    path = tmp_path / "misses.json"
    path.write_text("[1, 2", encoding="utf-8")
    kept = misses.Misses(path, NOW)
    assert not kept.blocked("page:2610.00001")
    monkeypatch.setattr(misses, "MAX_ENTRIES", 3)
    for index in range(5):
        kept.remember(f"page:2610.0000{index}")
    assert len(json.loads(path.read_text(encoding="utf-8"))) == 3

    assert misses.Misses(path, NOW + timedelta(hours=23)).blocked("page:2610.00004")
    assert misses.Misses(path, NOW + timedelta(hours=25)).retry_at == {}
    # A time further ahead than one wait can set (a clock that ran ahead) is not believed.
    assert misses.Misses(path, NOW - timedelta(days=3)).retry_at == {}


def test_a_redraw_from_what_is_kept_does_not_read_the_misses(monkeypatch, tmp_path):
    from plugins.ai_papers import ai_papers

    monkeypatch.setenv("AI_PAPERS_CACHE_DIR", str(tmp_path))
    plugin = ai_papers.AiPapers({"id": "ai_papers"})
    monkeypatch.setattr(plugin, "_misses", lambda now: pytest.fail("a redraw asked for the kept misses"))
    monkeypatch.setattr(plugin, "get_dimensions", lambda _device: (800, 480))

    image = plugin.generate_image({"_theme_render_only": True, "_inkypi_theme": {"mode": "day"}},
                                  SimpleNamespace(load_env_key=lambda _key: None))

    assert image.size == (800, 480)
