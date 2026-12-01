# Hi Jack Ops R1.3 — одно обновление: мультичат, диалог и подтверждаемые задачи

Только изолированный пилот `/opt/hi-jack-ops-agent-test` на казахстанском VPS.
Старый Timeweb, Admin Helper, JACKSIDE, iiko и исторические рейтинги не трогать.
Внешние секреты нигде не распечатывать и не копировать в Telegram/ChatGPT.

## Перед установкой

- Убедиться, что R1.2 updater работает: `systemctl status hi-jack-ops-updater.timer`.
- Подготовить бота в @BotFather: `/setprivacy` → `@HJackAI_bot` → `Disable`.
  После изменения настройки снова добавить бота в группы.
- Сотрудники должны знать об автоматизированном анализе рабочих переписок.
- **Бота в канал клуба не добавлять:** для стиля уже подготовлена историческая
  выгрузка. Подключать только связанную группу комментариев; её
  автоматические пересылки дают контекст постов для обработки обращений.
- Отдельно перед установкой подготовить владельцем два приватных JSON-файла:
  канал `{"style":"...","examples":["..."]}` и руководство
  `{"context":"..."}`. Держать файлы **вне Git**, например в
  `/var/lib/hi-jack-ops-agent-test/private/`, с правами владельца службы
  и `0600`. Не копировать в репозиторий или логи исходный экспорт Express.

## 1. Обновить код одним подтверждением в Telegram

В **личной переписке** с `@HJackAI_bot` нажать «🔄 Обновления» или `/update`.
Проверить показанный SHA и название релиза, затем подтвердить установку.
Отдельный обновлятор обязан проверить фиксированный GitHub-commit, тесты,
SQLite backup, остановить/перезапустить **только** пилотный service, либо
откатить код при сбое. **Если обновлятор сообщил об ошибке, дальше не идти.**

Проверить через терминал Cursor (без вывода env и токенов):

```bash
systemctl status hi-jack-ops-agent-test.service --no-pager
systemctl status hi-jack-ops-updater.timer --no-pager
cd /opt/hi-jack-ops-agent-test
.venv/bin/python -m unittest discover -s tests -p 'test_ops_*.py' -q
.venv/bin/python -m ops_agent.bot --demo
```

Сразу после обновления `HJOPS_MULTICHAT_ENABLED` по умолчанию остаётся
`false`; новые чаты пока игнорируются. Это безопасное состояние для установки.

## 2. Получить все ID без остановки работающего poller

В каждом из пяти групповых чатов отправить **от своего Telegram-аккаунта**:

`/chatid@HJackAI_bot`

Это работает даже до внесения ID в конфигурацию. Бот отвечает **только тебе
в личку**, никому в группе. Обязательные пять групп: операционный,
руководство, общий рабочий, дилерский, комментарии к каналу.

Карта чатов, согласованная с Исламом (владельцем):

| Telegram | Настройка | Участники |
| --- | --- | --- |
| Hi, Jack STAFF | `HJOPS_OPERATIONS_CHAT_IDS` | Ислам, Стас, Артём, Илья |
| Hi, Jack express | `HJOPS_STRATEGY_CHAT_IDS` | Ислам, Стас, Рома, Роксана |
| Hi, Jack all staff | `HJOPS_STAFF_CHAT_IDS` | Ислам, Стас, все сотрудники |
| Hi, Jack dealer | `HJOPS_DEALER_CHAT_IDS` | Ислам, Стас, дилеры |
| Hi, Jack Friends&Comments | `HJOPS_COMMENTS_CHAT_IDS` | Комментарии игроков |

ID канала для выбранной схемы не требуется. Бот может получать сведения о
публичных постах через связанную группу комментариев, но изменения исходных
публикаций таким способом не гарантируются.

## 3. Единовременно назначить пять групп и приватные профили

Открыть закрытый файл **только на VPS**:

```bash
nano /etc/hi-jack-ops-agent-test.env
```

Оставить все существующие токены, ключи, owner ID и тестовую группу без
изменений. Выставить числовые ID (не названия чатов), подставив реальные
значения вместо комментариев:

