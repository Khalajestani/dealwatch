# Dealwatch

A small private web app that keeps your household shopping list and wish list and, every day, has Claude check the
items that are due at the Dutch shops you allow. It remembers every price it sees, works out what "normal" is per
item, and shows only the offers that are genuinely below it or under your target. Not interested today? Not now puts a
deal away until it gets cheaper or a new offer starts.

You decide what to buy. Dealwatch never orders anything.

It runs on the Raspberry Pi at `https://dealwatch.home.arpa` (home network and VPN only) and works as a Home Screen
app on the iPhone. Claude runs on your Claude plan: no API key, nothing billed per check ([docs/assistant.md](docs/assistant.md)).

## Honest assessment

- **It is a research assistant, not a price-comparison engine.** Search results can be stale or ambiguous (pack
  sizes, marketplace sellers, "vanaf" prices). Every price carries its link, a short quote and a confidence score, and a
  deal that Claude only saw in a search result says so.
- **The value builds over time.** Until an item has 3 checks behind it only a target price or a big discount counts.
  After that its usual price (the median of the best price per check) decides, and the shop's "van" price no longer does.
  Give it 4 to 6 weeks.
- **Where it pays off:** stocking up on consumables in 1+1 and 2e-halve-prijs weeks (per-unit prices make bulk packs
  comparable), and waiting for a target price on wish-list items. Where it does not: items whose price barely moves.
- **It uses your plan's allowance.** A batch of up to 6 items is one Claude run of one to three minutes with a handful of
  searches. Items due around the same day are checked together, and on a day with nothing due Claude is not started
  at all. Past shows what each check used. If the plan's limit is reached, the check stops and the rest waits.
- **Supermarket offers are structured data**: reading them directly is the top item on the [roadmap](docs/roadmap.md).

## How it works

1. **Plan**: the items that are due (need every 3 days, stock up weekly, wishlist every 2 weeks) are ordered by urgency
   and split into batches of about 6 by category; small categories share a batch, and an item due within 2 days rides
   along when there is room. Nothing due, nothing runs.
2. **Search**: one Claude run per batch. The app holds every search and page read to the enabled shops and to a budget
   of lookups; Claude records each item's best offers (price, pack, promotion, validity, URL, evidence, confidence).
3. **Judge**: offers from other sites are dropped, prices per unit computed, and each offer compared with what the item
   usually costs. It is a deal from 10% under that for a need, 20% for stock up and 30% for a wishlist item (Settings),
   or at your target price. Offers Claude was not sure of are kept, but they are never a deal and do not count in the
   usual price. Nor does a price far off the others (well over twice as high, or well under half): mostly another brand.
4. **Settle**: each item has at most one live deal. It opens, refreshes, stays put away after Not now, or ends.
5. **Remember**: one price point per item per check, from the offers Claude was sure of, and one row per deal with what
   you did with it.

Details: [architecture](docs/architecture.md) · [decisions](docs/decisions.md) ·
[requirements](docs/requirements.md) · [on the Pi](docs/raspberry-pi.md) · [Claude](docs/assistant.md) · [recovery](docs/recovery.md)

## Using it

Four tabs: Today, List, Past and Add, at the bottom on a phone and along the top on a wider screen. The three dots
hold Check now, Ask, Shops and Settings. Light or dark follows the device.

**Today** is the page to open now and then. The line on top says when prices were last checked. Each deal is a tile;
tap one and its card opens below it: the price, what it saves, until when, how it compares with every earlier check, and
up to three shops as bars against the usual price. Tap a shop to open that one instead. Then:

- **Open** goes to the offer at the shop.
- **Not now**, or swipe the card left, puts it away. It comes back when the price drops another 5% (Settings), with the
  price you passed at, or when a new offer starts after this one ended.
- **I bought it**, or swipe right, skips a refill for 60 days, or moves a one-off to Bought for good.

Undo is in the message that follows. "That is all for today" means nothing is worth buying right now; what you set aside
can be brought back there or on Past.

