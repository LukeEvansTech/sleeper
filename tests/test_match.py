import datetime as dt

import pytest
from sleeper import groups, match

EDWARD = {"set": "FMA", "who": "Edward Elric", "max": {"2": 1000}, "rawmax": {"2": 300}}
DEFAULTS = {"psa_1star_max": 80, "raw_1star_max": 20}


def test_stars_buckets():
    assert match.stars("Union Arena FMA Edward 3 Star Serial") == "3"
    assert match.stars("Edward SR** signature UE09BT") == "2"
    assert match.stars("Edward alt art FMA-1-011") == "1"
    assert match.stars("Edward Elric UE09BT common") == "-"


def test_bare_asterisk_is_a_separator_not_a_star():
    # listing 820176195712: a plain SR, the asterisks are punctuation
    assert match.stars("Lust * UE09BT/FMA-1-090 SR * Union Arena * Fullmetal Alchemist * NM") == "-"
    assert match.stars("*Sealed* Mikasa Ackermann (Winner) Attack on Titan Union Arena") == "-"
    assert match.stars("Union Arena | Father (SR*) | UE09BT/FMA-1-079 | NM") == "1"
    assert match.stars("Angel Devil (010) (R*) - UE22BT: CHAINSAW MAN") == "1"
    assert match.stars("Attack On Titan Vol. 2 / Mikasa Ackerman (066) / U*") == "1"


def test_union_arena_searches_use_set_words():
    (k1, q1), (k2, q2) = match.searches(EDWARD)
    assert (k1, k2) == ("psa", "raw")
    assert "psa 10" in q1 and "ue09bt" in q1
    assert q2.startswith("union arena fullmetal alchemist Edward Elric")


def test_free_form_want_without_rawq_has_psa_search_only():
    w = {"set": "DBS", "who": "Vegito", "q": "vegito bt7-118 psa 10"}
    assert match.searches(w) == [("psa", "vegito bt7-118 psa 10")]


def test_keep_needs_union_arena_marker_and_grade():
    t = "PSA 10 Edward Elric 2 Star Union Arena FMA"
    assert match.keep(EDWARD, "psa", t, t)
    assert not match.keep(EDWARD, "psa", "PSA 10 Edward Elric 2 Star", "")
    assert not match.keep(EDWARD, "psa", "Edward Elric 2 Star Union Arena", "")


def test_keep_drops_japanese_and_foreign_sellers():
    t = "PSA 10 Edward Elric Japanese Union Arena"
    assert not match.keep(EDWARD, "psa", t, t)
    t2 = "PSA 10 Edward Elric Union Arena 2 star"
    assert not match.keep(EDWARD, "psa", t2, t2 + " Located in Japan")


def test_japanese_want_takes_japanese_titles_and_sellers():
    w = {"set": "PKM", "who": "Hoopa", "q": "hoopa psa 10", "id": "hoopa", "lang": "japanese"}
    t = "PSA 10 Hoopa 155/XY-P Movie Promo 2015 Pokemon Card Japanese"
    assert match.keep(w, "psa", t, t + " Located in Japan")
    assert not match.keep({**w, "lang": None}, "psa", t, t)
    assert not match.keep(w, "psa", "PSA 10 Hoopa Japanese proxy", "")  # still not a fake
    assert not match.keep(w, "psa", "PSA 10 Hoopa Korean", "")  # nor another language
    assert not match.keep(w, "psa", t, t + " Located in China")
    denji = {"set": "CSM", "who": "Denji", "cards": "UA16BT/CSM-1-001", "lang": "japanese"}
    t3 = "PSA 10 Union Arena Chainsaw Man Denji UA16BT/CSM-1-001 Japanese"
    assert match.keep(denji, "psa", t3, t3)  # a Japanese set code is not foreign
    for code in ("UE22BT/CSM-1-001 English", "UEX07BT/CSM-1-001", "UEPR/CSM-1-001"):
        t4 = f"PSA 10 Union Arena Chainsaw Man Denji {code}"
        assert not match.keep(denji, "psa", t4, t4 + " Located in Japan"), code  # English prints


def test_japanese_union_arena_promo_needs_no_english_set_hint():
    rei = {"set": "EVA", "who": "Rei", "match": "Rei Ayanami", "cards": "UAPR/EVA-1-071 R"}
    t = "PSA 10 Rei Ayanami Evangelion UAPR Japanese"
    assert match.keep({**rei, "lang": "japanese"}, "psa", t, t + " Located in Japan")
    assert not match.keep(rei, "psa", t, t)
    for t in (
        "PSA 10 Rei Ayanami Union Arena UA44ST Japanese",
        "PSA 10 Rei Ayanami EX10BT Japanese",
    ):
        assert match.keep({**rei, "lang": "japanese"}, "psa", t, t), t


