"""The summary email is drawn by the shared mail macros, which carry both appearances; the app's
template and the Summary page set no colour or style of their own."""

import datetime as dt
import re
from pathlib import Path
from types import SimpleNamespace

from fieldkit import design
from jinja2 import ChoiceLoader, Environment, FileSystemLoader
from sleeper import match

TEMPLATES = Path(__file__).parent.parent / "sleeper" / "templates"
RATINGS = ("great", "good", "fair", "high", "unknown")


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


def render(cap: int = 2) -> str:
    loader = ChoiceLoader([FileSystemLoader(TEMPLATES), FileSystemLoader(design.PATH)])
    env = Environment(loader=loader, autoescape=True)
    for name in ("money", "bid", "star", "when", "day"):
        env.filters[name] = str
    env.globals["kind_label"] = match.label
    env.globals["deal_link"] = lambda r: "https://x.example/open"
    rows = [card(i, r, i % 2 == 0) for i, r in enumerate(RATINGS)]
    g = {
        "now": dt.datetime(2026, 1, 1),
        "new_count": 5,
        "live": 9,
        "live_graded": 5,
        "live_raw": 4,
        "unread": "No sweeps ran since the last summary.",
        "ending": rows,
        "new_graded": rows,
        "new_raw": rows,
        "new_other": [],
    }
    page = env.get_template("summary_email.html").render(
        g=g,
        img=lambda r: "",
        link=lambda p: "https://x.example" + p,
        cap=cap,
        title="T",
        d=design.mail("sleeper"),
    )
    assert "fk-bad" in page and (cap > 2 or "And 3 more" in page)
    return page


def test_the_mail_is_the_shared_one_in_both_appearances():
    page = render(cap=5)  # every verdict shown
    assert '<meta name="color-scheme" content="light dark"' in page
    light = page.split("@media (prefers-color-scheme: light)", 1)[1].split("</style>")[0]
    # each verdict's tone is one of the shared classes, repainted for a light device
    for cls in ("fk-ok", "fk-warn", "fk-bad", "fk-muted"):
        assert f'class="{cls}"' in page and f".{cls} " in light
    for word in RATINGS:
        assert f">{word} · 50% of market<" in page
    assert "No sweeps ran since the last summary." in page and "x.example/runs" not in page
    assert "searches failed" not in page and page.count(">Open deal</a>") == 15
    assert render().count(">Open deal</a>") == 6  # the cap, then "And 3 more"


def test_the_app_sets_no_style_of_its_own_on_the_mail_or_its_page():
    for name in ("summary_email.html", "summary.html"):
        text = (TEMPLATES / name).read_text()
        assert (
            "style=" not in text and "<style" not in text and not re.search(r"#[0-9a-f]{6}", text)
        )
