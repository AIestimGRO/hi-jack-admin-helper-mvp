# Hi, Jack Ops R1 — единое обновление и приёмка на тестовом VPS

**Не выполнять на старом Timeweb VPS или внутри действующих JACKSIDE/Admin Helper приложений.** Все команды ниже предназначены только для VPS в Алматы с тестовым `@HJackAI_bot`. Установка R1 и подключение реальных рабочих групп — разные решения.

## Предусловия

- Разрабатываемая ветка `feature/hj-ops-agent-pilot-20261201` полностью обновлена.
- В `ops_agent/env.example` отсутствуют реальные секреты; существующий `/etc/hi-jack-ops-agent-test.env` не публиковать.
- Группа `-5393155459` — изолированный тестовый операционный чат; ID владельца остаётся `234826011`.
- Никакие другие Telegram-группы в переменные для автоотправок не добавлять.

## Одно обновление

1. Остановить только тестовую службу:

```bash
systemctl stop hi-jack-ops-agent-test.service
```

2. Сделать согласованную резервную копию актуальной SQLite и проверить её. Команда сама выбирает уникальное имя файла с доступом только root:

```bash
python3 -c 'import sqlite3,tempfile,os; fd,p=tempfile.mkstemp(prefix="hjops-pre-r1-",suffix=".sqlite",dir="/root"); os.close(fd); src=sqlite3.connect("/var/lib/hi-jack-ops-agent-test/ops.sqlite"); dst=sqlite3.connect(p); src.backup(dst); print("Backup:",p,"Integrity:",dst.execute("PRAGMA integrity_check").fetchone()[0]); src.close(); dst.close()'
```

3. Подтянуть **всю** версию R1 и проверить её одним запуском тестов:

```bash
cd /opt/hi-jack-ops-agent-test
git pull --ff-only
.venv/bin/python -m unittest discover -s tests -p 'test_ops*.py' -v
```

4. В `/etc/hi-jack-ops-agent-test.env` оставить прежние секреты и известные рабочие переменные без изменений. Добавить:

```ini
HJOPS_MANAGEMENT_ENABLED=true
HJOPS_ROUTINE_CHAT_IDS=-5393155459
HJOPS_AUTO_QUESTIONS_ENABLED=true
HJOPS_AUTO_QUESTION_CHAT_IDS=-5393155459
```

Убедиться, что `HJOPS_AI_ENABLED=true` и `HJOPS_SENDING_ENABLED=true` по результатам ранее успешного GPT-пилота. Не публиковать значение ключа. Если служба уже работала в другом режиме, не включать дополнительные внешние группы.

5. Запустить **одну** тестовую службу:

```bash
systemctl start hi-jack-ops-agent-test.service
systemctl status hi-jack-ops-agent-test.service --no-pager
journalctl -u hi-jack-ops-agent-test.service -n 40 --no-pager
```

6. Проверить SQLite после миграции без изменения рейтинга/прикладных БД:

```bash
python3 -c 'import sqlite3; c=sqlite3.connect("/var/lib/hi-jack-ops-agent-test/ops.sqlite"); print("Integrity:",c.execute("PRAGMA integrity_check").fetchone()[0]); print("Tasks:",c.execute("SELECT COUNT(*) FROM work_items").fetchone()[0]); print("Manager tables:",c.execute("SELECT name FROM sqlite_master WHERE type=? AND name IN (?,?,?,?)",("table","task_details","knowledge","task_history","shift_reports")).fetchall())'
```

## Приёмка в Telegram (один сеанс, 5 сценариев)

1. **Обычная задача:** в тестовой группе написать `Артём, подготовь запасной стол к завтрашнему турниру до 18:00`; в личке проверить `/board`. Ответственный и срок должны быть извлечены из исходного сообщения, а не придуманы.
2. **Нет ответственного:** `Нужно проверить запас воды к завтрашнему турниру, пока непонятно кто отвечает`; агент должен аккуратно спросить в тестовой группе. Сотрудник отвечает **реплаем**; ответ появляется владельцу в личке, а задача остаётся открытой до проверки.
3. **Срок и просрочка:** владелец назначает срок тестовой задаче через `/due ID 2026-12-02T18:00+03:00` (подставить будущий проверяемый срок), подтверждает через `/approve ID`; агент позже напоминает/эскалирует без дубликатов. Время реального ожидания зависит от выбранного срока.
4. **Отчёт, но не закрытие:** сотрудник пишет `/report ID Стол готов`; бот сообщает собственнику, задача **не становится** `done` до команды владельца `/done ID`.
5. **Память и смена:** владелец пишет `/remember OPENING Клуб открывается в 14:00 по Москве`, затем `/knowledge OPENING`; сотрудник пишет `/shift open Бар и столы готовы` и `/shift close Смена закрыта`. Должны появиться записи и приватные уведомления.

### Нормальное поведение

- Владелец получает сводку после 11:00 МСК (единожды в сутки) и уведомления о действительно высоких приоритетах.
- В тестовой группе после 13:30 МСК приходит чек-лист открытия. Если к 14:20 нет `/shift open`, владелец получает приватное уведомление.
- Владелец может читать `/history ID` и поправлять ответственного через `/assign ID Имя`.
- Нельзя отправлять автоматические сообщения в стратегический, дилерский и произвольный чат.

## Откат

Если сообщения или автоматические проверки некорректны, можно **не удалять историю**:

```bash
systemctl stop hi-jack-ops-agent-test.service
```

В закрытом env установить:

```ini
HJOPS_MANAGEMENT_ENABLED=false
HJOPS_AUTO_QUESTIONS_ENABLED=false
```

Затем запустить только этот тестовый сервис снова. Старые `work_items` и история остаются; новые таблицы безвредны в выключенном режиме. Если ошибка связана с базой, не восстанавливать поверх живой базы наугад — использовать резервную копию из пункта 2 и отдельно определить корректную процедуру восстановления.

**Ни одна команда не изменяет реальные iiko, турниры, рейтинг или JACKSIDE.**
