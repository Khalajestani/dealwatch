# Decisions log

Short entries: what was decided, why, and what it would take to change. Newest at the bottom. An entry that a later
one replaced says so in its first line.

## D1. Python, FastAPI and SQLite, server-rendered UI (14/09/2026)

One process, one database file, no JavaScript toolchain: easiest for a personal tool to run for years and for an
agent to change. uv pins Python 3.12.

## D2. Claude searches the shops instead of scraping them (14/09/2026)

Retailer sites (bol, AH, Kruidvat) have bot protection and change their layout; scraping is fragile and against most
terms of use. Claude's web search returns current results with URLs, and an allowlist of domains maps one to one
onto the Shops page. Trade-off: prices come from search results and pages the model reads, so every offer
carries evidence and a confidence, and only the price history makes them trustworthy. Structured shop sources are
on the roadmap. Since D17 the search is Claude Code's own, held to the shops by the app (D19).

## D3. One Claude run per batch of about 6 items, grouped by category (14/09/2026)

Grouping shares the instructions and lets one shop list fit every item in the run. Larger batches read worse;
4 to 8 is the sweet spot.

## D4. Deal means cheaper than its own history first (14/09/2026)

How far under is decided per priority since D29. Shop "van/voor" prices are marketing; the median of what we have seen
over 90 days is the honest baseline. A first offer can only be judged by the shop's regular price or a target price, and
its card says so.

## D5. Prices per unit (14/09/2026)

Household bulk packs are the point of stocking up; comparing per roll, per wash or per 100 ml makes an 8-pack and a
24-pack comparable.

## D6. Allowlist search by default (14/09/2026)

Searching only enabled shops wastes fewer lookups and keeps results usable. Open mode exists for discovery, with
blocked shops excluded.

## D7. Naive UTC times, additive migrations (14/09/2026)

Times are stored in UTC and shown in the time zone from Settings, so the container's UTC clock never shifts what is
shown. New tables and nullable columns are added at start (`db.init_db`); anything more needs a real migration.
The "no login" part of this entry is replaced by D20.

## D8. Price points are the tracked series; the baseline is the median of the best price per check (14/09/2026)

Raw offers mix cheap and expensive shops, so their median made mediocre prices look like deals. One row per item
per check (min, average, median, max, per unit, best offer) is what a person means by "the price that week". Raw
offers stay for checking and per-shop statistics. Since 14/10/2026 the baseline reads price points only (the
fallback to raw offers was for data from before price points, and there is none). Since D31 only offers Claude was sure
of are in them, and since D32 a best price far off the others does not move the baseline.

## D9. Charts are server-rendered SVG with a small hover script (14/09/2026)

No chart library: the app stays dependency-free and works offline. Two validated series colours, sparse labels, a
legend and a table under each chart.

## D10. A review card before every add; Claude helps, the owner decides (14/09/2026)

The smart entry fills in the form, the owner confirms. Claude's summary and confidence are shown so a bad read is
obvious. Only the name is required anywhere.

## D11. Duplicate detection is lexical, not a Claude call (14/09/2026)

Token overlap with a small Dutch to English word list plus a typo ratio is instant, free and predictable. It runs
while typing, on the review card and when Ask adds an item.

## D12. UI: server-rendered, inline SVG icons, restrained colour (14/09/2026)

White cards on a light page, one indigo accent for actions, colour only for states and categories. Dark mode
follows the device.

## D13. Fakes for tests, never the real Claude (14/09/2026)

Tests use a made-up price source (`tests/conftest.py`), a stand-in for the Claude wrapper and a scripted stand-in
for Claude Code itself. Since 14/10/2026 the fakes live in the tests only: there is no fake mode in the app.

## D14. Hosted on the Pi beside ENDUR∆NCE and TOOL·E, through the shared proxy (14/10/2026)

The Pi, the Caddy proxy, the private certificate authority and the device trust were already there. Dealwatch adds
its folder `/srv/dealwatch`, its container on the `proxy` network with no published port, one site file and one DNS
rule. As in TOOL·E (its D2), the site file lives here (`deploy/proxy/dealwatch.caddy`) and `deploy/ship.sh site`
writes it to the Pi, so ENDUR∆NCE's repository is not touched. The launchd file for the Mac is gone: one way to run it.

To change: another host needs Docker, the `proxy` network and the same site file.

## D15. A daily check; priorities still decide how often an item is looked at (14/10/2026)

