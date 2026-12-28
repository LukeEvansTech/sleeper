"""Live listings of one TCGplayer product, read from the feed its product page calls.

English copies shipping to the US, cheapest delivered first. The feed answers 403 to any client
that is not a browser, so the request carries a browser's User-Agent.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.request
from typing import Any, Callable

from . import match
from .db import DB

log = logging.getLogger(__name__)
PREFIX = "tcg"  # a TCGplayer listing's item id is "tcg<listing id>"; an eBay one is all digits
FEED = "https://mp-search-api.tcgplayer.com/v1/product/{}/listings"
UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
# shortcut: the cheapest 50 only, which covers every listing under a ceiling until a product has
# more than 50 of them; page with "from" then.
BODY = {
    "filters": {
        "term": {
            "sellerStatus": "Live",
            "channelId": 0,
            "language": ["English"],
            "condition": match.OFFER_CONDITIONS,
        },
        "range": {"quantity": {"gte": 1}},
        "exclude": {"channelExclusion": 0},
    },
    "from": 0,
    "size": 50,
    "sort": {"field": "price+shipping", "order": "asc"},
    "context": {"shippingCountry": "US", "cart": {}},
}


def product_url(product: int) -> str:
    return f"https://www.tcgplayer.com/product/{int(product)}?Language=English"


def listing_url(item_id: str, w: dict) -> str:
    """Open the seller's eBay listing or the marketplace page for the exact printing."""
    if item_id.startswith("ct"):
        blueprint = item_id[2:].partition("-")[0]
        return f"https://www.cardtrader.com/en/cards/{int(blueprint)}"
    if not item_id.startswith(PREFIX):
        return f"https://www.ebay.com/itm/{item_id}"
    return product_url(w["tcgplayer"]) if w.get("tcgplayer") else "https://www.tcgplayer.com/"


def _post(product: int) -> Any:
    req = urllib.request.Request(
        FEED.format(int(product)),
        data=json.dumps(BODY).encode(),
        headers={"User-Agent": UA, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as r:  # nosec B310 - fixed https host
        return json.load(r)


def listings(
    product: int, tries: int = 3, wait: float = 20, post: Callable[[int], Any] = _post
) -> list[dict] | None:
    """Return qualifying offers, [] for no matches or None when every read failed."""
    for attempt in range(tries):
        try:
            res = post(product)["results"][0]
            rows = res["results"]
            if res["totalResults"] and not rows:
                raise ValueError(f"{res['totalResults']} listings counted, none returned")
            return [
                {
                    "id": f"{PREFIX}{int(x['listingId'])}",  # the feed sends 679589853.0
                    "usd": float(x["price"]),
                    "ship": float(x.get("shippingPrice") or 0),
                    "foil": x["printing"] != "Normal",
                    "title": f"{x['condition']}, "
                    f"{'non-foil' if x['printing'] == 'Normal' else x['printing']}, "
                    f"sold by {x['sellerName']} on TCGplayer",
                }
                for x in rows
                if match.mint_condition(x.get("condition"))
            ]
        except Exception as e:  # pylint: disable=broad-exception-caught
            log.warning(
                "TCGplayer product %s, try %d: %s: %s", product, attempt + 1, type(e).__name__, e
            )
            if attempt + 1 < tries:
                time.sleep(wait)
    return None


def collect(
    w: dict, blocked: set[str], defaults: dict, cache: dict, ok: list[str], failed: list[str]
) -> list[dict]:
    """This sweep's listing rows for a want with a product id, each of kind raw. Adds PREFIX to
    ``ok`` or ``failed``, the sweep's lists of what was read for the want."""
    product = match.tcg_product(w)
    if not product:
        return []
    key = product_url(product)
    if key not in cache:
        cache[key] = listings(product)
    if cache[key] is None:
        failed.append(PREFIX)
        return []
    ok.append(PREFIX)
    # shortcut: no star bucket, so only a flat raw ceiling (raw_max, rawmax.any) applies; read the
    # bucket from the product when a starred card gets a product id.
    cap = match.ceiling(w, "raw", "-", defaults)
    return [
        {
            "item_id": r["id"],
            "kind": "raw",
            "want_id": w["_id"],
            "title": f"{w['who']}: {r['title']}"[:200],
            "usd": r["usd"],
            "ship": r["ship"],
            "star": "-",
            "auction": 0,
            "bids": "",
            "time_left": "",
            "ends": None,
            "obo": 0,
            "img": "",
            "cur": "USD",
            "cap": cap,
            "deal": int(cap is not None and r["usd"] + r["ship"] <= cap),
        }
        for r in cache[key]
        if r["id"] not in blocked and r["usd"] > 0
        if r["foil"] or not w.get("foil")  # a foil want: no non-foil printing
        if not (r["foil"] and match.NONFOIL.search(w["who"]))  # and the other way round
    ]


def retire(db: DB, w: dict) -> None:
    """A want that no longer reads TCGplayer (product id removed, raw off) has no rows left there."""
    if not match.tcg_product(w):
        db.run("UPDATE listings SET active = 0 WHERE want_id = ? AND item_id LIKE 'tcg%'", w["_id"])
