"""Which eBay listings count for a want, and what it would pay for them.

A want is a dict (stored as JSON in the wants table). Keys, all optional except set and who:

    set       short tag for the game or set: FMA, EVA, CSM, AOT (Union Arena), DBS, FIN, TLA, ...
    who       display name; for Union Arena wants also the words a title must contain
    match     words that must all appear in the title, overriding who
    magic_names  printed and underlying names of a Magic card; either can appear in a title
    magic_finish  finish of this catalogue printing, to reject conflicting titles
    magic_set  full set name, since a title may omit the set code
    q / rawq  free-form eBay query for the PSA search / the raw search (anything not Union Arena)
    id        regex the title must match (card number or name)
    need      another regex the title must match
    max       PSA ceilings in USD by star bucket: {"1": 80, "2": 800, "3": ..., "any": ...}
    rawmax    raw ceilings by star bucket; raw_max a flat raw ceiling
    raw       false to skip the raw search
    nostar    raw listings with no star marker still count
    needstar  PSA listings must carry a star marker
    refs      official-art filenames for the photo check
    tcgplayer TCGplayer product id: its listings are read as raw copies, against the raw ceiling
    cards     free-text card numbers ("011, 012 (1★, 2★)") used to find Union Arena refs
    pop       {"term": ..., "row": regex} picks this card's PSA pop rows
    lang      "japanese", "chinese" or "indonesian": titles and sellers naming that language
              count, and titles naming another language (English included) don't
    raw_caution  a warning shown on every raw listing of the want (e.g. fakes of it are sold)
    resume    a date ("2027-01-11"): the want is paused, and a sweep on or after it switches it on
    psa_pop   {"gems": n, "total": n} typed in from elsewhere, used when the pop rows have fewer
"""

from __future__ import annotations

import datetime as dt
import re
import unicodedata
import urllib.parse
from collections.abc import Iterable

from . import groups, printing_data

FOREIGN = re.compile(
    r"japan|\bjp\b|\bjpn\b|japanese|chinese|\bcn\b|\bcsv ?\d|korean|\bfrench\b|german|italian|"
    r"spanish|espa[nñ]ol|"
    r"portugu[eê]s|\bthai\b|indonesian|ua\d\dbt|uapr|"
    r"ua37|ua44|ex\d\dbt|\bsao\b|proxy|custom|orica|fan ?art|playmat|sleeve",
    re.I,
)
FOREIGN_SELLER = re.compile(
    r"(Located in|from) (Japan|Hong Kong|China|Korea|Taiwan|Germany|France|Italy|"
    r"Spain|Belgium|Netherlands|Australia)"
)
# Japanese Union Arena codes: promos, boosters, starter decks (UA44ST) and expansions (EX10BT).
JP_CODES = r"\buapr\b|\bua\d\d(?:bt|st)?\b|\bex\d\dbt\b"
# Language markers in a title. English set codes: UE07BT, UEX07BT, UE07ST, UEPR.
LANGS = {
    "english": re.compile(r"english|\beng?\b|\b[u]ex?\d\d(?:bt|st)\b|\b[u]epr\b", re.I),
    "japanese": re.compile(r"japan(?:ese)?|\bjpn?\b|" + JP_CODES, re.I),
    "indonesian": re.compile(r"\bindonesian\b", re.I),
    "chinese": re.compile(r"chinese|simplified|\bcn\b|\bcsv?\d|\bcsv \d", re.I),
}
# Where sellers of each language's cards are, as match.FOREIGN_SELLER names them.
LANG_PLACES = {
    "japanese": ("Japan",),
    "chinese": ("China", "Hong Kong", "Taiwan"),
    "indonesian": ("Indonesia",),
}
# Graders other than PSA. ACE, TAG and ARS are also words, so they count only before a grade
# ("TAG 9", "TAG GEM MINT 10"), never before a card number ("Ace 10-131S").
# "PSA" up to its grade: "PSA 9", "PSA-9", "PSA: 9", "(PSA) 9", "PSA MINT 9", "PSA NM-MT 8.5". Only a
# grade's own words may sit between, so a pop count ("PSA POP 1") is not one.
PSA_TO = r"psa[\s:)-]*(?:(?:gem|mint|mt|nm|ex|vg|graded?)[\s-]*)*"
# A raw card sold on hope: "PSA 10 contender", "potential PSA 10", "PSA 10?", "PSA 10 ready!".
PSA_HOPE = re.compile(
    PSA_TO + r"(?:10|[1-9](?:\.5)?)\+?\s*(?:(?:contender|candidate|potential|worthy|likely)\b|\?"
    r"|ready\s*(?:[!?]|$|(?:to|for)\s+(?:be\s+)?(?:grad|psa|submi)))"
    r"|(?:potential|possible|future|likely|could be|should be)\s+(?:a\s+)?\(?"
    + PSA_TO
    + r"(?:10|[1-9])",
    re.I,
)