**Add**: "Say it or snap it": type or tap the mic and say what to watch ("Page toilet paper 24 rolls, buy
under 30 cents a roll"), add a photo of the pack, or paste a product link. Claude fills in a review card: name,
brand, category, priority, pack and unit, Dutch search hints, any target you named. Nothing is saved until you
press Add item, and likely duplicates are pointed out. "Type it in" is the same form by hand, and Edit on an item
page shows it again; it asks only what the checks use (what to look for, how much you need it, when to tell you) and
only the name is required.

**Ask**: by text or voice, optionally with a photo. "What are the best deals right now?", "Is the coffee cheaper than
usual?", "I bought toilet paper today", "Watch Dreft dishwasher tablets, I need them soon". It can read an item's
history, add, change, and mark items bought (a refill), already bought (a one-off), paused, resumed or due for the
next check. It cannot delete.

**List**: every item with its latest price per unit and how far that is under or over the usual one. From 7 items on
there is a search, a category filter and chips with counts (deals, next check, waiting, no price yet, snoozed, paused).
An item page has its price now, usual and lowest, the chart, the prices by shop, its deals so far and every offer seen.
Actions: Bought it (a refill: skipped for 60 days), Already bought (a one-off: moved to Bought for good), Check next
time, Pause, Edit; Delete is on the Edit page. The tick on the list is Bought it for household, personal care,
groceries, health and pets & baby items, Already bought for the rest. **Bought for good**, folded away under the list,
keeps what was bought with the date and its history; Undo puts an item back.

**Past**: what you bought and about what it saved. Tap it for the numbers: the saving per purchase and what was left on
the table, how many shops, searches and prices there were, who is cheapest most often, and the tokens per check. Then
what is set aside, every past deal with what became of it (bought, not now, ended) and, folded away, the last checks:
what each found, searched and used. The CSV links for a spreadsheet are at the bottom.

**Shops**: each shop is enabled (searched), disabled (temporarily off) or blocked (never used; offers from it
are dropped). Category tags limit a shop to the batches where it makes sense. Settings, Search mode switches between
enabled shops only (default) and the open web minus blocked shops.

**Checks** run daily at 02:30. Check now, under the three dots, takes what is due, or everything that is
watched when nothing is.

**Settings**: model and effort, search mode, batch size and caps, from how much off you hear about a deal, baseline
window, check intervals, locale, schedule. Everything has inline help.

## Your data

Everything is in one SQLite file, `data/dealwatch.db`, backed up every night with the item photos (newest 30 kept, `make pi-backups`
copies them to the Mac, `make pi-restore` puts one back; [docs/recovery.md](docs/recovery.md) when data is lost or wrong). CSV exports: `/export/deals.csv`,
`price_points`, `observations`, `items`, `runs`, and `/items/{id}/price_points.csv`.

| Table | One row per | Notes |
|---|---|---|
| `deals` | deal | price, pack, usual price, percent under it, promotion, validity, first and last seen, what you did and when |
| `observations` | offer seen | price, regular price, pack, unit, unit price, promotion, confidence, evidence, URL, whether its page was opened, the assessment |
| `price_points` | item and check | of the offers Claude was sure of: min, average, median and max per pack and per unit, the best offer, promotion and deal counts |
| `run_items` | item and check | found, not found or error, with Claude's note |
| `runs` | price check with something to do | status, batches, web lookups, tokens, plan and log as JSON |

## On the Mac

Requirements: [uv](https://docs.astral.sh/uv/) (installs Python 3.12 itself).

```bash
uv sync
cp .env.example .env          # safe as it is; add DEALWATCH_CLAUDE_CODE_OAUTH_TOKEN to use Claude
make dev                      # http://127.0.0.1:8765
make test                     # never reaches Claude
make lint
```

Deploying and day-to-day running on the Pi: [docs/raspberry-pi.md](docs/raspberry-pi.md).

## Project layout

```
src/dealwatch/
  config.py         process settings from DEALWATCH_* environment variables
  settings.py       settings edited in the app (database), validation, settings-page specs
  models.py         Item, Retailer, Run, RunItem, Observation, Deal, PricePoint, Setting, ChatMessage
  db.py             engine, session, additive columns at start
  migrate.py        migration steps, each run once
  formatting.py     how prices, packs, dates and times read
  items.py          the one write path for items (forms and Ask)
  queries.py        reads shared by the pages and Ask
  security.py       login, same-origin check, security headers
  backup.py         nightly backup (also `dealwatch-backup`)
  seed.py, domains.py
  services/
    claude.py       the one place that runs Claude Code: plan only, web policy, errors as sentences
    tool.py         typed functions as tools
    planner.py      due logic, batches, budgets
    search.py       one Claude run per batch, the record_item tool, the instructions
    runner.py       a price check from plan to deals
    pricing.py      unit prices, usual price, what counts as a deal, price points
    deals.py        the life of a deal: open, not now, back, bought, ended
    insights.py     per-item statistics, the card of a deal, the look back
    extract.py      smart entry: words, photo or link to a draft item
    ask.py, ask.md  the Ask page's turn, snapshot and tools
    similar.py      duplicate detection
    scheduler.py    the daily check and the nightly backup
  web/              app.py (routes), templates, static (style.css, app.js, PWA files), charts.py
tests/              pytest, with stand-ins for Claude (conftest.py)
deploy/             dealwatch/ (compose, make-env.sh), proxy/ (site file), ship.sh
docs/               requirements, decisions, architecture, design-style, assistant, raspberry-pi, recovery, roadmap
```
