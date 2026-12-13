# HI, JACK OPS — пакет передачи разработки
Дата: 13.12.2026  
Направление: JACK OPS AI / Telegram-агент / рейтинг турниров  
Статус пакетов: PR #87 и PR #88 объединены в интеграционную ветку; Production не обновлялся.

## 1. Контрольная точка

- Source repository: AIestimGRO/hi-jack-admin-helper-mvp
- Интеграционная ветка: feature/jack62-deterministic-schedule
- Текущий integration HEAD после PR #88: 5255055a2cc185042d1eb55eb1c0a3c3e520adb9.
- База изменений: 3c16b7a8e136fbdfe3402eca49132ad24995b61f — последняя подтверждённая LIVE-точка из handover 12.12.2026.
- Рабочая ветка: fix/jack-usable-unlinked-rating-and-low-noise-20261213
- PR: #87 — Fix unlinked rating resolution and reduce JACK chat noise.
- PR #87 — Fix unlinked rating resolution and reduce JACK chat noise — merged 13.12.2026.
- Merge commit интеграционной ветки: 5f19c2aaa673e8978c3bff7d89b1a2a5e45c9658.
- Последний функциональный code commit: 1768539f9c143463aa9765fa79081bda4c737429. Полный PR CI прошёл на code head 8f028edf642e6a6e9e40808cc82361b60f78003b; перед merge был документационный head 4d149e58940145efe6cd94e6ecf45b036bba9af6.
- Post-merge combined regression и JACK CONTROL acceptance на merge SHA завершились SUCCESS.
- **Production deploy не выполнялся.** Изменения в GitHub integration ещё не означают, что они доступны в Telegram.

## 2. Причина работ

По последнему доступному экспорту сообщений JACK отчёт турнира #132 был отправлен владельцу в заблокированном состоянии: три вопроса, среди перечисленных причин — отсутствие корректной карты/телефона в комментарии заказа и отсутствие игрока в Mini App. Сообщение не давало владельцу понятного и короткого пути разрешить такие вопросы.

В коде уже существовала операция unlinked_participant, которая позволяет включить отдельного участника в банк и места, исключив его строку из импорта Mini App. Однако штатный owner dialogue не позволял начать такой сценарий для нескольких identity blockers: он ожидал другой тип разъяснения, а при нескольких возможных вопросах отказывался как неоднозначный.

Отдельно обнаружено, что групповой обработчик отправлял обычные сообщения на AI-классификацию, хотя задачи персоналу допускаются только при явном языке поручения или привязке к существующей задаче. При прямом обращении к JACK могло выполняться и классифицирование как задачи, и отдельный диалоговый вызов.

## 3. Изменения в рабочей ветке

### 3.1. Разъяснение участников без профиля

Изменён ops_agent/jackclub/resolution_dialogue.py.

- Добавлен запуск owner-only сценария по естественным фразам об отсутствующем номере, карте, телефоне или профиле.
- Используется только актуальный заблокированный отчёт, связанный с доставленным Excel и его ревизией.
- Для missing_card и unknown_player владелец может выбрать конкретный вопрос, несколько вопросов, первый/второй или оба.
- Если возможных identity blockers несколько, JACK не угадывает, а задаёт один предметный вопрос с номерами из Excel.
- Предварительный расчёт показывает число участников, количество импортируемых профилей, банк и оставшиеся блокировки.
- Выбранный участник учитывается в банке и местах, но не попадает в импорт Mini App. Создание профиля или пользователя не требуется.
- Локальное применение возможно только после явного ответа «Пересчитай рейтинг».
- Публикация в Mini App не выполняется этим диалогом и остаётся отдельной операцией с действующим owner approval.
- Если исходный артефакт устарел, не читается или участника нельзя безопасно связать с одним игровым заказом, JACK сообщает, что рейтинг не изменён; патч не применяется и участник не исключается из банка.
- Явный номер турнира в сообщении фильтрует несколько найденных отчётов.

Изменён ops_agent/jackclub/desk.py.

