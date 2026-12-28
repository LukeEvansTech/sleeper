import datetime as dt

from sleeper import value

TODAY = dt.date(2026, 11, 4)
W = {"_id": 1, "set": "FMA", "who": "Edward Elric"}


def sold(kind, star, *prices):
    return [
        {"want_id": 1, "kind": kind, "star": star, "usd": p, "date": "2026-10-20"} for p in prices
    ]


def test_comps_window_and_median():
    rows = sold("psa", "2", 100, 200, 300) + [
        {"want_id": 1, "kind": "psa", "star": "2", "usd": 999, "date": "2026-01-01"}
    ]
    c = value.comps(rows, TODAY)[(1, "psa", "2")]
    assert (c.median, c.count, c.low, c.high) == (200, 3, 100, 300)


def listing(kind="psa", usd=150.0, ship=0.0, cap=1000.0, auction=0):
    return {"kind": kind, "star": "2", "usd": usd, "ship": ship, "cap": cap, "auction": auction}


def test_slab_below_median_is_great_buy():
    cmp = value.comps(sold("psa", "2", 200, 210, 220), TODAY)
    v = value.assess(listing(usd=140), W, cmp, [], {"FMA": 0.77}, 39.99, 6)
    assert v.rating == "great"
    assert "Buy the slab" in v.advice


def test_slab_where_grading_is_much_cheaper_says_so():
    cmp = value.comps(sold("psa", "2", 1000, 1100, 1200) + sold("raw", "2", 150, 160), TODAY)
    v = value.assess(listing(usd=1050), W, cmp, [], {"FMA": 0.77}, 39.99, 6)
    assert v.grade_cost is not None and v.grade_cost < 300
    assert "raw and grading is cheaper" in v.advice


def test_raw_to_grade_uses_card_pop_when_enough_graded():
    pop = [{"descr": "Edward Elric 2 Star 012", "gems": 5, "total": 10, "set_name": "x"}]
    cmp = value.comps(sold("psa", "2", 1000), TODAY)
    v = value.assess(listing(kind="raw", usd=200), W, cmp, pop, {"FMA": 0.77}, 39.99, 6)
    assert round(v.grade_cost) == round((200 + 39.99 + 6) / 0.5)
    assert "Buy to grade" in v.advice
    assert any("this card's PSA pop (5/10)" in r for r in v.reasons)


def test_no_history_under_ceiling_is_good_not_unknown():
    v = value.assess(listing(usd=50, cap=80), W, {}, [], {}, 39.99, 6)
    assert v.rating == "good"


def test_auction_gets_a_max_bid_under_ceiling_and_median():
    cmp = value.comps(sold("psa", "2", 500), TODAY)
    v = value.assess(listing(usd=100, ship=10, cap=400, auction=1), W, cmp, [], {}, 39.99, 6)
    assert v.max_bid == 390


def test_gem_rate_stays_in_its_star_bucket():
    pop = [
        {"descr": "Edward Elric 2 Star 012", "gems": 1, "total": 10, "set_name": "x"},
        {"descr": "Edward Elric 012", "gems": 99, "total": 100, "set_name": "x"},
    ]
    rate, _ = value.gem_rate(W, "2", pop, {})
    assert rate == 0.1


def test_max_bid_stays_a_deal_at_the_new_cutoff():
    cmp = value.comps(sold("psa", "2", 100), TODAY)
    v = value.assess(listing(usd=50, ship=0, cap=100, auction=1), W, cmp, [], {}, 39.99, 6)
    assert v.max_bid == 92
    at_bid = value.assess(listing(usd=v.max_bid, cap=100), W, cmp, [], {}, 39.99, 6)
    assert at_bid.is_deal
    raw = value.comps(sold("raw", "2", 50), TODAY)
    v = value.assess(listing(kind="raw", usd=10, cap=60, auction=1), W, raw, [], {}, 39.99, 6)
    assert v.max_bid == 46


def test_max_bid_never_rounds_past_the_cutoff():
    cmp = value.comps(sold("psa", "2", 139.25), TODAY)
    v = value.assess(listing(usd=50, cap=1000, auction=1), W, cmp, [], {}, 39.99, 6)
    assert v.max_bid == 128
    assert value.assess(listing(usd=v.max_bid, cap=1000), W, cmp, [], {}, 39.99, 6).is_deal


def test_infinite_ceiling_gives_no_bid_rather_than_crashing():
    v = value.assess(listing(usd=50, cap=float("inf"), auction=1), W, {}, [], {}, 39.99, 6)
    assert v.max_bid is None


