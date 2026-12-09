## Проверка таблиц08:30 и отзывы09:10 —09.12.2026

СПП-дополнение09.12.2026: в той же книге «СПП ВБ»/datedoc — максимум по всему листу, «ЦЕНЫ ОЗ КЛИЕНТ»/datedoc — максимум отдельно по nameblock ultra/laser/novok, без проверки каждогоSKU. Для обеих статей по выбору владельца допустимы сегодня и вчера поМСК, позавчера и раньше — предупреждение. Нет/неразобранные/будущие даты и ошибка чтения не успех; неизвестное не подменять старой датой. Вместе с13прежними это17проверок:13+1WB+3Ozon. Сохранять всё, в1214 только проблемы, прежний08:30таймер безLLM/новыхAPI/записи в источники. Это отдельный двухдневный допуск СПП, он не ослабляет требование только сегодняшней метки product_price. Книги/gid только в приватном реестре, поля искать по именам, не по буквам. Историю/SENDING/uncertain не переигрывать; при включении новых статей — отдельный однократный учёт, не повтор прежнего дневного задания.

Дополнение09.12.2026:13-япроверка — дата обновления в последней непустой ячейке первой строки product_price, формат `[🔄 ]ДД-ММ ЧЧ:ММ`. По выбору владельца только сегодняшняя датаМСК, не24часа; буквальное время без сдвигаEtc/GMT, отсутствие/невалидность/другая дата/будущее время — проблема. Год не указан, не выдумывать. Raw/координаты/результат сохранять, успех молча; ошибка чтенияUNKNOWN. Не фиксироватьY1 и не выдавать метку за независимое обновление каждой цены. Старые дневные снимки/квитанции сохранять, новая конфигурация со следующего планового прохода, приёмка отдельно без отправки.

MSP_TABLE_METRIC_PRESENCE_V1: читать docs/communication/TABLE_METRIC_CHECKS.md и apps/hermes/msp_table_checks_skill/SKILL.md. Ежедневно08:30Europe/Moscow включая выходные, product_price: все6 wb/oz×ultra/laser/novok, отдельно price/price_disc_min, минимум2 положительных значения, не требовать каждую строку. Сохранять все результаты, в «Кабинет МП» только проблемы, успех молча; ошибка чтения — UNKNOWN/не проверены, не0/успех. Расширять общий реестр, безLLM/записи в исходник/таймеров на каждую метрику. Код apps/msp_table_checks, точные deployment-пины deploy/table-checks/release.json; приватные registry/integrations/снимки не публиковать. Отзывы с09:10, далее5мин до23:55 (09:10/5 +10..23:00/5), независимые финансы09:00 неизменны. Историю/SENT/uncertain не переигрывать; приёмочное чтение не будущий календарный цикл. Проверка публикации обязана завершаться main-merge при прямом поручении владельца и readback установленного кода, не только локальным «готово».

<!-- SIG015_SHARED_FBS_DISTRIBUTION_BALANCE_V2_20261130 -->
<!-- SIG015_JOURNAL_AND_DAILY_REUSE_V1_20261201 -->
SIG015_JOURNAL_EVERY_SOURCE_CARD_V1_20261201: Google-журнал обязателен для каждого точного SKU/площадки/кабинета из текста сигнала. Общий артикул/однафразаTelegram/пропускповторныхMCP не объединяют карточки. Подтверждённая№8 проходит общий guard обоих Google-адаптеров несмотря на исходную№4; неподтверждённая№8 не обходит защиту. Проверять реальные адаптеры и покрытие всех позиций. Общий скан проверяет каждого потребителя по targets даже после завершения. Одна дневная строкаGoogle накарточку и отдельный учёт/комментарий каждого исходного сигнала, unknown write только сверять.
SIG015_DAILY_IDENTICAL_RESULT_REUSE_V1_20261201: первый сигнал календарного дняМСК полностью; последующие только по точным площадке/кабинету/SKU и одинаковым завершённым итогам сегодняшнего утра и последнего вчерашнего сигнала. Перенос утреннего результата без новых MCP/Google/команд, новый поартикульный учёт и комментарий новому оригиналу с исходным временем/безповторнойпроверки. Новые/различающиеся/ошибки/unknown/assumed_zero/вложенные неизвестности/незавершённое не пропускать; промежуточные items и все части owner+discussion оснований/промежуточных сигналов должны быть завершены/подтверждены. Сравнивать точные строки/targets баланса, не только сумму;№5/7не кэшировать. Индекс сегодня+2дня только в прежнейSQLite, бизнес-историю не удалять; копияне новоеизмерение/основание, следующееутрополное. Начатыйпроходнепрерывать. Канон docs/signals/SIG015_DAILY_RESULT_REUSE.md и SIG015_SHARED_FBS_BALANCE.md, навык msp-signals/references/sig015-daily-result-reuse.md, runtime daily_result_reuse=true; установку/первое применение различать.
<!-- /SIG015_JOURNAL_AND_DAILY_REUSE_V1_20261201 -->

