"""The words of a rendered page: scripts and tags dropped, entities read, white space folded."""

import html
import re


def plain(page: str) -> str:
    page = re.sub(r"<script\b.*?</script>", " ", page, flags=re.S)
    return (
        re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]*>", " ", page))).replace(" ,", ",").strip()
    )