OTHER_GRADER = re.compile(
    r"\b(bgs|beckett|cgc|sgc|hga|[a]gs)\b"
    r"|\b(tag|ace|ars)(?:\s+(?:grad\w*|gem|mint|pristine))*\s*\d{1,2}(?:\.5)?\b(?![-/.]\w)",
    re.I,
)
# a grade written straight after the grader ("PSA10") still names a slab
# or a slab's grade with no grader named: a CGC "Pristine 10" sat on a raw search (2026-12-13)
# TAG, ACE and ARS need a grade or a slab's word next to them here too: "Tag Team", "ACE SPEC".
GRADED = re.compile(
    r"\b(psa|bgs|cgc|beckett|sgc)(?:\b|(?=\d))"
    r"|\b(?:tag|ace|ars)[\s:)-]*(?:grad|slab|gem|pristine"
    r"|(?:mint[\s:-]*)?\d{1,2}(?:\.5)?\b(?![-/.]\w))"
    r"|\bgraded by (?:tag|ace|ars)\b"
    r"|(?<![\w/.#-])(?:10|[1-9](?:\.5)?)\s*\(?(?:tag|ace|ars)\b(?!\s+(?:team|spec)\b)"
    r"|\b(?:pristine|gem[- ]?(?:mint|mt))\s*10\b",
    re.I,
)

# Union Arena sets the character wants cover: eBay OR-words for the PSA search, the set name for raw
# searches, and the title hint a listing must carry to count.
UA_SETS = {
    "FMA": {
        "words": '(fma,fullmetal,alchemist,ue09bt,"union arena")',
        "raw": "fullmetal alchemist",
        "hint": r"union arena|ue09|uepr|fma-1",
    },
    "EVA": {
        "words": '(evangelion,ue15bt,"union arena")',
        "raw": "evangelion",
        "hint": r"union arena|ue15|uepr|eva-1",
    },
    "CSM": {
        "words": '("chainsaw man",csm,ue22bt,"union arena")',
        "raw": "chainsaw man",
        "hint": r"union arena|ue22|uepr|csm-1",
    },
    "AOT": {
        "words": '("attack on titan",aot,ue10bt,uex07bt,"union arena")',
        "raw": "attack on titan",
        "hint": r"union arena|ue10|uex07|uepr|aot-[12]",
    },
}
SET_HINT = {k: re.compile(v["hint"], re.I) for k, v in UA_SETS.items()}
JP_UA_HINT = re.compile(JP_CODES, re.I)
# A Union Arena print in the card list of a want, e.g. UE22BT/CSM-1-056_p1 (set, card id, parallel).
PRINT_ID = re.compile(r"\b([A-Z0-9]+)/([A-Z]+-(?:\d-)?(?:\d{3}|AP\d{2})(?:_p\d)?)")
# The card number a seller writes in a title, e.g. EVA-1-083 or CSM-1-AP03.
TITLE_NO = re.compile(r"\b[A-Z]{2,4}-\d-(\d{3}|AP\d{2})(?:_p\d)?(?![0-9A-Za-z])", re.I)


