"""The queue previews one auction at a time and only submits an explicit decision."""

from urllib.parse import urlsplit

import pytest
import test_snipes
from sleeper import config, snipes, snipes_web

ITEM = test_snipes.ITEM
PATH = test_snipes.PATH
URL = test_snipes.URL
env = test_snipes.env


def test_gateway_approval_requires_deliberate_opt_in(monkeypatch):
    monkeypatch.setenv("SLEEPER_SNIPE_APPROVAL_KEY", test_snipes.KEY)
    monkeypatch.setenv("SLEEPER_SNIPES", "1")
    assert not config.Snipes().enabled
    monkeypatch.setenv("SLEEPER_SNIPES", "gateway")
    assert config.Snipes().enabled
    monkeypatch.delenv("SLEEPER_SNIPE_APPROVAL_KEY")
    assert config.Snipes().enabled


def test_queue_refusals_stay_in_the_queue(env):
    data = {"ticket": env.q()["ticket"], "decision": "approve", "bid": "9.50"}
    headers = {"Origin": URL}
    page = env.client.post(PATH + "?p=1", headers=headers, data=data)
    assert page.status_code == 409 and "Action refused" in page.text
    assert 'value="9.50"' in page.text and "Cancel" in page.text and "PSA 10 auction" in page.text
    stale = dict(data, decision="skip", ticket="old")
    failed = env.client.post(PATH + "?p=1", headers=headers, data=stale)
    assert failed.status_code == 409 and 'name="bid"' not in failed.text
    data["bid"] = "30.10"
    encoded = PATH.replace("snipes", "%73nipes")
    assert env.client.post(encoded, headers=headers, data=data).status_code == 403
    assert env.client.post("/api/v1" + encoded, headers=headers, json=data).status_code == 403
    assert not env.calls and env.q()["state"] == "review"


def test_queue_photos_and_review(env):
    env.db.run("UPDATE listings SET pic='slab.jpg'")
    page = env.client.get("/snipes")
    assert "no-store" in page.headers["cache-control"]
    assert 'src="/img/slab.jpg"' in page.text and "s-l1600.jpg" in page.text
    assert 'name="bid"' not in page.text and 'name="key"' not in page.text
    (auction,) = env.client.get("/api/v1/watchlist").json()["snipes"]
    review = env.client.get("/api/v1" + PATH).json()
    assert auction["image"] == review["image"] == "/img/slab.jpg"
    assert auction["image_full"] == review["image_full"]
    assert review["minimum_bid"] == 12.50 and review["maximum_bid"] == 35
    assert auction["next_bid"] is None and review["next_bid"] is None
    assert review["common_endings"] == list(snipes.value.COMMON_ENDINGS)
    assert all(isinstance(n, int) and 0 <= n <= 99 for n in review["common_endings"])
    assert not env.calls


def test_pending_bid_refresh_leaves_open_editor_alone(env):
    env.db.run(
        """INSERT INTO snipes SELECT '123456789013',2,title,?,bid,delivery,median,
               sales,ends,revision,'other','checking',1,updated,0,NULL,'',NULL FROM snipes""",
        snipes.printing(env.w | {"who": "Another"}),
    )
    listing = env.client.get("/snipes")
    assert "location.reload()" in listing.text
    editor = env.client.get(f"/snipes?review={ITEM}")
    assert "location.reload()" not in editor.text
    nonce = editor.headers["content-security-policy"].split("'nonce-")[1].split("'")[0]
    assert f'<script nonce="{nonce}">' in editor.text
    assert nonce not in listing.headers["content-security-policy"]