- Владелец получает в заблокированном отчёте понятную инструкцию: ответить на Excel фразой «номер одного нет в базе», затем выбрать вопрос/вопросы.
- Инструкция показывается только владельцу, не сотрудникам и не остальным проверяющим.

### 3.2. Снижение лишних AI-вызовов

Изменён ops_agent/core.py.

- Обычная групповая переписка не отправляется на AI-классификацию.
- Анализ вызывается для явного языка поручения или контекстного ответа на существующую задачу.
- Прямое обращение к JACK не классифицируется предварительно как задача персоналу; оно проходит через отдельный диалоговый путь.
- Учитывается прямое упоминание JACK и в середине сообщения после имени сотрудника.

Изменён ops_agent/dialogue.py и prompt в ops_agent/ai.py.

- В рабочих чатах не-direct продолжения больше не вызывают модель автоматически.
- В Express продолжение темы разрешено для вопроса, возражения, предложения или нового аргумента.
- Обычная последовательность реплик не создаёт лишний ответ JACK на каждое сообщение.

Изменён ops_agent/multichat.py.

- Комментарии, локально определённые как обычная переписка, не отправляются на AI-классификацию.
- Для потенциальных жалоб, вопросов и предложений AI-уточнение сохраняется.

Изменены ops_agent/agent_runtime.py и ops_agent/owner_intents.py.

- У детерминированных миссий убрано промежуточное подтверждение, которое дублировало итоговый ответ.
- У legacy owner-intent убрано отдельное сообщение о ходе подбора, если следом отправляется карточка действия/уточнения.

## 4. Тесты

Добавлены/изменены:
- tests/test_jackclub_unlinked_dialogue.py — несколько identity blockers, выбор обоих, preview, локальное применение, отказ от выбора постороннего issue.
- tests/test_jackclub_desk.py — owner report объясняет путь разрешения отсутствующей карты/профиля.
- tests/test_jackclub_corrections.py — участник без карты/профиля остаётся в банке и местах, но исключается из импорта; остальные профили продолжают импортироваться.
- tests/test_jackclub_unlinked_dialogue.py — несколько identity blockers, выбор обоих, preview, локальное применение, отказ от выбора постороннего issue, безопасный отказ при устаревшем архиве и фильтр по номеру турнира.
- tests/test_ops_multichat.py — обычная переписка без AI, direct JACK без двойной классификации, Express continuation, комментарии без лишнего AI-вызова.

Проверки PR #87 на code head SHA 8f028edf642e6a6e9e40808cc82361b60f78003b и документационном head 4d149e58940145efe6cd94e6ecf45b036bba9af6:
- Hi Jack Ops combined regression: SUCCESS — 725 тестов Full R1/R2.1 и 149 тестов JACK CLUB regression.
- Backend CI: SUCCESS — 1 363 теста passed, 1 предупреждение Starlette/httpx deprecation.
- Ruff: SUCCESS.
- Compile: SUCCESS.
- pip-audit: SUCCESS — known vulnerabilities не обнаружены.
- Playwright E2E: SUCCESS.

Полный CI на code head 8f028edf642e6a6e9e40808cc82361b60f78003b и документационном head 4d149e58940145efe6cd94e6ecf45b036bba9af6: SUCCESS. Post-merge проверки на merge SHA 5f19c2aaa673e8978c3bff7d89b1a2a5e45c9658:
- Hi Jack Ops combined regression, run 49103747224: 725 Full R1/R2.1 + 149 JACK CLUB tests passed.
- JACK CONTROL acceptance, run 49103747231: 155 Full OPS + 725 Full R1/R2.1 + 149 JACK CLUB tests passed.

Production deploy не выполнялся.

## 5. Утверждённые ограничения, не изменены