def test_review_bid_avoids_common_endings_even_in_a_tight_range():
    assert set(value.COMMON_ENDINGS) == {n for n in range(100) if n % 5 == 0 or n in (1, 99)}
    assert value.review_bid(35.01, 33.99, 1) is None
    assert value.review_bid(35.02, 33.99, 1) == 35.02
    assert value.review_bid(35.00, 34.98, 0) == 34.98


def test_snipe_bid_skips_round_amounts_and_stays_under_the_limit():
    assert value.snipe_bid(103.00) == 102.98  # .00 and .99 are where other bidders sit
    assert value.snipe_bid(102.87) == 102.87
    assert value.snipe_bid(50.05) == 50.04
    assert value.snipe_bid(10.01) == 9.98
    assert value.snipe_bid(77.23) == 77.23
    assert value.snipe_bid(0.0) is None and value.snipe_bid(float("inf")) is None
    for limit in (1.07, 33.3, 250.1, 999.999):  # never above the limit, never a skipped ending
        got = value.snipe_bid(limit)
        c = round(got * 100) % 100
        assert got <= limit and c % 5 and c not in (1, 99)


def test_snipe_bid_is_none_below_the_next_minimum_bid():
    assert value.snipe_bid(102.98, current=100.0) == 102.98  # 100 + 2.50 is 102.50
    assert value.snipe_bid(102.40, current=100.0) is None
    assert value.snipe_bid(102.50, current=100.0) is None  # steps down to 102.48: under the minimum
    assert value.snipe_bid(20.04, current=20.04, bids=0) == 20.04
    assert value.snipe_bid(20.04, current=20.04, bids=1) is None
    assert [value.increment(x) for x in (0.5, 3, 30, 120, 300, 600, 1500, 3000, 6000)] == [
        0.05, 0.25, 1, 2.5, 5, 10, 25, 50, 100,
    ]  # fmt: skip


NOW = dt.datetime(2026, 11, 10, 12, 0)


def auction(usd, bids="3 bids", hours=30, **kw):
    ends = (NOW + dt.timedelta(hours=hours)).isoformat(timespec="minutes")
    return {**listing(usd=usd, auction=1, **kw), "bids": bids, "ends": ends}


def test_early_low_bid_is_not_a_deal_while_the_auction_runs():
    cmp = value.comps(sold("psa", "2", 700, 720, 740), TODAY)
    a = auction(33, ship=0, cap=200)  # $33 now, but these finish near $720
    v = value.assess(a, W, cmp, [], {}, 39.99, 6, now=NOW)
    assert not v.is_deal and v.expected == 720 and v.rating == "great"
    assert "Expected finish $720" in v.advice and "bid up to" in v.advice
    # At a fixed price or once the auction is over, the low price qualifies on its own.
    assert value.assess({**a, "auction": 0}, W, cmp, [], {}, 39.99, 6, now=NOW).is_deal
    done = auction(33, hours=-1, cap=200)
    assert value.assess(done, W, cmp, [], {}, 39.99, 6, now=NOW).is_deal


def test_auction_without_comps_is_a_deal_only_in_its_final_hour():
    early = value.assess(auction(10, hours=30, cap=200), W, {}, [], {}, 39.99, 6, now=NOW)
    assert early.rating == "unknown" and not early.is_deal
    last = value.assess(auction(10, hours=0.5, cap=200), W, {}, [], {}, 39.99, 6, now=NOW)
    assert last.is_deal
    assert early.expected is None and last.expected is None


def test_max_bid_is_under_ceiling_and_95_percent_of_the_median_less_delivery():
    cmp = value.comps(sold("psa", "2", 500), TODAY)
    # ceiling 470, 0.92 x 500 = 460 -> the 460 limit, less $10 delivery
    v = value.assess(auction(100, ship=10, cap=470), W, cmp, [], {}, 39.99, 6, now=NOW)
    assert v.max_bid == 450 and v.snipe == 449.98
    assert "92% of the PSA 10 sold median $500" in v.limit_why and "$10.00 delivery" in v.limit_why
    # a ceiling lower than that wins
    v = value.assess(auction(100, ship=0, cap=300), W, cmp, [], {}, 39.99, 6, now=NOW)
    assert v.snipe == 299.98 and "your ceiling of $300" in v.limit_why