The owner asked for daily scheduled jobs. The default schedule is every day at 07:00 instead of Monday and Thursday.
Each run only takes the items that are due by their priority's interval, so a daily run does not mean every item
every day: it means an item never waits more than a day past its interval. The nightly backup at 03:00 is the second
job; both live in the one scheduler inside the web process.

To change: Settings, Schedule (start time), and the check intervals per priority. D28 moved the check to 02:30.

## D16. Checks run one batch after another (14/10/2026)

Each batch is a Claude Code process of about 300 MB. Running them in parallel on the Pi would double the memory for
a check nobody waits for. The parallel-batches setting is gone.

## D17. Claude runs on the owner's plan through Claude Code; no API key (14/10/2026)

Replaces the Anthropic API client (`ANTHROPIC_API_KEY`, billed per token and per search), its cost table, cost
estimates, the dry run that showed them, prompt caching and server-side fallbacks. The owner's rule is no payment
outside the Claude subscription. Same design as ENDUR∆NCE D39 to D41 and TOOL·E D3: each call is one run of Claude
Code started by the Agent SDK, signed in with a plan token, with no settings, memory or session read or kept. The
five credentials that would be billed are removed from the environment before it starts, and a reached plan limit
or a failed sign-in stops the run and the rest of that check (items stay due). One file, `services/claude.py`,
does this for the checks, the smart entry and Ask.

Models are Claude Code's names on the plan: Sonnet by default for checks (reading prices off pages is worth it),
Opus or Haiku in Settings. A run records its web lookups and, since D29, its tokens; no dollars.

To change: if plan logins for the Agent SDK are ever closed, Claude stops and nothing is charged; the app keeps
working without it.

## D18. Results come back through a tool, not as one JSON reply (14/10/2026)

Claude Code's structured output works through a built-in tool that the lockdown would refuse, and one large JSON
reply is lost entirely when a run is cut short. Instead Claude calls `record_item` once per item. Its arguments are
checked like a form (a wrong field goes back to the model as an error to fix), and whatever was recorded is kept
when the run times out or hits the limit; only the items it did not get to stay due. The smart entry, which answers
with one small object, uses JSON in plain text like TOOL·E's photo recognition.

## D19. The web is held to the shops by the app, not by the prompt (14/10/2026)

Claude Code gets exactly two of its own tools for checks, WebSearch and WebFetch, and none for Ask. A PreToolUse
hook sees every search and page read before it runs: it pins each search to the batch's allowed shops (or away from
the blocked ones in open mode, whatever the model asked), refuses pages from other sites, and refuses everything once
the batch's budget of lookups is used. The budget replaces the API's `max_uses`. Offers from other domains are
dropped again when stored. Ask has no web on purpose: prices come from the checks, which keeps answers grounded in
the recorded history and quick.

## D20. One password login, no sign-out (14/10/2026)

Same as TOOL·E D6 and R7: one password, a signed cookie for 90 days per device, HTTPS-only on the Pi, eight wrong
passwords lock the login for ten minutes, redirects stay on the site, state-changing requests must come from the
app's own pages. The app refuses to start with a password and the built-in or a short signing key. There is no
sign-out button; a new password (`make-env.sh --replace`) signs every device out. `/healthz` stays public for the
container health check.

## D21. Smart entry: one box for words, voice, a photo and a link (14/10/2026)

The three tabs (type it, from a link, from a photo) became two: "Say it or snap it" and the plain form. The box
takes typed or spoken words (speech is turned into text in the browser), an optional photo and, when the words hold
a product link, Claude reads that page (and may search that shop only). Claude also picks up what was said about
buying it: running low becomes priority need, "under 30 cents a roll" becomes the unit target. Several items at once
go through Ask, which adds them directly and checks for duplicates.

## D22. Ask: questions about prices and keeping the list, by voice or text (14/10/2026)

Like TOOL·E's Ask. Haiku by default with a picker remembered on the device. It can read an item's history, list the
latest deals, add (refusing likely duplicates unless confirmed), change, and mark bought, paused, resumed or due; it
cannot delete. A photo can go with a question, for example a shelf label to compare with the history.

## D23. Removed: the command line, notifications, the deal-source scaffold, report files (14/10/2026)

- The Typer CLI repeated what the pages do; on the Pi everything is in the app. `dealwatch-backup` stays.
- E-mail and Telegram reports were never configured and would need more secrets on the Pi; the dashboard is the
  place to look, on the Home Screen. To bring one back: a step after `runner._finalize` and its secrets in
  `make-env.sh`.
- The direct deal-source interface had no source; it is described on the roadmap instead.
- Report files in `data/reports/` duplicated the database; the per-check report itself went with D29.
- The JSON endpoints `/api/health`, `/api/runs/latest` and `/api/items/{id}/prices` had no user; `/healthz`
  replaces the first. CSV exports stay.

