"""Browse API client against a fake HTTP layer: rows must read like the website's search cards."""

import datetime as dt
import json
import urllib.parse

from sleeper import config, match, sweep
from sleeper.ebay_api import BrowseAPI, row, split_query, time_left

NOW = dt.datetime(2026, 11, 5, 12, 0, tzinfo=dt.timezone.utc)


def item(n, title, **kw):
    out = {
        "itemId": f"v1|{n}|0",
        "legacyItemId": str(n),
        "title": title,
        "price": {"value": "25.00", "currency": "USD"},
        "buyingOptions": ["FIXED_PRICE"],
        "shippingOptions": [{"shippingCost": {"value": "4.50", "currency": "USD"}}],
        "itemLocation": {"country": "US"},
        "image": {"imageUrl": f"https://i.ebayimg.com/images/g/{n}/s-l225.jpg"},
    }
    out.update(kw)
    return out


class FakeHTTP:
    def __init__(self, pages, statuses=None):
        self.pages, self.statuses, self.calls = pages, list(statuses or []), []

    def __call__(self, req):
        url = req.full_url
        self.calls.append(req)
        if "oauth2/token" in url:
            return 200, json.dumps({"access_token": "tok", "expires_in": 7200}).encode()
        if self.statuses:
            return self.statuses.pop(0), b"{}"
        if "get_item_by_legacy_id" in url:
            return (
                200,
                json.dumps(
                    {
                        "image": {"imageUrl": "https://i.ebayimg.com/images/g/a/s-l500.jpg"},
                        "additionalImages": [
                            {"imageUrl": "https://i.ebayimg.com/images/g/b/s-l500.jpg"},
                            {"imageUrl": "https://i.ebayimg.com/images/g/a/s-l500.jpg"},
                        ],
                    }
                ).encode(),
            )
        offset = int(dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))["offset"])
        return 200, json.dumps(self.pages[offset // 200]).encode()


def api(http):
    return BrowseAPI("id", "secret", pause=0, fetch=http)


def test_split_query_moves_exclusions_out():
    q, drop = split_query("union arena sr aki -psa -bgs -cgc -tag")
    assert q == "union arena sr aki"
    assert drop == ["psa", "bgs", "cgc", "tag"]
    q, drop = split_query('card psa 10 -"first edition" -jp')
    assert q == "card psa 10" and drop == ["first edition", "jp"]
    q, drop = split_query("cloud psa 10 -(lot, bundle) (sr,sec)")
    assert q == "cloud psa 10 (sr,sec)" and drop == ["lot", "bundle"]


def test_row_reads_like_a_search_card():
    end = (NOW + dt.timedelta(days=1, hours=4, minutes=5)).isoformat()
    r = row(
        item(
            7,
            "Aki SR 2 star",
            buyingOptions=["AUCTION", "BEST_OFFER"],
            currentBidPrice={"value": "12.00", "currency": "USD"},
            bidCount=3,
            itemEndDate=end,
            itemLocation={"country": "JP"},
        ),
        NOW,
    )
    assert r is not None
    assert r["id"] == "7" and r["price"] == "$12.00"
    assert match.shipping(r["text"]) == 4.5
    assert match.terms(r) == (4.5, "3 bids", "1d 4h left", None)
    assert "3 bids" in r["text"] and "1d 4h left" in r["text"] and "or Best Offer" in r["text"]
    want_end = dt.datetime.fromisoformat(end).astimezone().replace(tzinfo=None)
    assert r["ends"] == want_end.isoformat(timespec="minutes")
    assert match.FOREIGN_SELLER.search(r["text"])  # a Japanese seller is dropped as on the site


def test_row_free_delivery_and_missing_price():
    free = item(8, "x", shippingOptions=[{"shippingCost": {"value": "0.00"}}])
    got = row(free)
    assert got is not None
    assert match.shipping(got["text"]) == 0.0
    assert row(item(9, "x", price=None)) is None


def test_row_has_its_terms_as_fields():
    fixed = row(item(8, "Aki SR free shipping"))
    assert fixed is not None and match.terms(fixed) == (4.5, "", "", None)
    unknown = row(item(9, "Aki SR", shippingOptions=[]))
    assert unknown is not None and match.terms(unknown) == (None, "", "", None)


def test_time_left_wording():
    assert time_left((NOW + dt.timedelta(minutes=95)).isoformat(), NOW) == "1h 35m left"
    assert time_left((NOW - dt.timedelta(minutes=1)).isoformat(), NOW) == ""


def test_api_countdowns_stop_at_the_card_limit():
    limit = NOW + match.MAX_LEFT
    assert time_left(limit.isoformat(), NOW) == "30d 0h left"
    later = (limit + dt.timedelta(seconds=1)).isoformat()
    auction = item(8, "Card PSA 10", buyingOptions=["AUCTION"], itemEndDate=later)
    got = row(auction, NOW)
    assert got is not None and "left" not in got["text"]
    assert match.terms(got)[2] == ""
    assert got["ends"]  # still keep the exact end separately


def test_search_pages_filters_and_sends_location():
    pages = [
        {"total": 250, "itemSummaries": [item(i, f"Aki SR {i}") for i in range(200)]},
        {"total": 250, "itemSummaries": [item(500, "Aki SR PSA 10"), item(501, "Aki SR raw")]},
    ]
    http = FakeHTTP(pages)
    rows = api(http).search(match.search_url("union arena aki -psa"))
    assert len(rows) == 201  # the PSA title is dropped by the -psa exclusion
    search = [c for c in http.calls if "item_summary" in c.full_url]
    assert len(search) == 2
    assert "zip%3D97035" in search[0].get_header("X-ebay-c-enduserctx")
    assert "-psa" not in search[0].full_url
    assert "AUCTION" in urllib.parse.unquote(search[0].full_url)


def test_raw_condition_is_filtered_by_ebay_even_when_the_title_omits_it():
    http = FakeHTTP([{"total": 0}])
    want = {"_id": 1, "q": "Avatar Destiny", "rawq": "Avatar Destiny"}
    sweep.collect(api(http), want, set(), {}, "2026-12-31", False)
    psa, raw = [
        dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(c.full_url).query))
        for c in http.calls
        if "item_summary" in c.full_url
    ]
    assert "aspect_filter" not in psa and "category_ids" not in psa
    assert raw["category_ids"] == "183454"
    assert raw["aspect_filter"] == "categoryId:183454,Card Condition:{Near Mint or Better}"


