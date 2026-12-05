"""The tabs every page shows, and the fixed choices of the Deals filter form."""

TABS = [
    ("deals", "Deals", "/"),
    ("ended", "Ended", "/ended"),
    ("wants", "Wants", "/wants"),
    ("owned", "Owned", "/owned"),
    ("export", "Export", "/export"),
    ("summary", "Summary", "/summary"),
    ("runs", "Runs", "/runs"),
]
# A page's tab from the first part of its path, where the two differ.
NAV = {"": "deals", "deal": "deals", "run": "runs"}
# The Runs page's own columns; Alerted is the new deals alerted, then how the alert went.
RUN_COLUMNS = [
    ("Searches", "searches"),
    ("Deals", "deals"),
    ("Alerted", lambda r: f"{r['new_deals']} {r['alerts'] or ''}".strip()),
]

KINDS = (("", "Graded and raw"), ("psa", "Graded"), ("raw", "Raw"))
BUYS = (("", "Any"), ("bin", "Buy now"), ("auction", "Auction"), ("offers", "Offers"))
# The listings page's price slider: the same steps on every card, then "any price".
PRICE_SCALE = (25, 50, 75, 100, 150, 200, 250, 300, 400, 500, 750, 1000, 1500, 2000, 3000, 5000)


def price_cap(v: str) -> int:
    """A ?max= cap in whole dollars; 0 (any price) when absent, unreadable or past the scale."""
    try:
        cap = int(float(v))
    except (TypeError, ValueError, OverflowError):  # inf and nan as well
        return 0
    return cap if 0 < cap <= PRICE_SCALE[-1] else 0