def test_chinese_want_takes_chinese_titles_and_sellers():
    w = {"set": "PKM", "who": "Sylveon", "q": "sylveon psa 10", "id": "sylveon", "lang": "chinese"}
    t = "PSA 10 2026 Pokemon TCG Sylveon ex CSV9.5C-234/208 SAR Exclusive Chinese"
    assert match.keep(w, "psa", t, t + " Located in Hong Kong")
    assert not match.keep(w, "psa", "PSA 10 Sylveon ex SAR Japanese", "")
    assert not match.keep(w, "psa", t, t + " Located in Japan")
    assert not match.keep(w, "psa", "PSA 10 Sylveon ex Spanish", " Located in Hong Kong")


def test_cn_titles_and_uk_sellers():
    w = {"set": "PKM", "who": "Sylveon", "q": "sylveon psa 10", "id": "sylveon", "lang": "chinese"}
    t = "The Pokémon Company Sylveon ex 234/208 CSV 9.5 CS CN Holo SAR 270HP PSA 10"
    assert match.keep(w, "psa", t, t + " Located in United Kingdom")  # a UK seller, no import VAT
    edward = "PSA 10 Edward Elric 2 Star Union Arena UE07BT"
    assert match.keep(EDWARD, "psa", edward, edward + " Located in United Kingdom")
    for cn in ("PSA 10 Edward Elric 2 Star Union Arena CN", "PSA 10 Edward Elric CSV 9.5 SAR"):
        assert not match.keep(EDWARD, "psa", cn, cn), cn  # a Chinese print, for an English want


def test_psa_wants_take_psa_slabs_only():
    for t in (
        "TAG 10 Edward Elric 2 Star Union Arena (PSA 10 equivalent)",
        "BGS 9.5 Edward Elric 2 Star Union Arena PSA 10 candidate",
        "CGC 10 Pristine Edward Elric 2 Star Union Arena PSA 10",
        "Edward Elric 2 Star Union Arena ACE 10 not PSA 10",
        "TAG 9 Edward Elric 2 Star Union Arena PSA 10 candidate",
        "TAG GEM MINT 10 Edward Elric 2 Star Union Arena PSA 10 equivalent",
    ):
        assert not match.keep(EDWARD, "psa", t, t), t
    t = "PSA 10 Edward Elric 2 Star Union Arena"
    assert match.keep(EDWARD, "psa", t, t)
    ace = {"set": "FIN", "who": "Ace", "q": "ace psa 10", "id": "ace"}
    assert match.keep(ace, "psa", "PSA 10 Ace Final Fantasy", "")  # a card named Ace
    assert match.keep(ace, "psa", "Final Fantasy Ace Gem Mint PSA 10", "")
    assert match.keep(ace, "psa", "Final Fantasy Ace Graded PSA 10", "")
    assert match.keep(ace, "psa", "Final Fantasy Ace 10-131S PSA 10", "")  # a card number


def test_japanese_wants_search_japanese_titles():
    rei = {"set": "EVA", "who": "Rei", "match": "Rei Ayanami", "lang": "japanese", "raw": False}
    assert "uapr" in match.searches(rei)[0][1]
    assert "uapr" not in match.searches({**rei, "lang": None})[0][1]
    eren = {"set": "AOT", "who": "x", "match": "Eren Yeager & Mikasa Ackerman", "lang": "japanese"}
    q = match.searches(eren)[0][1]
    assert len(q) <= 100 and "uapr" in q and "ue10bt" not in q  # the Browse API's limit


def test_raw_must_be_ungraded_and_starred():
    assert match.keep(EDWARD, "raw", "Union Arena Edward Elric 2 star", "")
    assert not match.keep(EDWARD, "raw", "Union Arena Edward Elric 2 star BGS 9.5", "")
    assert not match.keep(EDWARD, "raw", "Union Arena Edward Elric common", "")


def test_dbs_autographs_are_not_the_printed_signature():
    w = {"set": "DBS", "who": "Vegito", "q": "x"}
    assert not match.keep(w, "psa", "Vegito SPR PSA 10 signed by Sabat", "")
    assert match.keep(w, "psa", "Vegito SPR PSA 10 BT7-118", "")


def test_ceilings():
    assert match.ceiling(EDWARD, "psa", "2", DEFAULTS) == 1000
    assert match.ceiling(EDWARD, "psa", "1", DEFAULTS) == 80
    assert match.ceiling(EDWARD, "psa", "3", DEFAULTS) is None
    assert match.ceiling(EDWARD, "raw", "2", DEFAULTS) == 300
    assert match.ceiling(EDWARD, "raw", "1", DEFAULTS) == 20
    assert match.ceiling({"max": {"any": 50}}, "psa", "-", DEFAULTS) == 50


