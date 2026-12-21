"""Playwright CLI contract test against synthetic HTML. No traffic to Gixen or eBay."""

import subprocess
from pathlib import Path

import pytest
from sleeper import gixen
from sleeper.config import Snipes

# Playwright's context stays offline and each fake document is served by a route.
SITE = r"""
  await page.context().setOffline(true);
  const scenario = "SCENARIO";
  const added = (await page.context().cookies()).some(c => c.name === "done");
  const session = scenario.startsWith("session");
  const respond = async route => {
    const headers = {};
    const req = route.request();
    const path = new URL(req.url()).pathname;
    const posted = req.method() === "POST";
    let html = "";
    const credentials = '<input name=username><input type=password name=password>';
    const index = path === "/main/index.php";
    const signedIn = added && (scenario === "signed-in" || session);
    if (index && !signedIn) {
      html = '<form method=post action="https://www.gixen.com/main/home_1.php">' +
             credentials + '<input type=submit value="Log in Now"></form>';
      if (scenario === "relative") html = html.replace("https://www.gixen.com/main/home_1.php", "home_1.php");
      if (scenario === "wrong-site") html = '<base href="https://other.example/">' +
          html.replace("https://www.gixen.com/main/home_1.php", "home_1.php");
    } else if (session && index && signedIn) {
      html = '<a href="/main/home_2.php">My Snipes</a>';
      if (scenario === "session-link") html = html.replace("home_2.php", "home_2.php?action=delete");
    } else if (scenario.startsWith("paired") && path === "/main/home_1.php") {
      html = '<meta http-equiv="refresh" content="1;url=/main/home_2.php">';
    } else if (path === "/main/home_2.php") {
      html = '<table><tr><th></th><th>eBay Item Number</th><th>Time to End</th><th>Bid</th>' +
             '<th>Current bid</th><th>Status</th><th>Edit</th><th>Delete</th></tr>';
      if (scenario.startsWith("paired-result")) {
        if (req.url().endsWith("?mirror=2")) {
          const status = scenario.endsWith("won") ? "WON" :
            scenario.endsWith("pending") ? "PENDING" : "BID UNDER ASKING PRICE";
          html = '<table><tr><th>eBay Item Number</th><th>Time To End</th><th>Bid</th><th>Status</th></tr>' +
                 '<tr><td>123456789012</td><td>ENDED</td><td>12</td><td>' + status + '</td></tr>' +
                 '<tr><td>Title</td><td colspan="4">WON</td></tr>';
          if (scenario.endsWith("missing")) html = html.replace("123456789012", "123456789099");
          if (scenario.endsWith("paged")) html += '<a href="?page=2">2</a>';
          if (scenario.endsWith("offline")) return route.abort();
          if (scenario.endsWith("timeout")) return;
        } else {
          html += '<tr><td rowspan="2"></td><td>123456789012</td><td colspan="4">WON</td>' +
                  '<td><input name=editmaxbid_123456789012 value="12">' +
                  '<input name=edititemid_123456789012 value="123456789012"></td><td></td></tr>' +
                  '<tr><td></td><td>ENDED</td><td>12</td><td>USD 22.00</td>' +
                  '<td>BID UNDER ASKING PRICE<br><a href="#">Why did I lose this auction?</a></td></tr>' +
                  '</table><a href="/main/home_2.php?mirror=2">Gixen Mirror - Miami</a><table>';
          if (scenario.endsWith("unknown-won")) {
            html = html.replace("BID UNDER ASKING PRICE", "PENDING").replace("Gixen Mirror - Miami", "Backup");
          }
          if (scenario.endsWith("absolute-won")) html = html.replace('href="/main/', 'href="https://www.gixen.com/main/');
          if (scenario.endsWith("foreign")) html = html.replace('href="/main/', 'href="https://other.example/main/');
          if (scenario.endsWith("upsell")) html = html.replace("/main/home_2.php?mirror=2", "/help/mirror.php");
          if (scenario.endsWith("unsafe")) html = html.replace("mirror=2", "mirror=2&action=delete");
          if (/-(paged|offline|timeout)$/.test(scenario)) {
            html += '<tr><th>Item #</th><th>Bid</th><th>Status</th></tr>' +
                    '<tr><td>123456789013</td><td>10</td><td>SCHEDULED</td></tr>';
          }
        }
      }
      if (added || scenario === "paired-existing") {
        html += '<tr><td rowspan="2"></td><td>123456789012</td><td colspan="4">Title</td>' +
          '<td><input name=editmaxbid_123456789012 value="RECEIPT">' +
          '<input name=edititemid_123456789012 value="123456789012"></td><td></td></tr>' +
          '<tr><td></td><td>1d</td><td>34.98</td><td>USD 22.00</td><td>SCHEDULED</td><td colspan=2></td></tr>';
      }
      html += '</table>';
    } else if ((index && signedIn) || (path === "/main/home_1.php" && posted)) {
      if (session && posted) headers["Set-Cookie"] = "checked=yes; Path=/";
      const listed = scenario === "existing" || (added && scenario !== "unconfirmed");
      html = '<table><tr><th>eBay Item Number</th><th>Bid</th><th>Current bid</th><th>Status</th></tr>' +
             (listed ? '<tr><td>123456789012</td><td>RECEIPT</td><td>34.98</td><td>SCHEDULED</td></tr>' : '') + '</table>';
      if (scenario === "blank-time") {
        html = '<table><tr><th>Item #</th><th>Time to End</th><th>Bid</th><th>Status</th></tr>' +
               '<tr><td>123456789012</td><td> </td><td>10</td><td>WON</td></tr>' +
               '<tr><td>123456789013</td><td></td><td>10</td><td>LOST</td></tr></table>';
      }
      if (scenario === "results") {
        html = '<table><tr><th>Item #</th><th>Time to End</th><th>Bid</th><th>Status</th><th>Edit</th></tr>';
        for (const [n, status] of ["WON", "LOST", "OUTBID", "OUTSNIPED", "CANCELLED",
            "NOT WON", "OUTBID", "BID UNDER ASKING PRICE", "WON"].entries()) {
          html += '<tr><td>12345678901' + n + '</td><td>' + (n >= 6 ? "1d" : "ENDED") +
                  '</td><td>10</td><td>' + status + '</td><td>' +
                  (status === "OUTBID" ? '<input name="editmaxbid_12345678901' + n + '">' : '') +
                  '</td></tr>';
        }
        html += '</table>';
      }
      if (scenario === "missing") html = "<p>My Snipes</p>";
      if (scenario === "paged") html += '<a href="?page=2">2</a>';
      if (scenario === "next") html += '<a href="/more" rel="next">More</a>';
      if (scenario === "split") html += '<p>Page 1 of 3</p>';
      if (scenario === "filtered") html += '<select name="group"><option value="2">Group 2</option></select>';
    } else if (path === "/autosnipe.php" && !posted) {
      html = '<table><tr><form method=post action="https://www.gixen.com/autosnipe.php"><td>' +
             credentials + '</td></tr><tr><td><input name=itemid><input name=maxbid>' +
             '<input type=submit value=Add></td></tr></form></table>';
      if (scenario === "changed") html = html.replace("value=Add", "value=Add formaction=/new");
      if (session && (await page.context().cookies()).some(c => c.name === "checked")) {
        html = '<form method=post action="/logout"><input type=submit value="Log out"></form>' +
               '<form method=post id=addsnipe action="/autosnipe.php">' +
               '<input name=itemid><input name=maxbid><select name=snipegroup><option value="0">None</option></select>' +
               '<input type=hidden name=submitted value=1><input type=submit value=" Add "></form>';
        if (scenario === "session-unknown") html = html.replace("Log out", "Sign in");
        if (scenario === "session-partial") html = html.replace("name=itemid", "name=username><input name=itemid");
        if (scenario === "session-changed") html = html.replace("action=\"/autosnipe.php\"", "action=\"/other\"");
        if (scenario === "session-group") html = html.replace('value="0"', 'value="2"');
      }
    } else if (path === "/autosnipe.php" && posted) {
      const data = new URLSearchParams(req.postData());
      const account = session
        ? !data.has("username") && !data.has("password") && data.get("submitted") === "1" && data.get("snipegroup") === "0"
        : data.get("username") === "tester" && data.get("password") === "fake";
      if (account && data.get("itemid") === "123456789012" && data.get("maxbid") === "MAX_BID") {
        headers["Set-Cookie"] = "done=yes; Path=/";
      }
      html = "<p>Check My Snipes</p>";
    }
    await route.fulfill({ headers,contentType: "text/html",body: html });
  };
"""


