# Design

Sleeper's pages use the shared design language that ships in the fieldkit library
(`fieldkit/design/`, specified in fieldkit's `DESIGN.md`). The app owns three things: its name,
its accent (teal) and its icon (a moon), all set by the `sleeper` row of fieldkit's
`identities.json`. Pages set `data-app="sleeper"`, link `/design/app.css`, and carry no style sheet,
script or font of their own. Light and dark follow the device; there is no switch.

- A listing is a table row: a thumbnail, the card, the price, its rating as a badge with the
  percentage of market beside it, and the details in words. The rating word always shows.
- Deals, here and on the phone, draws a listing as its card's official art once the photo check has
  matched the two; a click on the picture opens the seller's photo, and on the phone a tap opens the
  deal, which shows it. A PSA slab is drawn as that art in a case, under a label with its grade, and an
  unclear photo check is enough for it. One card's own page, and any other listing without a match,
  shows the seller's photo. So does a slab whose label was read as something else.
- Great and Good use the green badge, Fair the warning colour, High the red, Unknown none.
  A steal is a plain `Steal` badge.
- Filters are a plain form with an Apply button.
