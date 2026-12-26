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
  dropped offers, warnings). A check cut off by a restart is marked failed at the next start.
- **RunItem**: per (check, item): `found`, `not_found` or `error` with a note. Items with an error keep their old
  `last_checked_at`, so they are due again.
- **Observation**: one offer: shop, title, URL, price, regular price, pack quantity, unit, unit price, promotion,
  validity, confidence, evidence, `verified` (Claude read the price on the shop's page and the app saw that page
  opened), plus the assessment (`baseline_price`, `discount_pct`, `under_target`, `is_deal`, `reasons`: one sentence).
- **Deal**: a deal from its first to its last sighting, with a copy of the offer, the usual price of that moment and
  what became of it: `status` open, dismissed (Not now) or bought, `decided_at`, `ended_at`. `passed_price` is what it
  cost when you last said Not now. This is the lasting record for later analysis.
- **PricePoint**: one per (item, check) with offers: min, average, median and max per pack and per unit, the best
  offer, promotion and deal counts. The tracked series behind the usual price, the charts and the exports.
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
3. `_persist_group`: drops offers whose URL is outside the batch's shops or from a blocked shop, stores the rest
   with unit prices, writes RunItems and updates `last_checked_at`. Items a failed batch did not get to are errors.
4. `deals.assess_run`: per offer, the usual price (`pricing.baseline_for_item`: median of the best price per check over
   the window, strictly before this check) and `pricing.assess_offer` decide; then the deal of each checked item is
   settled (below). Items the check did not reach keep theirs.
5. Price points, status, tokens used.

## The life of a deal (`services/deals.py`)

An item has at most one live deal. After each check of that item:

- **A deal was found**: it opens, or refreshes the open one. One you set aside stays quiet, unless it is
  `return_drop_pct` cheaper than what you passed at, or it had ended and 14 days have gone by since Not now
  (`QUIET`); then a new deal opens.
- **None was found**: the live one ends, unless the shop gave an end date that has not passed.

Bought (page, list or Ask) closes the deal as bought; Undo within a day opens it again. The pages read
`queries.live_deals` and `queries.past_deals`.

## Claude (`services/claude.py`)

`Claude.ask(text, system, model, effort, tools, photo, web, timeout, max_turns)` runs Claude Code once: the system
prompt from a temporary file, Claude Code's own tools off except WebSearch and WebFetch when a `WebPolicy` is given,
the app's tools served in process (`create_sdk_mcp_server`), `permission_mode="dontAsk"`, no settings sources, its
own empty config folder, no session kept, and an environment holding only the plan token. A photo travels as an
image block in the one user message. Rate-limit events with status `rejected` and a failed sign-in raise
`CannotRun`; other failures raise `Unavailable` with a sentence for the person. `tool.py` turns a typed Python
function with a docstring into a tool whose arguments are validated before it runs.

## Smart entry and Ask

- `services/extract.py`: `draft(claude, text, photo)` sends the words (and the photo, shrunk by `prepare_image`),
  allows a lookup on the shop of a link in the words, and parses one JSON object into `ExtractedItem`, which
  `to_draft()` turns into the review card's fields.
- `services/ask.py`: `reply()` stores both sides; `build_system` adds the date, a compact snapshot of every item with
  the best offer of its latest check, and the last 20 turns; `make_tools` offers get_item, latest_deals, add_item
  (refuses likely duplicates via `similar.find_similar`), update_item and item_action, all through `items.py`.

## Insights and charts

`services/insights.py` derives per-item statistics from price points on demand (basis, series, last and previous,
lowest ever, 30-day average, trend) and the per-shop breakdown. `web/charts.py` renders inline SVG; `static/tracker.js` adds the hover crosshair.

## Web (`web/app.py`, `security.py`)

Server-rendered Jinja pages, plain forms, a few enhancements in `static/app.js` (confirm prompts, busy state, the
mic, the remembered model picker, live similar items, the More menu, the service worker). `style.css` holds the
colour tokens for both themes and the parts every page is made of: list rows with a category tile, cards, badges,
the segmented switch, the phone tab bar. `_macros.html` has the one item form (`item_form`, for adding and editing)
and the shared bits (`tile`, `next_check`, `bought_button`). The pages: Deals (`/`, `home.html`), List (`/items`), Add,
History (`/history`), Ask, Shops, Settings. `POST /deals/{id}` takes dismiss or restore and answers with a message that
carries Undo. How prices, packs and times read is in `formatting.py`. A page with a check running refreshes itself every
20 seconds. The content security policy allows
scripts from the app only, so there are no inline handlers. `security.install` adds the login, the same-origin check
for state-changing requests and the headers.

## Migrations (`migrate.py`)

`db.init_db` adds new tables and nullable columns. Anything more is a step in `migrate.STEPS`, run once and counted by
SQLite's `user_version`, so an older backup goes through the same steps after a restore. Step 1 (25/12/2026) replays all
checks through the deal rule to fill `deals`, and drops the per-check reports and the checks that had nothing to do.

## Failure handling

A batch error marks its unrecorded items `error` (they stay due) and the check `partial`; no completed batch makes it
`failed`. An exception in the pipeline marks the check `failed` with the error. Only one check runs at a time.