def test_money_and_shipping():
    assert match.money("$1,234.50") == 1234.5
    assert match.money("") == 0.0
    assert match.shipping("Buy It Now +$5.64 delivery Located in United States") == 5.64
    assert match.shipping("Free delivery") == 0.0
    assert match.shipping("Buy It Now") is None


def test_a_countdown_is_read_up_to_thirty_days():
    assert match.left_of("3 bids 1d 4h left") == ("1d 4h left", dt.timedelta(days=1, hours=4))
    assert match.left_of("30d left")[1] == dt.timedelta(days=30)
    assert match.left_of("45d left") == ("", None)
    assert match.left_of("Buy It Now") == ("", None)


def test_terms_of_a_search_card_come_from_the_text_after_its_title():
    title = "Cloud PSA 10 free shipping"
    r = {"title": title, "text": f"{title} $30.00 +$4.50 delivery 3 bids 35m left"}
    assert match.terms(r) == (4.5, "3 bids", "35m left", dt.timedelta(minutes=35))
    assert match.terms({**r, "text": f"{title} $30.00"}) == (None, "", "", None)


def test_raw_any_ceiling():
    w = {"rawmax": {"any": 50}}
    assert match.ceiling(w, "raw", "-", DEFAULTS) == 50
    assert match.ceiling(w, "raw", "1", DEFAULTS) == 50


def test_star_ceiling_beats_any():
    assert match.ceiling({"max": {"1": 80, "any": 1000}}, "psa", "1", DEFAULTS) == 80
    assert match.ceiling({"max": {"1": 80, "any": 1000}}, "psa", "2", DEFAULTS) == 1000


def test_raw_false_skips_rawq():
    assert match.searches({"q": "a", "rawq": "b", "raw": False}) == [("psa", "a")]


def test_match_words_apply_with_custom_query():
    w = {"set": "FIN", "who": "Cloud", "q": "cloud psa 10", "match": "cloud strife"}
    assert not match.keep(w, "psa", "PSA 10 Tifa Lockhart", "")
    assert match.keep(w, "psa", "PSA 10 Cloud Strife surge foil", "")


def test_hyphenated_and_triple_asterisk_stars():
    assert match.stars("Edward 2-Star UE09BT") == "2"
    assert match.stars("Edward SR*** serial") == "3"
    assert match.stars("Edward SR***") == "3"


def test_digit_star_symbol():
    assert match.stars("Edward 2★ UE09BT") == "2"
    assert match.stars("Edward 3☆ serial") == "3"
    for title, expected in (("2★Foil", "2"), ("2★Alt Art", "2"), ("1★SR", "1"), ("3☆Foil", "3")):
        assert match.stars(title) == match.stated_stars(title) == expected


def test_title_naming_an_unlisted_card_number_is_another_card():
    w = {"set": "EVA", "who": "Production Model-02", "cards": "081, 082"}
    assert not match.keep(w, "raw", "Union Arena Production Model-02 UE15BT/EVA-1-083 SR* NM", "")
    assert match.keep(w, "raw", "Union Arena Production Model-02 UE15BT/EVA-1-081 SR* NM", "")
    aki = {"set": "CSM", "who": "Aki Hayakawa", "cards": "UE22BT/CSM-1-056_p1 SR★★"}
    assert not match.keep(
        aki, "raw", "Union Arena Aki Hayakawa Chainsaw Man UE22BT/CSM-1-053 U*", ""
    )
    assert match.card_numbers("011, 012 (1★, 2★), 040, UEPR 010/012/039") == {
        "010",
        "011",
        "012",
        "039",
        "040",
    }


def test_card_numbers_accept_ids_without_a_set_prefix():
    assert match.card_numbers("EVA-1-081") == {"081"}
    assert match.card_numbers("UE15BT/EVA-1-082_p1 SR★, 081") == {"081", "082"}
    w = {"set": "EVA", "who": "Production Model-02", "cards": "EVA-1-081"}
    assert match.keep(w, "raw", "Union Arena Production Model-02 UE15BT/EVA-1-081 SR* NM", "")


def test_card_numbers_read_parallels_and_action_points():
    assert match.card_numbers("EVA-1-081_p1") == {"081"}
    assert match.card_numbers("AP03, AP04") == {"AP03", "AP04"}
    w = {"set": "CSM", "who": "CSM Action Point cards", "q": "x", "cards": "AP03"}
    assert match.keep(w, "psa", "PSA 10 Union Arena Chainsaw Man CSM-1-AP03 Action Point", "")
    odd = {"set": "EVA", "who": "Rei", "cards": "the blue one"}  # nothing readable: no check
    assert match.keep(odd, "raw", "Union Arena Rei Ayanami UE15BT/EVA-1-010 R* NM", "")