## D24. Dates as dd/mm/yyyy (14/10/2026)

Owner convention across the apps. Times show as "Wed 14/10/2026 07:00" in the time zone from Settings.

## D25. Number keypads, a comma as decimal point, readable image files (15/10/2026)

Carried over from ENDUR∆NCE. Prices ask for the decimal keypad and counts for the digit pad (`inputmode`), and the
fields stay text fields: a phone set to a Dutch region offers only a comma, which a number field would drop. The
server already read "4,50" for target prices; settings now do too. The Dockerfile makes `/app` readable for the
app user whatever the modes on the Mac (an owner-only template was a 500 on the Pi there), and a test fails on an
unreadable file under `src`.

## D26. A checked restore an agent can run (15/10/2026)

Putting a backup back meant typing file commands on the Pi, and no backup had been copied off it yet.
`dealwatch-backup --restore ARCHIVE` checks the archive (a whole SQLite database, nothing unpacking outside its
folder), backs up what is there, then swaps the database and photos; the app adds the columns an older database
lacks on start. `deploy/ship.sh restore` runs it on the Pi with the app stopped and starts it again either way.
`make pi-backups` writes a fresh archive before copying, so the Mac gets the state of that moment.
[recovery.md](recovery.md) is written for an agent: rules (copy first, never edit on the Pi, code before data) and
the usual cases. ENDUR∆NCE and TOOL·E work the same way.

## D27. A mobile-first redesign: a quiet status line, alerts, what is watched (16/10/2026)

Its home page and tab bar are replaced by D29, its look and category tints by D30. The owner found the dashboard and the overall UI hard to read on the
phone (R3). Home is now one status line for the last check (a green dot when it went well, red with the reason when it
failed, Check now beside it), then the alerts (deals, price drops), then Watching: the active items, the next to be
checked first. The four stat tiles are gone; their numbers are in the Watching count and the status line. Lists are
rows with a category tile instead of wide tables; tables stay only on the detail pages, where they scroll sideways. On
a phone a bottom tab bar (Home, Items, Add, Ask, More) replaces the two rows of pills, and the CSV links moved from
the footer to the Tracker page.

- **Deals are each item's deal from its latest check**, not only the last check's: a daily check takes only the items
  that are due, so a one-item check emptied the dashboard while other deals were still on. Ended promotions are left
  out; the last check's finds are marked new. Ask's latest_deals reads the same (`queries.current_deals`).
- **One item form for adding and editing** (`item_form`), in three short sections, asking only what the checks use:
  name, brand, category and search words; priority as a switch that shows each interval; the targets and bulk packs;
  the check interval folded away. Notes and the product link are not asked any more (the search does not read them);
  what the smart entry or Ask put there is kept and shown on the item page. Editing is its own page like Add, with
  Delete at the bottom; a wrong value shows the form again with what was typed.
- **Typing an item in adds it directly.** The live similar-items hint under the name already warns of duplicates, so
  the review card stays for the smart entry, where Claude filled the fields in (D10 still holds for that).
- Colour: the indigo accent stays (D12), a warm orange marks deals, and each category has its own tint, mixed into
  the surface so both themes read. Fields use 16 px text so the iPhone does not zoom in, and buttons are at least
  42 px high.

To change: the item form is in `_macros.html`; the rest is in D30.

## D28. The check at 02:30; bought for good next to bought for now (17/10/2026)

- **02:30 Europe/Amsterdam** (R4). The check runs on the owner's Claude plan, whose usage limit is a rolling 5-hour
  window from the first message: a check at 02:30 has its window closed by 07:30, so the morning starts fresh. The
  schedule is one setting, `schedule_time` (HH:MM), daily, on the local clock of the time zone from Settings, so it
  stays 02:30 in summer and winter time. It replaces the cron field: the check is daily by design (D15). On the
  night the clocks go forward 02:30 does not exist and the check runs at 03:30. A check missed while the app was down
  still runs within the hour (it does since D31). No other scheduled step reaches Claude (the backup never does; Ask, the
  smart entry and Check now run only when used), and each check logs its start and end in local time.
- **Two kinds of bought.** Refills (toilet paper, detergent, kitchen towels) are bought again: Bought it skips them
  for 60 days (was 30). One-offs (a charger) are done: Already bought sets `status` to `bought` with `bought_at`, and
  the item is no longer checked or reported, but never deleted: it waits under Bought for good with Undo. The one-click button
  in the lists follows the category (`models.REFILL_CATEGORIES`); the item page and Ask offer both.
