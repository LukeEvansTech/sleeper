"""eBay's Browse API as a drop-in for the headless browser in ebay.py.

It takes the same search URLs and returns the same row shape (id, title, price, text, img), so the
sweep and the title filters in match.py work unchanged. The ``text`` field is rebuilt from the API's
structured fields in the wording the search cards use ("+$4.50 delivery", "3 bids", "1d 4h left",
"or Best Offer", "Located in Japan"), which is what match.keep reads. Delivery cost, bids and time
left are also fields of their own, which match.terms takes as they are.

Two gaps against the website: the Browse API has no sold-listings search (sold comps still arrive
through POST /api/sold), and its ``q`` has no ``-word`` exclusion, so excluded words are applied to
titles here instead.
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from .match import MAX_LEFT

log = logging.getLogger(__name__)

API = "https://api.ebay.com"
LIMIT_REACHED = 2001  # errorId of a 429 for the app's daily limit, which no retry outlasts
SCOPE = "https://api.ebay.com/oauth/api_scope"
PAGE = 200  # the Browse API's maximum page size
MAX_ROWS = 400
MAX_PAGES = 10
Q_MAX = 100  # longer q strings are truncated by eBay
# ISO codes for seller countries, in the words a search card uses (match.FOREIGN_SELLER reads them).
COUNTRIES = {
    "JP": "Japan",
    "HK": "Hong Kong",
    "CN": "China",
    "KR": "Korea",
    "TW": "Taiwan",
    "DE": "Germany",
    "FR": "France",
    "IT": "Italy",
    "ES": "Spain",
    "BE": "Belgium",
    "NL": "Netherlands",
    "AU": "Australia",
    "GB": "United Kingdom",
}

Fetch = Callable[[urllib.request.Request], tuple[int, bytes]]


def _fetch(req: urllib.request.Request) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:  # nosec B310 - fixed https host
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def error_ids(raw: bytes) -> set[int]:
    """The errorIds in an eBay error body (empty when it is not one)."""
    try:
        body = json.loads(raw)
        return {int(e["errorId"]) for e in body.get("errors", []) if "errorId" in e}
    except (ValueError, TypeError, KeyError, AttributeError):
        return set()


def split_query(q: str) -> tuple[str, list[str]]:
    """eBay website query -> (Browse API q, excluded words)."""
    keep, drop = [], []
    # A quoted phrase or a parenthesised (a,b) group is one term.
    for word in re.findall(r'-?"[^"]*"|-?\([^)]*\)|\S+', q):
        if word.startswith("-") and len(word) > 1:
            body = word[1:]
            parts = body[1:-1].split(",") if body.startswith("(") else [body]
            drop += [x.strip().strip('"').lower() for x in parts if x.strip().strip('"')]
        else:
            keep.append(word)
    return " ".join(keep).strip(), drop


def _money(amount: dict | None) -> float | None:
    try:
        return float(amount["value"]) if amount else None
    except (KeyError, TypeError, ValueError):
        return None


def time_left(end: str, now: dt.datetime | None = None) -> str:
    """'2d 4h left' / '3h 12m left' from an ISO end time, in the search card's wording."""
    try:
        at = dt.datetime.fromisoformat(end.replace("Z", "+00:00"))
    except ValueError:
        return ""
    remaining = at - (now or dt.datetime.now(dt.timezone.utc))
    secs = int(remaining.total_seconds())
    if secs <= 0 or remaining > MAX_LEFT:
        return ""
    d, rest = divmod(secs, 86400)
    h, m = rest // 3600, rest % 3600 // 60
    return f"{d}d {h}h left" if d else f"{h}h {m}m left"


def full_size(url: str) -> str:
    """The same listing photo can arrive at different resolutions."""
    return re.sub(r"/(?:s-l\d+|\d+x\d+)\.", "/s-l1600.", url)


def same_gallery(first: str, second: str) -> bool:
    """Browse can reorder the same secondary photos. The main image is checked separately."""
    return first == second or set(json.loads(first)) == set(json.loads(second))


