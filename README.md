# sleeper

A personal trading-card deal finder. It searches eBay.com (US view, priced for delivery to a US
forwarding address) for every card on a want list, judges each listing against your ceiling, recent
sold prices and the cost of grading a raw copy, and sends one alert per new deal. Each alert opens
that deal's own page, with the listing photo beside the official art and a verdict on whether to
buy the slab, buy raw and grade, or pass.

## How it works

```text
sweep (cron) ─▶ eBay search per want (Browse API or headless Chromium) ─▶ listings
              ─▶ ceiling + comps + gem rate ─▶ verdict per listing
              ─▶ photo check against the official art (OpenCV ORB)
              ─▶ slab check: a vision model reads the label; a CGC or non-10 slab is dropped
              ─▶ alert each new deal (Apprise), deal page per alert
```

- **Wants** are edited on the Wanted page (or loaded with `POST /api/import`). A Union Arena want
  (set `FMA`, `EVA`, `CSM`, `AOT`) builds its searches from the card name; any other card takes an
  eBay query. Live raw searches use eBay’s **Near Mint or Better** filter for CCG singles,
  even when the title omits the condition.
  Ceilings are per star bucket, in USD, compared with the landed price (price plus
  delivery). The Wanted page shows each want as a card with its official art; on the page for one want you
  can untick arts you don't want, and listings whose photo matches only those stop counting as
  deals. 1★ defaults for cards with no ceiling of their own are set at the foot of the Wanted page.
- **Managing a want.** On Wanted, filter by **To find**, **To submit** or **In grading**.
  In Table, choose **Group by → My copies** to see all three in that order. Listings has the
  same **My copies** filter. Search for a sub-set name in Cards to see the whole sub-set.
  **Mark as owned** opens the grade and purchase form. Open a card's name to switch between
  **Graded only** and **Raw copies too** or to review what **Remove this want** would delete.
  **Check this card’s searches** runs the eBay queries and shows which listings match and why
  others were dropped. This uses the Browse API and leaves listings and alerts untouched.