```ini
# HJOPS_OPERATIONS_CHAT_IDS=-5393155459,ID_HI_JACK_STAFF
# HJOPS_STRATEGY_CHAT_IDS=ID_EXPRESS
# HJOPS_STAFF_CHAT_IDS=ID_ALL_STAFF
# HJOPS_DEALER_CHAT_IDS=ID_DEALER
# HJOPS_CHANNEL_IDS=
# HJOPS_COMMENTS_CHAT_IDS=ID_КОММЕНТАРИЕВ
# HJOPS_CHANNEL_PROFILE_PATH=/var/lib/hi-jack-ops-agent-test/private/channel_voice.json
# HJOPS_LEADERSHIP_PROFILE_PATH=/var/lib/hi-jack-ops-agent-test/private/leadership_context.json
HJOPS_MULTICHAT_ENABLED=true
```

Строки с `#` выше — **образцы, а не работающие настройки**. Изменить настоящие
строки `HJOPS_*_CHAT_IDS` в env, проверить, что нет пересекающихся ID.
Не добавлять новые чаты в `HJOPS_AUTO_QUESTION_CHAT_IDS` или
`HJOPS_ROUTINE_CHAT_IDS` — там должен оставаться только тестовый чат.

```bash
systemctl restart hi-jack-ops-agent-test.service
systemctl status hi-jack-ops-agent-test.service --no-pager
```

## 4. Принять сразу весь релиз

В личном Telegram диалоге с ботом:

1. `/sources` — пять групп и канал со статусом «не подключён».
2. Написать обычное сообщение в каждом из четырёх рабочих чатов;
   проверить появление автопересланного клубного поста и комментария в
   дискуссионной группе без добавления бота в сам канал.
3. `/signals` — вопрос/жалоба игрока с источником из комментариев.
4. `/replydraft ID` — получить **только личный** черновик ответа.
5. Кнопка «📰 Анонсы» → описать пост обычным сообщением или написать
   `/postdraft ЗАДАЧА` → получить личный **неопубликованный** черновик по
   офлайн-профилю, даже когда наблюдений канала в SQLite нет.
6. `/learn` — увидеть предлагаемые правила **без автоматического принятия**;
   выбрать корректное `/learn_approve ID`, спорное `/learn_reject ID`.
7. После 14:00 МСК приватная сводка приходит не чаще одного раза в день.
8. Пока `HJOPS_DIALOGUE_ENABLED=false`, убедиться, что в Express, all staff,
   dealer, канал и комментарии бот **ничего не отправлял**.

## 5. Включить диалог и подтверждаемые задачи после базовой проверки

В закрытом env на VPS, **не копируя реальные ID и ключи в переписку**, установить:

```ini
# HJOPS_AI_ENABLED=true
# HJOPS_MANAGEMENT_ENABLED=true
# HJOPS_DIALOGUE_ENABLED=true
# HJOPS_DIALOGUE_CHAT_IDS=ID_HI_JACK_STAFF,ID_EXPRESS
# HJOPS_TASK_SUGGESTIONS_ENABLED=true
# HJOPS_TASK_SUGGESTION_CHAT_IDS=ID_HI_JACK_STAFF
# HJOPS_TASK_APPROVER_IDS=VERIFIED_STAS_USER_ID
```

Это образцы: ведущий `#` означает, что строка не применяется. Настоящие значения
могут быть только числовыми ID, ранее полученными из проверенного Telegram.
Владельцу Исламу дополнительное разрешение не требуется; Стас получает право
на кнопки **только** после определения его Telegram user ID и добавления в
`HJOPS_TASK_APPROVER_IDS`. All staff/dealer в список диалога на первом
этапе не добавлять; они могут быть подключены позже тем же разрешающим флагом.

После изменения env перезапустить **только тестовый** service и выполнить
живую приёмку в этом порядке:

1. В Hi, Jack express: «Джек, оценим идею турнира?» → содержательный ответ.
2. От Стаса: следующая реплика **без** «Джек» по той же теме → Джек может
   продолжить разговор. Затем смена темы → не вмешивается. После 30 минут
   тишины старая сессия не возобновляется.
3. В Hi, Jack STAFF: «Артём, проверь остатки воды» → Джек отвечает **на
   исходное сообщение** с кнопками «Артёму», «Илье», «Не задача».
4. Неуполномоченный сотрудник не может назначить; Ислам (или проверенный Стас)
   нажимает кнопку → задача `approved`, указан ответственный, есть история.
