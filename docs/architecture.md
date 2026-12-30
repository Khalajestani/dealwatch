# Architecture

## Components

```
 Browser / Home Screen app ──HTTPS──> Caddy on the Pi ──> FastAPI (web/app.py) ──> items.py (one write path)
                                                             │        └─────────> ask.py, extract.py ─┐
                                                             │ thread                                   │
 scheduler (02:30 check, 03:00 backup) ──> runner ──> planner, search ──> claude.py ──> Claude Code ───┘
                                             │        pricing, deals                    (Agent SDK, plan token)
                                             └──> SQLite data/dealwatch.db
```

One process: the web app hosts the scheduler; checks run on a background thread and share `execute_run()` and a
process-wide lock. Everything that talks to Claude goes through `services/claude.py`.

## Data model (`models.py`)

- **Item**: what to watch. `priority` sets the check interval (need 3 days, stock up 7, wishlist 14, unless
  `check_interval_days` is set). `unit` and an offer's pack size give the per-unit price. `target_price` and
  `target_unit_price` are "definitely buy" thresholds. `snooze_until` (set by Bought it), `active` (False is paused),
  `status` (`active`, or `bought` for good with `bought_at`), `last_checked_at`. `Item.watched` (not paused, not
  bought) is what the planner and `is_due` read, and `queries.live_deals` leaves out bought and snoozed items.
- **Retailer**: bare `domain`, `status` enabled, disabled or blocked, optional `categories`, `sort_order`.
- **Run** (a price check): status (`running`, `success`, `partial`, `failed`), counters (batches, items,
  `web_lookups`, `tokens`), `plan_json` (batches, shops, budgets), `log_json` (what was searched and read per batch, errors,
  dropped offers, warnings).
- **RunItem**: per (check, item): `found`, `not_found` or `error` with a note. Items with an error keep their old
  `last_checked_at`, so they are due again.
- **Observation**: one offer: shop, title, URL, price, regular price, pack quantity and unit price in the item's unit,
  promotion, validity, confidence, evidence, `verified` (Claude read the price on the shop's page and the app saw that
  page opened), plus the assessment (`baseline_price`, `discount_pct`, `under_target`, `is_deal`, `reasons`: one
  sentence). `rank` sorts offers cheapest first. One with a confidence under `MIN_CONFIDENCE` (0.5) is stored and shown
  as unsure, and counts nowhere.
- **Deal**: a deal from its first to its last sighting, with a copy of the offer, the usual price of that moment
  (`usual_basis` says whether it is per unit or per pack; `value`, `usual` and `saving` compare on that footing) and what
  became of it: `status` open, dismissed (Not now) or bought, `decided_at`, `ended_at`. `passed_price` is what it
  cost when you last said Not now. This is the lasting record for later analysis.
- **PricePoint**: one per (item, check) with offers Claude was sure of: min, average, median and max per pack and per
  unit, the best offer, promotion and deal counts. The tracked series behind the usual price, the charts and the exports.
  `per_unit(unit)` leaves out a price per another unit, from before the item's was changed.
- **Setting**: key and value behind `settings.Settings`.
  **ChatMessage**: the Ask conversation.

## A price check (`services/runner.py`)

1. `build_plan` (planner): due items by priority, last check and id, grouped by category into batches of `group_size`;
   small categories share a batch, each with its own shops. Items due within `RIDE_ALONG` (2 days, at most a third of
   their interval) fill the free places, never a batch of their own. Capped at `max_groups_per_run`, the rest waits. Per
   batch: the enabled shops per category (allowlist mode) or the blocked shops (open mode), a budget of
   `min(max_searches_per_group, 2 per item + 1)` web lookups, and each item's price worth having. With nothing due
   there is no Run row and no Claude run.
2. Batches run one after another (D16). `ClaudeSearchClient.search_group` starts one Claude Code run with the
   batch as JSON, WebSearch and WebFetch held by a `WebPolicy` (D19), and one tool, `record_item` (D18). A reached
   plan limit or a failed sign-in stops the remaining batches.
3. `_persist_group`: drops offers whose URL is outside the batch's shops or from a blocked shop (the shop is
   read from the address, never from what the model calls it), stores the rest with the pack in the item's unit
   (`pricing.quantity_in`: 500 g is 0.5 for an item per kg; what cannot be converted is an unknown pack) and its unit
   price, writes RunItems and the log so far, and updates `last_checked_at`. Items a failed batch did not get to are
   errors.
4. `deals.assess_run`: per offer, the usual price (`pricing.baseline_for_item`: median of the best price per check over
   the window, strictly before this check, without those far off the others, see `baseline_of`) and
   `pricing.assess_offer` decide, per unit against per unit or per pack against per pack; then the deal of each checked
   item is settled (below). Items the check did not reach keep theirs.
5. Price points (`pricing.record_price_points`), status, tokens used.