- **Catalogue** (`/catalogue` on the web) searches TCGdex for Pokémon, Scryfall for Magic
  and the North American Union Arena list. Search by name or set and collector number. Open a
  printing to check the art, finish and available marketplace IDs. Add it to Wanted for PSA 10
  searches or to Owned or Grading with searches paused. An existing printing links to its record.
  Source replies are cached for a day. Selected art stays in the reference folder. No catalogue
  download or scheduled sync is needed.
  - When Scryfall gives a Magic printing an alternate name, Sleeper shows both names, for
    example Minas Morgul (Cabal Coffers). New wants search eBay for either name with the
    collector number. Raw copies use the same names if you switch them on.
  - With `SLEEPER_POKEWALLET_API_KEY` set, Automatic tries PokeWallet after an empty or failed
    English or Japanese TCGdex search by name or number. You can also choose PokeWallet directly.
    Check the set language and artwork before adding a card. Only opening a printing or confirming
    a new card fetches its image.
  - Choose Pokémon TCG Data for English cards by exact set name or code. It provides artwork
    without finish verification, so only manual additions use this source.
  - With `SLEEPER_JUSTTCG_API_KEY` set, open a printing with a TCGplayer ID and choose **Check
    JustTCG prices** to compare current Near Mint prices by finish. Raw market prices shown in
    the catalogue never change graded values, purchases or ceilings.
  - Expand **API limits** to see how many new requests are available. Sleeper can use up to
    eight JustTCG requests in a row and restores one every 45 minutes. PokeWallet starts with
    16 and restores one every 88 seconds. This stays within the
    [JustTCG](https://justtcg.com/docs/rate-limits) and
    [PokeWallet](https://pokewallet.io/api-docs) free allowances even during sustained use.
    A set list, search and image each cost one PokeWallet request. Cache hits cost nothing.
    Each attempt counts before it leaves Sleeper. Restarts keep the balance, and smaller
    allowances reported by either provider take precedence. After a refusal, Sleeper waits
    at least an hour and honours longer Retry-After values. For a temporary outage (503),
    Sleeper honours Retry-After without the one-hour minimum. A paused lookup shows a retry
    time in UTC. Only a fresh request can trigger another call.
- **Import Collectr CSV** (`/collectr` from Owned) previews a dated USD export for graded Pokémon
  and Magic cards. Only newer prices on matching holdings start checked. Select individual new
  cards or existing wants to add to Owned. Watchlist entries are skipped. Check conflicting grades,
  quantities, duplicate rows, other owners and unsupported editions manually. Pokémon prices require
  a matching finish. For older cards, open the record to confirm the finish and preview the CSV again.
  When TCGdex has no results or is unreachable, selected new English Pokémon cards can use
  PokeWallet. The set, name, number and finish must match one unambiguous printing. Partial
  results or a conflicting TCGdex finish stop the import. CSV previews make no provider calls.
  The preview expires after 30 minutes. A changed collection or failed lookup cancels the selection.
- **Settings** (`/settings`) says which pages open as a table and which as cards. The switch on a page
  changes that visit only.
- **Put back** on a card's page returns a listing taken off as another printing. It then stays until
  it ends: no later check takes it off.
- **Sub-sets.** The Wanted page goes by franchise, then sub-set (FIN Surge foils #519-550). Its
  Cards view shows every card of a sub-set in number order once any of them is wanted or held, the
  ones neither wanted nor held faded (**Show: Wanted and held** hides them) and the ones held as a
  slab faded too. **Hide greyed out** beside a sub-set's name takes its faded cards, paused wants
  included, off the page and out of its search until **Show** brings them back; the phone still
  shows them. Its table lists the
  wants still open under the same headings. A pill under a card says what is held: Have raw, In
  grading or Have slab, owned ones included. Deals carries the same pill beside each listing, in
  both views. The sub-sets are `sleeper/checklists.json`, made with
  `python -m sleeper.checklists DEFS.json` (Scryfall's names and pictures); a want joins its card
  by the print set and number in its name ("Kefka FIN #543"), a copy in Grading with no want by
  the set and number on its PSA line, or in its name.
  Run `python -m sleeper.checklists --cache` with the server's `SLEEPER_DATA` after updating
  the checklist. It saves Scryfall pictures in `refs/` and skips copies already there. The web
  and phone grids prefer the art selected for each want, then the saved checklist picture,
  and use Scryfall directly for any picture still missing.
- **Export** (`/export`) makes a checklist for sorting bulk, with each card's picture, name and
  print code: the wants that are on, by print set and treatment, or under **Cards I don't have**
  the cards of one set with no copy, raw or graded: every want, paused ones too, and the rest of
  each sub-set that has a card on Wanted. A sub-set with none there is left out, even with some of it
  in Owned. A copy away at grading counts as held. A card that is neither a want nor in a sub-set,
  such as an ordinary common, is not listed. The phone reads the same list from
  `/api/v1/missing`.
- **Card details.** For one want, `GET /api/v1/deals` includes `printing_rows`, the badge labels
  grouped by row. The first row describes the finish, frame and rarity. The second gives the
  franchise, collector number with set code, and language. Empty labels and rows are omitted.
  The page reads the want, bundled checklists and saved printing data without making a lookup.
  Older phones still read `finish` on its own.
- **One print per want**: a want whose `cards` is a single print (`UE09BT/FMA-1-012_p1 SR★★`) only
  keeps listings whose title agrees with that print's number and star count. A starred print skips a
  PSA title that says no star. Prints split from one
  card carry `family` (the card's want ID) and `match` (its name): they share one eBay search and
  one set of sold comps, each listing goes to one print, and a deal whose photo matches a sibling's
  art moves to that sibling. Click a photo to enlarge it, and click the enlarged photo to
  zoom in on that spot. Click the name of a want to open its
  live listings and deals. Closing a photo keeps your place, filters and sort order.
- **Deal**: under the ceiling and either `great`, `good` or `unknown` (no sold prices yet). A raw
  copy rated `fair` or `high` still counts when grading it costs under 85% of the PSA 10 sold
  median. Anything else under the ceiling is listed but not alerted.
- **Running auctions** rate the current bid plus known delivery against the 90-day sold median.
  The estimated winning bid is the higher of the current bid and the median, before delivery.
  Sleeper adds delivery when checking the ceiling and grading costs. The estimated total still
  determines priority for individual alerts. A low bid alone doesn't trigger a deal alert.
  With sales history, the next bid must fit the max bid and the estimated total must
  fit the ceiling, unless the ceiling leaves the max bid unchanged or the max bid reaches the lowest
  sale in 90 days. A raw copy can also qualify on grading value. With no comps it is `unknown` and not a deal until it is within six hours
  of its end, the default sweep interval. Each shows a **max bid**: the lower of the
  ceiling and 92% of the PSA 10 sold median (for a raw copy: what still beats grading, else 92% of the raw median), less delivery, then nudged to an amount other bidders
  avoid (not ending in 0 or 5, .01 or .99), or none when that is below the next eBay increment.
- **Outcomes**: each sweep asks the Browse API how listings that left the search (or auctions past
  their end) finished, up to 200 a sweep, again after 20 hours while still on sale and not after 30
  days. A sold auction's final price joins the sold comps (fixed-price sales do not: their price is unknown); the Ended page lists deals and alerts with
  their final price and, for an auction, whether sniping at sleeper's max bid would have won it.
  That max bid is recalculated for just before the end from sales on earlier days, never the
  auction's own result (the ceiling is the one sleeper stored for the listing; grading figures are today's). Beating the final price counts as "in range",
  not a win, because eBay hides the winner's own maximum, and the page totals the results.
- **Owned** moves a card from Wanted to Owned and stops its searches. On the web, choose **Bought on**
  and optionally enter **Amount paid** in USD, GBP or EUR. The day defaults to today. For a card
  already in Owned, open it and use **Save purchase** to add or correct the details. To work through
  a collection, go to **Owned → Purchases**, optionally tick **Missing prices only**, and save each
  row. With JavaScript, the other rows keep their edits and the filter stays in place. Clear the amount
  to remove the price. Each owned entry keeps one purchase, even when the grade counts several copies.
  **Want again** asks before removing a recorded price. What you paid stays separate from **Worth**.
  The estimate for a PSA 10 uses the median of the
  last five recorded PSA 10 sales in the print's star bucket. Other grades and cards with no sales
  use the market price from a price guide (`POST /api/owned/<id>/market` with `{"usd", "as_of"}`). The
  total counts each copy ("PSA 10 x2"). `/api/v1/wants` leaves owned cards out of its `sets` (its `subsets`, the Cards view, keep them, marked held); `/api/v1/owned` lists them.
- **Verdict**: `great` / `good` / `fair` / `high` against the 90-day sold median for the same
  card, kind (PSA 10 or raw) and star bucket, plus the cost of one PSA 10 by grading a raw copy:
  `(raw price + grading fee + shipping) / gem rate`. The gem rate is the card's own PSA pop when 10
  or more have been graded, otherwise the set's.
- **Search source**: with `EBAY_CLIENT_ID` and `EBAY_CLIENT_SECRET` set (a production keyset from
  the eBay developer console), searches and listing photos go through the Browse API; without
  them, through headless Chromium. The Browse API query has no `-word` exclusion, so excluded words are
  matched against titles instead, and it has no sold search.
- **TCGplayer and CardTrader** offers appear only on individual cards. Sleeper keeps offers
  marked Mint or Near Mint and leaves both sources out of the homepage, search results, deal
  notifications and summary emails. Seller condition and slab grade are separate. Sleeper
  does not import seller photos from either source.
  - Add `"tcgplayer": <product id>` to the extra JSON for a want. Each sweep checks the cheapest
    50 matching English copies shipping to the US. They count as raw copies against the
    flat raw ceiling (`raw_max`). On TCGplayer, use **All Filters → Listings With Photos**
    to check photos of specific copies. Near Mint is its highest standard condition.
- **Sold comps**: eBay sends signed-out sold searches to a sign-in page, so sales are read
  from PriceCharting: one read every three minutes, each card about once a day, its latest 30 eBay
  sales as a PSA 10 and, for a want that looks for raw copies, its latest 30 ungraded, with the
  price paid. It has no Union Arena, and a refused read stops it for a day. Sales
  can also be posted to `POST /api/sold`.
- **At once**: a PSA 10 under $50 with delivery to buy now, and a new PSA 10 of a card until five of
  them have turned up (listed or sold), each get their own alert whatever the ceiling. With the Browse API, eBay's newest PSA 10s are read
  up to five times an hour for these (of Pokémon only those under $60; one of a scarce card waits for a sweep). A
  new want sends no scarce-card alert for a day: the sweep is finding what was there already.
  A paused want is searched by no sweep, but a PSA 10 of it to buy now under $60 is still told.
- **Fair price, ending soon**: a PSA 10 auction (or a lower grade, for a want that takes them) that is no
  deal, because it is over the ceiling or the max bid, still gets one quiet alert when it ends within eight hours and its next bid is a fair price:
  under the 90-day sold median (three sales or more) but over 75% of it, and at least 15% under the
  cheapest Buy It Now of the same grade. A lower bid is no price yet. A card with a ceiling of zero, and an auction
  already alerted or proposed as a snipe, are left out.
- **Alerts**: the first sweep records a baseline and sends one summary. After that each new deal
  (or a deal now 10% cheaper than when alerted, or one first told of as a new PSA 10 or a fair-price
  auction) gets its own alert, up to
  `SLEEPER_ALERT_INDIVIDUAL` per sweep; the rest go in one digest that opens the sweep's page. A
  listing whose photo does not match the official art is held back. A listing is marked alerted
  only after the send succeeds.

## Approving bids on PSA 10 auctions

On iPhone, tap the heart on a listing to save it to **Watchlist**. The phone groups
favourites into auctions, buy-it-now listings and listings no longer live. Removing a
favourite leaves any bid and its reservation alone. Ended is under **More**.

**More → Settings → Deadline reminders** controls email and phone alerts for saved
auctions. Reminders start on at 24 hours, one hour and 15 minutes before the end.
You can also choose six hours, 30 minutes and five minutes. Turning reminders off
keeps your selected times. The server checks every minute even without Gixen and
skips earlier reminders if you save late. Removing the heart stops future alerts.
Known scheduled bids and pending submissions are skipped. Reminders never place a bid.

Set `SLEEPER_AUCTION_POLL=1` with Gixen credentials to read My Snipes once an hour,
even with approvals off. Results and notifications can take about an hour to appear.
A failed read keeps the last result, shows a warning and waits an hour. Each further
failure doubles the wait up to one day.
**Snipes** on the site and phone shows **Won** and **Lost** under **Results**,
including bids you added in Gixen. The latest auction ends come first, with undated
results last. Search by title or result. A winning bid is the final
auction price before delivery, shown only when eBay confirms a sale in USD with bids.
Sleeper checks the mirror when available before reporting a loss. A live outbid,
a missing snipe or an unrecognized status never counts as a loss. Results stay visible
for a week from the first confirmation even if Gixen removes them sooner, and longer
while a reservation remains open.

Sleeper releases a reservation automatically seven days after Gixen confirms a loss.
It uses the first successful check of the same account after that time, even if Gixen has
removed the ended auction. A conflicting status delays release. A correction to **Won**
stops it, and a later correction back to **Lost** starts a new week. Wins, unconfirmed
outcomes and older reservations without a known account still need manual review.
The reservation only blocks duplicate bids in Sleeper. It does not hold funds.

The first successful check for an account is silent. On upgrade, only previously scheduled
snipes can trigger an alert on that first check. After that, Sleeper sends a notification
for each new result and labels corrections. Tap it to open the listing if Sleeper has it.
Sleeper retries rejected deliveries for up to a week. Checking My Snipes never
places a bid.

Approvals are off by default. Once enabled, open **Snipes** and tap the listing photo
to enlarge it. **Dismiss** removes just that auction from the queue, even after another sweep.
It leaves the listing and want alone. **Approve** opens the suggested bid for review. Check
the auction and certificate, keep or edit the bid, then choose **Approve bid** to submit it.
The site's passkey sign-in covers these decisions. Opening a link or running a sweep never
submits a bid. Check My Snipes for any bid you already placed manually. Sleeper stops if it
sees the item or recognizes pagination or filters that could hide an existing bid.

A proposal needs an active, unowned want, a matching photo, a confident PSA 10 label read,
known delivery, a USD auction and at least three comparable sales in 90 days. Eligible auctions
appear in **Needs approval** even if the card has no ceiling or the auction is outside Deals.
Open **Details** for the latest five matching PSA 10 sales, their dates and current Buy It Now
alternatives. The suggestion uses the median of the last 30 days, falling back to 90 days
when there are fewer than three sales. A cheaper matching Buy It Now lowers the reference
price. Sale prices may exclude delivery. Split prints share their family's sales, but
fixed-price alternatives must match the specific printing. Only active USD listings seen
in the last day with known delivery count towards the limit.
Listings with unknown delivery are shown separately. The default delivered limit is 85% of
that reference price. If prices age out or the comparison changes,
the old ticket cannot approve a bid. The next sweep checks the auction again.
A card ceiling can lower that limit further. Set it to zero to rule out bids for that card.
Sleeper subtracts delivery and leaves about 3% room to raise the suggested bid when
the auction minimum allows. On the web, tap **−1%** or **+1%** to adjust the bid before
delivery. Each tap skips common endings, so type the auction's exact minimum if you want it.
Taps up do not stop at the market limit, and the page says when a bid is above it. Reverse a
tap to restore the previous amount. You can also type an exact **Gixen max bid (USD)**, up to
$9,999,999.99. Sleeper shows the total with delivery and reserves it on approval. The amount
you enter goes to Gixen to the cent, including round amounts. It must meet the next minimum bid.
The market limit and any lower card ceiling decide which auctions are proposed and what is suggested,
not how much you can bid on one. An auction already offered stays in **Needs approval** after its
next minimum bid passes that limit, with no suggestion and no second alert. It leaves if the limit
no longer covers delivery. A proposal that ends or stops qualifying before you approve it is
removed from **Snipes**, unless Gixen reported a result for a bid you placed there yourself.
An auction already past the limit when Sleeper first sees it is not proposed. Each approval
stands on its own.
Reservations for other cards do not reduce the amount you can bid.

Imported sales count towards the median. Restrict access to `/api/sold` and `/api/import`
to trusted sources. Check the comparable sales and the exact delivered total before
approving each auction, especially when there is no matching Buy It Now.

After an upgrade changes a suggestion, the next sweep refreshes the proposal and can
send a new alert. Previously approved amounts stay unchanged.

Sleeper needs a Browse API search to verify the currency and photo gallery.
It skips auctions with five minutes or less left. A different main photo or a changed set
of gallery photos rules out the auction, even if the old pictures later return. Sleeper
recognizes common eBay thumbnail sizes but treats unfamiliar photo URLs as changes.

To enable this feature, use an authenticated internal HTTPS route and set `SLEEPER_PUBLIC_URL`
to its origin. Use a dedicated host and a network policy that restricts direct access to
the service. Anyone who can reach the backend can
read a proposal ticket and supply an Origin header. The gateway must limit POST requests
under `/snipes` and `/api/v1/snipes` to the signed-in user and their phone. Exclude
automation tokens even if they can edit wants.

Upgrading removes the extra key. Sleeper ignores `SLEEPER_SNIPE_APPROVAL_KEY` and leaves
approvals off with the former `SLEEPER_SNIPES=1` setting.

Configure the Browse API and slab reader. New proposals and
approvals require an Apprise destination or a registered phone with Apple push configured.
Set the following in the service environment and restart Sleeper.

- Set `SLEEPER_GIXEN_USERNAME` and `SLEEPER_GIXEN_PASSWORD` from your secret store. Use
  Gixen credentials for an account already linked to eBay. The deployment can also use
  `SLEEPER_AUCTION_USERNAME` and `SLEEPER_AUCTION_PASSWORD` for these two fields. Sleeper blocks a form submission
  if the encoded credentials differ from what you configured. This can affect non-ASCII
  characters on older pages.
- After securing the routes, set `SLEEPER_SNIPES=gateway`. The optional
  `SLEEPER_SNIPE_PERCENT` defaults to 85. Set it to a whole number from 1 to 100.
  An invalid or blank percentage disables sniping. Sleeper ignores the former
  `SLEEPER_SNIPE_MAX_USD` and `SLEEPER_SNIPE_BUDGET_USD` settings. There is no fixed
  dollar cap per auction or across reservations. Totals include delivery to the
  forwarding address. Taxes, import charges and onward shipping are extra.

Set `SLEEPER_SNIPES=0` and restart to stop new submissions. Existing Gixen snipes stay live.
The Snipes pages stay available read-only for existing reservations. Sweeps still recover
interrupted checks and send outstanding results when a notification channel is available.
Automatic release for confirmed losses continues while polling is on. Re-enable sniping
to release a reservation manually. Each new bid still needs approval.

**Add to Gixen** on an auction without a proposal opens the same review on the site as on the phone.
Check the listing, set the bid and approve it, and Sleeper adds the snipe to Gixen for you. Opening
the review places no bid. With sniping off, the link opens Gixen's own form instead.

Approval reserves the full delivered amount. The detail page refreshes while Sleeper checks
Gixen. Sleeper sends an alert with the result. Sleeper uses the bundled Playwright CLI in a
temporary browser session to check My Snipes, refreshes the auction through eBay and submits
once. It confirms the item, bid and scheduled status in Gixen. A changed form, failed login
or missing confirmation can stop the process. Check Gixen if the result is uncertain.
Sleeper retries a refused notification only at the destination that refused it, or at every
destination if it cannot tell what arrived. If it stops before submitting anything, a later sweep
can offer a fresh bid that needs its own approval. It never repeats a possible submission.
While a bid is reserved, Sleeper blocks other bids for that want or printing. If either want
lacks a collector number, Sleeper compares the name, set and language. The reserved total
includes only bids approved in Sleeper.

Check the result in Snipes or Gixen and record wins in Owned before using **Release reservation**.
Sleeper also checks Owned for duplicate wants of the same printing. Confirmed bids stay
locked through the auction's final minute, even if you cancel in Gixen. For an uncertain
result, wait at least five minutes and confirm the bid has ended or is absent before
releasing. Release clears the reservation in Sleeper. Cancel or change an
active snipe directly in Gixen.

## Reports

`/reports` opens with figures about the collection, and the phone reads the same sections from
`GET /api/v1/reports`:

- **Overview**: sets started and completed, what the owned cards are worth, the gain since they
  were bought, what grading has cost and snipes won. A tile is left out until there is something
  to count.
- **Set completion**: the share held of each set with a checklist and a card held, counted as
  Wanted counts "N of M held". Only the special printings in `sleeper/checklists.json` have one.
- **Price trend by set**: a year of sales in 30-day steps, PSA 10 and raw apart, for the six with
  the most sales. A plain median rises when a dearer card happens to sell, so each sale counts as
  a percent of its own card's median price over the year: 100 is a card's usual price. A step
  needs ten sales, a card five, and a chart four steps. Sales are read as the market reports
  below read them, for every want, paused and owned ones too, without the lower PSA grades.
- **Paid against worth**: the owned cards that gained the most and the least. Only a price paid
  in dollars is compared, since worth is in dollars.
- **Grading results**: the grades your own cards came back with.
- **Deals found per set**: the eBay listings on Deals now, and those on Ended that were a deal
  when last seen or when their alert was sent.

### Market reports

Under the figures, choose Owned or Active wants. The report compares median sale prices over
7, 30 and 90 days with the preceding periods of the same length. A change needs at least two
sales in each period. The sale count and time since the last sale show how much evidence there is.
A difference of more than 20% from a linked guide price prompts a price check.

Open a printing to see sales, PSA population changes and a grading estimate. Try a raw purchase
price to see the break-even PSA 10 rate and estimated return after grading, postage and 16%
selling costs. The estimate uses the observed PSA 10 rate when at least ten cards have been graded,
falls back to the set rate when available and gives lower grades zero resale value.
The calculator leaves purchases, deal alerts and ceilings unchanged.

- [PokeInvest](https://www.pokeinvest.io/data-api) supplies Pokémon guide prices and population
  history. Sleeper checks one card at most each hour, starting with owned cards. A known TCGplayer
  product ID can identify the printing. Otherwise, **Matches to review** lets you check the set,
  language and finish before linking. Requests share a 24-hour cache and a four-request allowance
  that restores one request every 45 minutes.
- **Review eBay sales** lets you select individual sales for a linked Pokémon printing. A review
  expires after 30 minutes. Each eBay item number counts once across all sources and printings,
  including links and Browse IDs. An existing Sleeper sale takes precedence even when it arrives
  later. A listing with several units sold still counts once. You can remove an accepted sale or
  disconnect the source. Guide prices and asking prices stay separate from the sales history.
- Daily jobs at 20:35 UTC record local population counts, update the USD to GBP rate from the
  ECB via [Frankfurter](https://frankfurter.dev/) and check supported Union Arena sets via
  [TCGCSV](https://tcgcsv.com/). A raw price needs one matching card number, rarity and finish.
  For English Magic printings you can request [Scryfall](https://scryfall.com/) prices by set
  and collector number, with separate regular, foil and etched prices. A scheduled report source
  that fails for three days sends one quiet alert until it recovers.
- **CardTrader** shows English offers on a want and in its market report. With
  `SLEEPER_CARDTRADER_TOKEN` set, the daily report job checks enabled wants. Use **Check
  CardTrader offers** for a new card or to check an older result. Sleeper uses the
  [marketplace API](https://www.cardtrader.com/en-EU/docs/api/full/reference) in read-only mode.
  It groups offers by raw or seller-reported grade, with condition, seller country, quantity
  and CardTrader Zero eligibility. CardTrader can cache prices for a day.
  - The card’s listing table also compares US and UK asking prices against its ceilings,
    before delivery and fees. Sleeper uses USD quotes directly and converts GBP with a
    current ECB rate. Other currencies stay in the worldwide list. Message the seller on
    CardTrader to ask about condition or request photos before buying.
  - Sleeper looks for one printing by set, number and name for Magic, Pokémon and Union Arena.
    It checks any saved TCGplayer and Cardmarket IDs. To choose a different printing or supply
    a missing match, open **Edit want** and add `"cardtrader": 327` under **Advanced (JSON)**.
    Replace 327 with the blueprint number from the CardTrader card link. A product ID names one
    seller’s offer. For Pokémon, Sleeper checks the first-edition flag on each offer, even when
    the two editions share a blueprint.
  - The single-card response at `/api/v1/deals?want=ID` includes the cached `cardtrader`
    snapshot separately from the deals. Only snapshots under 26 hours old contribute to
    the listing table. A failed check keeps the previous snapshot visible for a week.
    An empty list from CardTrader clears the offers.
- **Compare eBay UK and US** reads one page per country on demand. It compares domestic
  fixed-price offers before delivery and taxes. The comparison reuses results for six hours
  and skips currency conversion when the ECB rate is over five days old. Two comparisons are
  available initially, then one more every four hours. No new API keys are needed.

Sleeper uses the [Browse balance](https://developer.ebay.com/develop/api/buy/api_call_limits)
and reset time reported by eBay. It estimates each remaining scheduled sweep from unique searches,
25% for extra pages, up to 200 auction checks and 25 photo checks, with 150 calls in reserve.
When headroom falls, regional comparisons pause and new listing checks slow from five an hour to
two, one or none. Run now checks that another full sweep fits. The estimate cannot guarantee
coverage if retries, extra pages or other clients use more calls than expected.

## Run it

Sleeper relies on the gateway for sign-in. Use an authenticated internal route. `serve` listens on
the loopback address unless `SLEEPER_BIND` is set, and the container image sets it to `0.0.0.0`.

```sh
uv venv -p 3.13 .venv && uv pip install -p .venv -r requirements.txt -r requirements-dev.txt
.venv/bin/python -m playwright install chromium
.venv/bin/python -m pytest -q
SLEEPER_DATA=data SLEEPER_SCHEDULE='0 0 1 1 *' .venv/bin/python -m sleeper serve   # :8080
.venv/bin/python -m sleeper sweep --only Vegito --no-notify
.venv/bin/python -m sleeper push-test              # one test alert to every registered phone
.venv/bin/python -m sleeper push-forget a1b2c3d4   # remove the one phone whose token starts with that
```

A phone that has not opened the app for 90 days is dropped at the next alert and registers again
when it is opened; `APNS_KEEP_DAYS` changes the number of days, and `0` keeps every phone.
`push-forget` takes the characters `push-test` shows for a phone, or more of its token.

Docker: `docker build -t sleeper .` then
`docker run --read-only --tmpfs /tmp -v sleeper:/data -p 127.0.0.1:8080:8080 sleeper`. The image
runs as uid 65532 and works with a read-only root filesystem as long as `/tmp` is writable.

### Phones by account

By default, registration ignores the account header. Turning the setting off keeps existing
assignments, even if a phone registers again.
`APNS_REQUIRE_ACCOUNT=true` assigns each phone to the account in `X-Signed-In-Account` and
refuses a registration without exactly one valid value. Turn it on only when a trusted gateway is
the only way to reach the app, removes any `X-Signed-In-Account` the caller sent and sets it to
the verified `sub` of the sign-in. Anybody who can reach the app directly can claim any account.

To remove a person's phones, withdraw access at the gateway and end existing sessions or wait
for their tokens to expire. Otherwise a phone can register again. Run the first line and paste
the exact `sub` at the prompt, preserving case. Then run the second line.

```sh
IFS= read -r ACCOUNT
.venv/bin/python -m sleeper push-forget-account -- "$ACCOUNT"
```

Keep the quotes and `--` so shell punctuation and leading dashes stay literal. The command
prints only how many phones it removed and can be repeated. If it says `removed 0` when you
expected a phone, check the spelling. Signing out does not run it.

Phones registered before the setting was on have no account, so this command does not find them.
Each gets one when it next registers, on opening the app; remove any other with
`push-forget DEVICE`, using the characters `push-test` shows.

## Configuration

| Variable                   | Default             | Description                                                            |
| -------------------------- | ------------------- | ---------------------------------------------------------------------- |
| `SLEEPER_DATA`             | `data`              | Directory for `sleeper.db`, official art (`refs/`) and photos.         |
| `SLEEPER_BIND`             | `127.0.0.1`         | Address `serve` listens on. The container image sets `0.0.0.0`.        |
| `SLEEPER_PUBLIC_URL`       | none                | Base URL of the web UI; alert links are absolute when set.             |
| `SLEEPER_ALLOWED_HOSTS`    | none                | More hostnames to serve, comma separated, beside the public URL host.  |
| `SLEEPER_SCHEDULE`         | `0 2,8,14,20 * * *` | Cron for the in-process sweep.                                         |
| `SLEEPER_REPORT_REFRESH`   | `1`                 | Set to `0` to disable scheduled report refreshes.                      |
| `SLEEPER_CARDTRADER_TOKEN` | none                | Bearer token for read-only CardTrader offers.                          |
| `SLEEPER_TZ`               | `Europe/London`     | Timezone the schedule is read in.                                      |
| `APPRISE_URLS`             | none                | Comma-separated Apprise URLs. Empty sends nothing.                     |
| `APNS_REQUIRE_ACCOUNT`     | `false`             | Assign each phone to its signed-in account (Phones by account).        |
| `SLEEPER_ALERT_INDIVIDUAL` | `5`                 | Deals per sweep that get their own alert; the rest share a digest.     |
| `SLEEPER_GRADING_FEE`      | `39.99`             | PSA fee per card, USD.                                                 |
| `SLEEPER_GRADING_SHIP`     | `6`                 | Return shipping per card, USD.                                         |
| `SLEEPER_TRIES`            | `8`                 | Page loads per search before it counts as failed.                      |
| `SLEEPER_SOLD_PRICES`      | `1`                 | `0` stops reading sold prices from PriceCharting.                      |
| `EBAY_CLIENT_ID`           | none                | Browse API App ID. With the secret, replaces the browser for searches. |
| `EBAY_CLIENT_SECRET`       | none                | Browse API Cert ID.                                                    |
| `SLEEPER_LLM_URL`          | none                | Endpoint (OpenAI-compatible) that reads slab labels; empty: no check.  |
| `SLEEPER_LLM_KEY`          | none                | Its API key.                                                           |
| `SLEEPER_LLM_MODEL`        | `claude`            | Vision model name at that endpoint.                                    |

With neither `SLEEPER_PUBLIC_URL` nor `SLEEPER_ALLOWED_HOSTS` set, Sleeper answers only under
`localhost`, `127.0.0.1` and `::1`. To open it under a LAN address or a machine name, add that
address or name to `SLEEPER_ALLOWED_HOSTS`. `/health` and `/metrics` answer under any name.

## API

| Route                                    | Purpose                                                                                                                         |
| ---------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------- |
| `POST /api/import`                       | `{wants, defaults, gem_rates, block, pop: {fetched, rows}}`; wants match on set and name.                                       |
| `POST /api/sold`                         | `{sold: {item_id: {set, who, kind, star, usd, date, title}}}`.                                                                  |
| `PUT /api/refs/<name>`                   | Upload one official-art image (JPEG or PNG).                                                                                    |
| `GET /api/v1/deals`                      | Live listings as JSON. `show` is `deals`, `new` or `all`; `kind`, `buy`, `sort`, `max`, `set` and `want` filter as on the page. |
| `GET /api/v1/deals/<item>/<kind>`        | One listing with its reasons, photos, sold prices and the card's other listings.                                                |
| `POST /api/v1/deals/<item>/<kind>/block` | Take a listing off the live lists. Optional body `{reason}`.                                                                    |
| `GET /api/v1/ended`                      | Ended deals, newest first. Pass `next_offset` as `offset` for more. Counts cover all matching deals.                            |
| `GET /api/v1/wants`                      | Every want not owned, by set and card number, with its live listing and deal counts, `neverMatches` and `duplicateCards`.       |
| `GET /api/v1/wants/<id>/explain`         | Runs the searches of one want now and gives, row by row, whether it was kept and if not which rule dropped it.                  |
| `GET /api/v1/reports`                    | The figures at the top of Reports as sections: tiles, bars, a chart for each price trend and a table.                           |
| `GET /health`                            | Process is up.                                                                                                                  |
| `GET /metrics`                           | `sleeper_last_success_timestamp_seconds` and friends, for alerting.                                                             |

The `/api/v1` routes give a phone app the same figures the pages show. Prices are US dollars and
`total` includes known delivery. CardTrader listings have IDs starting with `ct`, a null
`delivery` and an asking price before delivery and fees in `total`.

On the phone, Add to Gixen requests `GET /api/v1/snipes/{item}?manual={kind}` for an
auction without a proposal. This returns an editable USD bid and a ten-minute ticket.
It does not reserve money or enter the auction in Snipes. Only the signed-in approval
POST with the exact bid can do that. Manual selection replaces automatic PSA screening.
The server still checks the listing, delivery, minimum bid and reservations before submission.

For a loss with a scheduled release, `GET /api/v1/watchlist` includes `release_after`
on the snipe. This is the earliest automatic release time in UTC.
For a confirmed result, `GET /api/v1/snipes/{item}` returns the Gixen status as `observed`
and the winning bid as `final` (null if unknown). The local reservation keeps its own `state`.
For a bid review, this endpoint includes a nullable `market` with the window,
median, sale count, recent sales, fixed-price listings and the suggestion explanation.
The original `median` and `sales` retain the 90-day figures. It returns the terms and, only while a decision
is pending, the current ticket. For an eligible auction, `minimum_bid`
is the least that can be approved and `maximum_bid` is the market limit, both in USD before
delivery. An approval may go above `maximum_bid`. Once the suggested `bid` is too low to place,
`next_bid` is the auction's next minimum, here and in each of the watchlist's `snipes`. Otherwise
it is null. The top-level `common_endings` array lists
cent endings (integers from 0 to 99) to skip when stepping. These are still allowed
in a manually entered bid. Send the ticket and `decision` as JSON in a
same-origin POST to that path. Use `skip` to dismiss or `approve` with `bid` as a USD decimal
string to approve an exact amount. Omitting `bid` approves the original suggestion if it
still meets the minimum. Older clients can still send a key, which Sleeper ignores. Read
the same path for the result. Never retry the POST after a lost response.