def test_dismiss_only_the_reviewed_ticket(env, monkeypatch):
    monkeypatch.setattr(snipes_web, "PER_PAGE", 1)
    env.db.run("""INSERT INTO snipes SELECT '123456789013',2,title,printing,bid,delivery,median,
               sales,ends,revision,'other','uncertain',1,updated,0,NULL,'',NULL FROM snipes""")
    assert "Skip auction" not in env.client.get("/snipes?review=123456789013").text
    assert 'name="bid"' not in env.client.get(f"/snipes?review={ITEM}").text
    page = env.client.get("/snipes?p=2").text
    assert "Skip auction" in page and f'action="{PATH}?p=1"' in page
    data = {"decision": "skip", "ticket": env.q()["ticket"]}
    assert env.client.post(PATH, data=data).status_code == 403
    assert env.post("skip", ticket="other").status_code == 409
    assert env.q()["state"] == "review"
    result = env.client.post(PATH + "?p=1", data=data, headers={"Origin": URL})
    assert result.url.path == "/snipes" and "Next page" not in result.text
    assert PATH not in result.text and "123456789013" in result.text
    env.run()
    assert env.q()["state"] == "skipped" and not env.calls
    assert env.client.get("/api/v1" + PATH).json()["reserved"] == 38.98


def test_changed_auction_cannot_be_approved_from_the_queue(env):
    env.db.run("UPDATE listings SET active=0")
    page = env.client.get(f"/snipes?review={ITEM}").text
    assert "inactive" in page and "Skip auction" in page and 'name="bid"' not in page
    assert env.post().status_code == 409
    assert env.post("skip").headers["location"] == "/snipes" and not env.calls
    assert "No snipes to show" in env.client.get("/snipes").text


@pytest.mark.usefixtures("require_chromium")
@pytest.mark.parametrize(
    "action,expected",
    [("suggestion", 3398), ("custom", 2401), ("steps", 3502), ("dismiss", 0), ("no-js", 3398)],
)
def test_queue_in_chromium(env, action, expected):
    """Intercept every request and send only Sleeper requests to the local test app."""
    from playwright.sync_api import sync_playwright

    redirects = []

    def serve(route):
        req = route.request
        url = urlsplit(req.url)
        if url.hostname != "sleeper.example":
            route.abort()
            return
        response = env.client.request(
            req.method,
            req.url,
            headers=req.all_headers(),
            content=req.post_data_buffer,
            follow_redirects=False,
        )
        # Chromium can follow a redirect outside Playwright's interception. Keep it offline.
        if response.status_code == 303:
            redirects.append(response.headers["location"])
            response = env.client.get(redirects[-1])
        route.fulfill(
            status=response.status_code, headers=dict(response.headers), body=response.content
        )

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(
            offline=True,
            java_script_enabled=action != "no-js",
            viewport={"width": 375, "height": 750},
        )
        page.route("**/*", serve)
        page.goto(URL + "/snipes")
        if action == "dismiss":
            page.get_by_role("button", name="Skip auction").click()
            page.get_by_text("No snipes to show").wait_for()
            assert not env.calls
        else:
            page.get_by_role("link", name="Review bid", exact=True).click()
            amount = page.get_by_label("Gixen max bid (USD)")
            assert amount.input_value() == "33.98" and not env.calls
            assert not page.locator('[name="key"]').count()
            if action == "no-js":
                assert page.locator("#bid-steps").is_hidden()
            if action == "custom":
                amount.fill("24.01")
                assert page.locator("#total").inner_text() == "$29.01 with delivery"
            if action == "steps":
                amount.evaluate("input => { input.value = '31.00' }")
                page.get_by_role("button", name="Approve bid of $33.98").click()
                assert page.get_by_role("button", name="Approve bid of $31.00").is_visible()
                assert not redirects and not env.calls
                amount.fill("33.98")
                up = page.get_by_role("button", name="+1% Increase bid")
                down = page.get_by_role("button", name="−1% Decrease bid")
                for value in ("34.32", "34.66", "35.02", "35.37"):
                    up.click()
                    assert amount.input_value() == value
                down.click()
                assert amount.input_value() == "35.02"
                assert (
                    page.locator("#total").inner_text()
                    == "$40.02 with delivery, above the market limit"
                )
                assert page.get_by_role("button", name="Approve bid of $35.02").is_visible()
                assert not redirects and not env.calls
            page.get_by_role("button", name="Approve bid").click()
            page.get_by_text("Scheduled on Gixen").wait_for()
            assert env.calls == [(ITEM, expected)]
            assert not page.get_by_role("button", name="Skip auction").count()
        assert redirects == ["/snipes"]
        browser.close()