def test_title_parallel_suffix_and_hyphenated_lists():
    w = {"set": "EVA", "who": "Production Model-02", "cards": "081-082"}
    assert match.card_numbers("081-082") == {"081", "082"}
    assert not match.keep(w, "raw", "Union Arena Production Model-02 EVA-1-083_p1 SR* NM", "")
    assert match.keep(w, "raw", "Union Arena Production Model-02 EVA-1-082_p1 SR* NM", "")


def test_hyphenated_action_point_lists():
    assert match.card_numbers("AP03-AP04") == {"AP03", "AP04"}


def test_single_print_wants_check_bare_numbers_and_stars():
    w = {
        "set": "FMA",
        "who": "Edward Elric · 012 SR★★",
        "match": "Edward Elric",
        "cards": "UE09BT/FMA-1-012_p1 SR★★",
    }
    assert match.print_of(w) == ("012", "2")
    assert match.print_of({"cards": "UEPR/FMA-1-039_p2 U"}) == ("039", "-")
    assert match.print_of({"cards": "UE09BT/FMA-1-012_p1 SR★★, UE09BT/FMA-1-040_p1 SR★"}) is None

    def keep(t):
        return match.keep(w, "psa", t, t)

    assert keep("Union Arena Edward Elric (012) 2 Star PSA 10")
    assert keep("Union Arena Edward Elric 2 star psa 10 pop 1/250")  # a serial is not a card number
    assert not keep("Union Arena Edward Elric #040 2 star psa 10")
    assert not keep("Union Arena Edward Elric 1 star psa 10")
    assert match.comp_id({"_id": 5, "family": 2}) == 2 and match.comp_id({"_id": 5}) == 5


def test_starred_print_takes_no_slab_without_a_star():
    w = {"set": "FMA", "who": "Lanfan", "cards": "UE09BT/FMA-1-023_p1 SR★"}
    plain = "2025 UNION ARENA UE09BT/FMA FULL METAL ALCHEMIST #023 LANFAN PSA 10"
    assert match.why_dropped(w, "psa", plain, plain) == "unstarred"
    for said in (
        "SR One Star",
        "SR 1st Star",
        "SR One - Star",
        "1st  Star",
        "1  Star",
        "SR1-Star",
        "Alt Art",
    ):
        t = f"Union Arena Lanfan 023 Fullmetal Alchemist {said} PSA 10"
        assert match.stars(t) == "1" and match.keep(w, "psa", t, t), said
    for said in ("Two Star", "2nd Star"):
        t = f"Union Arena Lanfan 023 {said} PSA 10"
        assert match.stars(t) == "2" and match.why_dropped(w, "psa", t, t) == "stars", said
    assert match.stars("Negative Energy One-Star Ball BT10-119 PSA 10") == "-"  # its name
    promo = w | {"cards": "UEPR/FMA-1-023 UR"}  # a print with no star has none to ask for
    assert match.keep(promo, "psa", plain, plain)


def test_print_of_needs_one_print_and_reads_unknown_rarity():
    assert match.print_of({"cards": "UE15BT/EVA-1-082_p1 SR★, 081"}) is None  # another card too
    assert match.print_of({"cards": "UE09BT/FMA-1-012_p1 SR★★, FMA-1-012_p2 SR★"}) is None
    assert match.print_of({"cards": "UE22BT/CSM-1-056_p1"}) == ("056", None)
    w = {"set": "CSM", "who": "Aki", "cards": "UE22BT/CSM-1-056_p1"}
    title = "Union Arena Chainsaw Man Aki CSM-1-056 2 Star PSA 10"
    assert match.keep(w, "psa", title, title)  # unknown rarity: any star count passes


def test_stated_stars_ignores_generic_art_words():
    assert match.stated_stars("Edward Elric FMA-1-012_p1 Parallel PSA 10") == "-"
    assert match.stated_stars("Edward SR*** PSA 10") == "3"
    assert match.stated_stars("Edward 1-star alt art") == "1"
    assert match.stated_stars("Edward U* foil") == "1" and match.stated_stars("Edward R** x") == "2"
    w = {
        "set": "FMA",
        "who": "Edward",
        "match": "Edward Elric",
        "cards": "UE09BT/FMA-1-012_p1 SR★★",
    }
    t = "Union Arena Edward Elric FMA-1-012_p1 Parallel PSA 10"
    assert match.keep(w, "psa", t, t)


def test_spaced_serial_is_not_a_card_number():
    assert match.BARE_NO.findall("Union Arena Edward Elric 3 Star Serial #001 /250 PSA 10") == []
    assert match.BARE_NO.findall("Union Arena Lanfan (023) SR*") == ["023"]


def test_caution_is_for_raw_listings_only():
    w = {"raw_caution": " Proxies are sold. "}
    assert match.caution(w, "raw") == "Proxies are sold."
    assert match.caution(w, "psa") == ""
    assert match.caution({}, "raw") == ""