def row(item: dict, now: dt.datetime | None = None) -> dict | None:
    """One itemSummary as a search-card row; None when it has no usable id or price."""
    item_id = item.get("legacyItemId") or (item.get("itemId", "").split("|") + ["", ""])[1]
    title = item.get("title", "")
    options = item.get("buyingOptions") or []
    usd = _money(item.get("currentBidPrice")) if "AUCTION" in options else None
    priced = item.get("currentBidPrice") if usd is not None else item.get("price")
    if usd is None:
        usd = _money(item.get("price"))
    if not item_id or not title or usd is None:
        return None
    bits = [title, f"${usd:,.2f}"]
    ship: dict = next(iter(item.get("shippingOptions") or []), {})
    cost = _money(ship.get("shippingCost"))
    if cost == 0:
        bits.append("Free delivery")
    elif cost is not None:
        bits.append(f"+${cost:,.2f} delivery")
    bids = left = ""
    if "AUCTION" in options:
        n = int(item.get("bidCount") or 0)
        bids = f"{n} bid" if n == 1 else f"{n} bids"
        bits.append(bids)
        left = time_left(item.get("itemEndDate", ""), now)
        if left:
            bits.append(left)
    if "BEST_OFFER" in options:
        bits.append("or Best Offer")
    country = (item.get("itemLocation") or {}).get("country", "")
    if country:
        bits.append(f"Located in {COUNTRIES.get(country, country)}")
    img = (item.get("image") or {}).get("imageUrl") or next(
        (i.get("imageUrl", "") for i in item.get("thumbnailImages") or []), ""
    )
    out = {
        "id": str(item_id),
        "title": title,
        "price": f"${usd:,.2f}",
        "text": " ".join(bits),
        "ship": None if cost is None else round(cost, 2),
        "bids": bids,
        "time_left": left,
        "img": img,
        # every photo in gallery order at eBay's largest: a search lists them all, at no extra call
        "gallery": json.dumps(
            list(
                dict.fromkeys(
                    full_size(u)
                    for u in [img]
                    + [i.get("imageUrl", "") for i in item.get("additionalImages") or []]
                    if u
                )
            )
        ),
        # The listing's own currency: eBay.com shows a Canadian auction in dollars converted from CAD.
        "cur": (priced or {}).get("convertedFromCurrency") or (priced or {}).get("currency", ""),
    }
    if "AUCTION" in options:
        try:  # the exact end, in the sweep's local clock like its other timestamps
            end = dt.datetime.fromisoformat(item.get("itemEndDate", "").replace("Z", "+00:00"))
            out["ends"] = end.astimezone().replace(tzinfo=None).isoformat(timespec="minutes")
        except ValueError:
            pass
    return out


class SearchRows(list[dict]):
    """Usable results, and whether the list is short of what eBay has."""

    partial = False  # a summary could not be read, even on an empty page
    cut = False  # it stops at the row limit with results left: neither failed nor complete

    def add_page(self, items: list[dict], excluded: re.Pattern | None) -> None:
        for item in items:
            try:
                r = row(item)
                if r is None:
                    raise ValueError("Incomplete listing")
                # The listing table stores these fields as non-null text.
                for key in ("id", "title", "img", "cur"):
                    if not isinstance(r[key], str):
                        raise TypeError("Expected listing text")
                    r[key].encode("utf-8")
            except (AttributeError, TypeError, ValueError, OverflowError) as exc:
                self.partial = True
                number = item.get("legacyItemId") if isinstance(item, dict) else None
                ident = number if re.fullmatch(r"[0-9]{1,16}", str(number)) else "unknown"
                log.warning("listing %s skipped: not readable (%s)", ident, type(exc).__name__)
                continue
            if not (excluded and excluded.search(r["title"])):
                self.append(r)