def test_limit_below_the_next_bid_gives_no_max_bid():
    cmp = value.comps(sold("psa", "2", 100), TODAY)
    v = value.assess(auction(95, cap=100), W, cmp, [], {}, 39.99, 6, now=NOW)  # limit 92 < bid 95
    assert v.snipe is None and v.max_bid is None
    assert "below the next minimum bid" in v.advice


def test_good_current_bid_cannot_make_an_unbiddable_auction_a_deal():
    cmp = value.comps(sold("psa", "2", 100), TODAY)
    v = value.assess(auction(91, cap=100), W, cmp, [], {}, 39.99, 6, now=NOW)
    assert v.rating == "good" and v.snipe is None  # next bid $92, max snipe $91.98
    assert not v.is_deal


def test_a_raw_auction_past_its_limit_is_no_deal_however_well_grading_pays():
    slabs = sold("psa", "2", 300)
    for rows, hours in ((slabs + sold("raw", "2", 95), 30), (slabs, 0.5)):
        cmp, rates = value.comps(rows, TODAY), {"FMA": 0.77}
        over = auction(99, cap=100, hours=hours, kind="raw")  # next bid $100, max snipe $99.98
        v = value.assess(over, W, cmp, [], rates, 39.99, 6, now=NOW)
        assert v.snipe is None and "already below the next minimum bid" in v.advice
        assert not v.is_deal, hours
        under = auction(90, cap=100, hours=hours, kind="raw")
        v = value.assess(under, W, cmp, [], rates, 39.99, 6, now=NOW)
        assert v.snipe == 99.98 and v.is_deal, hours
        # Once it has ended, or at a fixed price, there is no next bid to make.
        fixed = {**over, "auction": 0}
        assert value.assess(fixed, W, cmp, [], rates, 39.99, 6, now=NOW).is_deal


def test_a_bid_at_the_median_does_not_claim_there_are_no_comps():
    cmp = value.comps(sold("psa", "2", 100), TODAY)
    v = value.assess(auction(100, cap=300), W, cmp, [], {}, 39.99, 6, now=NOW)
    assert "already at the $100 sold median" in v.advice
    above = value.assess(auction(105, ship=5), W, cmp, [], {}, 39.99, 6, now=NOW)
    assert above.rating == "high" and above.expected == 105
    assert "above the $100 sold median" in above.advice


def test_running_auction_that_usually_sells_within_the_ceiling_is_a_snipe_deal():
    cmp = value.comps(sold("psa", "2", 700, 720, 740), TODAY)
    v = value.assess(auction(300, cap=1000), W, cmp, [], {}, 39.99, 6, now=NOW)
    assert v.is_deal and v.snipeable and v.snipe == 662.39  # 0.92 x 720 = 662.40
    assert "Expected finish $720" in v.advice and "bid up to $662.39" in v.advice
    # already bid past the limit: nothing left to snipe
    gone = value.assess(auction(690, cap=1000), W, cmp, [], {}, 39.99, 6, now=NOW)
    assert not gone.is_deal


def test_an_auction_over_the_ceiling_at_its_median_is_a_snipe_when_the_bid_reaches_a_past_sale():
    cmp = value.comps(sold("psa", "2", 180, 300, 350), TODAY)
    v = value.assess(auction(17, ship=0, cap=290), W, cmp, [], {}, 39.99, 6, now=NOW)
    assert v.is_deal and v.snipeable and v.snipe == 275.98  # 0.92 x 300 = 276: the ceiling is spare
    # a ceiling that lowers the bid still reaches the $180 sale
    mid = value.assess(auction(17, ship=0, cap=250), W, cmp, [], {}, 39.99, 6, now=NOW)
    assert mid.is_deal and mid.snipe == 249.98
    # a ceiling equal to the market limit does not lower the bid
    tie = value.comps(sold("psa", "2", 240, 250, 260), TODAY)
    assert value.assess(auction(17, ship=0, cap=230), W, tie, [], {}, 39.99, 6, now=NOW).is_deal
    # a ceiling under every recent sale holds it
    low = value.assess(auction(17, ship=0, cap=150), W, cmp, [], {}, 39.99, 6, now=NOW)
    assert not low.is_deal


def test_a_raw_auction_worth_grading_keeps_the_grading_limit():
    cmp = value.comps(sold("raw", "2", 80) + sold("psa", "2", 1000), TODAY)
    v = value.assess(
        auction(100, ship=0, kind="raw", cap=300), W, cmp, [], {"FMA": 0.77}, 39.99, 6, now=NOW
    )
    assert v.snipe is not None and v.snipe > 200  # not held to 92% of the $80 raw median