def test_queue_search_reads_every_page_and_keeps_the_search(env, monkeypatch):
    monkeypatch.setattr(snipes_web, "PER_PAGE", 1)
    env.db.run(
        """INSERT INTO snipes SELECT '123456789013',2,'Pokémon Óld Pike',printing,bid,delivery,
               median,sales,ends,revision,'other','closed',1,updated,0,NULL,'',NULL FROM snipes"""
    )
    first = env.client.get("/snipes").text
    assert PATH in first and "123456789013" not in first and 'data-live="reserved results"' in first
    found = env.client.get("/snipes?q=POKEMON%20old%20released").text  # its state is a word too
    assert "123456789013" in found and PATH not in found
    assert "123456789013" not in env.client.get("/snipes?q=pokemon%20approval").text
    none = env.client.get("/snipes?q=zzz").text
    assert "Nothing matches “zzz”" in none and 'id="results"' in none
    # an open bid editor keeps what is typed in it: no swap, and its links keep the search
    editor = env.client.get(f"/snipes?q=approval&review={ITEM}").text
    assert 'name="bid"' in editor and "data-live" not in editor
    assert (
        editor.count(f'action="{PATH}?p=1&amp;q=approval"') == 2
    )  # Dismiss, and the bid's own form
    data = {"decision": "skip", "ticket": env.q()["ticket"]}
    result = env.client.post(PATH + "?p=1&q=approval", data=data, headers={"Origin": URL})
    assert result.url.query == b"q=approval" and "Nothing matches" in result.text
    # a page whose last row went is not left empty
    assert env.client.get("/snipes?q=pike&p=3").url.query == b"q=pike"
    # a bid still being placed is kept fresh even where the search leaves it out
    assert "location.reload()" not in env.client.get("/snipes?q=zzz").text
    env.db.run("UPDATE snipes SET state='sending', updated=unixepoch() WHERE item_id=?", ITEM)
    assert "location.reload()" in env.client.get("/snipes?q=zzz").text
    assert env.client.get(PATH).headers["Refresh"] == "5"


@pytest.mark.usefixtures("require_chromium")
def test_a_bid_being_placed_does_not_drop_the_search(env):
    from playwright.sync_api import sync_playwright

    env.db.run(
        """INSERT INTO snipes SELECT '123456789013',2,'Old Pike',printing,bid,delivery,
               median,sales,ends,revision,'other','sending',1,unixepoch(),0,NULL,'',NULL FROM snipes"""
    )

    reads = []

    def serve(route):
        url = urlsplit(route.request.url)
        if url.hostname != "sleeper.example":
            route.abort()
            return
        if route.request.resource_type in ("document", "fetch"):
            reads.append(url._replace(scheme="", netloc="").geturl())
        got = env.client.get(route.request.url)
        route.fulfill(status=got.status_code, headers=dict(got.headers), body=got.content)

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(offline=True)
        page.route("**/*", serve)
        page.clock.install()
        page.goto(URL + "/snipes")
        box = page.get_by_role("searchbox")
        box.press_sequentially("pike")
        page.clock.run_for(1000)
        page.wait_for_url("**/snipes?q=pike")
        page.clock.run_for(12000)  # still in the box: nothing is read under the typing
        assert reads == ["/snipes", "/snipes?q=pike"] and box.input_value() == "pike"
        box.blur()
        with page.expect_navigation():
            page.clock.run_for(6000)
        assert page.url.endswith("/snipes?q=pike")
        assert page.get_by_role("searchbox").input_value() == "pike"
        assert page.locator("#results tbody tr").count() == 1
        # a link pressed just before the reload is due is not cut off by it
        seen = len(reads)
        page.evaluate("dispatchEvent(new Event('beforeunload'))")
        page.clock.run_for(12000)
        assert len(reads) == seen
        browser.close()
