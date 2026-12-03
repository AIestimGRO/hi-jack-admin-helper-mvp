# JACK 6.0 — порядок приёмки и активации

Это runbook, не команда для слепого выполнения на рабочем сервере. Подготовленный code SHA OPS 823b4e4817b003a50eb00c50f87a6f71b8a94ae1; Mini App 4f8e70ffaac0d0e25d5aa46a50904dde4fbb64ab. Не предполагается наличие SSH-доступа у автора аудита.

## A. Инвентаризация и обратимость

1. Read-only: определить реально запущенные версии, unit-файлы, Unix-пользователей, рабочие каталоги, python, env-файлы, PostgreSQL, Celery/Redis, URL API и свободное место. Не печатать значения токенов. Сверить с утверждёнными refs. Не менять существующую ветку разработчика автоматически.
2. Создать согласованные резервные копии SQLite (включая approval DB/архив Excel), iiko/JACKSIDE кэшей и Mini App PostgreSQL; проверить восстановление на отдельном экземпляре. WAL и несколько БД требуют согласованного снимка. Не откатывать рабочую БД слепым restore при новых данных после deployment.
3. Подготовить изолированный worktree и virtualenv, пройти CI-equivalent smoke с выключенными внешними отправками и отдельными синтетическими данными. Флаги HJOPS_AGENT_ENABLED и HJOPS_JACKCLUB_SCHEDULE_WRITE_ENABLED оставить false до отдельных этапов приёмки.

## B. Model catalog / ledger

- HJOPS_OWNER_CONTROL_ENABLED=true и штатные права владельца. HJOPS_AGENT_ENABLED=true только после проверки каталога, бюджета и worker.
- HJOPS_AGENT_MODELS_JSON: JSON object с fast, standard (обязательны), optional reasoning, deep, engineering. Каждый profile: model (точный ID доступного API), effort (поддерживаемое значение или пустая строка), max_output (256–16000).
- HJOPS_API_RATES_JSON: exact model ID → input_per_million / output_per_million USD; media_reserve_usd для применимых media-операций по существующему контракту. Никаких вымышленных моделей, цен и денежных лимитов.
- HJOPS_API_BUDGET_ENABLED=true; HJOPS_AGENT_MISSION_USD, HJOPS_API_DAILY_USD, HJOPS_API_MONTHLY_USD — явно утверждённые владельцем. HJOPS_FOUNDATION_DB: один защищённый ledger path у всех допущенных OPS процессов; проверить совместимость прежних моделей и медиа, отдельный бюджет разработчика.
- Для каждого профиля выполнить небольшой реальный запрос к выбранному endpoint с поддерживаемым effort и structured output; проверить usage, ledger, ошибки и отсутствие секретов в логах. При отсутствии профиля не заменять его тайно.

## C. Служба агента

deploy/systemd/hjops-agent-worker.service — шаблон под ранее использованные пути, проверить фактическую установку. Отдельный root-owned env /etc/hi-jack-ops-agent-worker.env с минимально необходимыми настройками модели, полномочий, БД и scoped интеграций; не копировать целиком все секреты. Telegram bot token и GitHub developer token worker не нужны. Не предоставлять доступ к каталогу разработчика без отдельной проверки. Основной poller и worker должны иметь одинаковые согласованные flags/model profiles; agent_worker — один экземпляр на DB. Проверить heartbeat, /missions, /health и ledger. В шаблоне намеренно нет принудительного watchdog до подтверждения реального максимального времени инструмента.

Read-only acceptance: через личку владельца, не командами, попросить сопоставить список турниров, продажи за период и задачи; запросить глубокий профиль, уточнить период, проверить ссылки на реальные данные и статус миссии. Проверить перезапуск, ошибку API, недостаточный бюджет, неопределённое подтверждение и чужой Telegram ID. Для staging сначала использовать отдельный бот, разрешённые тестовые чаты, отдельные данные и mock внешних записей: HJOPS_SENDING_ENABLED в worker нужен для штатного контура, не включать его на неограниченной рабочей копии.

## D. Production schedule (отдельный гейт)

Mini App backend R5.0: additive migration ops_integration/0002_schedule_dispatch.py. На восстановленной копии базы провести миграцию и сверку существующих таблиц; stage write и production schedule не смешивать. Не менять frontend для rating_month.

Новый секрет schedule, не совпадающий с read/rating/staging:
- Backend: JACKCLUB_OPS_SCHEDULE_WRITE_ENABLED=true, JACKCLUB_OPS_SCHEDULE_DATABASE=точное имя проверенной production DB, JACKCLUB_OPS_SCHEDULE_WRITE_TOKEN, JACKCLUB_OPS_OWNER_ID; JACKCLUB_OPS_SCHEDULE_LIFECYCLE_ACK=legacy-two-minute только после подтверждения владельцем действующей политики.
- OPS: HJOPS_JACKCLUB_SCHEDULE_WRITE_ENABLED=true, HJOPS_JACKCLUB_SCHEDULE_WRITE_TOKEN, существующие scoped read credentials/host. Привязка хоста и запрет stage credentials обязательны.
- Backend management command dispatch_ops_schedule должен выполняться регулярно отдельным контролируемым процессом/таймером в фактическом окружении Django с реальными зависимостями Celery и Nenadengi. Сначала убедиться в heartbeat и мониторинге blocked/uncertain; свежий heartbeat сам по себе не доказывает доступность брокера/партнёра. Не включать API, пока dispatcher не испытан. При неопределённой отправке нельзя blind retry.
- Изоляция среды обязательна: не проверять реальные внешние эффекты на живых турнирах. Приёмка контролируемым тестом: создать на разрешённую дату по аналогу, уточнить лимит мест, сверить перед подтверждением все отличия, после записи получить tournament_id, сверить точные данные и два receipt. Проверить появление в Mini App, отражение у партнёра, реальный переход lifecycle по согласованному правилу. Receipt брокера — принятие задачи, не гарантия будущего старта. При потерянном ответе проверять по operation key.

## E. Self-development и откат

Старые developer/updater должны оставаться заблокированными до согласования новой базы, allowlist, CI и защищённого rollback. Не предоставлять агенту root, произвольный shell, raw GitHub access или изменение собственных прав. Допустить предложение инструмента, отдельно проверить патч и установку. Проверить новый инструмент в каталоге после reviewed deployment.

При аварии остановить новый worker, выключить новые flags в согласованных окружениях, выключить schedule publisher/dispatcher после сверки pending/uncertain; не терять журнал миссий и ключи операций. Возвращать только проверенные совместимые кодовые версии; DB rollback отдельно после сверки новых записей. Уже отправленные сообщения и созданные турниры не исчезают при откате кода. Не удалять live записи без явного согласования.

Критерии GO: все затронутые P0 из аудита закрыты доказательствами, модельные ответы проверены живыми сценариями, проведена сверка БД и внешних эффектов, подтверждён rollback. До этого готовность только к изолированному испытанию.