def test_a_failed_later_page_fails_the_search():
    pages = [{"total": 250, "itemSummaries": [item(i, f"Aki SR {i}") for i in range(200)]}]

    class SecondPageDown(FakeHTTP):
        def __call__(self, req):
            if "offset=200" in req.full_url:
                return 503, b"{}"
            return super().__call__(req)

    assert api(SecondPageDown(pages)).search(match.search_url("aki")) is None
    assert api(FakeHTTP([], statuses=[404])).search(match.search_url("aki")) is None


def test_row_cap_counts_rows_left_after_exclusions():
    lots = {"total": 1000, "itemSummaries": [item(i, f"Cloud lot {i}") for i in range(200)]}
    keep = {"total": 1000, "itemSummaries": [item(900 + i, f"Cloud {i}") for i in range(200)]}
    rows = api(FakeHTTP([lots, lots, keep, {"total": 1000}])).search(match.search_url("cloud -lot"))
    assert len(rows) == 200 and rows[0]["id"] == "900"


def test_sold_search_is_empty_without_a_call():
    http = FakeHTTP([])
    assert api(http).search(match.search_url("aki", sold=True)) == []
    assert not http.calls


def test_retries_then_gives_up():
    http = FakeHTTP([{"total": 0, "itemSummaries": []}], statuses=[500, 429])
    assert api(http).search(match.search_url("aki")) == []
    assert api(FakeHTTP([], statuses=[500] * 4)).search(match.search_url("aki")) is None


def test_item_photos_full_size_and_unique():
    assert api(FakeHTTP([])).item_photos("7") == [
        "https://i.ebayimg.com/images/g/a/s-l1600.jpg",
        "https://i.ebayimg.com/images/g/b/s-l1600.jpg",
    ]


def test_keyset_switches_the_sweep_to_the_api(tmp_path, monkeypatch):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    monkeypatch.delenv("EBAY_CLIENT_ID", raising=False)
    monkeypatch.delenv("EBAY_CLIENT_SECRET", raising=False)
    assert not isinstance(sweep.default_source(config.load()), BrowseAPI)
    monkeypatch.setenv("EBAY_CLIENT_ID", "id")
    monkeypatch.setenv("EBAY_CLIENT_SECRET", "secret")
    assert isinstance(sweep.default_source(config.load()), BrowseAPI)


