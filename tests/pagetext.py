"""The words of a rendered page: scripts and tags dropped, entities read, white space folded."""

import html
import re


def plain(page: str) -> str:
    page = re.sub(r"<script\b.*?</script>", " ", page, flags=re.S)
    return (
        re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]*>", " ", page))).replace(" ,", ",").strip()
    )


def confirmation(client, path: str) -> dict:
    """Read the hidden fields from the page that asks before deleting."""
    page = client.get(path)
    action = path.partition("?")[0]
    assert page.status_code == 200 and f'action="{action}"' in page.text
    assert ">Cancel</a>" in page.text
    return dict(re.findall(r'type="hidden" name="([^"]+)" value="([^"]*)"', page.text))


def delete_want(client, want_id: int):
    path = f"/wants/{want_id}/delete"
    assert (
        client.post(path, data=confirmation(client, path), follow_redirects=False).status_code
        == 303
    )
