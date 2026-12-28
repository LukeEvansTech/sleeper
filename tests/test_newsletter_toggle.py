"""Who gets the email: whoever opted in on the Settings page."""

from fieldkit import people
from sleeper import summary
from test_summary import FakeSMTP, env  # noqa: F401  # pylint: disable=unused-import

ME = {people.ACCOUNT: "me", people.EMAIL: "luke@example.com"}
KIT = {people.ACCOUNT: "kit", people.EMAIL: "kit@example.test"}


def test_the_summary_goes_to_whoever_opted_in(env):  # noqa: F811
    _, _, client = env
    page = client.get("/settings", headers=ME).text
    assert "Opt in to newsletter" in page and "Sent to luke@example.com." in page
    assert "How each page opens" in page  # beside the app's own settings
    assert "You get no emails" in client.get("/settings", headers=KIT).text  # not asked for
    client.put("/api/v1/email", json={"on": True}, headers=KIT)
    client.post("/summary/send")
    client.post("/settings/newsletter", headers=ME)  # an unticked box sends nothing
    client.post("/summary/send")
    assert [m["To"] for m in FakeSMTP.sent] == [
        "luke@example.com, kit@example.test",
        "kit@example.test",
    ]
    client.put("/api/v1/email", json={"on": False}, headers=KIT)
    assert client.post("/summary/send").status_code == 409 and len(FakeSMTP.sent) == 2
    assert "Nobody gets the daily email" in client.get("/summary").text


def test_whoever_opts_out_while_a_sweep_runs_gets_no_summary(env, monkeypatch):  # noqa: F811
    _, db, client = env
    client.get("/settings", headers=ME)
    settled = summary._settled  # pylint: disable=protected-access

    def slow(*args):
        people.switch(db, "me", False)
        return settled(*args)

    monkeypatch.setattr(summary, "_settled", slow)
    client.post("/summary/send")
    assert not FakeSMTP.sent