def test_incomplete_or_bad_searches_fail():
    lots = {"total": 5000, "itemSummaries": [item(i, f"Cloud lot {i}") for i in range(200)]}
    assert api(FakeHTTP([lots] * 10)).search(match.search_url("cloud -lot")) is None
    assert api(FakeHTTP([])).search(match.search_url("x" * 120)) is None
    assert api(FakeHTTP([])).search(match.search_url("-psa -bgs")) is None
    bad = FakeHTTP([{"total": 0, "itemSummaries": []}])
    real = bad.__call__
    bad_json = iter([b"not json"])

    def flaky(req):
        if "item_summary" in req.full_url and (body := next(bad_json, None)):
            return 200, body
        return real(req)

    assert api(flaky).search(match.search_url("aki")) == []


def test_row_keeps_the_listings_own_currency():
    assert row(item(1, "x"))["cur"] == "USD"
    cad = {
        "value": "66.00",
        "currency": "USD",
        "convertedFromValue": "90.00",
        "convertedFromCurrency": "CAD",
    }
    auction = item(2, "x", buyingOptions=["AUCTION"], currentBidPrice=cad, bidCount=1)
    assert row(auction)["cur"] == "CAD"


def test_a_reached_daily_limit_stops_every_later_call():
    """eBay answers 429 with errorId 2001 until the limit resets: one try, then no calls at all."""
    limit = json.dumps({"errors": [{"errorId": 2001, "message": "Too many requests."}]}).encode()
    calls = []

    def http(req):
        calls.append(req.full_url)
        if "oauth2/token" in req.full_url:
            return 200, json.dumps({"access_token": "tok", "expires_in": 7200}).encode()
        return 429, limit

    b = api(http)
    assert b.search("https://www.ebay.com/sch/i.html?_nkw=quillfern") is None
    assert b.search("https://www.ebay.com/sch/i.html?_nkw=brassle") is None and b.item("1") is None
    assert len(calls) == 2  # the token and the one refused search

    busy = FakeHTTP([{"itemSummaries": []}], statuses=[429])  # a 429 that says nothing is retried
    assert api(busy).search("https://www.ebay.com/sch/i.html?_nkw=quillfern") == []


def test_row_lists_every_photo_at_ebays_largest():
    extra = [{"imageUrl": f"https://i.ebayimg.com/images/g/{x}/s-l225.jpg"} for x in "a"]
    extra.append({"imageUrl": "https://i.ebayimg.com/images/g/b/225x225.jpg"})  # a GalleryPlus one
    r = row(item(7, "Aki SR", additionalImages=extra + [extra[0]]), NOW)
    assert r is not None and json.loads(r["gallery"]) == [
        "https://i.ebayimg.com/images/g/7/s-l1600.jpg",
        "https://i.ebayimg.com/images/g/a/s-l1600.jpg",
        "https://i.ebayimg.com/images/g/b/s-l1600.jpg",
    ]


def test_an_unreadable_summary_keeps_the_shared_search_partial(caplog):
    broken = item(3, "Card PSA 10", buyingOptions=["AUCTION"], bidCount="unknown")
    good = item(4, "Card PSA 10")
    http = FakeHTTP([{"total": 2, "itemSummaries": [broken, good]}])
    source, cache = api(http), {}
    for wid in (1, 2):
        want = {"_id": wid, "who": "Card", "q": "card psa 10"}
        found, _, ok, failed = sweep.collect(source, want, set(), {}, "2026-01-01", False, cache)
        assert [r["item_id"] for r in found] == ["4"]
        assert not ok and failed == ["psa"]
    assert len([c for c in http.calls if "item_summary" in c.full_url]) == 1
    assert "listing 3 skipped: not readable (ValueError)" in caplog.text
    assert broken["title"] not in caplog.text


def test_a_partial_page_can_have_no_usable_rows():
    want = {"_id": 1, "who": "Card", "q": "card psa 10"}
    for summary in (
        item(5, "Card PSA 10", price=None),
        item(6, "Card PSA 10", price={"value": "25", "currency": None}),
        item(7, "Card PSA 10", image=None, thumbnailImages=[{"imageUrl": None}]),
    ):
        source = api(FakeHTTP([{"total": 1, "itemSummaries": [summary]}]))
        found, _, ok, failed = sweep.collect(source, want, set(), {}, "2026-01-01", False)
        assert not found and not ok and failed == ["psa"]
    source = api(FakeHTTP([{"total": 0, "itemSummaries": []}]))
    found, _, ok, failed = sweep.collect(source, want, set(), {}, "2026-01-01", False)
    assert not found and ok == ["psa"] and not failed