def test_psa_10_prospects_are_not_slabs():
    w = {"set": "PKM", "who": "Hoopa", "q": "hoopa psa 10"}
    for t in [
        "Hoopa #155/XY-P Movie Promo Holo 2015 Sealed NM PSA 10 CONTENDER",
        "Hoopa 155/XY-P potential PSA 10",
        "Hoopa XY-P 155 PSA 10?",
        "PSA 10 READY! Hoopa 155/XY-P Holo",
        "Hoopa 155/XY-P Holo PSA 10+ Likely",
        "Hoopa 155/XY-P PSA 10 ready to grade",
        "Likely PSA 10 Hoopa 155/XY-P",
    ]:
        assert not match.keep(w, "psa", t, ""), t
    assert match.keep(w, "psa", "PSA 10 Hoopa 155/XY-P Movie Promo GEM MINT", "")


def test_ready_to_ship_is_not_a_psa_10_prospect():
    w = {"set": "PKM", "who": "Hoopa", "q": "hoopa psa 10"}
    assert match.keep(w, "psa", "Hoopa 155/XY-P GEM MINT PSA 10 READY TO SHIP", "")
    assert match.keep(w, "psa", "Hoopa 155/XY-P GEM MINT PSA 10 READY FOR DISPATCH", "")
    assert match.keep(w, "psa", "Hoopa 155/XY-P PSA 10 Ready-to-ship", "")
    assert match.keep(w, "psa", "Hoopa 155/XY-P PSA 10 READY STOCK US SELLER", "")
    assert match.keep(w, "psa", "Hoopa 155/XY-P PSA 10 Contenders promo", "")


def test_a_slab_titled_psa10_is_not_a_raw_copy():
    w = {"set": "FIN", "who": "Seifer", "q": "seifer psa 10", "id": "seifer", "nostar": True}
    slab = "2025 MTG FINAL FANTASY 0534 SEIFER ALMASY BORDERLESS SURGE FOIL PSA10"
    assert match.why_dropped(w, "raw", slab, slab) == "graded"
    assert match.why_dropped(w, "psa", slab, slab) is None
    loose = "Seifer Almasy (Borderless) (Surge Foil) [FIN - 534]"
    assert match.why_dropped(w, "raw", loose, loose) is None


def test_a_raw_copy_for_a_foil_want_must_say_foil():
    w = {"set": "SLD", "who": "Meteorfall", "q": "meteorfall", "nostar": True, "foil": True}
    plain, foil = "Meteorfall Secret Lair NM", "Meteorfall Secret Lair Rainbow Foil NM"
    assert match.why_dropped(w, "raw", plain, plain) == "foil"
    assert match.why_dropped(w, "raw", foil, foil) is None
    assert match.why_dropped(w, "psa", plain + " PSA 10", "") is None  # the slab label decides
    assert match.why_dropped({**w, "foil": False}, "raw", plain, plain) is None
    assert match.says_foil("Surge Foil, not foiled twice") and match.says_foil("NONFOIL and Foil")
    for no in ("Non-Foil", "Nonfoil", "Non Foil", "Not Foil", "Non - Foil", "No foil"):
        assert match.why_dropped(w, "raw", f"Meteorfall {no} NM", "") == "foil"


@pytest.mark.parametrize(
    "finish",
    [
        "NONE SURGE FOIL",
        "non-surge",
        "NonSurge",
        "not a surge foil",
        "no – surge foil",
        "Not the surge foil",
        "isn't surge foil",
        "without surge foil",
        "not in surge foil",
        "non-surged foil",
        "No Surgefoils",
        "not borderless surge foil",
        "isn't surge foil".replace("'", ""),  # sellers omit the apostrophe
        "w/o surge foil",
        'Not "Surge Foil"',
        "not extended-art surge foil",
        "not-a-surge foil",
        "NOT (SURGE FOIL)",
        "not extended art surge foil",
    ],
)
def test_denied_surge_overrides_a_matching_number_and_foil(finish):
    w = {
        "who": "Example HOC #84 Borderless, Surge Foil",
        "q": "example psa",
        "need": r"\b0*84\b|surge",
        "nostar": True,
        "foil": True,
    }
    title = f"FOIL ({finish}) Example HOC 0084"
    assert match.why_dropped(w, "raw", title, "") == "surge"
    assert match.why_dropped(w, "psa", title + " PSA 10", "") == "surge"
    assert match.keep(w | {"who": "Example HOC #84 Foil"}, "raw", title, "")
    assert match.keep(w, "raw", "Example 0084 (Surge Foil)", "")
    assert match.keep(w, "psa", "Example 0084 PSA 10", "")


@pytest.mark.parametrize(
    "phrase",
    [
        "Damage: None. Surge Foil",
        "Creases? No! Surge Foil",
        "Card No. Surge Foil",
        "Non-Borderless Surge Foil",
        "Damage: None - Surge Foil",
        "Creases: No (Surge Foil)",
        "Surge Foil: No damage",
    ],
)
def test_a_negative_in_another_phrase_does_not_deny_the_finish(phrase):
    w = {"who": "Example HOC #84 Surge Foil", "q": "example surge foil"}
    assert match.keep(w, "psa", f"Example 84 PSA 10 {phrase}", "")