def card_numbers(cards: str) -> set[str]:
    """Card numbers a want lists, from print ids and bare numbers ("081, 082", "UEPR 010/012")."""
    out = {i.split("-")[-1].split("_")[0].upper() for _, i in PRINT_ID.findall(cards or "")}
    rest = PRINT_ID.sub(" ", cards or "")
    card_id = re.compile(r"\b[A-Z]{2,4}-\d-(\d{3}|AP\d{2})(?:_p\d)?(?![0-9])", re.I)
    out |= {n.upper() for n in card_id.findall(rest)}  # EVA-1-081(_p1) without its set prefix
    rest = card_id.sub(" ", rest)
    out |= {n.upper() for n in re.findall(r"(?<![A-Za-z0-9_])(AP\d{2})(?!\d)", rest, re.I)}
    out |= set(re.findall(r"(?<!\d)(\d{3})(?!\d)", rest))  # card ids are gone; 081-082 is two
    return out


# A card number written on its own in a title: "#023", "(023)", " 023 ". Only zero-led numbers, so a
# grade, a pop count or a "/250" serial is never read as one.
BARE_NO = re.compile(r"(?<![\w/.-])#?(0\d{2})(?![\w/])(?!\s*/)")  # "#001 /250" is a serial


def print_of(w: dict) -> tuple[str, str | None] | None:
    """(card number, star bucket) when the whole card list is one print, e.g. ("012", "2") for
    "UE09BT/FMA-1-012_p1 SR★★". The bucket is "-" for a rarity with no stars (a promo's "UR") and
    None when no rarity is written, so the star count is unknown and not checked."""
    cards = w.get("cards") or ""
    found = PRINT_ID.findall(cards)
    if len(found) != 1:
        return None
    if len(re.findall(r"\b[A-Z]{2,4}-\d-(?:\d{3}|AP\d{2})", cards)) != 1:
        return None  # "…012_p1 SR★★, FMA-1-012_p2 SR★" is two prints of one number
    num = found[0][1].split("-")[-1].split("_")[0].upper()
    if card_numbers(cards) != {num}:  # "…082_p1 SR★, 081" lists another card too
        return None
    m = re.search(PRINT_ID.pattern + r"\s+([A-Z]{1,3})(★*)(?=[\s,]|$)", cards)
    if not m:
        return num, None
    return num, str(len(m.group(4))) if m.group(4) else "-"


def comp_id(w: dict) -> int:
    """The want id sold comps are kept under: a split print shares its family's comps."""
    return int(w.get("family") or w["_id"])


US_ZIP = "97035"  # the Oregon forwarding address: eBay prices shipping and eligibility for it


def _star_words(title: str) -> str:
    """Leave a boundary after a symbol even if the next word touches it, as in 2★Foil."""
    t = re.sub(r"\b([us]r|[ruc])(?=[123][\s-]*(?:star|[★☆]))", r"\1 ", title.lower())
    for word, n in (("one|1st", "1"), ("two|2nd", "2"), ("three|3rd", "3")):
        t = re.sub(rf"\b(?:{word})(?=[\s-]+stars?\b(?! ball))", n, t)  # a Dragon Ball card's name
    t = re.sub(r"(\d)[\s-]+star", r"\1 star", t)
    return re.sub(r"\b([123])\s*[★☆]", r"\1 star ", t)


def stars(title: str) -> str:
    """Star bucket from a listing title: 3 (serial), 2 (signature), 1 (alt art), - (none)."""
    t = _star_words(title)
    if re.search(r"\b3 ?stars?\b|★★★|☆☆☆|sr\*\*\*|serial", t):
        return "3"
    if re.search(r"\b2 ?stars?\b|★★|☆☆|sr\*\*|signature", t):
        return "2"
    # "*" only next to a rarity ("SR*", "R*"): sellers also use it as a separator ("Lust * SR * NM").
    if re.search(r"\b1 ?stars?\b|alt(ernate)? ?art|parallel|★|☆|\b(?:ur|sr|r|u|c)\*", t):
        return "1"
    return "-"


# A PSA grade in a title; never a card number ("PSA 10/102").
PSA_GRADE = re.compile(r"\b" + PSA_TO + r"(10|[1-9](?:\.5)?)\b(?![-/.]\w)")


