"""The summary email must keep its dark stylesheet in step with the colours it sets inline."""

import datetime as dt
import re
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace

from jinja2 import Environment, FileSystemLoader

TEMPLATES = Path(__file__).parent.parent / "sleeper" / "templates"
RATINGS = ("great", "good", "fair", "high", "unknown")
# a colour set inline: a hex value after color/background/border (shorthand or longhand)
INLINE_COLOUR = re.compile(r"(?:color|background|border[a-z-]*)\s*:[^;]*#[0-9a-fA-F]{3,8}")


def card(n: int, rating: str, auction: bool) -> dict:
    v = SimpleNamespace(total=100.0, rating=rating, market=0.5, snipe=90.0 if auction else None)
    return {
        "item_id": f"id{n}",
        "kind": "psa",
        "want": {"who": "Sample", "set": "SET"},
        "star": "-",
        "v": v,
        "cap": 120,
        "auction": auction,
        "bids": 2,
        "ends": "2026-01-01T12:00:00+00:00",
        "obo": True,
    }


def render() -> str:
    env = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=True)
    for name in ("money", "bid", "star", "when", "day"):
        env.filters[name] = str
    rows = [card(i, r, i % 2 == 0) for i, r in enumerate(RATINGS)]
    g = {
        "now": dt.datetime(2026, 1, 1),
        "new_count": 5,
        "live": 9,
        "live_graded": 5,
        "live_raw": 4,
        "runs": 3,
        "bad_runs": 1,
        "failed_searches": 2,
        "searches": 40,
        "ending": rows,
        "new_graded": rows,
        "new_raw": rows,
    }
    page = env.get_template("summary_email.html").render(
        g=g, img=lambda r: "", link=lambda p: "https://x.example" + p, cap=2, title="T"
    )
    assert "sx-bad" in page and "And 3 more" in page  # the sample reaches every branch
    return page


class Inline(HTMLParser):
    """Collects the classes of every element that sets a colour inline."""

    def __init__(self):
        super().__init__()
        self.coloured: list[tuple[str, set[str]]] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if INLINE_COLOUR.search(a.get("style") or ""):
            self.coloured.append((tag, set((a.get("class") or "").split())))


def dark_classes(page: str) -> set[str]:
    media = page.split("@media (prefers-color-scheme: dark)", 1)[1].split("</style>")[0]
    media = media.split("/* Outlook")[0]
    return set(re.findall(r"\.(sx-[a-z]+)", media))


def test_dark_meta_tags():
    page = render()
    assert '<meta name="color-scheme" content="light dark">' in page
    assert '<meta name="supported-color-schemes" content="light dark">' in page


def test_every_inline_colour_has_a_dark_rule():
    page = render()
    dark = dark_classes(page)
    parser = Inline()
    parser.feed(page)
    assert len(parser.coloured) > 20
    bare = [(tag, cls) for tag, cls in parser.coloured if not cls & dark]
    assert not bare
    for rating in RATINGS:  # each rating's colour class has its own dark rule
        assert f"sx-{rating}" in dark


def test_dark_rules_are_important():
    # inline styles beat a style block unless the rule says !important
    page = render()
    media = page.split("@media (prefers-color-scheme: dark)", 1)[1].split("</style>")[0]
    rules = re.findall(r"\.sx-[^{]*\{([^}]*)\}", media.split("/* Outlook")[0])
    assert rules and all("!important" in r for r in rules)
