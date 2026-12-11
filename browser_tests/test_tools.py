"""The lookups: what is asked of the site's data, what is sent back, and the
message shapes the API insists on."""

from __future__ import annotations

import json
from itertools import pairwise

import pytest
from conftest import stream
from playwright.sync_api import expect
from sitedata import BIG, NAMES, VOLVO, VOLVO_CAR

NOVEMBER = {"from": "2026-11-01", "to": "2026-12-01"}


def results(body):
    """The tool results in a request's last message."""
    last = body["messages"][-1]
    assert last["role"] == "user"
    assert all(b["type"] == "tool_result" for b in last["content"])
    return last["content"]


def run(chat, api, name, args):
    """Ask, let the model call one tool, and return its parsed result."""
    api.replies = [stream(("tool", "t1", name, args), stop="tool_use"), stream("done")]
    chat.start().ask("q")
    (result,) = results(api.requests[-1])
    assert result["tool_use_id"] == "t1"
    return result.get("is_error", False), result["content"]


def ok(chat, api, name, args):
    is_error, content = run(chat, api, name, args)
    assert not is_error, content
    return json.loads(content)


# ── the loop ────────────────────────────────────────────────────────────────


def test_volvo_end_to_end(chat, api, page):
    api.replies = [
        stream(("thinking", "", "sig-1"), ("tool", "t1", "find_company", {"query": "volvo"}), stop="tool_use"),
        stream(("thinking", "", "sig-2"),
               ("tool", "t2", "get_company_transactions", {"lei": VOLVO, **NOVEMBER}), stop="tool_use"),
        stream("Two buys and a sale."),
    ]
    chat.start().ask("What have Volvo insiders done the last 30 days?")
    expect(chat.replies).to_have_text("Two buys and a sale.")
    expect(chat.lookups.nth(0)).to_contain_text("Searched companies for “volvo”: 2 found")
    expect(chat.lookups.nth(1)).to_contain_text(
        "Looked up AB Volvo transactions, 2026-11-01 to 2026-12-01: 3 rows")
    link = chat.lookups.nth(1).locator("a")
    expect(link).to_have_attribute("href", f"/company.html?lei={VOLVO}")
    expect(link).to_have_attribute("target", "_blank")

    assert len(api.requests) == 3
    last = api.requests[2]["messages"]
    assert [m["role"] for m in last] == ["user", "assistant", "user", "assistant", "user"]
    # thinking goes back exactly as it came, in place
    assert last[1]["content"] == [
        {"type": "thinking", "thinking": "", "signature": "sig-1"},
        {"type": "tool_use", "id": "t1", "name": "find_company", "input": {"query": "volvo"}}]
    assert last[3]["content"][0]["signature"] == "sig-2"
    # every request of the turn is an exact prefix of the next: the API rejects
    # thinking blocks whose earlier messages changed
    assert last[:3] == api.requests[1]["messages"]
    assert last[:1] == api.requests[0]["messages"]
    assert api.requests[0]["tools"] == api.requests[2]["tools"]
    assert api.requests[0]["system"] == api.requests[2]["system"]


def test_later_turns_carry_lookups_but_no_thinking(chat, api):
    api.replies = [
        stream(("thinking", "", "sig-1"), ("tool", "t1", "find_company", {"query": "volvo"}), stop="tool_use"),
        stream(("thinking", "", "sig-2"), "Found it."),
        stream("Later."),
    ]
    chat.start().ask("one").ask("two")
    messages = api.requests[2]["messages"]
    assert [[b["type"] for b in m["content"]] for m in messages] == [
        ["text"], ["tool_use"], ["tool_result"], ["text"], ["text"]]