def uses_stars(w: dict) -> bool:
    """Catalogue identities name the game. Older wants use a set tag."""
    if key := w.get("catalogue"):
        return str(key).startswith("ua|")
    return w.get("set") in UA_SETS or w.get("set") == "DBS"


def title_stars(w: dict, title: str) -> str:
    """Use the same star prices for market comparisons, listings and sales."""
    return stars(title) if uses_stars(w) else "-"


def sale_bucket(w: dict, star: str) -> str:
    """Keep an imported grade even when its star suffix means nothing for this game."""
    if uses_stars(w):
        return star
    return star.partition("s")[0] if star.startswith("g") else "-"


def bucket(w: dict, kind: str, title: str) -> str:
    """The price bucket of a listing or sale: its stars, and for a slab below PSA 10 its grade
    first ("g9", "g9s2" with two stars). Only a want with ``"grades": "any"`` takes such a slab,
    and the bucket keeps its ceiling, sold comps and trend apart from the PSA 10s."""
    star = title_stars(w, title)
    m = PSA_GRADE.search(title.lower()) if kind == "psa" and w.get("grades") == "any" else None
    if not m or m.group(1) == "10":
        return star
    return f"g{m.group(1)}" + (f"s{star}" if star != "-" else "")


def grade_of(star: str) -> str:
    """The PSA grade a bucket stands for: "9" for "g9s2", "10" for a plain star bucket."""
    return star[1:].partition("s")[0] if star.startswith("g") else "10"


def label(kind: str, star: str = "-") -> str:
    """What a listing or sale is, in words: "PSA 10", "PSA 9" or "raw"."""
    return f"PSA {grade_of(star)}" if kind == "psa" else "raw"


def star_label(star: str) -> str:
    """ "2★" for a bucket with stars ("2", "g9s2"); nothing for one without."""
    n = star.partition("s")[2] if star.startswith("g") else star.strip("-")
    return f"{n}★" if n else ""


def stated_stars(title: str) -> str:
    """The star count a title states outright ("2 star", "★★", "SR**"), else "-". Unlike stars(),
    words like "parallel" or "alt art" say nothing about the tier, so they don't count here."""
    t = _star_words(title)
    for n in ("3", "2", "1"):
        k = int(n)
        if re.search(
            rf"\b{n} ?stars?\b|(?<![★☆]){'[★☆]' * k}(?![★☆])|\b(?:ur|sr|r|u|c)\*{{{k}}}(?!\*)", t
        ):
            return n
    return "-"


def searches(w: dict) -> list[tuple[str, str]]:
    """(kind, query) pairs for one want; kind is psa or raw."""
    if "q" in w:
        out = [("psa", w["q"])]
        if w.get("rawq") and w.get("raw", True):
            out.append(("raw", w["rawq"]))
        return out
    if w.get("set") not in UA_SETS:
        return []
    name = w.get("match") or w["who"]
    ua = UA_SETS[w["set"]]
    words = ua["words"]
    if w.get("lang") == "japanese":  # Japanese listings carry UAPR, not the English set codes
        words = re.sub(r",[u]ex?\d\dbt", "", words)[:-1] + ",uapr,japanese)"
    out = [("psa", f"{name} psa{'' if w.get('grades') == 'any' else ' 10'} {words}")]
    if w.get("raw", True):
        out.append(("raw", f"union arena {ua['raw']} {name} -psa -bgs -cgc -tag"))
    return out


OFFER_CONDITIONS = ("Mint", "Near Mint")


def mint_condition(condition: object) -> bool:
    """Require an explicit seller condition, independent of any claimed slab grade."""
    return isinstance(condition, str) and condition.strip().title() in OFFER_CONDITIONS


def tcg_product(w: dict) -> int | None:
    """The TCGplayer product whose listings count as raw copies of this want, unless raw is off.
    The feed is read for English copies only, so a want in another language reads nothing."""
    on = w.get("tcgplayer") and w.get("raw", True) and not w.get("lang")
    return int(w["tcgplayer"]) if on else None