SIG015 новая№8: после FBS0/исключениявыкл/достоверногоотсутствиятабличного0, перед№4. Все связанные карточки/дубли/кабинеты, WB+Ozon СОВМЕСТНО; Q=1Сбезвычитаний,S=сумма уникальных размещенийFBS. ТолькоS>0 иQ−S≤2→«Общего остатка недостаточно для всех связанных карточек. Остаток распределён на другие карточки.» ВJ/общийреестр/точныйкомментарий безперечня. Превышение допускается, физическийзапас такнеобъявлять. Прежние ветки/счётчики/неизвестности/команды/outbox сохранять. Канон docs/signals/SIG015_SHARED_FBS_BALANCE.md; runtime shared_distribution_balance=true.
<!-- /SIG015_SHARED_FBS_DISTRIBUTION_BALANCE_V2_20261130 -->

<!-- SIG015_MCP_FAILURE_5X120_COMPACT_V1_20261130 -->
SIG015: для любых новых итогов/карточек заголовок «Сигнал: Карточки с обнуленными остатками». Любой отказMCP→5проверок общим циклом с паузой120сек после неудачи; первая входитв5. До пятой без писем, после пятой краткая подтверждённая причина/времяМСК владельцу/758 и оригиналу безSKU/перечня/остатков. Счётчики/числа/успехи/uncertain сохранять; мутации не повторять, связь не превращать в измеренный0. Полный канон docs/signals/SIG015_MCP_FAILURE_COMPACT.md; остальные согласованные ветки не отменять.
<!-- /SIG015_MCP_FAILURE_5X120_COMPACT_V1_20261130 -->
## Отправка только после полной сверки —04.12.2026

MSP_COMPLETE_COMPARISON_REQUIRED_V1_20261204: читать docs/operations/COMPLETE_COMPARISON_REQUIRED_20261204.md. Неполная/ошибочная/устаревшая сверка запрещает финансовый PNG и Да/Нет. Проверить шесть кабинетов/два итога, точный период и сохранённый READY с snapshot_id; общий WARNING не скрывает UNKNOWN. Проверенное расхождение>1% остаётся предупреждением. waiting_comparison/10мин не расходует cost-попытки, после восстановления все прежние свежие проверки. Root-decoder исправляется отдельно от sender-overlay, не объявлять пакет установленным. Историю/sent/uncertain и очищенные кнопки сохранять, старые отправки не повторять.

## Сверка Ozon по загруженным отчётам —03.12.2026

MSP_OZON_RECONCILIATION_ARCHIVE_V1_20261203: читать docs/operations/OZON_RECONCILIATION_ARCHIVE_20261203.md. null sale_commission при валидном commission не отсутствие данных: одно представление комиссии, конфликт/неизвестное не0, полный контроль total_amount. Sender восстанавливает точный прежний отказ реализации по свежему официальному CURRENT/B7, полному ежедневному VERIFIED и независимым row/net-контролям. Root public/исходные ошибки сохранять; источник/as_of/хеши и новый расчёт отдельно. Без новых API/загрузок/Telegram/квот; информационные два блока/1%, K1/три себестоимости/Да-Нет/дедуп неизменны. PrivateTmp-проверка не будущая доставка.

## Распознавание K1 и ошибки чтения —03.12.2026

