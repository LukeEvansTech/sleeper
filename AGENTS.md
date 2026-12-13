# sleeper agent guide

Single-user trading-card deal finder. `README.md` covers what it does and how to run it; this file
holds what the code does not say.

- Pipeline: `sleeper/sweep.py` `run()` (collect per want → store → photo check → alert). Matching
  and ceilings: `match.py`; why a listing was dropped, and wants that can never match: `health.py`
  (listed on `/runs`). Verdicts: `value.py` (pure; test it there). Pages: `web.py` and
  `templates/`.
- Deployed on the talos-cluster (`kubernetes/apps/custom/sleeper`), which alerts on
  `sleeper_last_success_timestamp_seconds` from `GET /metrics`. The cluster runs the image of the
  latest `v*` tag: a merge to `main` deploys nothing until a tag is pushed and Renovate's pin PR merges.
- Before pushing: `python -m pytest -q`, then black, isort, flake8, pylint, ruff and mypy with the
  configs in `.github/linters/` (super-linter runs the same).

## Review rules

- **Mark an alert sent only after the send succeeded.** The alerts table is the ledger; writing it
  first loses the alert for good when the send fails.
- **A sweep that searched nothing is not a success.** `/metrics` reads `searches > 0` and the alert
  status as well as `status`.
- **eBay pages fail at random.** `Browser.search` returns `None` after every try failed and `[]`
  only for a genuine no-results page; code must not treat `None` as "no listings", or live
  listings get marked inactive.
- **A refused source may be worked around** (owner's decision, 2026-12-13):
  a browser's handshake or User-Agent, a rendered browser, proxy rotation and captcha solving
  are all allowed for a source that refuses a plain fetch. Use the lightest one that works. As
  built: a blocked eBay load is retried as is, and sold prices come from a signed-in browser
  through `/api/sold`.
- **TCGplayer is read with a browser's User-Agent** (owner's decision, 2026-12-10): its listings
  feed answers 403 to any other client, and `tcgplayer.py` sends that one header. Like an eBay
  search, `listings` returns `None` when every try failed and `[]` only for a product with
  nothing listed.
- **A want with `"foil": true` in its spec takes a PSA listing only when the slab label says foil.**
  Titles leave the finish out, so the label read decides; a label whose finish could not be read is
  inconclusive and the listing stays. A raw copy has no label, so its title must say foil. The key
  is set in the spec, not on the want form.
- **A TCGplayer listing is a raw listing whose item ID starts `tcg`.** eBay's raw search and the
  TCGplayer read each retire only their own rows, and nothing asks eBay about a `tcg` ID.