@pytest.mark.parametrize("key", ["id", "need"])
def test_a_denied_word_alone_cannot_satisfy_a_required_surge_pattern(key):
    w = {"who": "Example HOC #84", "q": "example psa"}
    title = "Example 84 Non-Surge Foil PSA 10"
    assert match.wrong_finish(w | {key: r"\bsurge\b"}, title)
    assert match.wrong_finish(w | {key: r"surge ?foil"}, "Example 84 No Surgefoil PSA 10")
    assert not match.wrong_finish(w | {key: r"84|surge"}, title)
    assert not match.wrong_finish(w | {key: r"non[- ]?surge"}, title)
    assert not match.wrong_finish(w | {key: r"^(?!.*surge).*84"}, title)


def test_surge_only_in_a_search_and_exclusions_in_a_plain_foil_search():
    w = {"who": "Example HOC #84", "q": "example psa", "nostar": True}
    title = "Example Foil (NONE SURGE FOIL)"
    assert not match.keep(w | {"rawq": "example surge foil"}, "raw", title, "")
    assert match.wrong_finish(w | {"foil": True, "rawq": 'example "surge foil"'}, title)
    assert not match.keep(w | {"rawq": "example surge foil -nonsurge"}, "raw", title, "")
    for excluded in ("-surge foil", "-(etched, surge foil)", '-"neon surge foil"'):
        assert match.keep(w | {"rawq": f"example foil {excluded}"}, "raw", title, "")
    assert not match.keep(w | {"who": "Example HOC #84 Surgefoil"}, "raw", title, "")
    assert not match.keep(w | {"set": "HOC", "q": "example surge psa 10"}, "raw", title, "")
    assert not match.wrong_finish({"set": "PKM", "q": "Lt. Surge Raichu"}, title)
    assert match.keep(w | {"who": "Example HOC #84 Non-Surge Foil"}, "raw", title, "")


@pytest.mark.parametrize("finish", ["", " Foil"])
def test_surge_in_the_card_name_does_not_require_a_surge_foil(finish):
    w = {
        "set": "WHO",
        "catalogue": "mtg|en|WHO|84",
        "who": "Surge of Brilliance WHO #84" + finish,
        "q": "Surge of Brilliance 84 psa 10",
        "match": "Surge",
    }
    assert match.keep(w, "psa", "Surge of Brilliance 84 Foil (Non-Surge Foil) PSA 10", "")


@pytest.mark.parametrize("query", ["(foil,surge)", '("surge foil",foil)', "(foil, surge foil)"])
def test_a_search_alternative_does_not_require_a_surge_foil(query):
    w = {"set": "HOC", "who": "Example HOC #84", "q": f"example {query} psa 10"}
    assert not match.wrong_finish(w, "Example 84 non-surge foil")
    assert match.wrong_finish(w | {"q": f"example {query} surge foil"}, "Example 84 non-surge foil")


def test_a_known_surge_printing_matches_the_badge_even_with_a_neutral_query():
    w = {"who": "Cloud, Midgar Mercenary FIN #0520", "set": "FIN", "q": "cloud 520"}
    title = "Cloud 0520 Foil (NONE SURGE FOIL) PSA 10"
    assert match.why_dropped(w, "psa", title, "") == "surge"
    assert not match.wrong_finish(w | {"who": "Example FIN #520"}, title)
    for finish in ("Non-Surge Foil", "Etched Foil", "Non-foil"):
        assert not match.wrong_finish(w | {"who": w["who"] + " " + finish}, title)


def test_a_want_that_says_non_surge_is_not_grouped_as_a_surge_foil():
    who = "Example HOC #84 Borderless, "
    assert groups.rarity({"who": who + "Non-Surge Foil"}) == "Borderless"
    assert groups.rarity({"who": who + "Surge Foil"}) == "Surge foil"


