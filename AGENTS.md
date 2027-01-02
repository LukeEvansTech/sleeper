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
- **Every Gixen snipe needs its own approval.** Only an explicit same-origin POST from the
  signed-in user with the current ticket can reserve a bid. The passkey session replaces the
  separate approval key. Enable `SLEEPER_SNIPES=gateway` only after verifying that the gateway
  protects both web and phone decisions, excludes automation tokens and that network policy
  restricts direct access. Origin and ticket checks alone cannot authenticate the user.
  Recheck the auction, exact amount and reservation before Add. Never retry a submission, even
  after a crash. Scheduled and uncertain bids hold the delivered amount and block the same want
  or printing until manual release or seven days after a confirmed loss. Only a successful
  check of the same Gixen account can release a loss automatically. Wins and unconfirmed
  outcomes stay reserved. Never release a confirmed bid before the end of the auction's final minute.
- **A crashed sweep says so at once**: `Problem: the sweep crashed`, with the error's name only,
  unless the sweep ran with `--no-notify`. The cluster's alert on the last success is the net
  under it.
- **A full sweep that failed without crashing says so once**, through `runs.finish`'s `common=`,
  and no more until a full sweep has worked. A sweep of some wants only has its own noun and no
  `common=`: it neither sends that alert nor clears its mark.
- **A full sweep that eBay cut off after some searches is `partial`, not `failed`**, with what it
  did as its `error` (`health.cut_short`): the pages, the phone and one quiet alert of its own
  (`health.tell_cut`) all say it. It is no success either, so the cluster's alert still comes.
  `failed` is for a sweep in which eBay answered no search at all.
