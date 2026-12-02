# Hi, Jack Ops R1 + R1.1 + R1.2 — одна установка на VPS в Алматы

**Назначение:** только изолированный VPS Hi, Jack Ops `83.141.108.74` (Ubuntu
24.04), каталог `/opt/hi-jack-ops-agent-test`, бот `@HJackAI_bot`, тестовая
группа `-5393155459`. **Никаких команд на старом Timeweb или в JACKSIDE.**

## Важно перед началом

- **Если API-ключ был показан на скриншоте или отправлен в чат, отозвать его**
  в кабинете OpenAI, создать новый, заменить значение только в
  `/etc/hi-jack-ops-agent-test.env`. Новый ключ не присылать в Telegram/ChatGPT
  и не включать в логи/GitHub. Проверить историю использования старого ключа.
- Работать из root SSH на VPS; `whoami` должен показать `root`. Существующие
  Telegram токены и остальные конфигурационные значения не печатать.
- Новые системные службы в этом релизе используются **только** для обновления
  `hi-jack-ops-agent-test.service`; все приложения Admin Helper, JACKSIDE,
  рейтинги, закупки и действующие чаты вне тестовой группы не затрагиваются.

## Один пакет: резервирование, код, тесты

Выполнить один раз. Если какой-либо шаг завершится ошибкой, не продолжать
запуск и сохранить вывод для диагностики (без секретов).

```bash
set -e
cd /opt/hi-jack-ops-agent-test
test "$(whoami)" = root
test -z "$(git status --porcelain)" || { echo 'HALT: dirty repository'; exit 1; }
git fetch origin feature/hj-ops-agent-pilot-20261201
systemctl stop hi-jack-ops-agent-test.service
python3 -c 'import sqlite3,tempfile,os; fd,p=tempfile.mkstemp(prefix="hjops-pre-r12-",suffix=".sqlite",dir="/root"); os.close(fd); src=sqlite3.connect("/var/lib/hi-jack-ops-agent-test/ops.sqlite"); dst=sqlite3.connect(p); src.backup(dst); print("Backup:",p,"Integrity:",dst.execute("PRAGMA integrity_check").fetchone()[0]); src.close(); dst.close()'
if git show-ref --verify --quiet refs/heads/feature/hj-ops-agent-pilot-20261201; then
  git switch feature/hj-ops-agent-pilot-20261201
else
  git switch --track -c feature/hj-ops-agent-pilot-20261201 origin/feature/hj-ops-agent-pilot-20261201
fi
git merge --ff-only origin/feature/hj-ops-agent-pilot-20261201
.venv/bin/python -m unittest discover -s tests -p 'test_ops_*.py' -q
python3 -m compileall -q ops_agent
install -o root -g root -m 0644 deploy/systemd/hi-jack-ops-updater.service /etc/systemd/system/hi-jack-ops-updater.service
install -o root -g root -m 0644 deploy/systemd/hi-jack-ops-updater.timer /etc/systemd/system/hi-jack-ops-updater.timer
systemctl daemon-reload
systemctl enable --now hi-jack-ops-updater.timer
echo 'Code/tests/updater timer installed. Edit env, then start bot.'
```

Проверить `nano /etc/hi-jack-ops-agent-test.env`. Должны быть включены:

```ini
HJOPS_SENDING_ENABLED=true
HJOPS_AI_ENABLED=true
HJOPS_MANAGEMENT_ENABLED=true
HJOPS_AUTO_QUESTIONS_ENABLED=true
HJOPS_AUTO_QUESTION_CHAT_IDS=-5393155459
HJOPS_ROUTINE_CHAT_IDS=-5393155459
HJOPS_WRITING_ENABLED=true
HJOPS_UPDATES_ENABLED=true
```

Не менять ранее настроенные numeric IDs владельца/операционного чата,
ожидаемый username, путь к SQLite или рабочие секреты, кроме **замены
любых раскрытых API-ключей**. Не добавлять других групп.

Запустить и проверить:

```bash
systemctl start hi-jack-ops-agent-test.service
systemctl status hi-jack-ops-agent-test.service --no-pager
systemctl status hi-jack-ops-updater.timer --no-pager
systemctl start hi-jack-ops-updater.service
systemctl status hi-jack-ops-updater.service --no-pager
python3 -c 'import sqlite3; c=sqlite3.connect("/var/lib/hi-jack-ops-agent-test/ops.sqlite"); print("Integrity:",c.execute("PRAGMA integrity_check").fetchone()[0]); print("Release tables:",c.execute("SELECT name FROM sqlite_master WHERE type=? AND name IN (?,?)",("table","release_requests","owner_composer")).fetchall())'
```

Нормально: `hi-jack-ops-agent-test.service` — `active (running)`;
`hi-jack-ops-updater.timer` — `active (waiting)`;
`hi-jack-ops-updater.service` — `inactive (dead)` после успешного oneshot.
Unit не должен оставаться работающим постоянно.

## Приёмка в Telegram

1. В **личном чате** `@HJackAI_bot` `/start`. Проверить шесть больших кнопок.
2. `📋 Задачи` → посмотреть список; кнопки одобрения/отклонения изменяют только
   нужную тестовую задачу. Пересланная или повторная кнопка не должна выполнять
   операцию повторно. В стратегический/дилерский чат ничего не отправляется.
3. `✉️ Письма` → `🧠 Добавить свой пример` → отправить свой клубный текст без
   команды → `✍️ Написать письмо` → отправить задание обычным текстом.
4. `🔄 Обновления`: при текущем релизе R1.2 ожидается сообщение, что версия
   актуальна. Для настоящего обновления и кнопок `🚀 Установить`/`❌ Отмена`
   потребуется **следующий** проверенный коммит в фиксированной GitHub-ветке.
5. Проверить `journalctl -u hi-jack-ops-agent-test.service -n 40 --no-pager`
   и `journalctl -u hi-jack-ops-updater.service -n 40 --no-pager`.

## Безопасность и восстановление

- Telegram-бот `hjops` не имеет прав запускать shell, `systemctl` или git;
  только ставит в SQLite запрос. Root updater читает запрос из SQLite, но
  принимает **только фиксированный GitHub origin и branch** и SHA, совпадающий
  с показанным владельцу. Нет произвольных адресов, команд и `shell=True`.
- До остановки службы новый коммит проверяется в отдельном git worktree. База
  сохраняется через SQLite Backup API в `/var/lib/hi-jack-ops-agent-test/backups/`
  с правами root. При провале тестов бот не останавливается.
- При ошибке перезапуска updater переключается обратно на предыдущее
  состояние кода в `detached HEAD` и повторно запускает службу. После такого
  отката **следующее автоматическое обновление блокируется** до ручной проверки
  ветки. SQLite backup не заменяется автоматически поверх живой базы.
- Если новый релиз требует изменения зависимостей Python/особой миграции,
  одна проверка `unittest` не означает совместимость. Такой релиз требует
  отдельной проверки/подготовки venv и одобрения владельца.
- Если updater не восстановил сервис, резервная копия и предыдущий SHA в
  журнале установки нужны для SSH-восстановления. Не выполнять `git reset
  --hard` и не восстанавливать SQLite поверх действующей службы наугад.

**Не делать `git pull` по каждому улучшению после bootstrap:** дальнейшие
версионированные обновления выполняются кнопкой владельца в Telegram.