5. Проверить, что Express и STAFF не получают лишних сообщений, а в
   Friends&Comments и канал агент **никогда** не публикует ответы.
6. `/board` в личке Ислама показывает подтверждённую задачу; дубликат на
   повторном Telegram callback не создаётся.

Для мгновенной безопасной остановки новых функций поставить
`HJOPS_DIALOGUE_ENABLED=false` и `HJOPS_TASK_SUGGESTIONS_ENABLED=false`,
перезапустить тестовую службу. Более общий выключатель мультичата остаётся
`HJOPS_MULTICHAT_ENABLED=false`.

Одна проверка SQLite без отображения текстов сообщений:

```bash
.venv/bin/python -c 'import sqlite3; p="/var/lib/hi-jack-ops-agent-test/ops.sqlite"; c=sqlite3.connect(p); print("integrity:",c.execute("PRAGMA integrity_check").fetchone()[0]); print("observations:",c.execute("SELECT role,COUNT(*) FROM observations GROUP BY role").fetchall()); print("audience:",c.execute("SELECT COUNT(*) FROM audience_signals").fetchone()[0])'
```

## Откат / остановка наблюдения

Самый безопасный быстрый выключатель — поставить
`HJOPS_MULTICHAT_ENABLED=false` в закрытом env и выполнить
`systemctl restart hi-jack-ops-agent-test.service`. Старая операционная
функциональность остаётся. Таблицы наблюдений не удаляются, данные сохраняются
для расследования и установленного срока хранения. Вернуть предыдущую версию
кода можно только после проверки SHA и backup у updater; не выполнять
`git reset --hard` и не перезаписывать живую SQLite.

Примечание: R1.3 содержит **только внутренние диалоги** в явном списке ID и
предложения задач с подтверждением. Он не содержит автоматических ответов клиентам, публикаций,
подтверждений оплат, изменений рейтинга, заказов или записи в JACKSIDE.

## Разовое восстановление первой установки: ошибка `UMask=0077`

**Факт 01.12.2026:** запрос релиза #2 `17dd95ead37c` завершился `failed` с
`Candidate tests failed`; бот остался на `30f6e6e0320b` и продолжает работать.
Проверка 146 тестов из Git-архива на VPS от `nobody` прошла успешно. Причина
отказа — Git-worktree, который прежний worker создаёт с закрытыми для
`nobody` правами из-за `UMask=0077` systemd-unit. Исправление worker
содержится **только в новом коммите** и само себя через старую кнопку не
установит без разового подготовительного действия.

Не ослаблять защиту глобально и не менять права на живом репозитории, `/etc`
или SQLite. На **этом изолированном VPS** допустим временный unit drop-in,
дающий `UMask=0022` только процессу тестового updater. Его root-ключи и база
не становятся публичными: база и backup создаются с явными режимами `0600`.
Вся прочая защита unit (`PrivateTmp`, `ProtectSystem`, `NoNewPrivileges`) остаётся.

После публикации исправленного коммита и перед повторным `/update`:

```bash
install -d -m 0755 /etc/systemd/system/hi-jack-ops-updater.service.d
printf '[Service]\nUMask=0022\n' | install -m 0644 /dev/stdin \
  /etc/systemd/system/hi-jack-ops-updater.service.d/99-hjops-release-bootstrap.conf
systemctl daemon-reload
systemctl show hi-jack-ops-updater.service -p UMask --no-pager
```

Сверить `UMask=0022`, затем **запросить новый релиз** кнопкой бота; прошлый
`failed`-запрос #2 нельзя одобрить повторно. Проверить новый SHA, подтвердить
установку, дождаться `succeeded` и сверить `git rev-parse --short=12 HEAD`.
После проверки немедленно убрать **только созданный временный drop-in**:

```bash
unlink /etc/systemd/system/hi-jack-ops-updater.service.d/99-hjops-release-bootstrap.conf
systemctl daemon-reload
systemctl show hi-jack-ops-updater.service -p UMask --no-pager
```

Ожидается исходное `UMask=0077`; уже обновлённый worker теперь сам делает
**только временную Git-копию** доступной для безопасных тестов `nobody`.
Не пытаться повторять установку и не удалять временный drop-in, пока неизвестен
результат нового запроса.