- **No mail digest to put the action in**: there are none (D23). The lists on Home and Items carry it instead.

To change: Settings for the start time and the snooze days, `REFILL_CATEGORIES` for which button a list shows.

## D29. Fewer, real deals you can put away; fewer Claude runs; a small lasting record (25/12/2026)

After seven weeks on the Pi the owner found it "not very practical" (R5). The record of those weeks: 53 checks, 38 of
them with nothing due, 17 Claude runs for 19 item checks, and 7 "deals", of which 4 were above the item's usual price
or nearly twice the cheapest offer of the same check and 1 was an unsure "vanaf" price. Replayed through the new rules,
2 deals are left, both real, and the same 19 item checks take 10 Claude runs.

- **A deal is well under the item's own usual price, or at the target.** How far depends on the priority: 10% for a
  need, 20% stock up, 30% wishlist, each a setting. The shop's "van" price counts only while an item has fewer than 3
  checks, then needs 25%, and never for an offer dearer than what was already seen. A promotion by itself is not a deal.
- **One live deal per item, kept in its own table** (`services/deals.py`). Not now puts it away; it is back when it is
  5% cheaper than what you passed at, or as a new offer after the old one ended (14 days, so that one missed search
  does not bring it back). A deal used to be a flag on an offer, which has no memory of what the owner decided.
- **Fewer runs, shorter instructions.** Small categories share a batch and items due within 2 days ride along; a check
  with nothing due does nothing and leaves no row. The instruction text per run is a fifth shorter; Claude opens a page
  only to confirm a likely deal, and an offer not confirmed that way says so on its card. Tokens are kept per check.
- **Four pages instead of seven**: Deals, List, Add, History (Today and Past since D30), with Ask, Shops and Settings under More. The Tracker, the
  Checks pages, the report per check, the price drops, Watching on Home and the score are gone: the same facts are on
  the item page and in History.
- **What is kept for later**: price points, offers and deals, all with CSV exports. A deal row holds the offer, the
  usual price of that moment and what the owner did, enough to ask later which deals were taken and what they saved.

Considered and not done: checking items with a steady price less often. Supermarket promotions last a week, so the
longer interval would miss exactly those.

To change: the percentages in Settings; the rule in `pricing.assess_offer`; `QUIET` in `deals.py`; `RIDE_ALONG` in
`planner.py`.

## D30. The look: tiles on top, one card, swipe it away; colour Sea (29/12/2026)

The owner turned the first three designs down as too much, then picked in rounds of previews: one deal at a time, a
glance at all of them, tiles with the chosen one joined to its card, and last the colour, Sea.
[design-style.md](design-style.md) has the look itself.

- **Today shows one deal fully and the rest as tiles.** The shops are on the card before any click: up to three, one
  offer each, as bars against the usual price. For that Claude records up to 3 offers per item, one per shop (was 2 in
  all, often the same shop twice).
- **A decision is a swipe or a button, always with Undo.** Left is Not now, right is bought. A second quick tap does not
  hit the next card, and the message is not shown again when the page is refreshed.
- **Past answers "was it worth it"**: saved, passed on, shops, searches and tokens, folded away until tapped. A saving is
  the usual price of that moment minus what was paid, for the pack on offer.
- **Gone**: category colours, sparklines, the chart crosshair and its script, the cards per deal. The search and chips on
  List appear from 7 items on.
- **Compare like with like.** A deal keeps whether its usual price is per unit or per pack (`usual_basis`). An offer
  without a pack size used to be set against a price per roll.
- **The shop is what the address says.** An offer needs a full web address, and the shop filter reads it from there. An
  address without https:// used to fall back to the shop the model named, which passed the filter.
- **Check now leaves out what was just bought.** It used to search refills that are skipped for 60 days.
- **An expired sign-in brings you back to the page** a button was pressed on; it used to end on an error.
- **Undo of a purchase also takes back its date**; before, the item still said it was bought today.

To change: colours and sizes at the top of `style.css`; how a swipe feels in `spring`, `project` and `drag` in `app.js`;
`SHOPS_ON_A_CARD` in `insights.py`; `FILTERS_FROM` in `web/app.py`.

## D31. A review: only sure prices count, one unit per item, nothing lost at a restart (29/12/2026)

Another agent reviewed the code (R7). Its points were checked against the newest backup of the Pi (53 checks, 41 offers),
the ones worth it were done, and a second look at the whole found a few more.