MSP_K1_PERIOD_RECOGNITION_V1_20261203: читать docs/operations/K1_PERIOD_FORMATS_20261203.md. Для K1 первичен effectiveValue, а не отображаемое название/DATE-формат или locale ОС; русский/английский текст месяца и числовые даты разбирает общий period_value.py. Не угадывать отсутствующий год и неоднозначный порядок без locale книги. observed_month отдельно от original_month; ошибка последующего снимка не означает «месяц не определён». Сохранять этап/безопасный код/время; прошлое подтверждение не выдавать за свежее. Только GET имеет один повтор при временном сбое, не POST/401/403/429. Ничего кроме разрешённой K1 не менять; первый день, три проверки себестоимости, свежесть, Да/Нет и защита дублей неизменны.


## Приветствия Hermes Group —03.12.2026

MSP_GROUP_NAMELESS_GREETING_V1_20261203: в обращениях SIG-013, SIG-032 и ежедневных рекламаций WB только «Привет!» без имён. Канон docs/communication/GROUP_NAMELESS_GREETINGS.md; точные изменения кода в deploy/group-greetings/. Сохранить @упоминания, права, кнопки, имена реальных авторов в истории/результатах, данные, расписания и дедупликацию. Только пять именных обращений; старые сообщения/outbox/квитанции не переписывать и не отправлять повторно. Загрузку кода проверять отдельно от нового Telegram-цикла. Не менять другие обработчики и не запускать сбор/MCP/модель ради проверки текста.

## Производство SIG-002 — три каталога, 02.12.2026

MSP_PRODUCTION_THREE_CATALOGS_V1_20261202: каноны docs/data-sources/PRODUCTION_CATALOGS.md и PRODUCTION_WOOD_SOURCE_CONTRACT.md. Проверять все три свежих каталога: швейка «ГЗП МП/ОРК 25» (I срок/J комментарий), металл «Загрузка ЛМ/АНТ» (M срок/L комментарий), дерево «МП Загрузка производства ИП Таранов, ИП Шалаев», точная вкладка `Загрузка ` с завершающим пробелом, gid0 (E заказано/G факт/J подтверждённый срок/K комментарий). production_wood_order/v_production_wood в общей SQLite; H только сверка, F raw-only; номера заказа/накладной/желаемого срока/ответственного нет — не выдумывать. Полный исходный grid и координаты сохранять, шаблоны не заказы, содержательную строку без артикула не терять. Недоступное/устаревшее дерево — УТОЧНИТЬ, не отсутствие заказа. Ответ владельца02.12 «пока не кому»: дерево table-only, без ЛС/контактного ожидания и чужих пар сотрудников, с базовой оценкой по трём каталогам и причиной неотправки в карточке. N/исходная дата/история/напоминания/контроль1С неизменны. Только явное авторизованное «Да» разрешает ценовую MCP-команду; «Нет» и молчание без MCP.

## Ручная готовность финансового отчёта —02.12.2026

MSP_MANUAL_REPORT_READINESS_V1_20261202: читать docs/operations/MANUAL_REPORT_READINESS_20261202.md. Telegram/TUI используют установленный readiness.py --report-date YYYY-MM-DD с исходной датой, свежим доказательством отрицательной суммы и тремя сохранёнными проверками. invalid_cost_cells(rows) без доказательства/книги/даты не является полным анализом: NEGATIVE_COST_PROOF_REQUIRED требует штатной проверки, а не утверждения «минус блокирует отчёт». READY_FOR_REPORT_GENERATION не равно доставке, UNKNOWN не ошибка расчёта; вход ничего не отправляет/не переключает/не сбрасывает. Не опираться на старую историю вместо действующей методики.


## Утренние проверки ресурсов МСП

MSP_MORNING_MCP_CHECKS_V1_20261130 + MSP_MORNING_MCP_RETRY_5X180_V1_20261130 + MSP_MORNING_SUBBLOCK_REPORT_V2_20261130: ежедневно06:30Europe/Moscow, отдельная задача «Кабинет МП»/-1002485321031/1214. Канон docs/communication/MORNING_RESOURCE_CHECKS.md, семантика config/msp-data/semantics/morning_resource_checks.json, навык msp-morning-checks. При каждом проходе свежий состав всех подразделов MCP«Маркетплейсы»; число9 историческое, не лимит. ✅только успешный безопасный запрос; ❌фактическая ошибка—установленная краткая причина; ⚪непроверен/нет безопасного теста/только видимость—причина. В отчёте MCP QR-сайт, фактические дата/времяМСК и каждый актуальный подблок; прежние ровно3строки отменены только для этого отчёта. Новые неизвестные методы не исполнять автоматически, удалённые не считать поломкой. pauseWB не вызывать ради теста. Общий401 не отдельные поломки. Всего5попыток,180сек после окончания отказа включая401/403,успехостанавливает;до пятого отказа нет сообщений. Счётчик/next_at/историю/защитуSENDING/ACCEPTED/UNCERTAIN сохранять;SENT1219/1224/1226неповторять. Безмутаций/LLM/прямыхAPIкабинетов; другиерассылки/таймерынеменять. ОбразецSENT1226 одобрен; первый календарный проход отдельно.


