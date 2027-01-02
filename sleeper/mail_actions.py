"""Where the summary mail leads: the route of its button and deal links, and, until 2027-01-15,
the Block link that mails sent before 2026-12-15 carry. Nothing new is sent with one.

One press of the signed link blocks the listing through the page's own function and lands on the
shared page that says so, with Undo.
"""

from typing import Any, Callable

from fastapi import HTTPException
from fieldkit import mail, pages

from .db import DB

PATH = "/mail/block"
# One block of a listing. The row's number alone is given out again once its row is deleted.
VERSION = "rowid || ' ' || created"


def mount(app: Any, tpl: Any, db: DB, common: Any, block: Callable[[str, str], None]) -> None:
    """Add the two routes, and give the mail template ``open_link`` and ``deal_link(row)``."""
    mail.open_page(app, tpl, db=db, since="0.10.0")  # the first phone app that opens the link
    tpl.env.globals["open_link"] = mail.open_link(common, "/", "deals")  # as an alert's open=

    def deal_link(r: dict[str, Any]) -> str:
        at = f"{r['item_id']}/{r['kind']}"
        return mail.open_link(common, f"/deal/{at}", f"deals/{at}")

    tpl.env.globals["deal_link"] = deal_link

    def told(fields: dict[str, str]) -> tuple[str, str, str]:
        item, kind = fields.get("item", ""), fields.get("kind", "")
        row = db.one("SELECT title FROM listings WHERE item_id = ? AND kind = ?", item, kind)
        if row is None:
            raise HTTPException(404, "no such listing")
        return item, kind, row["title"]

    def act(fields: dict[str, str]) -> tuple[Any, ...]:
        item, _kind, title = told(fields)
        fresh = item not in db.blocked()  # pressed twice, or blocked on the page since: no change
        live = [
            r["kind"]
            for r in db.all("SELECT kind FROM listings WHERE item_id = ? AND active = 1", item)
        ]
        ver = ""
        if fresh:
            block(item, "not wanted")
            made = db.one(
                f"SELECT {VERSION} AS v FROM blocked WHERE item_id = ?", item  # nosec B608
            )
            ver = made["v"] if made else ""  # a later block has another: Undo leaves it
        return (
            "Blocked",
            f"{title} will not be listed again.",
            "/",
            {"ver": ver, "live": ",".join(live)},
        )

    def undo(fields: dict[str, str]) -> tuple[str, str, str]:
        item, kind, title = told(fields)
        back = f"/deal/{item}/{kind}"
        with db.tx() as c:
            mine = (item, fields.get("ver") or "")
            if not c.execute(
                f"DELETE FROM blocked WHERE item_id = ? AND {VERSION} = ?", mine  # nosec B608
            ).rowcount:
                return (
                    "Left as it is",
                    f"{title} was not blocked by this press, so nothing was changed.",
                    back,
                )
            for was in filter(None, fields.get("live", "").split(",")):
                c.execute(  # not for a card paused or owned since: no sweep would retire it again
                    "UPDATE listings SET active = 1 WHERE item_id = ? AND kind = ? AND want_id IN "
                    "(SELECT id FROM wants WHERE enabled = 1) "
                    "AND want_id NOT IN (SELECT want_id FROM owned)",
                    (item, was),
                )
        return "Put back", f"{title} is listed again.", back

    pages.mail_action(app, tpl, db=db, path=PATH, act=act, undo=undo)
