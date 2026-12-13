"""The email a person receives must not change when its plumbing does.

``golden/summary_email.json`` was captured from the code before it moved onto fieldkit's mail and
images modules. Set UPDATE_GOLDEN=1 to write it again (only when the email is meant to change).
"""

# pylint: disable=redefined-outer-name

import io
import json
import os
import smtplib
import subprocess
import urllib.error
import urllib.request
from email import message_from_bytes, policy
from email.utils import parsedate_to_datetime
from pathlib import Path

import pytest
from fieldkit import net
from PIL import Image
from sleeper import config, summary

GOLDEN = Path(__file__).parent / "golden" / "summary_email.json"
EBAY = "https://i.ebayimg.com/images/g/{}/s-l140.jpg"


def photo(n: int) -> bytes:
    """What the CDN serves for s-l225: the long side is 225 pixels."""
    size = (161, 225) if n % 2 else (225, 169)
    out = io.BytesIO()
    Image.new("RGB", size, ((n * 37) % 256, (n * 91) % 256, 120)).save(out, "JPEG", quality=85)
    return out.getvalue()


class Resp:
    def __init__(self, data: bytes):
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def read(self, n=-1):
        return self.data[:n] if n >= 0 else self.data


class FakeSMTP:
    log: list = []
    sent: list = []

    def __init__(self, host, port=0, timeout=None, **_kw):
        FakeSMTP.log.append(("connect", host, port, timeout))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def ehlo(self):
        FakeSMTP.log.append(("ehlo",))

    def has_extn(self, name):
        return name == "starttls"

    def starttls(self, **kw):
        FakeSMTP.log.append(("starttls", sorted(kw)))

    def send_message(self, msg):
        FakeSMTP.sent.append(msg)
        return {}


def deals():
    """Two ending, 45 graded, 30 raw: 72 cards shown, so the 60-photo cap bites. One card has no
    photo, one photo link is not eBay's, one download fails, two cards share a photo."""

    def r(n, kind):
        return {"item_id": f"i{n}", "kind": kind, "img": EBAY.format(n)}

    ending = [r(900, "psa"), {"item_id": "i901", "kind": "psa", "img": ""}]
    graded = [r(n, "psa") for n in range(45)]
    graded[1]["img"] = "http://10.0.0.5/private.jpg"
    graded[4]["img"] = EBAY.format("fail")
    graded[7]["img"] = ending[0]["img"]
    raw = [r(100 + n, "raw") for n in range(30)]
    return {"ending": ending, "new_graded": graded, "new_raw": raw}


def render(g, img):
    cards = g["ending"][:40] + g["new_graded"][:40] + g["new_raw"][:40]
    html = "<html><body>" + "".join(f'<p>{c["item_id"]}<img src="{img(c)}"></p>' for c in cards)
    return html + "</body></html>", "\n".join(c["item_id"] for c in cards)


def body(msg, kind: str) -> str:
    part = msg.get_body((kind,))
    assert part is not None
    return part.get_content()


def capture(msg) -> dict:
    raw = message_from_bytes(msg.as_bytes(), policy=policy.default)
    html = body(raw, "html")
    cids = [p["Content-ID"] for p in raw.walk() if p.get_content_type() == "image/jpeg"]
    order = sorted((c for c in set(cids) if c[1:-1] in html), key=lambda c: html.index(c[1:-1]))
    norm = html
    for k, c in enumerate(order):
        norm = norm.replace(f"cid:{c[1:-1]}", f"cid:#{k}")
    images = []
    for p in raw.walk():
        if p.get_content_type() != "image/jpeg":
            continue
        img = Image.open(io.BytesIO(p.get_content()))
        cid = p["Content-ID"]
        images.append(
            {
                "ref": order.index(cid) if cid in order else None,
                "refs_in_html": html.count(f"cid:{cid[1:-1]}"),
                "cid_is_angled": cid.startswith("<") and cid.endswith(">"),
                "content_type": p.get_content_type(),
                "disposition": p.get_content_disposition(),
                "transfer": p["Content-Transfer-Encoding"],
                "size": list(img.size),
                "format": img.format,
            }
        )
    mid = raw["Message-ID"]
    return {
        "headers": {k: raw[k] for k in ("Subject", "From", "To", "MIME-Version")},
        "message_id_domain": mid[mid.rindex("@") + 1 : -1],
        "date_parses": parsedate_to_datetime(raw["Date"]) is not None,
        "parts": [
            [p.get_content_type(), p.get_content_disposition(), p.get_content_charset()]
            for p in raw.walk()
        ],
        "plain": body(raw, "plain"),
        "html": norm,
        "images": images,
    }


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setenv("SLEEPER_DATA", str(tmp_path))
    monkeypatch.setenv("SLEEPER_SMTP_HOST", "smtp.example")
    monkeypatch.setenv("SLEEPER_SMTP_PORT", "2525")
    monkeypatch.setenv("SLEEPER_MAIL_FROM", "noreply@example.com")
    monkeypatch.setenv("SLEEPER_SUMMARY_TO", "luke@example.com")
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    fetched: list[str] = []

    def fetch(url, *_a, **_k):
        fetched.append(url)
        if "fail" in url:
            raise urllib.error.URLError("down")
        return photo(int(url.split("/g/")[1].split("/")[0]))

    # the old code reads through urlopen, the new through fieldkit's public-address fetch
    monkeypatch.setattr(urllib.request, "urlopen", lambda u, **_k: Resp(fetch(u)))
    monkeypatch.setattr(net, "get_public", fetch)
    FakeSMTP.log, FakeSMTP.sent = [], []

    def go():
        g = deals()
        result = summary.send(config.load(), {**g, "new_count": 75, "live": 80}, render)
        return result, fetched

    return go


def test_the_email_a_person_receives_is_unchanged(run):
    result, fetched = run()
    assert result == "sent" and len(FakeSMTP.sent) == 1
    got = capture(FakeSMTP.sent[0])
    got["smtp"] = FakeSMTP.log
    got["fetched"] = fetched
    got["smtp"] = json.loads(json.dumps(got["smtp"]))
    if os.environ.get("UPDATE_GOLDEN"):
        GOLDEN.write_text(json.dumps(got, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        # the repo's JSON linter is prettier: a regeneration must not undo its layout
        subprocess.run(["npx", "--yes", "prettier@3", "--write", str(GOLDEN)], check=True)
    assert got == json.loads(GOLDEN.read_text(encoding="utf-8"))


def test_a_photo_link_that_is_not_public_is_left_out_not_fatal(run, monkeypatch):
    def refuse(*_a, **_k):
        raise ValueError("not a public address")

    monkeypatch.setattr(net, "get_public", refuse)
    result, _ = run()
    assert result == "sent"
    # only the header's icon, which is the app's own file and not downloaded
    assert len([p for p in FakeSMTP.sent[0].walk() if p.get_content_type() == "image/jpeg"]) == 1