def test_old_lookups_shrink_to_text(chat, api):
    api.replies = []
    for i in range(3):
        api.replies += [stream(("tool", f"t{i}", "find_company", {"query": "volvo"}), stop="tool_use"),
                        stream(f"answer {i}")]
    api.replies.append(stream("end"))
    chat.start().ask("q0").ask("q1").ask("q2").ask("q3")
    kinds = [b["type"] for m in api.requests[-1]["messages"] for b in m["content"]]
    assert kinds == ["text", "text",                                    # q0, collapsed
                     "text", "tool_use", "tool_result", "text",         # q1
                     "text", "tool_use", "tool_result", "text",         # q2
                     "text"]


@pytest.mark.parametrize("most", range(1, 14))
def test_trimming_never_splits_a_pair(chat, api, most):
    api.replies = []
    for i in range(3):
        api.replies += [stream(("tool", f"t{i}", "find_company", {"query": "volvo"}), stop="tool_use"),
                        stream(f"answer {i}")]
    api.replies.append(stream("end"))
    chat.start(config={"maxHistory": most}).ask("q0").ask("q1").ask("q2").ask("q3")
    messages = api.requests[-1]["messages"]
    assert len(messages) <= most
    assert [m["role"] for m in messages] == ["user", "assistant"] * (len(messages) // 2) + ["user"]
    assert messages[0]["content"][0]["type"] == "text"
    for before, after in pairwise(messages):
        calls = {b["id"] for b in before["content"] if b["type"] == "tool_use"}
        answers = {b["tool_use_id"] for b in after["content"] if b["type"] == "tool_result"}
        assert calls == answers


def test_parallel_calls_share_one_message(chat, api):
    api.replies = [
        stream("Looking.", ("tool", "a", "find_company", {"query": "volvo"}),
               ("tool", "b", "get_leaderboard", {}), stop="tool_use"),
        stream("done")]
    chat.start().ask("q")
    assert [r["tool_use_id"] for r in results(api.requests[1])] == ["a", "b"]
    expect(chat.replies).to_have_text(["Looking.", "done"])


def test_too_many_calls_at_once(chat, api):
    api.replies = [
        stream(*[("tool", f"t{i}", "find_company", {"query": "volvo"}) for i in range(8)], stop="tool_use"),
        stream("done")]
    chat.start().ask("q")
    assert [r.get("is_error", False) for r in results(api.requests[1])] == [False] * 6 + [True] * 2


def test_round_limit_forces_an_answer(chat, api):
    call = stream(("tool", "t", "find_company", {"query": "volvo"}), stop="tool_use")
    api.replies = [call, call, stream("enough")]
    chat.start(config={"maxToolRounds": 2}).ask("q")
    expect(chat.replies).to_have_text("enough")
    assert ["tool_choice" in r for r in api.requests] == [False, False, True]
    assert api.requests[2]["tool_choice"] == {"type": "none"}
    assert api.requests[2]["tools"] == api.requests[0]["tools"]


def test_truncated_call_is_not_run(chat, api):
    api.replies = [stream("Let me", ("raw_tool", "t", "find_company", '{"query": "vol'), stop="max_tokens"),
                   stream("ok")]
    chat.start().ask("q")
    expect(chat.lookups).to_have_count(0)
    expect(chat.notes).to_contain_text("cut off")
    chat.ask("again")
    assert all(b["type"] == "text" for m in api.requests[1]["messages"] for b in m["content"])


def test_unreadable_and_unknown_calls_are_answered(chat, api):
    api.replies = [
        stream(("raw_tool", "a", "find_company", "{nope"), ("tool", "b", "no_such_tool", {}),
               ("raw_tool", "c", "get_leaderboard", ""), stop="tool_use"),
        stream("done")]
    chat.start().ask("q")
    got = results(api.requests[1])
    assert [r.get("is_error", False) for r in got] == [True, True, False]    # no input at all is {}
    assert api.requests[1]["messages"][1]["content"][0]["input"] == {}


def test_error_mid_turn_drops_the_whole_turn(chat, api):
    api.replies = [stream(("tool", "t", "find_company", {"query": "volvo"}), stop="tool_use"), "drop", stream("ok")]
    chat.start().ask("q")
    expect(chat.notes.last).to_contain_text("Could not reach")
    chat.ask("q")
    assert len(api.requests[2]["messages"]) == 1


def test_stop_mid_turn(chat, api):
    api.replies = [stream("Checking.", ("tool", "t", "find_company", {"query": "volvo"}), stop="tool_use"),
                   "hang", stream("ok")]
    chat.start().send("q")
    expect(chat.lookups).to_have_count(1)
    chat.stop_button.click()
    chat.idle()
    chat.ask("next")
    kinds = [(m["role"], m["content"][0]["type"]) for m in api.requests[2]["messages"]]
    assert kinds == [("user", "text"), ("assistant", "text"), ("user", "text")]


def test_lookup_text_is_text(chat, api, page):
    run(chat, api, "find_company", {"query": "<img src=x onerror=window.__pwned=1>"})
    expect(chat.lookups).to_contain_text("<img src=x")
    assert page.locator("#claude-chat .lookup img").count() == 0
    assert page.evaluate("window.__pwned") is None


# ── people, as filed ────────────────────────────────────────────────────────


@pytest.mark.parametrize("name, args", [
    ("get_company_transactions", {"lei": VOLVO, **NOVEMBER, "counted_only": False}),
    ("search_transactions", {**NOVEMBER, "sort": "value", "limit": 60, "counted_only": False}),
])
def test_people_come_as_filed(chat, api, name, args):
    got = ok(chat, api, name, args)
    person = got["columns"].index("person")
    assert {r[person] for r in got["rows"]} <= set(NAMES)
    assert got["rows"][0][person] == NAMES[0]


def test_position_comes_as_filed(chat, api):
    got = ok(chat, api, "get_company_transactions", {"lei": VOLVO, "from": "2017-01-01", "to": "2017-12-31"})
    (row,) = got["rows"]
    assert row[got["columns"].index("position")] == "VD Bertil Provström"


# ── the tools ───────────────────────────────────────────────────────────────


def test_find_company(chat, api):
    got = ok(chat, api, "find_company", {"query": "volvo"})
    assert got["columns"] == ["lei", "name", "ticker"]
    assert [r[0] for r in got["rows"]] == [VOLVO, VOLVO_CAR]        # the exact short name first


@pytest.mark.parametrize("query, first", [("VOLCAR B", VOLVO_CAR), ("volcar-b", VOLVO_CAR),
                                          ("big company", BIG), ("company big", BIG)])
def test_find_company_ways_to_ask(chat, api, query, first):
    assert ok(chat, api, "find_company", {"query": query})["rows"][0][0] == first


def test_company_totals(chat, api):
    got = ok(chat, api, "get_company_totals", {"lei": VOLVO})
    assert got["rows"] == [["30d", "2026-11-01", "2026-12-01", 445000, 31000, 414000, 3, 1, 1]]
    assert "recent_transactions" not in got
    assert (got["short_interest_pct"], got["short_interest_position_date"]) == (2.5, "2026-11-28")


def test_company_transactions(chat, api):
    got = ok(chat, api, "get_company_transactions", {"lei": VOLVO, **NOVEMBER})
    assert got["totals"] == {
        "buy_value_sek": 445000, "sell_value_sek": 31000, "net_value_sek": 414000,
        "counted_transactions": 3, "distinct_buyers": 1, "distinct_sellers": 1}
    assert got["rows_left_out_of_totals"] == 1
    assert [r[1] for r in got["rows"]] == [NAMES[0], NAMES[1], NAMES[0]]
    assert got["rows"][1][2] == "Verkställande direktör (VD)"        # no-break spaces tidied
    assert [r[4] for r in got["rows"]] == ["buy", "sell", "buy"]
    assert got["truncated"] is False


def test_uncounted_rows_come_with_the_reason_and_stay_out_of_totals(chat, api):
    got = ok(chat, api, "get_company_transactions", {"lei": VOLVO, **NOVEMBER, "counted_only": False})
    why = got["columns"].index("left_out_because")
    assert [r[why] for r in got["rows"]] == [None, None, None, "nature_not_counted"]
    assert got["totals"]["counted_transactions"] == 3


def test_default_period_is_the_last_30_days(chat, api, page):
    page.clock.set_fixed_time("2026-12-01T12:00:00+01:00")
    got = ok(chat, api, "get_company_transactions", {"lei": VOLVO})
    assert (got["from"], got["to"]) == ("2026-11-01", "2026-12-01")  # the site's own 30d window


def test_today_is_stockholms(chat, api, page):
    page.clock.set_fixed_time("2026-11-30T23:30:00Z")                # already December there
    got = ok(chat, api, "get_company_transactions", {"lei": VOLVO})
    assert got["to"] == "2026-12-01"
    assert "Today's date is 2026-12-01." in api.requests[0]["system"][0]["text"]


def test_totals_survive_truncation(chat, api):
    got = ok(chat, api, "get_company_transactions", {"lei": BIG, **NOVEMBER})
    assert got["truncated"] is True
    assert got["matching_rows"] == 200 and got["shown_rows"] == len(got["rows"]) <= 60
    assert got["totals"]["buy_value_sek"] == 200 * 1000
    assert got["totals"]["distinct_buyers"] == 3


def test_leaderboard(chat, api):
    got = ok(chat, api, "get_leaderboard", {"sort": "net", "limit": 2})
    assert [r[1] for r in got["rows"]] == ["AB Volvo", "Big Company AB"]
    assert got["rows"][0][5] == 4000000 and got["truncated"] is True
    assert (got["from"], got["to"]) == ("2026-11-01", "2026-12-01")


def test_leaderboard_by_market_cap_leaves_out_the_unknown(chat, api):
    got = ok(chat, api, "get_leaderboard", {"sort": "pct_of_market_cap"})
    assert [r[0] for r in got["rows"]] == [BIG, VOLVO]
    assert got["rows"][0][6] == 20


def test_leaderboard_price_change(chat, api):
    """leaderboard.js's Δ price: today's price over the average bought,
    as a percent the model can read as written."""
    got = ok(chat, api, "get_leaderboard", {})
    at = {c: i for i, c in enumerate(got["columns"])}
    rows = {r[at["lei"]]: r for r in got["rows"]}
    volvo = rows[VOLVO]
    assert volvo[at["share_price_sek"]] == 125
    assert volvo[at["avg_buy_price_sek"]] == 100
    assert volvo[at["price_change_pct"]] == 25
    assert volvo[at["avg_sell_price_sek"]] == 200
    assert volvo[at["price_change_since_sells_pct"]] == -37.5
    big = rows[BIG]       # bought its quoted class, but has no current price
    assert big[at["avg_buy_price_sek"]] == 200
    assert big[at["share_price_sek"]] is None and big[at["price_change_pct"]] is None


def test_leaderboard_by_price_change_leaves_out_the_unknown(chat, api):
    got = ok(chat, api, "get_leaderboard", {"sort": "price_change", "direction": "asc"})
    at = got["columns"].index("price_change_pct")
    assert [(r[0], r[at]) for r in got["rows"]] == [(VOLVO_CAR, -20), (VOLVO, 25)]


def test_leaderboard_by_short_interest_leaves_out_the_unknown(chat, api):
    """0 is a figure (not on FI's list); null, no recent fetch, is left out."""
    got = ok(chat, api, "get_leaderboard", {"sort": "short_interest"})
    at = got["columns"].index("short_interest_pct")
    assert [(r[0], r[at]) for r in got["rows"]] == [(VOLVO, 2.5), (BIG, 0)]


def view(chat, api, path, args=None):
    """get_current_view, asked on the leaderboard at `path`: its result and
    whether it is an error."""
    api.replies = [stream(("tool", "t1", "get_current_view", args or {}), stop="tool_use"), stream("done")]
    chat.start(path).ask("q")
    (result,) = results(api.requests[-1])
    return result.get("is_error", False), result["content"]


def board_view(chat, api, path, args=None):
    is_error, content = view(chat, api, path, args)
    assert not is_error, content
    got = json.loads(content)
    at = {c: i for i, c in enumerate(got["columns"])}
    return got, [{c: r[i] for c, i in at.items()} for r in got["rows"]]


@pytest.mark.parametrize("path, offered", [("/index.html", True), ("/", True), ("/about.html", False),
                                           ("/transactions.html", False)])
def test_current_view_is_offered_on_the_leaderboard_only(chat, api, path, offered):
    chat.start(path).ask("q")
    assert ("get_current_view" in [t["name"] for t in api.requests[-1]["tools"]]) is offered


def test_current_view_is_the_table_on_screen(chat, api):
    got, rows = board_view(chat, api, "/index.html")
    assert [r["lei"] for r in rows] == [VOLVO, BIG, VOLVO_CAR]
    assert (got["from"], got["to"], got["period"]) == ("2026-11-01", "2026-12-01", "the last 30 days")
    assert got["transaction_types"] == "Förvärv and Avyttring (the default)"
    assert (got["instrument_types"], got["roles"], got["name_filter"]) == ("all", "all", None)
    assert (got["sort"], got["direction"]) == ("net", "desc")
    assert (got["companies_in_view"], got["transactions_in_view"]) == (3, 9)
    assert got["totals"]["net_value_sek"] == 4000000 + 200000 - 8999900
    volvo = rows[0]
    assert (volvo["share_price_sek"], volvo["avg_buy_price_sek"], volvo["price_change_pct"]) == (125, 100, 25)
    assert volvo["price_change_since_sells_pct"] == -37.5
    assert volvo["net_pct_of_market_cap"] == 0.4 and volvo["latest_transaction_date"] == "2026-11-16"
    assert rows[1]["price_change_pct"] is None
    assert [r["short_interest_pct"] for r in rows] == [2.5, 0, None]


def test_current_view_follows_the_visitors_sort_and_filter(chat, api):
    got, rows = board_view(chat, api, "/index.html?s=delta&d=asc&q=volvo")
    assert [(r["lei"], r["price_change_pct"]) for r in rows] == [(VOLVO_CAR, -20), (VOLVO, 25)]
    assert (got["sort"], got["direction"], got["name_filter"]) == ("price_change", "asc", "volvo")


def test_current_view_can_rank_and_filter_its_own_way(chat, api, page):
    got, rows = board_view(chat, api, "/index.html?q=volvo", {"sort": "price_change", "name": ""})
    assert [r["lei"] for r in rows] == [VOLVO, VOLVO_CAR, BIG]      # no price change: last
    assert (got["sort"], got["direction"], got["name_filter"]) == ("price_change", "desc", None)
    assert page.locator("#board-body tr").count() == 2              # the table is left as it was


def test_current_view_over_any_period(chat, api):
    got, rows = board_view(chat, api, "/index.html?p=90d")
    assert (got["from"], got["period"]) == ("2026-09-02", "the last 90 days")
    assert [r["lei"] for r in rows] == [BIG, VOLVO]
    volvo = rows[1]
    assert volvo["buy_value_sek"] == 15000 and volvo["transactions"] == 3
    assert (volvo["avg_buy_price_sek"], volvo["price_change_pct"]) == (100, 25)   # the warrant left out
    assert (volvo["avg_sell_price_sek"], volvo["price_change_since_sells_pct"]) == (200, -37.5)


def test_current_view_with_an_instrument_filter(chat, api):
    got, rows = board_view(chat, api, "/index.html?p=90d&i=Aktie")
    assert got["instrument_types"] == "Aktie"
    assert [r["buy_value_sek"] for r in rows if r["lei"] == VOLVO] == [10000]


def test_current_view_has_no_price_change_past_a_year(chat, api):
    got, rows = board_view(chat, api, "/index.html?p=all")
    volvo = next(r for r in rows if r["lei"] == VOLVO)
    assert volvo["price_change_pct"] is None and volvo["price_change_since_sells_pct"] is None
    assert "splits" in got["price_change_note"]


def test_current_view_says_what_the_page_says_when_it_fails(chat, api):
    is_error, content = view(chat, api, "/index.html?from=2026-12-01&to=2026-11-01")
    assert is_error and "The from date is after the to date." in content


def test_current_view_cuts_address_text_short(chat, api):
    got, _ = board_view(chat, api, "/index.html?q=" + "a" * 500)
    assert got["name_filter"] == "a" * 120


def test_the_table_still_sorts_and_filters(chat, page):
    """The table's own order goes through the same code the view reads."""
    chat.goto("/index.html?p=90d", {"greeting": ""})
    names = page.locator("#board-body td.col-name a")
    expect(names).to_have_text(["Big Company", "Volvo"])
    page.locator('th[data-key="delta"] button').click()
    expect(names).to_have_text(["Volvo", "Big Company"])
    page.locator("#filter").fill("vol")
    expect(names).to_have_text(["Volvo"])
    expect(page.locator("#board-caption")).to_contain_text("1 of 2 companies")


def test_current_view_bad_sort_is_an_error_result(chat, api):
    is_error, content = view(chat, api, "/index.html", {"sort": "vibes"})
    assert is_error and "must be one of" in content


def test_leaderboard_net_sellers(chat, api):
    got = ok(chat, api, "get_leaderboard", {"sort": "net", "direction": "asc", "limit": 1})
    assert got["rows"][0][0] == VOLVO_CAR


def test_search_grouped(chat, api):
    got = ok(chat, api, "search_transactions", {**NOVEMBER, "group_by": "company"})
    assert [r[0] for r in got["rows"]] == [VOLVO, BIG]
    assert got["rows"][0][2:5] == [445000, 31000, 414000]
    assert got["totals"]["buy_value_sek"] == 645000


def test_search_by_value(chat, api):
    got = ok(chat, api, "search_transactions", {**NOVEMBER, "sort": "value", "min_value_sek": 30000})
    assert [r[-1] for r in got["rows"]] == [300000, 145000, 31000]


def test_search_for_an_uncounted_nature(chat, api):
    got = ok(chat, api, "search_transactions", {**NOVEMBER, "nature": "Tilldelning"})
    assert got["matching_rows"] == 1 and got["totals"]["counted_transactions"] == 0
    assert got["rows"][0][-1] == "nature_not_counted"


@pytest.mark.parametrize("name, args, says", [
    ("find_company", {"query": "  "}, "must not be empty"),
    ("get_company_totals", {"lei": "../meta"}, "20-character LEI"),
    ("get_company_totals", {}, "20-character LEI"),
    ("get_company_totals", {"lei": "A" * 20}, "No company on this site"),
    ("get_company_transactions", {"lei": VOLVO, "from": "last month"}, "YYYY-MM-DD"),
    ("get_company_transactions", {"lei": VOLVO, "to": "2026-02-30"}, "YYYY-MM-DD"),
    ("get_company_transactions", {"lei": VOLVO, "from": "2026-12-01", "to": "2026-11-01"}, "must not be after"),
    ("get_leaderboard", {"sort": "vibes"}, "must be one of"),
    ("search_transactions", {"from": "2020-01-01", "to": "2026-01-01"}, "at most 92 days"),
    ("search_transactions", {**NOVEMBER, "nature": "Stöld"}, "Unknown nature"),
])
def test_bad_input_is_an_error_result(chat, api, name, args, says):
    is_error, content = run(chat, api, name, args)
    assert is_error and says in content