- Нельзя создавать новых пользователей или профили Mini App от имени агента.
- Отсутствие профиля не означает автоматическое исключение участника из банка/мест; вариант unlinked_participant должен быть явно выбран владельцем.
- Локальный пересчёт, формирование Excel и доставка Excel не являются публикацией.
- Публикация рейтинга в Mini App требует отдельного действительного подтверждения владельца и штатного guarded apply/read-back.
- Никаких записей в iiko, заказов, платежей, изменений регистраций или Production-рейтинга в рамках этого PR не выполнялось.
- Не ослаблять receipt, revision, artifact/file hash, owner authorization, idempotency и audit guards.

## 6. Production и открытые задачи

### Подтверждено
- Последняя подтверждённая LIVE-точка: 3c16b7a8e136fbdfe3402eca49132ad24995b61f от 12.12.2026.
- Integration branch после merge PR #87: 5f19c2aaa673e8978c3bff7d89b1a2a5e45c9658.
- PR #87 merged; post-merge regression и JACK CONTROL acceptance — SUCCESS.
- Merge не развёрнут. Никаких записей рейтинга, импорта в Mini App или создания профиля в рамках работ не выполнялось.

### Не подтверждено
- Фактическое состояние служб и HEAD VPS на 13.12.2026.
- Точный ID рейтинга, о котором идёт речь в текущей жалобе: в предыдущем контексте есть #131, последний OPS handover указывает #132. Не выбирать один из них без read-only сверки рабочей БД.
- Актуальный состав блокировок и связь identity blockers с конкретными игровыми сессиями.
- Публикация/импорт рейтинга: не выполнялись и не подтверждены.

