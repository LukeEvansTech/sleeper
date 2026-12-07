"""The summary email must keep its dark stylesheet in step with the colours it sets inline."""

import datetime as dt
import re
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace

from jinja2 import Environment, FileSystemLoader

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


def prop(name: str) -> str:
    """The property family a declaration sets: color, background or border."""
    name = name.strip().lower()
    return "background" if name.startswith("background") else name.split("-")[0]


class Inline(HTMLParser):
    """Collects the classes and the colour properties of every element that sets a colour inline."""

    def __init__(self):
        super().__init__()
        self.coloured: list[tuple[str, set[str], set[str]]] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        props = set()
        for decl in (a.get("style") or "").split(";"):
            name, _, value = decl.partition(":")
            if re.search(r"#[0-9a-fA-F]{3,8}", value):
                props.add(prop(name))
        if props:
            self.coloured.append((tag, set((a.get("class") or "").split()), props))


def dark_rules(page: str) -> dict[str, list[tuple[str, str]]]:
    """class -> its dark declarations as (property family, declaration text)."""
    media = page.split("@media (prefers-color-scheme: dark)", 1)[1].split("</style>")[0]
    media = media.split("/* Outlook")[0]
    rules: dict[str, list[tuple[str, str]]] = {}
    for selectors, body in re.findall(r"(\.sx-[^{]*)\{([^}]*)\}", media):
        decls = [(prop(d.split(":")[0]), d.strip()) for d in body.split(";") if ":" in d]
        for cls in re.findall(r"\.(sx-[a-z]+)", selectors):
            rules.setdefault(cls, []).extend(decls)
    return rules


def test_dark_meta_tags():
    page = render()
    assert '<meta name="color-scheme" content="light dark">' in page
    assert '<meta name="supported-color-schemes" content="light dark">' in page


def test_every_inline_colour_property_has_a_dark_override():
    page = render()
    rules = dark_rules(page)
    parser = Inline()
    parser.feed(page)
    assert len(parser.coloured) > 20
    missing = [
        (tag, sorted(cls), p)
        for tag, cls, props in parser.coloured
        for p in sorted(props)
        if not any(d[0] == p for c in cls for d in rules.get(c, []))
    ]
    assert not missing
    for rating in RATINGS:  # each rating's colour class has its own dark rule
        assert f"sx-{rating}" in rules


def test_every_dark_declaration_is_important():
    # inline styles beat a style block unless the declaration says !important
    rules = dark_rules(render())
    assert rules
    plain = [(c, d) for c, decls in rules.items() for _, d in decls if "!important" not in d]
    assert not plain


def test_the_summary_page_gives_every_mail_class_the_pages_own_colours():
    page = (TEMPLATES / "summary.html").read_text()
    style = page[page.index("<style>") : page.index("</style>")]
    used = set(re.findall(r"sx-[a-z]+", (TEMPLATES / "_summary_body.html").read_text()))
    used |= {f"sx-{r}" for r in ("great", "good", "fair", "high", "unknown")}
    assert used - {"sx-body"} <= set(re.findall(r"sx-[a-z]+", style))
    assert "#" not in style and style.count("!important") == style.count(";")