class BrowseAPI:
    """Search and item photos through the Browse API, with the Browser's interface."""

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        tries: int = 4,
        pause: float = 3.0,
        fetch: Fetch = _fetch,
    ):
        self._basic = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
        self.tries, self.pause, self._fetch = tries, pause, fetch
        self._token, self._expires = "", 0.0
        self._warned_sold = False
        self.spent = False  # eBay said the day's request limit is reached: stop asking
        self.why = ""  # set with it: why the sweep's run reads failed
        self.last_status = 0  # HTTP status of the last call (0: no answer)
        self.last_errors: set[int] = set()  # eBay errorIds in the last error answer

    def __enter__(self) -> "BrowseAPI":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def _auth(self) -> str:
        if not self._token or time.time() > self._expires:
            body = urllib.parse.urlencode({"grant_type": "client_credentials", "scope": SCOPE})
            req = urllib.request.Request(
                f"{API}/identity/v1/oauth2/token",
                data=body.encode(),
                headers={
                    "Authorization": f"Basic {self._basic}",
                    "Content-Type": "application/x-www-form-urlencoded",
                },
            )
            status, raw = self._fetch(req)
            if status != 200:
                raise RuntimeError(f"eBay token request failed: HTTP {status}")
            got = json.loads(raw)
            self._token = got["access_token"]
            self._expires = time.time() + int(got.get("expires_in", 7200)) - 120
        return self._token

    def _get(
        self, path: str, params: dict[str, str], zip_code: str = "", *, market: str = "US"
    ) -> dict | None:
        """GET with retries; None when every try failed."""
        if self.spent:
            return None
        url = f"{API}{path}?{urllib.parse.urlencode(params)}"
        for attempt in range(self.tries):
            try:
                headers = {
                    "Authorization": f"Bearer {self._auth()}",
                    "X-EBAY-C-MARKETPLACE-ID": f"EBAY_{market}",
                    "Accept": "application/json",
                }
                if zip_code:
                    ctx = urllib.parse.quote(f"country=US,zip={zip_code}")
                    headers["X-EBAY-C-ENDUSERCTX"] = f"contextualLocation={ctx}"
                status, raw = self._fetch(urllib.request.Request(url, headers=headers))
                self.last_status, self.last_errors = status, set()
                if status != 200:
                    self.last_errors = error_ids(raw)
                if status == 200:
                    return json.loads(raw)
            except Exception as e:  # pylint: disable=broad-exception-caught
                log.debug("browse api attempt %d failed: %s", attempt, type(e).__name__)
                status = 0
                self.last_status = 0
            if status == 429 and LIMIT_REACHED in self.last_errors:
                # a retry cannot help before the limit resets, and 600 searches of retries took hours
                log.warning("eBay's request limit for the day is reached; no more calls this sweep")
                self.spent = True
                self.why = "eBay's daily limit is reached"
                return None
            if status == 401:
                self._token = ""  # expired or revoked: fetch a new one on the next try
            elif 400 <= status < 500 and status != 429:
                log.warning("browse api %s: HTTP %d", path, status)
                return None
            time.sleep(self.pause * (attempt + 1))
        return None

    def left(self) -> tuple[int, str] | None:
        """(Browse calls left today, when eBay starts the count again), as eBay counts them;
        None when it would not say. Asking is not itself one of those calls."""
        try:
            path = "/developer/analytics/v1_beta/rate_limit/?api_name=browse&api_context=buy"
            headers = {"Authorization": f"Bearer {self._auth()}", "Accept": "application/json"}
            status, raw = self._fetch(urllib.request.Request(API + path, headers=headers))
            rates = [
                rate
                for api in json.loads(raw)["rateLimits"]
                for res in api["resources"]
                if res["name"] == "buy.browse"  # searches and item reads share this one count
                for rate in res["rates"]
            ]
            return (int(rates[0]["remaining"]), str(rates[0]["reset"])) if status == 200 else None
        except Exception as e:  # pylint: disable=broad-exception-caught
            log.debug("eBay would not say how many calls are left: %s", type(e).__name__)
            return None

    def search(self, url: str) -> list[dict] | None:
        """Rows for an eBay website search URL; [] for no results, None if every try failed."""
        p = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        if p.get("LH_Sold") == "1":
            if not self._warned_sold:
                log.info("the Browse API has no sold search; sold comps come from /api/sold")
                self._warned_sold = True
            return []
        q, drop = split_query(p.get("_nkw", ""))
        if not q:  # nothing to search for is a failed search, not an empty result
            log.warning("no search terms left in %r", p.get("_nkw", ""))
            return None
        if len(q) > Q_MAX:  # eBay would cut it, dropping terms; fail rather than search wrongly
            log.warning("query over %d characters for the Browse API: %s", Q_MAX, q)
            return None
        excluded = (
            re.compile(r"\b(" + "|".join(map(re.escape, drop)) + r")\b", re.I) if drop else None
        )
        kinds = "FIXED_PRICE" if p.get("LH_BIN") == "1" else "FIXED_PRICE|AUCTION"
        price = f",price:[..{p['_udhi']}],priceCurrency:USD" if p.get("_udhi") else ""
        newest = p.get("_sop") == "10"  # match.search_url's newest: one page is all it asks for
        out = SearchRows()
        # The row cap counts kept rows, as on the website where eBay applied exclusions itself.
        for offset in range(0, MAX_PAGES * PAGE, PAGE):
            params = {
                "q": q,
                "limit": str(PAGE),
                "offset": str(offset),
                "sort": "newlyListed" if newest else "price",
                # Without buyingOptions the API returns fixed-price listings only.
                "filter": f"deliveryCountry:US,buyingOptions:{{{kinds}}}{price}",
            }
            got = self._get("/buy/browse/v1/item_summary/search", params, p.get("_stpos", ""))
            if got is None:  # a partial result would retire the listings on the missing page
                return None
            items = got.get("itemSummaries") or []
            out.add_page(items, excluded)
            if (
                newest
                or len(out) >= MAX_ROWS
                or offset + PAGE >= int(got.get("total") or 0)
                or not items
            ):
                break
        else:  # page limit hit with results left: incomplete, so leave tracked listings alone
            return None
        more = bool(items) and offset + PAGE < int(got.get("total") or 0)
        out.cut = not newest and (len(out) > MAX_ROWS or len(out) == MAX_ROWS and more)
        del out[MAX_ROWS:]
        return out

    def regional(self, query: str, country: str) -> list[dict]:
        """One domestic fixed-price results page, isolated from the live sweep."""
        if country not in ("US", "GB") or not query or len(query) > Q_MAX:
            raise ValueError("Invalid regional search")
        data = self._get(
            "/buy/browse/v1/item_summary/search",
            {
                "q": query,
                "limit": "50",
                "sort": "price",
                "filter": f"itemLocationCountry:{country},deliveryCountry:{country},buyingOptions:{{FIXED_PRICE}}",
            },
            market=country,
        )
        if data is None:
            raise ValueError("Regional search failed")
        return data.get("itemSummaries") or []

    def item_photos(self, item_id: str) -> list[str]:
        """Full-size photo URLs for a listing, gallery order."""
        got = self._get(
            "/buy/browse/v1/item/get_item_by_legacy_id", {"legacy_item_id": str(item_id)}
        )
        if not got:
            return []
        imgs: list[Any] = [got.get("image") or {}] + list(got.get("additionalImages") or [])
        urls = [re.sub(r"s-l\d+", "s-l1600", i.get("imageUrl", "")) for i in imgs]
        return list(dict.fromkeys(u for u in urls if u))

    def item(self, item_id: str, *, zip_code: str = "") -> dict | None:
        """The listing as eBay shows it now, ended or not; None when every try failed."""
        return self._get(
            "/buy/browse/v1/item/get_item_by_legacy_id", {"legacy_item_id": str(item_id)}, zip_code
        )