<!-- MSP_DATED_STARS_20261105 -->
## Оценки с датами — приоритет 05.11.2026

При запросах об оценках, звёздах, отзывах или рейтинге читать
`/home/hermes/.hermes/skills/productivity/msp-self-purchases/references/RATING_DATED_RECORDS_20261105.md`.
Обязательная детализация найденных записей: дата публикации — 1–5★,
затем распределение и средняя. Текст не нужен. Общий рейтинг и изменение
счётчика — отдельные показатели, не замена отдельным оценкам.
Для заданного периода использовать msp_rating_history_cli.py с --from/--to:
MPSTATS comments + by_period; при отсутствии записей в окне WB автоматически
проверяется прямая лента WB с проверкой карточки и фильтром nmId.
Показывать дату последней отдельной записи, а не только обновление кэша.
Пустая выборка не доказывает отсутствие новых оценок; источник может отдавать
старые записи при свежем счётчике. Чужой товар или старые даты не заменяют
запрошенный товар/период. Собственные ID исключать точно; собственные даты
без ID откладывать отдельно. Прочие авторы не становятся доказанно независимыми.
Не требовать дату самовыкупа/отзыва для обычного анализа за 30/60 дней.
Прежние ограничения полноты сохраняются, но не запрещают показать найденные строки.
<!-- /MSP_DATED_STARS_20261105 -->

<!-- MSP_SEPARATE_PLANS_20261102 -->
## Раздельные планы выкупов и отзывов — правило владельца 02.11.2026

«Кол-во выкупов» — повторённый общий план собственных заказов карточки,
не уже выполненные заказы и не число единиц в строке. Одна строка — один
отдельный выкуп; факт считать только при признаках выполнения. Значения
плана в строках 22 и 28 не складывать: 5 и 5 — общий план 5, две строки.
«Кол-во отзывов» — независимый общий план отзывов; может отличаться от
плана заказов. Повторы этого плана тоже не суммировать. Возможность отзыва
на каждый выкуп не означает фактическую публикацию или обязательное равенство
планов. Пустой план отзывов — неизвестно, не ноль и не количество выкупов;
явный ноль допустим. Разные заполненные значения — конфликт соответствующего
плана, не выбирать молча последнее/первое/максимум. Группировать строго по
площадке + магазину/кабинету + SKU. Показывать отдельно оба плана, выполненные
выкупы, датированные записи отзывов и независимо подтверждённые публикации.
Завершённость и остатки каждого плана считать отдельно. Не объявлять серию
законченной по равенству числа отзывов плану заказов. Даты отзыва, окна до
90 дней, исключение своих оценок и ограничения полноты остаются прежними.
Канон: msp-self-purchases/references/SEPARATE_PURCHASE_REVIEW_PLANS_20261102.md
(в GitHub docs/self-purchases/SEPARATE_PURCHASE_REVIEW_PLANS_20261102.md).
Если установленная БД/отчёт ещё не содержит planned_review_count, прочитать
новую колонку исходного реестра отдельно; не восстанавливать её из quantity.
Это правило выше всех старых трактовок количества и завершённости серии.
<!-- /MSP_SEPARATE_PLANS_20261102 -->

## Отчёты, которыми можно пользоваться

Для ЛЮБОЙ задачи МСП по заказам, штукам, суммам, дням/неделям/месяцам читать [общий реестр](docs/data-sources/APPROVED_REPORTS.md). При отсутствии нужных данных в QRsite MCP использовать зарегистрированный отчёт `_01_заказы`, а не искать таблицы на Drive. SQL-инструкция на сервере: `/opt/mcp/data/msp/msp_report_catalog.sqlite3`; команда `python3 /home/hermes/.local/share/msp/approved-reports/report_catalog.py guide --report orders`. Сервисный аккаунт сервера проверен; 403 отдельного коннектора ChatGPT не отменяет этот доступ. Точный ID — только в приватном локаторе/серверном registry.json. Не менять исходный отчёт.

