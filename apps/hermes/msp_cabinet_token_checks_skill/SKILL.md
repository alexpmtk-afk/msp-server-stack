---
name: msp-cabinet-token-checks
description: "Use when checking cabinet tokens. Keep secrets private."
version: 1.0.0
author: Hermes Agent
license: MIT
metadata:
  hermes:
    tags: [msp, tokens, expiry, monitoring]
---

# Токены кабинетов — 06:00 МСК

## When to Use

Для проверки принятия серверных ключей WB/Ozon, сроков их действия, настройки
ежедневного расписания06:00МСК и короткой отсылки в «Кабинет МП».

Правило MSP_CABINET_TOKEN_CHECKS_V1_20261130. Канон
`/opt/mcp/projects/msp-server-stack/docs/communication/CABINET_TOKEN_CHECKS.md`.
Семантика cabinet_token_checks.json. Отдельный блок1214, ежедневно06:00Europe/Moscow;
это не MCP06:30 и не результат скачивания отчёта.

## Установка30.11.2026 — подтверждённое продолжение

После команды владельца root-код и обаunit установлены, manifest совпал,
timer active/enabled, следующий01.12.2026 06:00МСК. Квитанция
INSTALLED_WAITING_FIRST_CHECK; public/ и пользовательскийledger пустые,
InvocationID/ExecMainStart отсутствуют — первая проверка ещё не запускалась.
Первоначальныйinstaller остановился на task.py: пропущен обязательный --status
(exit2), не на API/токенах. Регистрация исправлена какhermes безпереустановки.
Запускsystemctl--no-ask-password отклонён: Interactive authentication required,
процесс/API не начинались. Для текущего экземпляра нужен только адресный
администраторский start msp-cabinet-token-checks.service, не повторROOT_COMMAND.

В будущийinstaller добавлены --status и безопасные stage/exit_code вместо
неинформативногоRuntimeError;24offline-теста. Исходный архив сhashdb6602f
сохранён неизменным; пакетv2 — только для новойустановки, не для этого экземпляра.
При вызове task.py всегда задавать обязательные --title/--status и проверять
CLI-контракт доroot-установки. Общая ошибкаinstaller не доказывает откат:
сначала receipt→units/timer→private/public/ledger→точный незавершённыйшаг.

## Область и смысл

Шесть существующих кабинетов WB/Ozon, ключи серверных загрузчиков. Не выдавать это
за проверку отдельных ключей QRsite/MPSTATS. WB: фиксированный GET common-api/ping,
200+StatusOK; окончание из локальногоJWTexp, без онлайн-декодеров, декодирование
не подтверждает подпись/авторизацию. Ozon: POST api-seller/v1/roles с пустым JSON —
документированное чтение;200+roles, expires_at с часовым поясом. Не считать срок
фиксированными90/180днями или бессрочным при отсутствии даты.

Отчёт: время началаМСК → площадка/кабинеты → значки/результат/причина → окончание
и полные оставшиеся дни. За7суток и менее ⚠️, отсутствующий срок ⚠️ при принятом
ключе.401—отклонена авторизация, не доказанное истечение;403—нет доступа к
проверке,429—лимит,сеть/неизвестность не инвалидируют ключ. Принятие контрольного
метода не доказывает все права/исправность API/скачивание отчётов.

## Граница безопасности и исполнения

Не читать/печатать/копировать токены через агента и не менять существующий
/etc/msp-marketplace-reports/cabinets.json или его0600/root-права. Новый root-
сборщик читает на месте и публикует только безопасную сводку; Telegram-часть
исполняется какhermes с закреплённым существующимhelper, без нового бота/LLM.
Фиксированные HTTPS/методы, запрет редиректов/прокси,<=6запросов в сутки,
claim до сети. Interrupted не повторять; один ledger на день, SENDING/ACCEPTED/
UNCERTAIN не пересылать. Не переносить сюда MCP5×180 и не трогать другие таймеры.

## Состояние и приёмка

30.11.2026 PREPARED_ROOT_REQUIRED:21локальный тест, network-denied/hermetic
извлечённый пакет, синтаксисunits/календарь и однофизическая Bash-строка проверены.
Реальной root-установки, проверки настоящих ключей/доставки пока нет.
Пакет `/home/hermes/workspace/msp-cabinet-token-checks-20261130/repo/packages/cabinet-token-checks-20261130/`.
ROOT_COMMAND.txt сначала копирует и проверяет архив/root-snapshot/manifest;
не запускать install.py подroot прямо из user-owned checkout.

После команды владельца читать `/var/lib/msp-cabinet-token-checks/installation.json`,
actualtimer/service/next/хэши и public/YYYY-MM-DD.json; пользовательский ledger
`/home/hermes/.local/share/msp/cabinet-token-checks/YYYY-MM-DD.json`, SENT/readback.
Проверять все6строк и повтор без сети, без дополнительного сообщения. Установка
и первый будущий календарный06:00—разные приёмки. Не повторять частичную установку
или uncertain ради проверки. Свежий статус важнее этой датированной записи.