def caution(w: dict, kind: str) -> str:
    """Warning text for a raw listing of this want, or "" (a PSA slab has been checked by PSA)."""
    return str(w.get("raw_caution") or "").strip() if kind == "raw" else ""


CCG_SINGLES = "183454"
NEAR_MINT = "Near Mint or Better"


def live_url(kind: str, q: str) -> str:
    """A live search and its cache key. PSA and raw can share the same words."""
    return search_url(q, raw=kind == "raw")


def search_url(
    q: str, sold: bool = False, newest: bool = False, under: float = 0, *, raw: bool = False
) -> str:
    """Every listing, cheapest first; ``newest`` asks for the newest alone, one page of them, and
    ``under`` for those to buy now at that price or less."""
    p = {"_nkw": q, "_ipg": "240", "_sop": "10" if newest else "15", "_stpos": US_ZIP}
    if raw and not sold:
        p |= {"_sacat": CCG_SINGLES, "Card Condition": NEAR_MINT}
    if under:
        p |= {"LH_BIN": "1", "_udhi": f"{under:g}"}
    if sold:
        p |= {"LH_Sold": "1", "LH_Complete": "1", "_sop": "13"}
    return "https://www.ebay.com/sch/i.html?" + urllib.parse.urlencode(p)


def shop_query(w: dict, psa_q: str) -> str:
    """Keep the printed name when stripping eBay's OR group for other shops."""
    plain = re.sub(r"\(.*?\)|-\S+|\bpsa 10\b", " ", psa_q)
    if w.get("magic_names") and psa_q.startswith("("):
        plain = w["magic_names"][0] + " " + plain
    return " ".join(plain.split()) or w["who"]


MAGIC_SET_CODES = {"FIN", "FIC", "FCA", "TLA", "TLE", "LTR", "LTC", "HOB", "HOC", "SPM", "SLD"}
NONFOIL = re.compile(r"\b(?:non|not|no)\W*foil", re.I)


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


def _requires_surge(pattern: str, title: str) -> bool:
    """A denied word must not satisfy a required finish. Leave exclusions and alternatives alone."""
    if "surge" not in pattern.lower() or not re.search(pattern, title, re.I):
        return False
    if re.search(pattern, groups.NOT_SURGE.sub(" ", title), re.I):
        return False  # e.g. a matching collector number in "84|surge"
    # A pattern asking specifically for non-surge would fail on a positive title.
    return bool(re.search(pattern, groups.NOT_SURGE.sub(r"\1", title), re.I))


def wants_surge(w: dict) -> bool:
    """The printing and its stated finish take precedence over search terms."""
    who = w.get("who") or ""
    if groups.NOT_SURGE.search(who) or NONFOIL.search(who):
        return False
    special = printing_data.details(w, printing_data.load()).get("finish", "")
    # A foil flag alone covers all foils. A specific search can still narrow it.
    if finish := groups.finish(w | {"foil": False}, special):
        return finish == "Surge foil"
    # A word in the card name, an exclusion or a set of alternatives is not required.
    magic = w.get("set") in MAGIC_SET_CODES or str(w.get("catalogue", "")).startswith("mtg|")
    named = re.search(r"\bsurge\b", who.partition("#")[0], re.I)
    for key in ("match", "rawq", "q"):
        query, _ = split_query(w.get(key) or "")
        query = re.sub(r"\([^)]*,[^)]*\)", " ", query)
        if named:
            query = re.sub(r"\bsurge\b", " ", query, count=1, flags=re.I)
        if groups.NOT_SURGE.search(query):
            continue
        if re.search(r"\bsurge[ -]*foil\b", query, re.I):
            return True
        if magic and re.search(r"\bsurge\b", query, re.I):
            return True
    return False


def wrong_finish(w: dict, title: str) -> bool:
    """An explicit denial of the wanted treatment outweighs even the right collector number."""
    if not groups.NOT_SURGE.search(title) or groups.NOT_SURGE.search(w.get("who") or ""):
        return False
    return wants_surge(w) or any(_requires_surge(w.get(key) or "", title) for key in ("need", "id"))


def says_foil(title: str) -> bool:
    """Does a title name a foil finish? "Non-foil", "nonfoil", "not foil" and "no foil" do not."""
    return "foil" in NONFOIL.sub(" ", title.lower())


