"""What a deal in the summary mail can do from the mail itself: Block, the deal page's own button.

One press of the signed link blocks the listing through the page's own function and lands on the
shared page that says so, with Undo. Marking a card owned asks for a grade, so it stays on the page.
"""

from typing import Any, Callable

from fastapi import HTTPException
from fieldkit import pages

from .db import DB

PATH = "/mail/block"


def mount(app: Any, tpl: Any, db: DB, common: Any, block: Callable[[str, str], None]) -> None:
    """Add the link's route and give the mail template ``mail_choices(r)``, a deal's links."""

    def choices(r: dict) -> list[tuple[str, str, str]]:
        return [
            ("Block", pages.mail_link(db, common, PATH, item=r["item_id"], kind=r["kind"]), "bad")
        ]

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
        if fresh:
            block(item, "not wanted")
        kept = {"fresh": int(fresh), "live": ",".join(live)}
        return "Blocked", f"{title} will not be listed again.", "/", kept

    def undo(fields: dict[str, str]) -> tuple[str, str, str]:
        item, kind, title = told(fields)
        back = f"/deal/{item}/{kind}"
        if fields.get("fresh") != "1" or item not in db.blocked():
            return (
                "Left as it is",
                f"{title} was not blocked by this press, so nothing was changed.",
                back,
            )
        with db.tx() as c:
            c.execute("DELETE FROM blocked WHERE item_id = ?", (item,))
            for was in filter(None, fields.get("live", "").split(",")):
                c.execute(
                    "UPDATE listings SET active = 1 WHERE item_id = ? AND kind = ?", (item, was)
                )
        return "Put back", f"{title} is listed again.", back

    tpl.env.globals["mail_choices"] = choices
    pages.mail_action(app, tpl, db=db, path=PATH, act=act, undo=undo)
