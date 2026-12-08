# Защищённое чтение рекламы WB

Канон: `docs/signals/ADVERTISING_PROTECTED_READER.md`, машинная карта `config/msp-data/semantics/advertising_analysis.json:live.protected_reader`. Читать вместе с `advertising-analysis-architecture.md` и `advertising-deep-diagnostics.md`.

Использовать отдельные `protected_client.py`/`protected_reader.py`, socket `/run/msp-wb-advertising-reader.sock`. Клиент без ключей/sudo/HTTP, проверяет root-peer; сервер только UID1001 и точные health/diagnose/probe. Четыре действующих операции: campaign/statistics/clusters/costs. Прочие bids/minus/budget — пока только планы. Не расширять финансовый helper, не копировать секреты, не менять права. Все управления через прежний MCP QRsite.

Доступ включается только совпадающей root-owned квитанцией `PROTECTED_READER_READY` и закреплённым release. Локальный enabled, подготовленный пакет/коммит или active unit сами по себе не доказательство. До установки WAITING_ROOT_READER; ошибка/чужаяидентичность/устаревание не0. После root-квитанции daily09:45 вызывает недельную диагностику выбранных ростов, не новый таймер/бот/LLM.

Ключ case — op/day/cabinet/ID/даты. Принятые ответы со старым observed_at повторно читаются изcache, безHTTP. Незавершённое/ошибка/unknown не переигрывается. Quota/progress/evidence/fsync/readback до credentials/сети; общие21сек/кабинет,8entries/case,60/день,180сек/case,429≥60/Retry-After безавторетрая. ЧастныйRAWcosts не отдавать чужимРК, не прибавлять кfullstats. Ledger/старыеистории не чистить.

Отдельно показывать API-период/время/расход/атрибуцированныештуки/полнуюсумму/отношение без0,7; основную табличнуюметодику не пересчитывать. После30мин STALE; неизвестныйновыйсостав — MAPPING_HOLD до товарной/качественнойсверки. Жалобы/даты/статусы/свежесть08:30 обязательны. ДРР не прибыль, нулевые заказы не доказанная нерелевантность.

Операторская установка: только pinned inert archive→root-ownedsnapshot→installer, не root-exec изhome. Исходные принятые4чтения переносятся вместе с квотой безreplay; один отдельный свежий metadata-probe проверяет настоящий sandbox/TLS/ключ. PARTIAL_NO_REPLAY сохранять, установщик не повторять. Различать подготовку, root-install, RPC/API, первыйновыйкалендарный09:45. Состояние читать по свежей root-квитанции/реальному socket, не историческому тексту этого файла.