def unaccent(name: str) -> str:
    """Sellers often leave accents out of a name."""
    if name.isascii():
        return name
    return "".join(c for c in unicodedata.normalize("NFD", name) if not unicodedata.combining(c))


def magic_short(name: str) -> str:
    """Sellers often stop at the first comma or give just the front face."""
    front = name.split(" // ")[0]
    short = front.split(",")[0]
    return short if len(short) >= 4 else front


def other_magic_set(w: dict, title: str, alternatives: Iterable[str]) -> str:
    """A known conflicting set, unless the seller also names the wanted set."""
    parts = w.get("catalogue", "").split("|")
    if not w.get("magic_names") or len(parts) != 4:
        return ""
    code = parts[2].upper()
    # A set code can be an ordinary word, e.g. ONE. Require the seller's capitals, or the number next.
    flags = 0 if code.isalpha() and code not in MAGIC_SET_CODES else re.I
    wanted = re.escape(code)
    if re.search(rf"\b{wanted}(?:\b|(?=\d))", title, flags) or re.search(
        rf"\b{wanted}\W*0*{re.escape(parts[3])}\b", title, re.I
    ):
        return ""
    # Prefer the more specific set name when one contains another (Modern Horizons 2).
    ours = w.get("magic_set", "")
    named = ours and _magic_words(ours) in _magic_words(title)
    for other in alternatives:
        if other.upper() == code:
            continue
        if named and _magic_words(ours) not in _magic_words(other):
            continue
        flags = 0 if len(other) <= 4 and other not in MAGIC_SET_CODES else re.I
        if re.search(rf"\b{re.escape(other)}\b", title, flags):
            return other
    return ""


def _magic_name(name: str, title_words: str) -> bool:
    short = magic_short(name)
    return _magic_words(short) in title_words or (
        "-" in short and _magic_words(short.replace("-", "")) in title_words
    )


def _magic_words(name: str) -> str:
    """Allow seller punctuation and missing apostrophes, keeping word boundaries."""
    plain = unaccent(name.casefold()).replace("&", " and ").replace("'", "").replace("’", "")
    return " " + " ".join(re.findall(r"\w+", plain)) + " "


def keep(w: dict, kind: str, title: str, text: str) -> bool:
    """Does this listing (title plus the search card's full text) belong to the want?"""
    return why_dropped(w, kind, title, text) is None


# Why a listing was dropped, as why_dropped() names it. "words" is the one the settings of a want cause
# most often: a required word that sellers never write.
REASONS = {
    "words": "a required word is missing",
    "id": "the id pattern does not match",
    "need": "the need pattern does not match",
    "set": "no word naming the set",
    "number": "another card number",
    "stars": "another star count",
    "language": "another language",
    "foreign": "a foreign print",
    "seller": "a foreign seller",
    "autograph": "an autograph",
    "unstarred": "no star marker",
    "grader": "another grader",
    "prospect": "a raw card sold as a PSA 10 prospect",
    "grade": "not a PSA 10",
    "graded": "a graded card on the raw search",
    "foil": "a raw copy that does not say foil",
    "finish": "the title names a different finish",
    "printing": "the collector number names another set",
    "surge": "the title says this is not a surge foil",
    "price": "no usable price",  # the sweep skips these too, whatever the title says
}