### Следующие действия
1. Получить явное разрешение владельца на Production deploy. Не считать merge PR разрешением на выкладку.
2. Перед deploy повторно сверить integration HEAD и live VPS; создать отдельный одноразовый guarded workflow в hj-vps-control для точного SHA, backup, no-in-flight, status, server tests и live evidence. Не использовать прямой ручной deploy и не включать автодеплой из PR.
3. После deploy подтвердить работу owner dialogue read-only проверкой; отдельно проверить graceful reload web worker, если он затронут.
4. Read-only сверить актуальный rating job (#131/#132) и список blockers. Не угадывать личность отсутствующего игрока.
5. После явного решения владельца подготовить новый Excel/локальный пересчёт; публикация — отдельная операция с approval и read-back.
6. После deploy проверить число AI-вызовов и исходящих сообщений в STAFF, dealer, all staff и Express на реальных сообщениях.


## 8. 13.12.2026 — частичная публикация рейтинга и аудит турнира #132

### 8.1. Утверждённое продуктовое поведение
- Если у участника есть корректные игровые данные и активный профиль Mini App отсутствует, это само по себе не блокирует импорт остальных участников.
- Такой участник остаётся в расчёте банка и мест, но его строка исключается из API payload. Другие активные профили получают свои рейтинги.
- Владелец получает отдельную кнопку «Утвердить частичную загрузку» с количеством отправляемых строк и участников, которые останутся в расчёте, но не попадут в импорт.
- Частичный payload обязательно передаёт исходное поле Место; пропуск первого места не должен сдвигать второе на первое.
- Неоднозначный заказ без номера/карты остаётся hard blocker до явного решения владельца: связать его с существующим участником/сессией или подтвердить отдельного unlinked участника. Не создавать игрока автоматически.
- Все остальные проверки целостности, owner approval, immutable artifact/hash, source revision, API preview, idempotency, write receipt и read-back сохраняются.

### 8.2. Код и CI
- OPS PR #88 — Allow owner-approved partial tournament rating uploads — merged в feature/jack62-deterministic-schedule; merge SHA 5255055a2cc185042d1eb55eb1c0a3c3e520adb9.
- Изменения OPS: Result.publication_ready, importable_players, publication_blockers, omitted_players; исключение неизвестных Mini App профилей из payload; explicit Место только для partial payload; preview validation сверяет только импортируемых игроков, очки, килы и исходные места; owner approval и Excel показывают частичную загрузку.
- OPS Backend CI на PR head: 1 372 теста passed; Ruff, compile, pip-audit и Playwright E2E — success. Combined regression: 725 Full R1/R2.1 + 158 JACK CLUB tests passed. Post-merge combined regression run 49108946453 — SUCCESS, 725 + 158 tests.
- Mini App API PR #3 — Preserve original places in partial rating imports — merged только в feature-ветку feature/jack8-owner-rating-olap, merge SHA 48c0b944d260b493f245699f9449dbf35a74893f. API принимает legacy 3-column и explicit-place 4-column payload; места могут иметь gaps, но должны быть уникальными целыми 1..500. Mixed format отвергается. API CI run 49108945558 — SUCCESS, 48 integration tests.
- API deploy script pinned to code SHA 3f2e679b63748d1693e6084eba20233a9c7f5f93, tournament scope для текущей задачи — 132. Script содержит ancestry/base/runtime-diff guards и backup/preflight. API code remains on feature branch; PR #1 остаётся draft/open и в Production не развёрнут.

### 8.3. Read-only аудит вчерашнего рейтинга
- Production OPS VPS HEAD на момент аудита: 3c16b7a8e136fbdfe3402eca49132ad24995b61f.
- Rating job ID 9, tournament #132, start 2026-12-12 16:00 +03:00, state blocked, revision 1.
- Archive hash verified. Снимок: 15 игроков в текущем расчёте, банк 9 700; 14 активных профилей Mini App и 1 unknown_player, отсутствующий в активном roster. Этот unknown-profile участник занимает 1-е место. Issue codes: missing_card, restored_card, unknown_player.
- Отдельный missing_card order содержит 5 игровых строк, ровно один primary Entry и один Finishgame. Не подтверждено, относится ли этот заказ к участнику 1-го места или к отдельному участнику/сессии. Автоматически связывать или добавлять отдельного игрока нельзя.
- Mini App tournament #132: INACTIVE, 13 registrations, 0 ranked. Production rating writer configured. Read-only legacy preview принял 14 строк, но перенумеровал места 1..14; explicit-place preview на текущем Production API отказан. Это подтверждает необходимость API deployment до partial upload.
- WRITE_ATTEMPTED=false, write receipt отсутствует, preview rows в job отсутствуют. Никакой rating apply/публикации не выполнялось.

### 8.4. Production и открытые gates
- PR #88 и API PR #3 merged в feature branches, но не развёрнуты в Production.
- OPS guarded deploy ранее одобрен владельцем, но partial rating deployment удерживается до обновления Mini App API: старый API не принимает explicit-place payload, а legacy preview сжимает места.
- hj-vps-control self-hosted runner не имеет доступа к /root/MIMalex/hi_jack_club (read-only проверка вернула PermissionError). Текущий runner может управлять OPS VPS, но не может выполнить Mini App API deploy script. Нужен отдельный авторизованный deployment path/runner или выполнение скрипта на Mini App host.
- Отдельное разрешение владельца на Mini App API Production deploy и доступный безопасный runner не подтверждены. Не считать согласие на OPS deploy автоматическим разрешением на другой Production service.
- После API deployment: read-only explicit-place preview; затем guarded OPS deploy на integration SHA; повторный расчёт #132; owner approval card; публикация только после отдельного явного подтверждения владельца и успешного read-back.
- Владелец должен уточнить: missing-card order — это та же личность, что и игрок 1-го места, или отдельный участник? Если тот же — требуется session link/merge; если отдельный — explicit unlinked_participant. До ответа не выбирать вариант.


## 7. История изменений требований

- Новое уточнение 13.12.2026: если у игрока нет номера/профиля, JACK должен предложить корректно учесть его в банке и местах без создания пользователя; не блокировать владельца бессмысленным сообщением о необходимости создать профиль.
- Новое уточнение 13.12.2026: обычная групповая переписка не должна расходовать AI-токены и вызывать ответы JACK без предметной причины.
- Ранее утверждённые ограничения на создание профилей и отдельное подтверждение публикации рейтинга сохранены.
- Отменённых требований в этом пакете нет.