@pytest.mark.usefixtures("require_chromium")
@pytest.mark.parametrize(
    "scenario,price,expected",
    [
        ("login", "34.98", "scheduled"),
        ("paired", "34.98", "scheduled"),
        ("paired", "30.50", "uncertain"),
        ("paired-existing", "34.98", "uncertain"),
        ("relative", "34.98", "scheduled"),
        ("wrong-site", "", "stopped"),
        ("paged", "", "stopped"),
        ("next", "", "stopped"),
        ("split", "", "stopped"),
        ("filtered", "", "stopped"),
        ("grouped", "US $1,034.98", "scheduled"),
        ("grouped", "US $10,34.98", "uncertain"),
        ("signed-in", "34.98", "scheduled"),
        ("signed-in", "19.99", "uncertain"),
        ("session", "34.98", "scheduled"),
        ("session", "19.99", "uncertain"),
        ("session-unknown", "", "stopped"),
        ("session-partial", "", "stopped"),
        ("session-changed", "", "stopped"),
        ("session-group", "", "stopped"),
        ("session-link", "34.98", "uncertain"),
        ("login", "19.99", "uncertain"),
        ("existing", "34.98", "uncertain"),
        ("unconfirmed", "", "uncertain"),
        ("missing", "", "stopped"),
        ("changed", "", "stopped"),
    ],
)
def test_cli_through_approved_form(tmp_path, monkeypatch, scenario, price, expected):
    script = tmp_path / "mock.js"
    source = gixen.SCRIPT.read_text(encoding="utf-8")
    source = source.replace("  let posted = false;", SITE + "  let posted = false;")
    source = source.replace("await route.continue();", "await respond(route);")
    assert SITE in source and "route.continue()" not in source
    source = source.replace("www.gixen.com", "gixen.example").replace("RECEIPT", price)
    bid = 103498 if scenario == "grouped" else 3498
    source = source.replace("MAX_BID", f"{bid/100:.2f}")
    script.write_text(source.replace("SCENARIO", scenario), encoding="utf-8")
    monkeypatch.setattr(gixen, "SCRIPT", script)
    settings = Snipes(username="tester", password="fake")
    approved = []
    assert (
        gixen.schedule(settings, "123456789012", bid, lambda: approved.append(1) or True)
        == expected
    )
    assert approved == (
        []
        if scenario
        in {
            "paired-existing",
            "missing",
            "existing",
            "wrong-site",
            "paged",
            "next",
            "split",
            "filtered",
        }
        else [1]
    )