def why_dropped(  # pylint: disable=too-many-return-statements,too-many-branches
    w: dict, kind: str, title: str, text: str
) -> str | None:
    """The first rule this listing fails (a key of REASONS), or None when it belongs to the want."""
    t = title.lower()
    # A free-form query (q) drops the name check, but explicit match words still apply.
    words = (w.get("match") or ("" if "q" in w else w["who"])).lower().split()
    if any(x not in t for x in words):
        return "words"
    numbered = title
    if w.get("magic_names") or w.get("catalogue"):
        # Neither a slab's grade nor its population identifies a collector number.
        numbered = re.sub(
            r"\b(?:gem(?:[- ]?(?:mint|mt))?\s*10|pop(?:ulation)?\s*[:.-]?\s*\d+)\b",
            " ",
            re.sub(PSA_GRADE.pattern, " ", title, flags=re.I),
            flags=re.I,
        )
    if w.get("magic_names"):
        title_words = _magic_words(t)
        if not any(_magic_name(name, title_words) for name in w["magic_names"]):
            return "words"
        if w.get("magic_finish") == "Nonfoil":
            if says_foil(t):
                return "finish"
        elif w.get("magic_finish") and NONFOIL.search(t):
            return "finish"
        if other_magic_set(w, numbered, MAGIC_SET_CODES):
            return "printing"
    for key, subject in (("id", numbered), ("need", t)):
        if w.get(key) and not re.search(w[key], subject, re.I):
            return key
    if w.get("set") in SET_HINT and not SET_HINT[w["set"]].search(t):
        if not (w.get("lang") == "japanese" and JP_UA_HINT.search(t)):
            return "set"
    catalogue_ua = str(w.get("catalogue", "")).startswith("ua|")
    if w.get("cards") and (w.get("set") in UA_SETS or catalogue_ua):
        if catalogue_ua:
            # The same collector number can occur in another franchise or parallel.
            selected = w["cards"].split("/", 1)[-1].split(" ")[0].lower()
            printed = re.findall(r"\b[a-z]{2,6}-\d+-(?:\d{3}|ap\d{2})(?:_p\d+)?\b", t)
            if printed and selected not in printed and selected.split("_")[0] not in printed:
                return "number"
        # A title naming a card number the want doesn't list is another card (083, not 081/082).
        seen = {n.upper() for n in TITLE_NO.findall(title)}
        listed = card_numbers(w["cards"])
        if seen and listed and not seen & listed:  # no readable numbers: no check
            return "number"
        one = print_of(w)
        if one:  # a single print: a bare number or a star count in the title must agree too
            bare = set(BARE_NO.findall(title)) if not seen else set()
            if bare and one[0] not in bare:
                return "number"
            if one[1] is not None and stated_stars(title) not in ("-", one[1]):
                return "stars"
            # "Serialized" or "signature" names a higher tier than this print has.
            tier, implied = one[1] or "", stars(title)
            unstated = stated_stars(title) == "-"  # a stated count was checked above and wins
            if unstated and tier.isdigit() and implied.isdigit() and implied > tier:
                return "stars"
            if kind == "psa" and tier.isdigit() and implied == "-":
                return "unstarred"  # the plain print of the number, or a promo with its own want
    t_foreign, text_foreign = t, text
    lang = w.get("lang")
    if lang in LANG_PLACES:  # its own language is allowed
        if any(rx.search(t) for name, rx in LANGS.items() if name != lang):
            return "language"  # names another language: another print
        t_foreign = LANGS[lang].sub(" ", t)
        for place in LANG_PLACES[lang]:
            text_foreign = text_foreign.replace(place, "")
    if FOREIGN.search(t_foreign):
        return "foreign"
    if FOREIGN_SELLER.search(text_foreign):
        return "seller"
    if w.get("set") == "DBS" and re.search(r"signed|autograph|\bauto\b|sabat|schemmel|nadolny", t):
        return "autograph"  # voice-actor autographs, not the printed Masters signature SPR
    if wrong_finish(w, title):
        return "surge"
    if kind == "psa":
        if w.get("needstar") and stars(title) == "-":
            return "unstarred"
        if OTHER_GRADER.search(t):
            return "grader"  # PSA only: a CGC, BGS or "TAG 10, PSA 10 equivalent" slab
        if PSA_HOPE.search(t):
            return "prospect"  # a raw card titled as a PSA 10 prospect, not a slab
        graded = PSA_GRADE.search(t)
        if graded and (w.get("grades") == "any" or graded.group(1) == "10"):
            return None  # a want of any grade takes every PSA slab
        return None if re.search(r"psa ?10|psa gem", t) else "grade"
    if GRADED.search(t):
        return "graded"
    if w.get("foil") and not says_foil(t):
        return "foil"  # a slab's label says its finish; a raw copy has only its title
    return None if (bool(w.get("nostar")) or stars(title) != "-") else "unstarred"


