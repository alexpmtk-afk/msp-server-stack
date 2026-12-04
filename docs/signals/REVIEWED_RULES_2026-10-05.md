# Reviewed signal rules — 2026-10-05

## Приоритет владельца04.12 — независимые итоги при human wait

MSP_HUMAN_WAIT_PARTIAL_BATCH_V1_20261204: канон docs/signals/HUMAN_WAIT_PARTIAL_BATCHES.md. Завершённые позиции не ждут ответа/подтверждения/уточнения человека по другим: общий поартикульный реестр + Google daily-upsert/readback + итог владельцу и точному главному оригиналу. Ожидающие остаются связанными подзадачами с причиной/исходным временем; владелец видит остаток, не ложное полное завершение. После ответа только остаток и связанный итог без повтора выполненного. Отдельные durable batch/outbox/claims с exact coverage, immutable text, send-response/readback; sending/uncertain не повторять. Технические проверки, разрешения и согласования прежние. Daily-reuse не принимает partially delivered whole signal. Реализован SIG015; другие handlers этим не объявляются внедрёнными. Старые outbox/команды/Google/сообщения, включая signal214, не переигрывать; новый cutoff/миграция с backup/lock, установка по acceptance.json.


These are the six signal types that were explicitly discussed with the user and partially reviewed on REMOTE. They are decision/routing instructions only. Automatic execution is disabled until approved API/MCP action tools and result verification are available.

## 1. SIG-002 — «Поднять цену»

**Новая утверждённая бизнес-семантика от 27.10.2026 имеет приоритет.** Полное объяснение в `apps/hermes/msp_signals_skill/references/production-orders.md`, раздел 6. Сигнал из `_04_работа с платным хранением / низкий остаток` уже рассчитал `_N` дней обеспеченности **конкретной карточки**; не пересчитывать его из таблиц продаж или остатков. Числовой SKU берётся из скобок; каждый блок `Товар N:` анализировать отдельно, включая переносы строк.

1. Через `product_listing` сопоставить SKU с внутренним артикулом. Проверить оба текущих каталога `production_sewing_order`, `production_metal_order`, фильтр `requester=МП`. Без даты в самом Telegram **не значит** нет заказа.
2. Количество фактической передачи пусто → 0. Заказ минус факт → непереданный остаток (минимум 0). В металле не полагаться на G «Осталось». Просмотреть все строки и комментарии: отмены, переносы, партии, брак у производителя; не двойной подсчёт завершённых.
3. Если до окончания `_N` по московской дате есть подтверждённая положительная производственная партия → **НЕ ПОДНИМАТЬ**. До склада Ozon логистику **не оценивать**: работает схема FBS с собственного склада. Если нет соответствующей будущей партии и данные достоверны → **ПОДНЯТЬ**, кроме подтверждённой распродажи/вывода из ассортимента → **НЕ ПОДНИМАТЬ**. При значимой неопределённости → **УТОЧНИТЬ**.
4. Актуальные остатки FBS при действительно необходимой проверке брать только из 1С через QRsite; обычного решения по сигналу они не требуют. Цена на маркетплейсе никогда не меняется автоматически.

**Примеры, подтверждённые владельцем 27.10.2026:** Ozon 3721851671, `_9`, 38 шт. 29.10 и 76 шт. 23.11 — **НЕ ПОДНИМАТЬ**, ранняя партия внутри 9 дней. WB 366748699 — распродажа и снятие с производства, **НЕ ПОДНИМАТЬ**, хотя простое сравнение с отсутствующей партией дало бы повышение.

## 2. SIG-016 — «Нужно обнулить FBS для распродажи FBO»

Meaning: when FBO stock is intentionally prioritized, disable the FBS stock for the exact item/account/marketplace.

Important:

- do not zero FBO;
- do not propagate the action to another product/account;
- internal articles must be preserved exactly;
- no automatic action until a verified API/MCP method, result check and repeat-safety contract exist.

## 3. SIG-015 — «Карточки с обнулёнными остатками»

Действует SIG015_LIVE_AUTOMATION_V1_20261120 и дополнительные ветки№6/7/8; полная матрица `SIG015_ZERO_STOCK_CARDS.md`. Прежнее ограничение одной имитацией отменено только для отдельно согласованного SIG015. Все остальные границы авторизации сохраняются.

Точная карточка/кабинет/площадка и неизменный SKU; известные количества не обнулять из-за метаданных. Проверить исключение, «Реальные остатки», затем совместный баланс всех связанных WB+Ozon карточек перед№4. Q=1С безвычитаний, S>0 и Q−S≤2. Подтверждённая№8 записывается обоими адаптерами её каноническим текстом в J КАЖДОЙ карточки исходного сигнала, даже еслиfacts содержит№4; неподтверждённая№8 не обходит защиту. Общий артикул/диагноз не объединяет строки разных SKU. Одна дневная Google-строка каждой карточки с readback; каждый исходный сигнал отдельно в SQLite и с точным комментарием.

SIG015_DAILY_IDENTICAL_RESULT_REUSE_V1_20261201: первый сигнал дняМСК полностью; последующие точные SKU/площадка/кабинет при одинаковых завершённых итогах сегодняшнего утра и последнего вчерашнего сигнала получают утренний результат без новых MCP/Google/команд. Новые/разные/ошибки/unknown/assumed_zero/незавершённое не пропускать;№5/7не кэшировать. Проверять все подтверждённые доставки и промежуточные состояния; сравнивать строки/targets общего баланса, не только сумму. Сохранять исходные времена и отдельный учёт/комментарий нового сигнала. Копия не основание, следующее утро полное. Производный индекс сегодня+2дня, бизнес-историю не удалять. Канон `SIG015_DAILY_RESULT_REUSE.md`.

## 4. SIG-021 — «Превышен расход по РК»

The signal identifies an advertising campaign whose spend is already considered unacceptable by the upstream rule.

Agreed action: pause exactly that campaign.

Do not:

- delete the campaign;
- invent an additional threshold;
- automatically resume it.

A safe API action tool is still expected. After any future pause request, read back the campaign state; a successful request alone is not proof that the pause actually applied.

## 5. SIG-022 — «Аномально высокий ДРР»

The signal identifies an advertising campaign with an upstream-calculated unacceptable DRR.

Agreed action: pause exactly that campaign.

The numeric value after the underscore is the DRR value in fractional form, not the amount by which a threshold was exceeded.

The same execution restrictions as SIG-021 apply.

## 6. SIG-032 — расхождение размеров/веса с контрольными данными

Recognition is semantic: the message says that items have a mismatch in dimensions or weight versus control data. The leading item count is not the signal type and may change.

Known rule:

- compare marketplace cabinet values with control actual dimensions/weight from the comparison table;
- user described a trigger when deviation is greater than 15% by a side or by weight;
- the exact percentage formula, units and rounding still need to be formalized;
- missing characteristics are a separate observed branch whose handling is not yet agreed.

No correction action is defined. Do not choose replacement values or edit marketplace cards automatically.
