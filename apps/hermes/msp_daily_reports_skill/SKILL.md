---
name: msp-daily-report-month
description: Use when checking the selected month of MSP reports.
version: 0.1.0
author: MSP owner (alexpmtk-afk), Hermes Agent
license: Proprietary
platforms: [linux]
metadata:
  hermes:
    tags: [msp, financial-report, month, sheets]
---

# Financial report month and readiness

## When to Use

Use for the financial PNG's selected-month control, month rollover, stale source values and readiness checks. Not for marketplace downloads, arbitrary sheet corrections or signal processing.

Read `docs/operations/REPORT_MONTH_PREFLIGHT_20261202.md` with `read_file` before operating this workflow. Resolve the live copy from the installed financial sender's working directory; do not treat an old source checkout as installation evidence.

## Procedure

- Latest owner policy 2026-12-04: read `docs/operations/COMPLETE_COMPARISON_REQUIRED_20261204.md`. Missing/stale/failed cabinet verification blocks financial photo and new approval. Require two complete totals and all six source components, durable READY bound to the exact snapshot, not merely aggregate WARNING. Verified >1% discrepancies remain informational. Wait ten minutes separately from cost attempts; re-run all existing month/source/COGS checks on recovery. Manual cost readiness alone is not delivery permission. Root collector repair is a separate admin boundary, not proven by a sender fallback test. Never restore cleared old buttons or reset sent/uncertain for a repair.

- For an unavailable marketplace comparison read `docs/operations/OZON_RECONCILIATION_ARCHIVE_20261203.md`. Distinguish missing reports from rejected metric computation. Null sale_commission with valid commission is not absent finance data; select one representation and retain full row controls, never default missing money to zero. The sender's fixed host-reader can recover this exact legacy failure from the verified current official B7 archive with all daily coverage, identity, freshness and matching independent net/row controls. Root public snapshots and old errors remain evidence; no API/Telegram replay. This is informational only and never bypasses month/COGS checks. Verify the actual installed PrivateTmp hook, not just the pure decoder tests.

- Read `docs/operations/K1_PERIOD_FORMATS_20261203.md`: use the effective K1 date independently of display format, and the shared period_value.py parser for numeric/Russian/English text. Use workbook locale for ambiguous numeric date order, never OS locale or a guessed year. Distinguish confirmed month from snapshot read errors; report stage/safe cause and timestamp, not an empty original_month. Only transient GET reads retry once; POST and 401/403/429 never retry automatically. Preserve literal type, dropdown and number format. Install the parser dependency with the transport/guard/cost collector.
- For a manual Telegram/TUI readiness query, read `docs/operations/MANUAL_REPORT_READINESS_20261202.md` and run the installed `readiness.py --report-date YYYY-MM-DD` in the sender's existing environment. Preserve the quoted report date. Never interpret a bare `invalid_cost_cells(rows)` call as a blanket negative-cost ban; NEGATIVE_COST_PROOF_REQUIRED requires the fresh bound chain. READY_FOR_REPORT_GENERATION is not a sent report, and this entry point has no Sheets/Telegram mutations.
- At09:20 Europe/Moscow read configured _ЭКОНОМИКА / «сводная общая» / gid0 / K1. Require the current month AND year, not merely a recent fetch timestamp.
- The owner's 2026-12-02 authorization permits only K1's existing current-month dropdown date. Require canEdit, preserve dropdown/date format/neighbors/formulas/permissions, claim before POST, independently read back. Do not retry an uncertain write; read first. No workbook locator or credentials in GitHub.
- On mismatch send a scoped Telegram notice. Confirmed selection change must be notified even while formulas are loading. Deduplicate notices and preserve uncertain sends.
- Use fresh Sheets API values, not a fictional F5/recalculation acknowledgement. Save pending and confirmed snapshots separately. Two consistent reads, source date and no formula errors are observable prerequisites, not proof that arbitrary external imports finished.
- At09:25 and before actual delivery require month READY and compare all report B1:B30 with fresh API values. Never deliver stale CSV/cached month values. Wrong/unknown/changing month or incomplete refresh means waiting_month, not financial success.
- Keep three per-cabinet cost checks and all nine B7:J7 stable with saved evidence. Under MSP_VERIFIED_RETURN_COGS_V1_20261202 and `docs/operations/VERIFIED_RETURN_COGS_20261202.md`, a negative sum is allowed only with a fresh reconciled formula/net-quantity/positive-unit-cost chain for that exact cell/cabinet/period at every stage; zero/missing/error/unproved negative still blocks. First cost cycle plus four >=10-minute retries; expiration permits only the existing nonfinancial notice. Month waiting neither consumes nor resets cost attempts.
- Owner clarification: day1 is read-only for K1; require the previous month/year for yesterday's report, then run all normal snapshot/cost/delivery checks. On mismatch hold PERIOD_CONFLICT without writing. From day2 require/select the current month/year. Do not relabel the report date.
- Preserve existing source photo, private two-block comparison, buttons/dedup and image-only forwarding after Yes. Do not replay old messages or provider requests for testing. Keep other timers, signals, the gateway and model-spend policy unchanged.
- Distinguish tested, installed, verified single-cell write, settled data, financial delivery and GitHub merge. Never claim future scheduled execution or completed recalculation from a running service/HTTP200.

## Pitfalls

This process uses Linux user-systemd, POSIX file locks and the existing protected server account. A personal OAuth connector is not proof of server permissions. A correct K1 is not proof of settled formulas or complete cost data. On the first day of a month keep periods distinct; do not silently relabel yesterday's data.

## Verification

Use `terminal` to run `python3 -m unittest discover -s tests -p test_msp_report_month_guard.py`. Verify installed timer/ExecStart, exact K1 value/list/date format through a separate read, durable state and the actual Telegram result. Do not send a duplicate financial image to test the change. Keep live source snapshots and credentials out of commits.
