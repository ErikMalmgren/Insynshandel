"""The pages `insyn export-pages` renders: what a crawler reads in the raw
HTML, and the page scripts taking over from it in a browser."""

from __future__ import annotations

import re

from playwright.sync_api import expect
from sitedata import NAMES, VOLVO


def _raw(chat, path):
    return chat.page.request.get(chat.base + path).text()


def test_the_raw_company_page_has_its_data_and_no_names(chat):
    html = _raw(chat, f"/company/{VOLVO}/")
    assert "<title>Volvo (VOLV-B) – insynshandel" in html
    assert f'<link rel="canonical" href="https://insyn.malmgren.dev/company/{VOLVO}/">' in html
    assert '<h1 class="page-title" id="heading">AB Volvo</h1>' in html
    assert "2026-11-17" in html and "Förvärv" in html
    # a person's name, and the free-text position that can hold it too
    assert not [n for n in NAMES if n in html]
    assert "VD Bertil" not in html


def test_the_company_page_takes_over_and_keeps_its_title(chat, page):
    chat.goto(f"/company/{VOLVO}/")
    expect(page.locator("#detail")).to_contain_text(NAMES[0])      # from the JSON
    expect(page.locator("#heading")).to_have_text("AB Volvo")
    expect(page.locator(".lede[lang=sv]")).to_contain_text("Insynshandel i AB Volvo")
    expect(page).to_have_title(re.compile(r"^Volvo \(VOLV-B\) – insynshandel"))


def _crawler(page):
    """robots.txt keeps crawlers out of /data/: every fetch there fails."""
    page.route("**/data/**", lambda route: route.abort("blockedbyclient"))


def test_a_crawler_kept_from_the_names_still_gets_the_page(chat, page):
    """The company page must stand as written, with no "unknown company"."""
    _crawler(page)
    chat.goto(f"/company/{VOLVO}/")
    page.wait_for_load_state("networkidle")
    expect(page.locator("#heading")).to_have_text("AB Volvo")
    expect(page.locator("#status")).to_have_attribute("data-state", "ready")
    expect(page.locator("#detail")).to_contain_text("latest counted transactions")
    expect(page.locator("main")).not_to_contain_text("unknown company")
    for name in NAMES:
        expect(page.locator("main")).not_to_contain_text(name)


def test_old_company_links_move_to_the_company_page(chat, page):
    chat.goto(f"/company.html?lei={VOLVO}")
    expect(page).to_have_url(re.compile(rf"/company/{VOLVO}/$"))
    expect(page.locator("#heading")).to_have_text("AB Volvo")


def test_the_company_index_links_every_company_page(chat, page):
    assert f'<a href="/company/{VOLVO}/">AB Volvo</a>' in _raw(chat, "/company.html")
    chat.goto("/company.html")
    links = page.locator("#company-list a")
    expect(links).to_have_count(3)                     # all of companies.json
    expect(links.filter(has_text="AB Volvo")).to_have_attribute("href", f"/company/{VOLVO}/")


def test_the_leaderboard_paints_from_the_html_then_from_its_script(chat, page):
    html = _raw(chat, "/")
    assert f'<a href="/company/{VOLVO}/">AB Volvo</a>' in html
    static_head = re.search(r'<tr id="board-head">(.*?)</tr>', html).group(1)
    assert static_head.count("<th") == 10 and "Δ price" not in static_head
    chat.goto("/")
    # the script's own head, Δ price included, replaces the static one
    expect(page.locator("#board-head th")).to_have_count(11)
    expect(page.locator("#board-head")).to_contain_text("Δ price")
    expect(page.locator("#board-body a").first).to_have_attribute("href", re.compile(r"^/company/\w+/$"))


def test_robots_keeps_crawlers_out_of_the_data(chat):
    robots = _raw(chat, "/robots.txt")
    disallowed = re.findall(r"^Disallow: (\S+)$", robots, re.MULTILINE)
    assert disallowed == ["/data/"]
    assert "Sitemap: https://insyn.malmgren.dev/sitemap.xml" in robots


def test_a_crawler_gets_the_static_leaderboard_and_company_index_without_errors(chat, page):
    _crawler(page)
    chat.goto("/")
    page.wait_for_load_state("networkidle")
    expect(page.locator("#board-body a").first).to_have_attribute("href", f"/company/{VOLVO}/")
    expect(page.locator("#status")).to_have_attribute("data-state", "ready")
    chat.goto("/company.html")
    page.wait_for_load_state("networkidle")
    expect(page.locator("#company-list a")).to_have_count(1)        # the indexed one only
    expect(page.locator("#status")).to_have_attribute("data-state", "ready")