- **Only offers Claude was sure of count in the prices.** A third of the offers had a confidence under 0.5. They were
  never called a deal, but they did set the usual price: a misread pack made kitchen towels "normally" 0.27 a roll, so a
  real 0.45 would have looked dear. Without them it is about 0.70. They are still stored, and shown as unsure.
- **One unit per item.** A pack is stored in the item's unit (500 g is 0.5 kg). One in a unit that cannot be converted
  counts as unknown, and so does the history per the old unit after an item's unit is changed. Per unit and per pack are
  never set against each other, also not where the shop's "van" price still counts.
- **A deal ends on its date**, not when a check notices, and the 14 quiet days run from its end. They ran from Not now, so
  an offer that lasted longer and was missed by one search came back as news. Bring back shows the offer as it is now. What
  you buy after Not now is not booked as that deal, and what you buy while a check runs is not found again by it. An offer
  that is already over goes back to Claude to leave out or to correct ("t/m 4 januari" read as this year's).
- **Dates are those of the calendar at home.** They were UTC, so an offer stayed on for an hour or two after midnight.
- **A late job still runs.** The scheduler skips a job that is more than a second late unless told otherwise, probably why
  five nightly backups are missing in November, and it forgets everything when the app stops, so a missed check was never
  made up for, though D28 says so. Now both may be an hour late, and a check missed while the app was down runs at the
  start. One that had started is not repeated, as it may be what brought the app down; what it had found is settled. A
  missed backup waits for the next night: made at every start, a crash loop would push the good ones out.
- **Every Claude run has its own temporary folder**; a check and a question on Ask used to share one.
- **A photo is shrunk before anything else**: 40% less memory for one of 48 megapixels, in a container that has 1 GB.
- **Ask knows which deals are on**, not only which offers once were, and on what date the best offer was seen.
- **A form that waits for Claude cannot be sent twice**, and works again after Back.

Considered and not done: paging and grouping in SQL for Past, and sharing one database session per page. With a few dozen
checks and under 100 KB of logs there is nothing to win yet.

To change: `MIN_CONFIDENCE` in `pricing.py`, `QUIET` in `deals.py`, `GRACE` in `scheduler.py`.

## D32. A price far off the others does not move the usual price (30/12/2026)

The first check after D31 looked for tuna in olive oil, an item without a brand, and only found one of 5.17 a tin. It
usually is 1.89. One more check like that, and a normal tin would have been "46% under its usual 3.53".

- **The usual price is the median of the best prices that belong together**: the largest group in which none is over
  twice another (2.15 times since D33), the cheapest of equal ones. Nothing stored changes, so the dear tin is still in
  the chart and on the item page as what that check found.
- **Not dropped one by one as they come in**, which was the first idea. An item whose history starts in a 1+1 offer, or
  whose price really goes up, would shut out its own normal price for up to 90 days. In simulated histories that missed
  50 to 58% of the real deals in those two cases, against 36% before. The group more than halves the false deals and
  misses about as many real ones as before.
- **What remains**: when more checks in the window found the dear one than the normal one, the dear one is the usual
  price. A brand on the item prevents that.

To change: `FAR_OFF` in `pricing.py`.

## D33. A second review: room around 1+1, buying during a check, a log that survives a restart (30/12/2026)

Another agent's review (R7), of which only what makes a clear difference was done. Each point was first tried on the
newest backup of the Pi and in simulated histories.

- **1+1 free stays with the normal price.** D32 drew the line at exactly twice, which is where 1+1 lies, so shops that
  differ a little split a product from itself: after 0.50, 0.50, 1.00 and 1.05 the usual price was 0.50, and the next 1+1
  was no deal. Now up to 2.15 times belongs together. In simulated histories with a 1+1 now and then that misses 3% of the
  real deals instead of 6%, with hardly more false ones.
- **What you buy while a check runs is not a deal you missed**, also when it had no deal yet or one you had set aside. D31
  covered an open one only. For the others the check opened a new deal, hidden while the item is skipped and later "left on
  the table" on Past.
- **The log is stored with each batch**, so Past also shows what a check cut off by a restart had searched.

Considered and not done:

- **Of two groups of the same size, the one with the closest prices.** A dear brand costs the same every time while the
  normal price differs per shop, so the dear one would win: 1.89, 1.99, 5.17 and 5.17 made a normal tin "63% under".
- **Per unit only once half of the checks have a unit price**, as on the item page. None of the 30 sure offers so far
  lacked one. It does happen after an item's unit is changed, and then 4 rolls would be set against a pack of 8: dearer
  ones became a deal and a real deal was missed.

To change: `FAR_OFF` in `pricing.py`.
