# SIG-021 / SIG-022 advertising workflow

This package is not activated merely by copying it. It uses the existing Telegram
application and archive, the approved Google workbook, and the shared signal
registry. It does not poll Telegram or call an LLM.

## Runtime interface

`engine.Runtime(Store(db), google, pause, transport, discussion_root, config, bridge)`

- `google.snapshot(campaign_id)` reads the full named grid and returns the unique
  row, raw effective/entered cells, numeric metrics or original text/error,
  cabinet, expected block ID, and observation time.
- `google.apply(campaign_id, previous_snapshot)` re-reads that full grid, checks
  cabinet identity and current status, and sends one `updateCells` request for
  the unique status cell only. Engine always performs full-grid readback.
- `pause(campaign_id)` is the sibling parent's `mcp.pause_campaign`, called once.
- `transport(method, arguments)` is existing `sig032-approval/flow.py:api`.
- `discussion_root(post_id)` returns only the exact archived automatic discussion
  parent from the source channel, matching its frozen text.
- `bridge.project(source, item)` projects an individual campaign to existing
  registry actions/events; the legacy stock-only structured validator is handled
  in the same SQLite transaction, without modifying the shared module.

Configuration requires `cutoff_at` (timezone-aware ISO), `cutoff_message_id`, and
`cabinet_blocks` (exact source labels to verified MCP numeric block IDs). Unknown
cabinet aliases block mutation. Do not infer aliases from a returned pause.
Production plugin requires `enabled: true`; installer requires `enabled: false`.

## Durability

Installer explicitly adds only `advertising_*` tables to the existing registry;
runtime does not migrate. Every source campaign is linked to an episode; both
signals share the latest episode. Every effect is claimed before transport,
receipts and attempts have append-only history, and business and delivery states
are independent. A claimed/sent/unknown pause or delivery is never replayed.
Google write uncertainty allows readback, never a second write. A successful
verified inactive sheet state followed by a newer source and a fresh active row
allows a new episode (no permanent campaign suppression). Failed/unknown episodes
remain frozen pending manual reconciliation; no invented campaign-status API.

No new source is re-admitted on an edit or archive rescan. Both datetime and
message-ID cutoffs must pass. Old campaigns are not executed just to fill history.
Confirmed WB pause does not imply an independent live WB read or successful Google
write. Confirmed Telegram delivery does not change business results.

## Release / acceptance

Run `python apps/msp_advertising/release.py test` for network-denied hermetic tests.
The test command discovers current tests, including parent-owned MCP/projection
suites; no hardcoded test count. All test mutations use temporary SQLite/runtime
paths, not the live registry.

`release.py check --settings FILE` performs read-only prerequisites, hash manifest,
registry integrity and cutoff checks. `release.py install --settings FILE` is an
explicit, separate owner operation: runs tests, rechecks hashes/cutoff, locks,
backs up the existing DB, copies and verifies hashes, migrates additive schema,
and installs a **disabled** plugin/settings. It refuses an existing or partial
installation instead of resetting state. It does not hot-reload or activate.
Parent-owned canonical journal projection and passive-notifier suppression must
be separately staged, pinned, tested on a backup, installed, and verified before
activation. Parent supplies `mcp.py`/`projection.py`; this package does not change
the shared QRsite client. Subsequent operation must distinguish installed files,
loaded process hashes/one handler/one worker, and the first genuine live result.
