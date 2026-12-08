# MSP signal notifications — simulation only

## Приоритет владельца04.12 — независимые итоги при human wait

MSP_HUMAN_WAIT_PARTIAL_BATCH_V1_20261204: канон docs/signals/HUMAN_WAIT_PARTIAL_BATCHES.md. Завершённые позиции не ждут ответа/подтверждения/уточнения человека по другим: общий поартикульный реестр + Google daily-upsert/readback + итог владельцу и точному главному оригиналу. Ожидающие остаются связанными подзадачами с причиной/исходным временем; владелец видит остаток, не ложное полное завершение. После ответа только остаток и связанный итог без повтора выполненного. Отдельные durable batch/outbox/claims с exact coverage, immutable text, send-response/readback; sending/uncertain не повторять. Технические проверки, разрешения и согласования прежние. Daily-reuse не принимает partially delivered whole signal. Реализован SIG015; другие handlers этим не объявляются внедрёнными. Старые outbox/команды/Google/сообщения, включая signal214, не переигрывать; новый cutoff/миграция с backup/lock, установка по acceptance.json.


## SIG015 — отдельная действующая процедура, не этот исторический симулятор

Для новых согласованных SIG015 действует `SIG015_ZERO_STOCK_CARDS.md`, включая подтверждённую№8 и журнал КАЖДОЙ исходной карточки. SIG015_DAILY_IDENTICAL_RESULT_REUSE_V1_20261201: утро полностью; в12/16часов или других следующих сигналах переносить утренний результат только при совпадении с последним вчерашним завершённым результатом точной карточки, без неизвестностей/незавершённых состояний и неподтверждённых доставок. Полныйканон `SIG015_DAILY_RESULT_REUSE.md`. Старые имитационные описания ниже не отменяют эту отдельную процедуру и не разрешают переигрывать историю. Другие типы этим дополнением не меняются.
## Реклама: отдельный боевой исполнитель30.11.2026

Разделы ниже описывают исторический пассивный симулятор. Для новых SIG-021/022 он не владеет результатом после включения `advertising/settings.json` enabled/live: обработчик `apps/msp_advertising` ведёт единый журнал, сверяет таблицу, ставит на паузу черезMCP, после paused обновляет точный статус и отправляет итог758 + комментарий оригиналу. Канон [ADVERTISING_WORKFLOW.md](ADVERTISING_WORKFLOW.md). Не выдавать прежнюю имитацию за фактическую паузу, не переигрывать историю и не менять другие типы.


Scope: the **six** partially reviewed signal types `SIG-002`, `SIG-016`,
`SIG-015`, `SIG-021`, `SIG-022`, `SIG-032`.

This integration does not perform any changes to marketplace prices, stock,
campaigns, or product attributes. It produces an explicitly labeled **TEST**
notification in the existing Telegram topic **АП_Лазер / Удалённый сервер**.

## Runtime chain

```text
Hermes Gateway existing Bot API polling (unchanged)
  -> channel_archive persistent SQLite
  -> independent msp-signal-notify.service (Hermes user, read-only archive)
  -> classify one of six signals and prepare simulated report
  -> existing apps/msp_data_sync/run_with_alerts.py:send_telegram
  -> existing Hermes bot outgoing Telegram Bot API
  -> АП_Лазер / Удалённый сервер (topic 758)
```

No second `getUpdates` loop, no second bot, no Telegram gateway restart.
The MSP data sync service and timer remain independent.

## Onboarding and idempotence

On first service launch, the notifier records a high-watermark of the
currently archived channel message IDs and **does not backfill history**.
After that, new posts trigger a simulated report within approximately one
60-second polling interval configured in `systemd/user/msp-signal-notify.service`, provided the services and network are healthy. This is the *scan interval*, not a guaranteed end-to-end delivery deadline.
Message edits can cause a fresh report if the content fingerprint changes.
SQLite `/opt/mcp/data/msp/msp_signal_notifications.sqlite3` tracks confirmed
deliveries separately from the daily MSP sync alert state. Unrecognized
messages produce no notification. A Telegram send failure is retried, not
marked delivered; a timeout occurring after a successful Telegram delivery may
cause a repeated message on retry (Bot API has no sendMessage idempotency key).

## Hermes manual analysis skill

For manual queries to Hermes, the canonical agent-facing skill is `apps/hermes/msp_signals_skill/SKILL.md`, deployed through `scripts/deploy/install-msp-signals-skill.sh` into `/home/hermes/.hermes/skills/productivity/msp-signals/`. The skill bundles the six reviewed rules as local references. Automatic notifier code and Hermes manual skill must agree; a GitHub documentation update alone does not make an agent session load the rule. Validate skill discovery and actual model behavior after installation. Manual reprocessing must not send duplicate Telegram topic notifications unless explicitly requested.

## Price advisory

For `SIG-002`, read the market SKU from parentheses (plain digits or labeled `(Арт. 123456789)`), stock coverage from `_N`, and full short/long year dates (`DD.MM.YY`, `DD.MM.YYYY`). Group wrapped multiline product sections using `Товар 1:`, `Товар 2:` rather than associating production dates across products. `Товар 1: X_6_\n(Арт. 123456789)` means six days without a date; `Товар 2: Y_9_26.10.26 (Арт. 987654321)` means nine days with 2026-10-26 arrival.
For every matching SKU produce a separate recommendation. Never fall back to generic "could not parse" if the described real signal has two resolvable product records. If the same source row has a valid production/inbound date,
compare it to `today (Europe/Moscow) + N days`:

* next incoming shipment **on or before** boundary: do not raise price;
* shipment **after** boundary: recommend raising price;
* **no production/inbound date anywhere in this item's row, but `_N` is known**:
  **recommend raising price** — the business meaning of the empty date field
  in this specific signal is "not ordered for production"; arrival is unknown;
* a date is printed but malformed, expired or ambiguous, or `_N` is absent:
  request verification; do not conflate an invalid date with an empty date.

Clarification approved 2026-10-09. Example: product `(123456789) _6` and no
production date → recommend raising price, explaining the absent production
order. This is advice only, never an actual price update.

The notifier does not select a new price or contact any marketplace API.

## Other five signals

The message explicitly says each result is an *imitation*:
FBS zeroed, stock restored, advertising paused, or product attributes updated.
None of those writes is attempted, and no text may claim verified completion.

## Operation

* Service source: `systemd/user/msp-signal-notify.service`.
* Current versioned `ExecStart` uses `--interval 60` (seconds); do not use the retired five-second setting.
* Entry point: `apps/msp_signal_notify/notify.py`.
* Input: `/home/hermes/.hermes/channel-archive/messages.sqlite3` (read-only).
* Output: Telegram Bot API via the existing `send_telegram` function.
* Token: inherited locally through `EnvironmentFile=/home/hermes/.hermes/.env`.
* Source code never prints, stores, or copies the token.
* Guard: `MSP_SIGNAL_TEST_MODE=1` must be set before execution.
* To stop: `systemctl --user stop msp-signal-notify.service`.
* Testing: `python3 -m unittest discover -s tests -p test_msp_signal_notify.py -v`.

When redeploying or recovering the simulator, check the existing token path, archive schema, unit tests and active `systemctl --user` unit before making any change. Do not infer actual execution or delivery from the polling interval alone. Business-action automation remains disabled.