def test_setup_failure_stops_before_submission(monkeypatch):
    def fail_config(path, *_args, **_kwargs):
        assert path.name == "config.json"
        raise OSError("read-only filesystem")

    monkeypatch.setattr(Path, "write_text", fail_config)
    monkeypatch.setattr(gixen, "_cli", lambda *_: pytest.fail("CLI started"))
    assert gixen.schedule(Snipes(), "123456789012", 3498, lambda: True) == "stopped"


@pytest.mark.parametrize(
    "steps,expected",
    [
        (['"scheduled"'], "uncertain"),
        (['"exists"'], "uncertain"),
        (['"unknown"'], "stopped"),
        (["unexpected output"], "stopped"),
        (['"clear"', '"unsent"'], "stopped"),
        (['"clear"', '"unknown"'], "uncertain"),
        (['"clear"', None], "uncertain"),
        (['"clear"', '"submitted"', None], "uncertain"),
    ],
)
def test_no_submission_retry_or_secrets_in_args(steps, expected, monkeypatch, caplog):
    runs = []
    key = "fixture-only-password"

    def cli(root, _session, *args):
        assert key not in repr(args)
        if args[0] == "run-code":
            assert key in (root / "action.js").read_text(encoding="utf-8")
            runs.append(args)
            response = steps[len(runs) - 1]
            if response is None:
                raise subprocess.TimeoutExpired("playwright", 40, output=key)
            return response
        if args[0] == "close":
            assert not (root / "action.js").exists()
        return ""

    monkeypatch.setattr(gixen, "_cli", cli)
    settings = Snipes(username="example", password=key)
    assert gixen.schedule(settings, "123456789012", 3498, lambda: True) == expected
    assert len(runs) == len(steps)
    assert key not in caplog.text and "123456789012" not in caplog.text
    if steps[-1] == '"unsent"':
        assert "Add form failed before submission" in caplog.text


