"""The words of a rendered page: tags dropped, entities read, white space folded."""

import html
import re


def plain(page: str) -> str:
    return (
        re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]*>", " ", page))).replace(" ,", ",").strip()
    )