## Совместная работа GitHub и VPS — полномочия от 27.10.2026

### Реклама WB — решение30.11.2026

Снимки30дней,правило02.12.2026: читать docs/data-sources/ADVERTISING_SNAPSHOTS_30D.md и msp-signals/references/advertising-snapshots-30d.md. В09:45 архивировать проверенные данные обеихрекламныхкниг, всеID/кабинеты/SKU/метрики/ошибки/месяцы; сегодня+29предыдущихМСКдней в daily/snapshots-30d. Чиститьтолькособственныеистёкшиеснимкипослепровереннойзаписи,неSQL/бизнесжурнал. Не выдумывать30прошлыхкопий/пропуски0, не складыватьмесячныесчётчикикаксуточные. Новыйsnapshotмодульобязателенвdependency manifest,старыйпутьбезархиванедопустим. Команды/пороги/autoResume/рассылки/LLMнеизменны.

Для SIG-021/022 читать `docs/signals/ADVERTISING_WORKFLOW.md`, `config/msp-data/semantics/advertising.json` и навык msp-signals/references/advertising-campaign-pause.md. Разрешены новые боевые сигналы после отсечки: свежая сверка кампании и показателей→одна MCP-пауза→только paused→статус точной кампании «отключена временно»/readback→короткий итог в758 и комментарий оригиналу. Единый журнал кампаний/ошибок в прежнейSQLite, безLLM/второгобота/исторического replay. ПорогиSIG02110%/3000 либо ошибкаM/2000, SIG02225%/1000 оставить;20% не утверждены. Разрешение не доказывает установку/живой проход: сверять runtime advertising/acceptance.json. Остальные исполнители не перенастраивать.

Для обоих MSP-репозиториев действует [единый регламент](docs/MSP_GITHUB_VPS_WORKFLOW.md). В рамках порученной задачи Hermes может создавать отдельные ветки, коммиты и PR, включая их публикацию. Это заменяет прежнее «GitHub изменяет только ChatGPT». Прямые изменения `main`, слияние PR и установка на VPS требуют отдельного согласования. Перед работой сверять актуальную базу, открытые PR и незакоммиченные изменения; не затирать работу другого помощника. Этот раздел не меняет бизнес-семантику и не разрешает операции с маркетплейсами или исходной базой.

## МСП: получение оценок — обязательное правило 28.10.2026

Для WB/Ozon и рейтинга сначала читать
`docs/self-purchases/RATING_HISTORY_SOURCES_20261028.md` и новый
Skill msp-self-purchases/references/RATING_HISTORY_SOURCES_20261028.md.
comments/by_period дают оценки без требования текста и четырёх полных
счётчиков. Считать даты и 1–5★; дата — только review_date, свои оценки
отдельно. Не объявлять выборку полной и не очищать рейтинг вычитанием 5.
Рабочий отдельный вход Hermes и манифест указаны в инструкции. Это выше
старого пункта 30. Дополнение 30.10.2026: основной отчёт теперь включает
звёзды автоматически; читать `docs/self-purchases/TELEGRAM_RATING_REPORT_20261030.md`.
Службы и операции маркетплейсов этим отчётом не изменяются.

## МСП Самовыкупы — действующий приоритет 27.10.2026

**Количество:** SQLite `self_purchase.quantity` / «Кол-во выкупов» — общий план для карточки, повторяющийся в строках. Это НЕ фактически купленные единицы каждой строки и НЕ опубликованные оценки. Одна завершённая строка — одно зарегистрированное событие. Не суммировать `quantity` и не приравнивать план/строки к опубликованным 5★ отзывам.

**Окна:** анализировать каждую зарегистрированную `review_date` отдельно, в равных полностью завершённых окнах ДО/ПОСЛЕ до 90 дней, без дня T и без наложения ПОСЛЕ на следующую записанную дату отзыва. Действующая модель привязывает базовое ДО к первой дате серии, а ПОСЛЕ — к текущему checkpoint. Если несколько отзывов записаны в один день, одна временная контрольная точка со счётчиком записей; если нет завершённых суток — `POST_WINDOW_PENDING`. Общий итог серии ДО первого / ПОСЛЕ последнего — только дополнительно, не взамен поэтапного. Примеры 30 дней являются архивными либо явным параметром. Канон: `docs/self-purchases/PER_REVIEW_CHECKPOINT_WINDOWS_20261023.md` и `apps/msp_self_analytics/series_analysis.py`.