def money(s: str) -> float:
    m = re.search(r"\d[\d,]*\.?\d*", s or "")
    return float(m.group(0).replace(",", "")) if m else 0.0


def shipping(text: str) -> float | None:
    """Delivery cost from a search card's text; 0 for free delivery, None when not shown."""
    if re.search(r"free (delivery|shipping)", text, re.I):
        return 0.0
    m = re.search(r"\+\s*\$(\d[\d,]*\.?\d*)\s*(delivery|shipping)", text, re.I)
    return float(m.group(1).replace(",", "")) if m else None


def ceiling(w: dict, kind: str, star: str, defaults: dict) -> float | None:
    mx = w.get("max", {})
    if kind == "raw":
        rawmax = w.get("rawmax", {})
        if star in rawmax:
            return float(rawmax[star])
        if "any" in rawmax:
            return float(rawmax["any"])
        if "raw_max" in w:
            return float(w["raw_max"])
        return float(defaults["raw_1star_max"]) if star == "1" else None
    if star in mx:
        return float(mx[star])
    if "g" + grade_of(star) in mx:  # a grade's ceiling covers its starred copies too
        return float(mx["g" + grade_of(star)])
    if "any" in mx:
        return float(mx["any"])
    return float(defaults["psa_1star_max"]) if star == "1" else None


def sold_date(text: str, today: str) -> str:
    m = re.search(r"Sold\s+([A-Z][a-z]{2} \d{1,2}, \d{4})", text)
    if not m:
        return today
    return dt.datetime.strptime(m.group(1), "%b %d, %Y").date().isoformat()


LEFT = re.compile(r"\b((?:\d+[dhm] )*\d+[dhm]) left\b")
MAX_LEFT = dt.timedelta(days=30)  # longer than any eBay auction runs


def left_of(text: str) -> tuple[str, dt.timedelta | None]:
    """An auction's countdown as shown ("1d 4h left", "35m left") and as a duration; none for one
    over MAX_LEFT."""
    m = LEFT.search(text)
    parts = re.findall(r"(\d+)([dhm])", m.group(1)) if m else []
    if not m or any(len(v) > 5 for v, _ in parts):
        return "", None
    n = {u: int(v) for v, u in parts}
    span = dt.timedelta(days=n.get("d", 0), hours=n.get("h", 0), minutes=n.get("m", 0))
    return (m.group(0), span) if span <= MAX_LEFT else ("", None)


def card_text(r: dict) -> str:
    """A search row's text without the listing's title. The browser reads it so (``rest``); in any
    other row the title comes first in the text."""
    if "rest" in r:
        return r["rest"]
    return r["text"].replace(" ".join(r["title"].split()), " ", 1)


def terms(r: dict) -> tuple[float | None, str, str, dt.timedelta | None]:
    """(delivery cost, bids, time left as shown, and as a duration) of a search row. A Browse API
    row has them as fields, with its exact end in ``ends``; a search card has only its text."""
    if "ship" in r:
        return r["ship"], r["bids"], r["time_left"], None
    text = card_text(r)
    bids = re.search(r"\d+ bids?", text)
    return shipping(text), bids.group(0) if bids else "", *left_of(text)


def ebay_id(raw: object) -> str:
    """One listing key across legacy IDs, Browse IDs and marketplace links."""
    token = str(raw).strip()
    if re.fullmatch(r"[0-9]{1,16}", token):
        return token
    browse = re.fullmatch(r"v1\|([0-9]{9,16})\|[0-9]+", token)
    if browse:
        return browse[1]
    try:
        parts = urllib.parse.urlsplit(token)
    except ValueError:
        return ""
    if parts.scheme not in ("https", "http") or not re.fullmatch(
        r"(?:(?:www|m)\.)?ebay\.(?:com|co\.uk|ca|com\.au|de|fr|it|es)", parts.netloc.lower()
    ):
        return ""
    item = re.fullmatch(r"/itm/(?:[^/]+/)?([0-9]{9,16})/?", parts.path)
    return item[1] if item else ""
