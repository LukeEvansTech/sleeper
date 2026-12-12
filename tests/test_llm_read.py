"""The vision reads against a fake chat endpoint: the exact request, and what is cached."""

# pylint: disable=redefined-outer-name  # pytest fixtures

import base64
import http.server
import io
import json
import threading

import pytest
from fieldkit.llm import LLM
from PIL import Image
from sleeper import slab
from sleeper.db import DB

SLAB = {"grader": "PSA", "grade": "10", "lang": "", "foil": None, "sure": True}


class Endpoint:
    """Answers each POST from `replies` (a string, or an int for an HTTP error) and logs it."""

    def __init__(self):
        self.replies: list = []
        self.seen: list = []  # (path, headers, body)
        ep = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):  # pylint: disable=invalid-name
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                ep.seen.append((self.path, dict(self.headers), body))
                reply = ep.replies.pop(0)
                self.send_response(reply if isinstance(reply, int) else 200)
                self.end_headers()
                if not isinstance(reply, int):
                    out = {"choices": [{"message": {"content": reply}}]}
                    self.wfile.write(json.dumps(out).encode())

            def log_message(self, *_):
                pass

        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"


@pytest.fixture
def ep():
    e = Endpoint()
    yield e
    e.server.shutdown()
    e.server.server_close()


@pytest.fixture
def db(tmp_path):
    return DB(tmp_path / "sleeper.db")


@pytest.fixture
def photo(tmp_path):
    path = tmp_path / "111.jpg"
    buf = io.BytesIO()
    Image.new("RGB", (30, 20), (200, 10, 10)).save(buf, "PNG")  # PNG under a .jpg name
    path.write_bytes(buf.getvalue())
    return path


def llm_for(ep):
    return LLM(ep.url, "k3y", "claude", timeout=90)


def test_a_slab_read_sends_exactly_this_request(ep, db, photo):
    ep.replies = [json.dumps(SLAB)]
    assert slab.read(llm_for(ep), db, photo) == SLAB
    path, headers, body = ep.seen[0]
    assert path == "/chat/completions"
    assert headers["Authorization"] == "Bearer k3y"
    assert headers["Content-Type"] == "application/json"
    assert body["model"] == "claude" and body["max_tokens"] == 200
    assert set(body) == {"model", "max_tokens", "messages"}
    [msg] = body["messages"]
    assert msg["role"] == "user"
    text, image = msg["content"]
    assert text == {"type": "text", "text": slab.PROMPT}
    assert image["type"] == "image_url"
    prefix = "data:image/jpeg;base64,"
    assert image["image_url"]["url"].startswith(prefix)
    sent = Image.open(io.BytesIO(base64.b64decode(image["image_url"]["url"][len(prefix) :])))
    assert sent.format == "JPEG" and sent.size == (30, 20)  # re-encoded, not shrunk


def test_a_card_language_read_sends_its_own_prompt(ep, db, photo):
    ep.replies = ['{"lang": "japanese", "sure": true}']
    assert slab.read_card_lang(llm_for(ep), db, photo) == {"card_lang": "JAPANESE", "sure": True}
    assert ep.seen[0][2]["messages"][0]["content"][0]["text"] == slab.CARD_PROMPT
    assert ep.seen[0][2]["max_tokens"] == 200


def test_a_failed_call_and_a_useless_answer_are_not_cached(ep, db, photo):
    llm = llm_for(ep)
    ep.replies = [500, "no idea", '{"grader": "SOMEONE", "sure": true}', '["not", "an object"]']
    for _ in range(4):
        assert slab.read(llm, db, photo) is None
    assert db.one("SELECT COUNT(*) AS n FROM llm_cache")["n"] == 0
    ep.replies = [json.dumps(SLAB)]  # the next try is asked afresh and stored
    assert slab.read(llm, db, photo) == SLAB
    assert len(ep.seen) == 5
    assert db.one("SELECT COUNT(*) AS n FROM llm_cache")["n"] == 1


def test_a_wrong_shaped_card_language_answer_is_not_cached(ep, db, photo):
    ep.replies = ['{"lang": "KLINGON", "sure": true}']
    assert slab.read_card_lang(llm_for(ep), db, photo) is None
    assert db.one("SELECT COUNT(*) AS n FROM llm_cache")["n"] == 0


def test_the_same_question_is_asked_once(ep, db, photo, tmp_path):
    ep.replies = [json.dumps(SLAB)]
    assert slab.read(llm_for(ep), db, photo) == SLAB
    assert slab.read(llm_for(ep), db, photo) == SLAB  # a new sweep, a new client
    assert len(ep.seen) == 1
    other = tmp_path / "222.jpg"  # another photo is another question
    buf = io.BytesIO()
    Image.new("RGB", (30, 20), (10, 10, 200)).save(buf, "PNG")
    other.write_bytes(buf.getvalue())
    ep.replies = [json.dumps({**SLAB, "grader": "CGC"})]
    assert slab.read(llm_for(ep), db, other)["grader"] == "CGC"
    assert len(ep.seen) == 2


def test_a_photo_that_is_no_image_is_evicted_and_not_sent(ep, db, tmp_path):
    junk = tmp_path / "junk.jpg"
    junk.write_bytes(b"not an image")
    assert slab.read(llm_for(ep), db, junk) is None
    assert not junk.exists()  # so the next sweep downloads it again
    assert not ep.seen