def test_a_want_of_any_grade_takes_lower_psa_slabs_in_their_own_bucket():
    w = {"_id": 1, "who": "Duncan Idaho", "q": "duncan idaho dune secret lair psa", "nostar": True}
    anyg = {**w, "grades": "any"}
    assert match.why_dropped(w, "psa", "Duncan Idaho Secret Lair PSA 9", "") == "grade"
    assert match.why_dropped(anyg, "psa", "Duncan Idaho Secret Lair PSA 9", "") is None
    assert match.why_dropped(anyg, "psa", "Duncan Idaho Secret Lair CGC 9", "") is not None
    assert match.why_dropped(anyg, "psa", "Duncan Idaho Secret Lair PSA ready", "") == "grade"
    assert match.why_dropped(anyg, "psa", "Duncan Idaho potential PSA 9", "") == "prospect"
    assert match.why_dropped(anyg, "psa", "Duncan Idaho PSA 9?", "") == "prospect"
    for title, want in (
        ("Duncan Idaho PSA 9 MINT", "g9"),
        ("Duncan Idaho PSA9", "g9"),
        ("Duncan Idaho PSA NM-MT 8.5", "g8.5"),
        ("Duncan Idaho PSA 10 GEM MINT", "-"),
        ("Duncan Idaho SLD #808 PSA GEM MT 10", "-"),
        ("Duncan Idaho PSA POP 1 MINT 9", "-"),  # a pop count is not a grade
    ):
        assert match.bucket(anyg, "psa", title) == want, title
    assert match.bucket(w, "psa", "Duncan Idaho PSA 9") == "-"  # a PSA 10 want has no grade bucket
    assert match.bucket(anyg, "raw", "Duncan Idaho like a PSA 9") == "-"
    assert match.label("psa", "g9") == "PSA 9" and match.label("psa", "2") == "PSA 10"
    assert match.label("raw") == "raw"
    assert match.star_label("g9") == "" and match.star_label("2") == "2★"
    assert match.star_label("-") == "" and match.star_label("") == ""
    # stars stay apart within a grade
    assert match.bucket(anyg | {"set": "FMA"}, "psa", "Edward Elric 2 star PSA 9") == "g9s2"
    assert match.label("psa", "g9s2") == "PSA 9" and match.star_label("g9s2") == "2★"
    caps = {**anyg, "max": {"g9": 50, "any": 300}}
    assert (
        match.ceiling(caps, "psa", "g9s2", {}) == 50 and match.ceiling(caps, "psa", "g9", {}) == 50
    )
    assert (
        match.ceiling(caps, "psa", "g8", {}) == 300 and match.ceiling(caps, "psa", "-", {}) == 300
    )
    assert match.why_dropped(anyg, "psa", "Duncan Idaho PSA POP 1 MINT 9", "") == "grade"
    ua = {"_id": 2, "who": "Edward Elric", "set": "FMA", "grades": "any"}
    assert " psa 10 " not in match.searches(ua)[0][1] and " psa " in match.searches(ua)[0][1]
    assert " psa 10 " in match.searches({**ua, "grades": None})[0][1]


def test_the_want_form_keeps_a_grade_buckets_ceiling():
    from sleeper import wantform

    form = {"who": "Duncan Idaho", "set": "DUNE", "q": "duncan idaho psa", "max_any": "150"}
    form["extra"] = '{"grades": "any", "max": {"g9": 50, "any": 300}}'
    assert wantform.spec_from_form(form)["max"] == {"g9": 50, "any": 150.0}
    form["extra"] = '{"grades": "any", "max": {"g9": "oops"}}'
    with pytest.raises(ValueError, match="ceiling in Advanced JSON"):
        wantform.spec_from_form(form)


def test_an_unchanged_save_keeps_every_ceiling_without_a_box():
    from sleeper import wantform

    w = {"who": "Duncan Idaho", "set": "DUNE", "q": "duncan idaho psa"}
    w |= {"max": {"-": 30, "2": 90.0, "g9": 50}, "rawmax": {"-": 5, "any": 8.0}}
    form = {k: w[k] for k in ("who", "set", "q")} | {"extra": wantform.advanced(w)}
    form |= {f"{p}_{b}": str(w[p].get(b, "")) for p in ("max", "rawmax") for b in wantform.BUCKETS}
    assert wantform.spec_from_form(form)["max"] == w["max"]
    assert wantform.spec_from_form(form)["rawmax"] == w["rawmax"]
    form["extra"] = "{}"  # taken out of Advanced: gone
    assert wantform.spec_from_form(form)["max"] == {"2": 90.0}


def test_a_slab_titled_with_a_grade_but_no_grader_is_not_a_raw_copy():
    w = {"_id": 1, "who": "Cloud", "q": "cloud psa 10", "rawq": "cloud", "nostar": True}
    slab = "MTG Cloud, Midgar Mercenary Chocobo Track Foil - Final Fantasy - Pristine 10"
    assert match.why_dropped(w, "raw", slab, "") == "graded"
    assert match.why_dropped(w, "raw", "Cloud Midgar Mercenary GEM MINT 10 slab", "") == "graded"
    assert match.why_dropped(w, "raw", "Cloud, Midgar Mercenary pristine, pack fresh", "") is None