- **A scheduled sweep waits for the lock** (fieldkit's `runs.scheduled`), at most an hour or a
  quarter of the time to the next one, then says so in the log and in the alert of a full sweep
  that failed, with no row in the ledger. One started by hand and the look between sweeps are
  refused at once.
- **A sweep searches first the wants eBay answered for longest ago** (`health.longest_waiting`), so
  one that is cut off does not miss the same cards as the last.
- **A sweep that searched nothing is not a success.** `/metrics` reads `searches > 0` and the alert
  status as well as `status`.
- **eBay pages fail at random.** `Browser.search` returns `None` after every try failed and `[]`
  only for a genuine no-results page; code must not treat `None` as "no listings", or live
  listings get marked inactive.
- **A search row that cannot be read is skipped**, and the log names its item ID. The other rows are
  stored. The search then counts as failed for that want, so it retires nothing.
- **A search list cut at its row limit retires nothing** (`SearchRows.cut`: 600 rows from the API,
  one page of 240 from the browser). What it holds is stored as usual. It is not a failed search:
  `/runs` lists it under "Searches too wide". A tracked price below the last row read does not prove
  a listing gone, since its price may have risen past the cut.
- **A refused source may be worked around** (owner's decision, 2026-12-13):
  a browser's handshake or User-Agent, a rendered browser, proxy rotation and captcha solving
  are all allowed for a source that refuses a plain fetch. Use the lightest one that works. As
  built: a blocked eBay load is retried as is, and eBay's own sold prices come from a signed-in
  browser through `/api/sold`.
- **A Magic listing of another printing is taken off the want** (`printings.py`), and off no other:
  the want for that printing finds it at the next search. Its title carries another of the card's
  numbers, or its photo scores over twice as high against another drawing as against the wanted one.
  Printings that share a drawing are told apart by the number only. Its API is asked once a second,
  two calls a want a month, and not for an hour after a 403 or 429: it bans.
  Its card's page lists what was taken off, and why; Put back there is final (`printings.KEPT`).
- **PriceCharting is read slowly and as itself** (`pricecharting.py`): one card every three minutes
  (a set's list comes in parts, ten seconds apart), sent as `sleeper`. Its search page refuses
  apps, so a card's page comes from its set's list by
  number and finish. On a 403 or 429, or an hour of failed reads, it stops for a day and says so once; do not work round that one.
- **TCGplayer is read with a browser's User-Agent** (owner's decision, 2026-12-10): its listings
  feed answers 403 to any other client, and `tcgplayer.py` sends that one header. Like an eBay
  search, `listings` returns `None` when every try failed and `[]` for a successful read with
  no matching offers.
- **A want with `"foil": true` in its spec takes a PSA listing only when the slab label says foil.**
  Titles leave the finish out, so the label read decides; a label whose finish could not be read is
  inconclusive and the listing stays. A raw copy has no label, so its title must say foil. The key
  is set in the spec, not on the want form.
- **A slab whose label names another language or finish is taken off that want only** (`printings.wrong`
  asks the label as last read, so it does not lapse). A want for that one takes it at the next search.
  Another grader's slab or a lower grade is blocked for every want.
- **Only Union Arena and Dragon Ball Super use star prices.** Star words on other games do
  not set a ceiling or split sale history. A lower PSA grade keeps its own bucket.
- **A starred Union Arena print takes only a listing whose title says a star** (owner's decision,
  2027-01-02): a slab that names none is the plain SR, or a promo that has a want of its own. A
  want for a print with no star (a promo, an Action Point) asks for none.
- **A want with `"grades": "any"` in its spec takes a PSA slab of any grade.** A slab below 10 keeps
  `kind` `psa` and carries its grade in its star bucket (`g9`, `g8.5`, `g9s2` with two stars, from the title), so its
  ceiling (`max.g9`, else `max.any`), sold comps and trend never mix with the PSA 10s. The label
  read drops one whose label is below the grade its title claims. Name it with `match.label`.
- **Two alerts do not wait for a deal** (owner's decision, 2026-12-15 and 16, `fresh.py`): a PSA 10
  to buy now under $50 with delivery, whatever its ceiling and recent sales, and a new PSA 10 of a
  card until five have turned up, each eBay item counted once, listed or sold (not in the first day
  of a want, when a sweep finds what was there already). Each is sent on its own. Between sweeps a look at eBay's newest PSA 10s runs five times an hour and sweeps
  only the wants it finds one for; it stops when the calls left are needed for the next full sweep.
- **A paused want is still told of one thing** (owner's decision, 2026-12-26): a PSA 10
  to buy now under $60 with delivery (`value.ASLEEP`). The look between sweeps finds it and sweeps
  that want for its bargains alone; no full sweep searches it, and the next one retires what the
  look left live. With a date to resume or without one; an owned card is told of nothing.
- **An auction at a fair price that ends soon is told quietly, whatever the ceiling** (owner's
  decision, 2026-12-28, `ending.py`): it is no deal, so it is not counted or listed as one
  (`run_alerts` leaves it out). A lower grade counts for a want that takes it. A bid under 75%
  of the median stays silent: hours before the end it says nothing about the final price. The
  window (`ending.HOURS`) must stay longer than the widest gap between sweeps.
- **`"foil": true` is not for a print that exists only in foil.** PSA labels a Chocobo Track foil
  "CHOCOBO BUNDLE" and never says foil, so the check would drop the real card. Surge foil labels
  say so.
- **A listing's photo is kept once** (owner's decision, 2026-12-13): each sweep downloads the photos
  of live listings that have none, for at most a minute a sweep, into `img/`, and pages and the phone load
  `/img/<name>`. A listing with none kept yet loads eBay's; the enlarged view always does. One that
  stopped being live a week ago loses its file (`pictures.prune`); `sleeper_photos_bytes` is the
  folder's size. A live deal also keeps every photo of its listing at eBay's largest, byte for byte
  (owner's decision, 2026-12-14: raw copies are judged for grading from them), after the alerts and
  for at most another minute; the addresses come with a Browse API search, at no extra eBay call (a browser search reads none,
  and leaves a kept gallery as it is). Deals only, so the volume holds them.
- **On the Deals and Listings pages a PSA slab is drawn, not photographed** (owner's decision,
  2027-01-01, `slab_art.py`): the official art in a case under a label with the grade, when the photo
  check says `match` or `unclear`. A raw copy needs `match`. `differs`, a changed photo, a label
  read that found a bare card or another grade, and one card's own page keep the seller's photo, and
  so does the enlarged view. The label never shows a
  barcode or certificate number.
- **Never prune `photos/`** (owner's decision, 2026-12-23), even once a listing has ended:
  when the volume fills, grow it. `pictures.prune` covers `img/` only.
- **CardTrader and TCGplayer offers belong only on individual cards.** Keep only seller
  conditions Mint and Near Mint, including on cached offers. Use `feed_listings` for the
  homepage, search, global counts, deal alerts, baseline and summary, even for price drops
  and inexpensive PSA 10s. Keep source health and historical alert records intact.
- **A TCGplayer listing is a raw listing whose item ID starts `tcg`.** eBay's raw search and the
  TCGplayer read each retire only their own rows, and nothing asks eBay about a `tcg` ID.
- **CardTrader listings start with `ct`.** Worldwide English offers stay on the printing. Only
  US and UK sellers with USD or convertible GBP asks from snapshots under 26 hours old enter
  sweeps for comparison before delivery and fees. Keep these out of eBay checks, sales
  and scarcity counts. Like TCGplayer, record
  CardTrader after `runs.finish` if eBay is down.
- **TCGplayer is a source of its own in the run ledger. When eBay is down it is recorded after
  `runs.finish`, not before.** That sweep has failed and says so at once; with a second source read
  by then, fieldkit would also send its alert about a source failing for three days, for the same
  fault.

## Different from fieldkit's APP.md, on purpose

- **Its own listings ledger, not `seen`.** A listing is told again when its price drops and is
  retired by the search that found it, which `seen`'s one row per item does not hold.
- **A second schedule.** The summary mail has its own time (`SLEEPER_SUMMARY_SCHEDULE`) and
  recipients, apart from the sweeps: whoever has "Opt in to newsletter" on in Settings. Everybody
  starts with it on. An address in `SLEEPER_SUMMARY_TO` gets the mail even before its owner opens the app.
- **The run's last success is `health.DELIVERED`**, not fieldkit's default: only a full sweep that searched
  and delivered its alerts counts, even when it found no listings. A successful part sweep
  still appears as the latest run on the phone. It leaves the last success on the phone and
  in `/metrics` unchanged.
- **An alert about several deals opens the phone's Deals list** (`open="deals"`): it has no one
  item to open. The "N more" alert keeps one deal a line as its body.
- **The summary mail's auction end is a clock time** (the `when` filter, "14:05 today"): a mail is
  read hours later, so the shared relative time would be wrong by then.
- **No verdict store, and the crash alert goes first.** Nothing here is rated Good or Bad: Block
  is an action with its own table, so fieldkit's `verdict.put` has nothing to store. The sweep
  calls `notify.crashed` before `runs.finish`, not after: a full disk must not silence it.
- **`export_file.html` carries its own styles.** It is a file to download and open offline, so it
  cannot link the shared style sheet.
- **Routes outside `/api/v1`** are not the phone's: `/api/search` feeds the site's own Cmd-K
  search, and `/api/import`, `/api/sold` and `/api/refs/…` are loaded by hand or by a signed-in
  browser (`README.md` lists them).

## Tell fieldkit what you build

When a change adds or alters something that does not come from fieldkit (a page part, a mail
part, a helper, an API shape, an alert, how a scheduled run behaves; on the phone a view, a
modifier or a setting), open an issue before you merge:

- server or web or mail: `gh issue create -R LukeEvansTech/fieldkit --label from-app`
- phone: `gh issue create -R LukeEvansTech/fieldkit-ios --label from-app`

Title: `<app>: <what it is>`. Body: what it does, the pull request, and which other apps could
use it. Do not wait for an answer; merge as usual.

fieldkit is a public repository: no personal data, prices, customer names or cluster internals
in the issue.

Not needed for wording, prompts, sources, version pins, or a fix inside logic only this app has.