**Доказательность:** дата в реестре не подтверждает публикацию. MPSTATS `sales` — оценка заказов, не независимые оплаченные продажи. Собственные заказы учитывать отдельно; не вычитать их без проверенной связи и полноты источника. `wb_sku(comments)` и `by_period` — неполные наблюдения; сохранённый запрос `lk_wb_card_table` дал 403. Количество новых 4–5★ без подтверждённого датированного распределения остаётся UNKNOWN. Разница накопительных счётчиков не является числом новых публикаций. Причинная эффективность не доказана. Денежную окупаемость по поручению владельца временно не рассчитывать. Не изменять маркетплейсы, заказы, отзывы или SQLite.

**Ответственность:** ChatGPT и Hermes могут готовить отдельные ветки, коммиты и PR по регламенту владельца от 27.10.2026. Слияние выполняется только по отдельному разрешению; владелец подтвердил слияние этой задачи 28.10.2026. Публикация GitHub не доказывает работу на VPS. Читать `docs/self-purchases/PROJECT_COMPASS.md`, `docs/self-purchases/NONFINANCIAL_SOURCE_CONTRACT_20261026.md` и `apps/hermes/msp_self_purchases_skill/SKILL.md`.

## МСП Самовыкупы — неподтверждённая похожесть не является контрольной группой

MPSTATS `wb_similar` возвращает **кандидатов**, а не гарантированно сопоставимые товары. Если отсутствует проверяемое описание назначения и ключевых характеристик, не включать кандидатов в контрольный расчёт как доказанные аналоги. Предварительный детерминированный `peer_prefilter.py` работает только со структурой предметов и идентификаторами, но не утверждает эквивалентности. См. [регламент](docs/self-purchases/PEER_PREFILTER_20261022.md). Итоговая история по `review_date`, quantity и реальным оценкам строится исключительно по проверенным источникам.

## МСП Самовыкупы — обязательное уточнение даты события (22.10.2026)

В оценке изменений после появления отзыва **T = дата отзыва** (`review_date`) из `Реестр выкупов/отзывов`, а не `Дата выкупа` (`purchase_date`). Дата покупки остаётся для учёта события и задержки до отзыва, но не запускает сравнение после отзыва. Отсутствует `review_date` — не проводить оценку последствий отзыва; не считать ссылку доказательством опубликованной даты без независимой проверки. Два сценария: новые товары без предыдущих оценок; карточки с низким рейтингом. Следить за **новыми датированными отзывами**, рейтингом, доступными заказами/продажами и другими причинами динамики. Старые результаты, рассчитанные относительно покупки, только подтверждают доступность MPSTATS. Канон: [REVIEW_PUBLICATION_EVENT_MODEL_20261022.md](docs/self-purchases/REVIEW_PUBLICATION_EVENT_MODEL_20261022.md); действующие формулы в `apps/msp_self_analytics/`. Не менять оригинальные исторические документы и не выполнять действий, создающих фиктивные заказы или отзывы.

## Financial report month preflight — owner decision 2026-12-02

Verified return-driven negative COGS: read `docs/operations/VERIFIED_RETURN_COGS_20261202.md`. MSP_VERIFIED_RETURN_COGS_V1_20261202 overrides the old strictly-positive sum condition only for freshly reconciled negative cells of the exact source/cabinet/period. Require the known formula chain, signed net quantities and positive unit costs, independent import readback and matching raw/displayed totals. Zero/missing/error/incomplete data, all other cabinets, three durable checks, raw stability, month rules and approvals remain mandatory. Never clamp the minus, replay sent/uncertain effects or publish private source snapshots. A read-only isolated test is not a real Telegram delivery.