@pytest.mark.usefixtures("require_chromium")
@pytest.mark.parametrize(
    "scenario,expected",
    [
        ("existing", {"123456789012": "scheduled"}),
        ("empty", {}),
        ("paired-existing", {"123456789012": "scheduled"}),
        ("inputs", {"123456789013": "outbid", "123456789014": "check"}),
        ("paired-result-lost", {"123456789012": "lost"}),
        ("paired-result-won", {"123456789012": "won"}),
        ("paired-result-pending", {"123456789012": "check"}),
        ("paired-result-unknown-won", {"123456789012": "won"}),
        ("paired-result-absolute-won", {"123456789012": "won"}),
        ("paired-result-foreign", {"123456789012": "check"}),
        ("paired-result-unsafe", {"123456789012": "check"}),
        ("paired-result-missing", {"123456789012": "check"}),
        ("paired-result-paged", {"123456789012": "check", "123456789013": "scheduled"}),
        ("paired-result-upsell", {"123456789012": "lost"}),
        ("paired-result-timeout", {"123456789012": "check", "123456789013": "scheduled"}),
        ("paired-result-offline", {"123456789012": "check", "123456789013": "scheduled"}),
        ("blank-time", {"123456789012": "check", "123456789013": "check"}),
        (
            "results",
            {
                f"12345678901{n}": state
                for n, state in enumerate(
                    ["won", "lost", "lost", "lost", "check", "check", "outbid", "check", "check"]
                )
            },
        ),
        ("paged", None),
        ("missing", None),
    ],
)
def test_poll_reads_only_statuses(tmp_path, monkeypatch, scenario, expected):
    site = SITE.replace(
        'if (scenario === "missing")',
        """if (scenario === "inputs") html = '<table><tr><td>Title SCHEDULED</td>' +
             '<td><input name="editmaxbid_123456789013" value="99"></td><td>OUTBID</td></tr>' +
             '<tr><td><input name="editmaxbid_123456789014"></td><td>WON</td></tr></table>';
           if (scenario === "missing")""",
    )
    script = tmp_path / "poll.js"
    source = gixen.SCRIPT.read_text(encoding="utf-8")
    source = source.replace("  let posted = false;", site + "  let posted = false;")
    source = source.replace("await route.continue();", "await respond(route);")
    assert site in source and "route.continue()" not in source
    source = source.replace("www.gixen.com", "gixen.example")
    script.write_text(source.replace("SCENARIO", scenario), encoding="utf-8")
    monkeypatch.setattr(gixen, "SCRIPT", script)
    result = gixen.poll(Snipes(username="tester", password="fake"))
    if expected is None:
        assert result is None
    else:
        mirror = scenario.startswith("paired-result") and not scenario.endswith(
            ("upsell", "unsafe", "foreign")
        )
        assert result == gixen.Snapshot(expected, mirror)