def test_serialized_listing_is_not_a_lower_star_print():
    w = {"set": "AOT", "who": "Eren Jaeger", "match": "eren", "cards": "UE10BT/AOT-1-092_p1 SR★★"}
    serial = "2026 UNION ARENA ATTACK ON TITAN EREN JAEGER SIGNED SERIALIZED AP 25/25 PSA 10"
    assert match.why_dropped(w, "psa", serial, "") == "stars"
    ok = "Union Arena Attack on Titan Eren Jaeger Signature Parallel PSA 10"
    assert match.why_dropped(w, "psa", ok, "") is None
    stated = "Union Arena Attack on Titan Eren Jaeger SR★★ Signature non-serial PSA 10"
    assert match.why_dropped(w, "psa", stated, "") is None


def test_a_psa_10_is_known_however_the_seller_writes_it():
    w = {"_id": 1, "set": "PKM", "who": "Hoopa", "q": "hoopa psa 10", "nostar": True}
    anyg = {**w, "grades": "any"}
    for said in (
        "PSA-10",
        "PSA - 10",
        "PSA: 10",
        "PSA Mint 10",
        "PSA Graded 10",
        "(PSA) 10",
        "PSA Gem-Mint 10",
        "PSA GEM MINT",
        "PSA10",
        "PSA 10/Gem Mint",
    ):
        t = f"Hoopa 155/XY-P {said} Movie Promo"
        assert match.why_dropped(w, "psa", t, "") is None, t
        assert match.why_dropped(anyg, "psa", t, "") is None, t
        assert match.bucket(anyg, "psa", t) == "-", t
        assert match.why_dropped(w, "raw", t, "") == "graded", t
    for said in (
        "PSA POP 10",
        "PSA 1",
        "PSA-1",
        "PSA-9",
        "PSA: 9",
        "PSA Mint 9",
        "(PSA) 9 pop 10",
        "PSA - 10/102",
        "PSA Graded 100/102",
        "PSA ready, 10 photos",
        "(not PSA) lot of 10",
    ):
        t = f"Hoopa {said} Movie Promo"
        assert match.why_dropped(w, "psa", t, "") == "grade", t
    assert match.bucket(anyg, "psa", "Hoopa 155/XY-P PSA-9") == "g9"
    assert match.bucket(anyg, "psa", "Hoopa 155/XY-P (PSA) 8.5") == "g8.5"


def test_a_prospect_is_known_however_the_seller_writes_psa_10():
    w = {"set": "PKM", "who": "Hoopa", "q": "hoopa psa 10"}
    for t in (
        "Hoopa 155/XY-P PSA-10 contender",
        "Hoopa 155/XY-P potential PSA-10",
        "Hoopa 155/XY-P PSA: 10?",
        "Hoopa 155/XY-P PSA Mint 10 candidate",
        "Hoopa 155/XY-P PSA Graded 10 potential",
        "Hoopa 155/XY-P possible (PSA) 10",
    ):
        assert match.why_dropped(w, "psa", t, "") == "prospect", t
    assert match.keep(w, "psa", "Hoopa 155/XY-P PSA-10 READY TO SHIP", "")


def test_tag_ace_and_ars_are_graders_only_before_a_grade():
    w = {"_id": 1, "set": "PKM", "who": "Any", "q": "x psa 10", "rawq": "x", "nostar": True}
    for t in (
        "Pikachu & Zekrom GX Tag Team 33/181 Team Up NM",
        "Pikachu & Zekrom GX (Tag Team) SM168 Black Star Promo",
        "Gengar & Mimikyu TAG TEAM GX 53/181 Ultra Rare",
        "Prime Catcher ACE SPEC 157/162 Temporal Forces NM",
        "Master Ball ACE SPEC Rare Holo Near Mint",
        "Gengar & Mimikyu SM 9 TAG TEAM 53/181",
        "Pikachu & Zekrom GX #33 Tag Team",
        "Final Fantasy Ace 10-131S NM",
        "Final Fantasy Ace Mint condition",
        "Ungraded Tag Team Reshiram & Charizard GX 20/214",
    ):
        assert match.why_dropped(w, "raw", t, "") is None, t
    for t in (
        "TAG 10 Pikachu",
        "TAG10 Pikachu",
        "TAG-9 Pikachu",
        "Pikachu TAG: 8.5",
        "Pikachu TAG GEM MINT 10",
        "Pikachu TAG Mint 9",
        "Pikachu TAG Pristine",
        "Pikachu TAG Graded",
        "Pikachu ACE slab",
        "Pikachu graded by TAG",
        "Pikachu ACE Grading 10",
        "Pikachu & Zekrom GX Tag Team 33/181 TAG 10",
        "Pikachu & Zekrom GX Tag Team 33/181 PSA 9",
        "Pikachu & Zekrom GX Tag Team 33/181 CGC9.5",
        "Pikachu ARS 10+",
        "Pikachu 9.5 TAG",
        "Pikachu 10 (TAG)",
        "Pikachu & Zekrom GX Tag Team 33/181 9 TAG",
    ):
        assert match.why_dropped(w, "raw", t, "") == "graded", t