## The life of a deal (`services/deals.py`)

An item has at most one live deal. After each check of that item:

- **A deal was found**: it opens, or refreshes the open one. One you set aside stays quiet, unless it is
  `return_drop_pct` cheaper than what you passed at, or it ended 14 days ago or longer (`QUIET`); then a new deal opens.
- **None was found**: the live one ends, unless the shop gave an end date that has not passed. Then it ends on that date.

Bring back shows the offer as the last check saw it, not as you passed it. Bought (page, list or Ask) closes an open deal
as bought and just ends one you had set aside; Undo within a day takes that back. A check leaves alone what was bought
while it ran. The pages read `queries.live_deals` and `queries.past_deals`. End dates are held against the date in the
time zone from Settings.

## Claude (`services/claude.py`)

`Claude.ask(text, system, model, effort, tools, photo, web, timeout, max_turns)` runs Claude Code once: in a temporary
folder of its own that holds the system prompt and is gone afterwards, Claude Code's own tools off except WebSearch and
WebFetch when a `WebPolicy` is given, the app's tools served in process (`create_sdk_mcp_server`),
`permission_mode="dontAsk"`, no settings sources, no session kept, and as credential only the plan token. A photo
travels as an image block in the one user message. Rate-limit events with status `rejected` and a failed sign-in raise
`CannotRun`; other failures raise `Unavailable` with a sentence for the person. `tool.py` turns a typed Python
function with a docstring into a tool whose arguments are validated before it runs.

## Smart entry and Ask

- `services/extract.py`: `draft(claude, text, photo)` sends the words (and the photo, shrunk by `prepare_image`),
  allows a lookup on the shop of a link in the words, and parses one JSON object into `ExtractedItem`, which
  `to_draft()` turns into the review card's fields.
- `services/ask.py`: `reply()` stores both sides; `build_system` adds the date, a compact snapshot of every item with
  its best offer, when that was seen and whether a deal is on, and the last 20 turns; `make_tools` offers get_item,
  latest_deals, add_item (refuses likely duplicates via `similar.find_similar`), update_item and item_action, all
  through `items.py`.

## Insights and charts

`services/insights.py` derives everything from the stored rows, on demand: `item_insights` (series, usual price before
the latest check, lowest, 30-day average, trend), `shop_breakdown`, `deal_cards` (a live deal with the other shops of the
same check, its saving, whether it is the lowest so far) and `look_back` (the numbers on Past). `web/charts.py` draws the
price per check and the tokens per check as inline SVG, coloured by `style.css`; each dot has a title with its price.

## Web (`web/app.py`, `security.py`)

Server-rendered Jinja pages and plain forms: Today (`/`, `/?deal=ID` opens one, `today.html`), List (`/items`), Past
(`/past`), Add, Ask, Shops, Settings. `_macros.html` has the one item form (`item_form`, for adding and editing) and the
shared parts (`pic`, `action`, `talk_box`). How prices, packs, dates and times read is in `formatting.py`.
`POST /deals/{id}` takes dismiss or restore, `POST /deals/restore` brings back all that is set aside; the answer is the
next page with a message that carries Undo. A page with a check running refreshes itself every 20 seconds.

`style.css` starts with the colour tokens of both themes; the look is recorded in [design-style.md](design-style.md).
`static/app.js` adds what makes it quick, and every page works without it:

- **Today**: the tile background and the card move on springs that can be caught at any moment. A swipe or button sends
  the form of the card with `fetch`, and the `<main>` of the page that comes back replaces the one on screen, so the app
  decides what is shown and there is no second copy of the rules in the browser. Without a connection the card returns.
- Elsewhere: confirm prompts, the busy state, the mic, the remembered model picker, live similar items, the service worker.

The addresses of `style.css` and `app.js` carry a hash of their content (`asset`), so a device never mixes a new page
with an old style. The content security policy allows scripts from the app only, so there are no inline handlers.
`security.install` adds the login, the same-origin check for state-changing requests and the headers.

## Migrations (`migrate.py`)

`db.init_db` adds new tables and nullable columns. Anything more is a step in `migrate.STEPS`, run once and counted by
SQLite's `user_version`, so an older backup goes through the same steps after a restore. Step 1 (25/12/2026) replays all
checks through the deal rule to fill `deals`, and drops the per-check reports and the checks that had nothing to do.
Step 2 (29/12/2026) makes the price points of checks with unsure offers again, without those.

## Failure handling

A batch error marks its unrecorded items `error` (they stay due) and the check `partial`; no completed batch makes it
`failed`. An exception in the pipeline marks the check `failed` with the error. Only one check runs at a time.

Both daily jobs may start up to an hour late (`scheduler.GRACE`). At start, `RunScheduler.start` runs a check that was
missed in the last hour, but never one that had already started. `runner.close_interrupted` settles that one instead: what
its finished batches stored becomes deals and price points, the items it did not reach stay due.