def test_a_raw_auction_keeps_the_raw_market_limit_when_grading_does_not_pay():
    cmp = value.comps(sold("raw", "2", 100) + sold("psa", "2", 100), TODAY)
    v = value.assess(
        auction(25, ship=0, kind="raw", cap=150), W, cmp, [], {"FMA": 0.77}, 39.99, 6, now=NOW
    )
    assert v.snipe == 91.98 and v.is_deal


def test_forecast_excludes_delivery_but_the_ceiling_includes_it():
    cmp = value.comps(sold("psa", "2", 100), TODAY)
    v = value.assess(auction(10, ship=30, cap=110), W, cmp, [], {}, 39.99, 6, now=NOW)
    assert v.expected == 100 and v.snipe == 61.98  # 0.92 x 100, less the $30 delivery
    assert (
        v.is_deal
    )  # the finish is over the ceiling, but the max bid is the market's, not the ceiling's


def test_raw_grading_still_uses_the_expected_cost_with_delivery():
    cmp = value.comps(sold("raw", "2", 100), TODAY)
    a = auction(20, ship=10, kind="raw", cap=200)
    v = value.assess(a, W, cmp, [], {"FMA": 0.5}, 40, 6, now=NOW)
    assert v.rating == "great" and v.expected == 100
    assert v.grade_cost == (100 + 10 + 40 + 6) / 0.5


def test_typed_psa_pop_sets_the_gem_rate_and_band():
    w = {"set": "FIN", "psa_pop": {"gems": 1, "total": 27}}
    assert value.card_pop(w, "-", []) == (1, 27)
    rate, src = value.gem_rate(w, "-", [], {"FIN": 0.6})
    assert round(rate, 3) == 0.037 and "1/27" in src
    assert value.Verdict("good", "", "", gem=rate).gem_band == "low"
    assert value.Verdict("good", "", "", gem=0.3).gem_band == "mid"
    assert value.Verdict("good", "", "", gem=0.5).gem_band == "high"
    assert value.Verdict("good", "", "").gem_band == ""


def test_pop_line_says_pop_gem_rate_and_what_prices_use():
    ring = {"set": "HOB", "psa_pop": {"gems": 0, "total": 8}}
    assert value.pop_line(ring, [], {}) == (
        "PSA pop 0/8, 0% gem rate (too few graded to price on)."
    )
    assert "prices use the HOB set average" in value.pop_line(ring, [], {"HOB": 0.5})
    assert value.pop_line({"set": "FIN", "psa_pop": {"gems": 1, "total": 27}}, [], {}) == (
        "PSA pop 1/27, 4% gem rate."
    )
    rows = [
        {"descr": "Edward 1 Star", "gems": 9, "total": 10},
        {"descr": "Edward 2 Star", "gems": 1, "total": 2},
    ]
    line = value.pop_line({"set": "FMA"}, rows, {"FMA": 0.77})
    assert line.startswith("1 star: PSA pop 9/10, 90% gem rate; 2 star: PSA pop 1/2")
    mixed = [{"descr": "Edward Promo", "gems": 3, "total": 5}, *rows[:1]]
    assert value.pop_line({"set": "FMA"}, mixed, {}).startswith("No star: PSA pop 3/5")
    assert value.pop_line({"set": "FMA"}, [], {"FMA": 0.77}) == (
        "No PSA pop for this card; the FMA set gem rate is 77%."
    )
    assert value.pop_line({"set": "HOB"}, [], {}) == "No PSA pop or gem rate for this card yet."


def test_a_running_auction_is_never_a_steal_on_its_opening_bid():
    assert value.Verdict("great", "", "", total=30, median=100).steal
    assert not value.Verdict("great", "", "", total=30, median=100, expected=100).steal
    assert not value.Verdict("great", "", "", total=50, median=100).steal


def test_a_lower_grade_slab_is_named_and_judged_on_its_own_grades_sales():
    cmp = value.comps(sold("psa", "2", 400, 420) + sold("psa", "g9", 100, 110, 120), TODAY)
    v = value.assess({**listing(usd=90), "star": "g9"}, W, cmp, [], {}, 39.99, 6)
    assert "PSA 9 $90" in v.headline and "PSA 10" not in v.headline and "★" not in v.headline
    assert v.median == 110 and any("PSA 9 sold median $110" in r for r in v.reasons)
    none = value.assess({**listing(usd=90), "star": "g8"}, W, cmp, [], {}, 39.99, 6)
    assert none.median is None and any("No PSA 8 sales" in r for r in none.reasons)