Read `docs/operations/REPORT_MONTH_PREFLIGHT_20261202.md` and the scoped skill `apps/hermes/msp_daily_reports_skill/SKILL.md`. At09:20 Europe/Moscow verify the configured financial workbook's summary K1 against the current month AND year. The owner authorizes only K1's existing dropdown date, with canEdit and independent readback; preserve validation, number format, formulas, neighbors and permissions. This is the sole exception to the financial source's read-only policy, not arbitrary spreadsheet editing. Wrong/unconfirmed month, unsettled data or stale payload blocks financial delivery at09:25 and immediately before sending. Keep all cabinet cost checks, five cost cycles, approval/dedup and image-only forwarding. Owner clarification: on day1 never write K1; expect the previous month/year for yesterday's report and continue normal readiness/cost gates if it matches. If it differs, hold PERIOD_CONFLICT without any selector write. From day2 require and if needed select the current month/year. Do not equate F5/HTTP200 with complete external recalculation. Unknown writes/messages must not be blindly replayed. Keep private workbook locators, credentials and live data out of GitHub. Preserve all unrelated timers and dirty production work; publish in a separate branch/PR, no implicit main merge.

# AGENTS.md

When handling **MSP Marketplace Telegram signals** or the SIG-002 price-advice case, agents must use the canonical `docs/signals/REVIEWED_RULES_2026-10-05.md` and the Hermes manual Skill `apps/hermes/msp_signals_skill/SKILL.md`; passive background processing uses `apps/msp_signal_notify/notify.py`. **Superseded for SIG-002 on 27.10.2026:** missing inbound date in the Telegram signal is NOT proof of missing production order. Use the approved `apps/hermes/msp_signals_skill/references/production-orders.md` decision workflow: per-card `_N` coverage; read `product_listing` and all three production tables (sewing, metal and wood; exact fields above); empty actual-production-received field = zero; compare confirmed incoming to coverage; liquidation/business owner overrides price raise; no Ozon FBO logistics calculation. The skill is instructions only; no marketplace write actions are authorized. Do not change Hermes Gateway or the MSP daily timer when deploying this skill.

## Обязательное правило МСП: журнал цен без даты\n\n**Утверждено владельцем 22.10.2026.** В `price_journal_current` и `price_journal_archive` любая строка с пустой/пробельной колонкой `дата` молча игнорируется, не становится `rejected`, не создаёт `sync_error`, не влияет на `partial` и не вызывает уведомления. Никакой эскалации владельцу. Подробно: [`docs/PRICE_JOURNAL_MISSING_DATE_POLICY.md`](docs/PRICE_JOURNAL_MISSING_DATE_POLICY.md). Применение на REMOTE и в Hermes **подтверждено**: [`docs/PRICE_JOURNAL_MISSING_DATE_ACCEPTANCE_20261022.md`](docs/PRICE_JOURNAL_MISSING_DATE_ACCEPTANCE_20261022.md). Это правило выше устаревших инструкций; непустая, но некорректная дата и другие ошибки датированных строк остаются проверяемыми.\n\n## МСП Самовыкупы — обязательный компас

При ЛЮБОЙ задаче по истории самовыкупов, запуску новых карточек, рейтингу, анализу конкурентов, рекомендации по SKU или прогнозу для Hermes сначала прочитай `docs/self-purchases/PROJECT_COMPASS.md` и `docs/self-purchases/DECISIONS_AND_DEVIATIONS.md`. Для сверки первоначального замысла авторизованному агенту также необходимо обратиться к **приватным** первоисточникам в `alexpmtk-afk/msp-server-bridge/docs/self-purchases/original/`: стенограмма совещания и первоначальная концепция v1.0. Не предполагай, что открытый GitHub-репозиторий автоматически даёт доступ к приватному архиву. Если доступа нет — явно сообщи об этом. Не переписывай первоисточники, изменения фиксируй в журнале решений. Перед утверждением выполнения на REMOTE отдельно проверь локальную копию и доступ Hermes. Не реализуй автоматизацию искусственных заказов или отзывов.

Instructions for chats, coding agents and automated assistants working with this repository.

## Before working with REMOTE

1. Read [docs/REMOTE_INTERACTION.md](docs/REMOTE_INTERACTION.md).
2. Read [inventory/services.yaml](inventory/services.yaml) for the current component map.
3. Do not assume that GitHub access means server access.
4. Use only an authorized execution channel actually available to the current agent/chat.
5. Never request, print, commit or copy production secrets into GitHub.
6. Prefer read-only diagnostics before state-changing actions.
7. After every state-changing action, perform an independent verification and report the result.

If the required REMOTE execution channel is not available, stop at preparation: produce the exact safe task or command for an authorized executor instead of pretending it was executed.
