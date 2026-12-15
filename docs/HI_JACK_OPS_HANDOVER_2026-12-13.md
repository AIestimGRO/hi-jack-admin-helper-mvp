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


## 9. 13.12.2026 — переход к семантическому управлению JACK (первый блок, draft)

### Решение владельца
- Не требовать заучивания команд и не решать проблемы новыми наборами фраз. Смысл естественного сообщения, контекст, инструменты и бизнес-правила — основа выбора действия. Экономия токенов не должна препятствовать пониманию поручений. Не менять согласованные лимиты/модели без отдельного решения.
- В личном диалоге владельца действующий goal-driven Agent Core должен быть главным маршрутом для новых разъяснений, а не регулярное выражение. Старые уже доставленные карточки согласования остаются действительными по прежним проверкам. Детерминированные расчёты и полномочия сохраняются.
- Заказ без карты: показать номер, исходные позиции и комментарий/его состояние, разрешать идентификацию обычной фразой. Не путать отсутствие идентификации и отсутствие профиля. При однозначной принадлежности использовать единый локальный перерасчёт, итоговый Excel и отдельное утверждение публикации владельцем. Артём должен иметь возможность давать фактические уточнения без полномочия публикации.

### Первый реализованный кодовый блок
- База integration HEAD ceac34a897221b9f359ae1a2ac2bef923ee2c6c9. Ветка feature/jack-semantic-control-20261213.
- При включённом HJOPS_AGENT_ENABLED новые естественные разъяснения владельца не перехватываются legacy resolution regex; уже доставленные legacy drafts сохраняют свой протокол. Для mission context реальный последний отчёт/финал может быть контекстом без обязательных вводных слов.
- rating_identity_lookup: точный локальный поиск имени/ника среди игроков конкретной версии, только player_ref и место в результате. rating_resolution_preview: новый link_missing_order с точной привязкой к исходным строкам; отдельная явная классификация повторного Entry при необходимости. При неполной классификации остаются blockers, строки не удаляются молча. Сохранены immutable archive, revision, source digest, replay, owner-only apply, отдельная публикация.
- Модель получает состояние комментария и игровые позиции из проверенного архива; текст комментария остаётся в приватном Excel. Список идентифицированных игроков — обезличенные ссылки и места. Local approval показывает действие и конкретную версию. Новые синтетические regression tests.
- Не меняли Production, бюджеты, roster, iiko и данные игроков. CI и фактическую доставку не считать подтверждёнными до проверки конкретного PR HEAD.

### Открыто и межсистемный delta для MASTER (не запись в общий файл)
- Проверить CI и live configuration Agent Core; развивать единый семантический маршрут для всех доменов, включая относительный Finishgame и продолжения без обязательных фраз. Не заменять работающие точные расчёты моделью.
- Довести карточку проблемного заказа в Telegram до полной компактной подачи, фактическое исходное значение комментария #132 проверить на VPS. Дополнить scoped dialogue Артёма с журналом фактов и локальным пересчётом, без прав утверждения/публикации; явное подтверждение локального apply владельцем пока сохранено. Проверить естественные фразы end-to-end на включённом Agent Core, реальную модель и budget ledger.
- Продолжить #132: выяснить личность, подтвердить классификацию Entry при необходимости, актуализировать расчёт; Mini App API deploy gate и отсутствие разрешения на изменение другого production service сохраняются. MASTER отдельно не перезаписывался; данный блок — межсистемное дополнение.

### Второй блок PR #89 (после первого CI)
- Первый HEAD 5dd1c787e5b76667238eb835c35146362c1bcabd: backend CI Ruff отказал по четырём E701 в новом тесте; исправлены формат и тест изменённой исходной строки. Не считать первое CI успешным.
- В приватный отчёт владельцу и Артёму добавлена краткая карточка missing_card: номер вопроса/заказа, игровые позиции с количеством и временем, комментарий из исходных строк, времена открытия/закрытия и сотрудник при наличии в OLAP; недоступные поля не выдумываются. Комментарий маскируется от контактов и не передаётся модели через caption. Модель получает состояние и ссылку Cn; раскрытие текста только локально по проверенной квитанции. Отдельно проверяется контекст-кандидат последнего отчёта, чтобы не блокировать новый явный запрос о другом турнире.
- Исправленные тесты отправлены на новый CI. Production и #132 не менялись. Scoped естественный диалог Артёма ещё не реализован: текущий доступ Артёма не расширялся, его сообщение не становится полномочием владельца.

### 13.12.2026 — уточнение приоритета владельцем и исправление CI
- Экономия токенов не является главным приоритетом архитектуры, но рациональное потребление обязательно. Не повышать действующие бюджеты без разрешения. Использовать модель для понимания смысла и сложных решений, детерминированные инструменты для вычислений, доступа и проверки; не повторять одинаковые вызовы, не заставлять владельца переформулировать запрос ради экономии. Готовые однозначные операции и кнопки не требуют ИИ; неоднозначные фразы должны получать семантический маршрут. Переход на более дорогой режим только по действующей политике, а не для каждого сообщения. Не отменять лимиты и аудит.
- CI #49113786385 на ab6859f7b3db070c19a10c3f33fceedaa6be0397 завершился failure: четыре новых теста link_missing_order выявили двойное экранирование Python raw regex. Исправлены оба случая (player_ref и implicit mission final). Новый CI требуется; предыдущий combined regression success не заменяет полный Pytest.

### Scoped semantic rating facts (development)
- Добавлен ограниченный маршрут произвольного ответа на доставленный заблокированный Excel владельцем или Артёмом, а также ответ на связанный уточняющий вопрос. Используется тот же настроенный STANDARD model и общий API ledger: один семантический вызов вместо отдельной классификации сложности + планирования + подтверждения. Не обрабатывает обычную групповую переписку. Общие поручения владельца остаются в Agent Core. Локальный пересчёт допускается только после проверенного факта, точной привязки к ревизии и проверки исходных строк; автоматической публикации нет. Отсутствие полномочий, старый отчёт, неопределённость или лимит — блокировка без повторной платной попытки. Профиль не создаётся. Артём не получает общих инструментов или права публикации.
- Поиск имени/ника расширен на активные профили из сохранённого roster, если игрок ещё не был учтён из-за заказа без карты; это отличается от объединения уже учтённых сессий и от отдельного участника без профиля. Проверка на текущем API и неизменный архив обязательны. Новые локальные факты привязаны к автору, исходному документу и версии; прежние решения не переносятся в новую версию автоматически.
- Уточнение владельца о разумном расходе реализуется здесь ограничением вызовов, существующими лимитами и отсутствием повторных вызовов при детерминированном пересчёте. Настройки Production и бюджеты не изменены. Общий семантический маршрут за пределами рейтинга и фактическая приёмка остаются отдельными этапами.

- Добавлены сквозные синтетические проверки от личного Telegram-ответа владельца/Артёма через один mock model call до реальной постановки локального prepare в очередь; stale/group отказы, отдельный зарегистрированный участник, журнал факта с решением и моделью. Владелец может продолжать уточняющий вопрос без reply, пока это последнее доставленное сообщение. Mock-проверки не являются проверкой живой модели.

- Сохранены бесплатные точные сценарии даже при наличии неявного контекста последнего отчёта. Однозначная существующая операция изменения порядка мест не отправляется повторно в платный разбор факта только из-за ответа на Excel. Неявный контекст — кандидат, не команда и не полномочие.


## 13.12.2026 — актуальная контрольная точка PR #89 (заменяет устаревшие статусы выше)

- Рабочая ветка: `feature/jack-semantic-control-20261213`; PR #89 открыт как **Draft**, base: `feature/jack62-deterministic-schedule`. HEAD: `9d56629bda3a535a0efb0e8453f3a2cd97fd9989`. 6 коммитов, 12 изменённых файлов. PR не объединён.
- CI именно на HEAD `9d56629`: CI #49115831682 SUCCESS (Ruff, Compile, полный Pytest, pip-audit, Playwright E2E); Hi Jack Ops combined regression #49115831693 SUCCESS. Это автоматические проверки GitHub, не live Telegram/Production приёмка.
- В HEAD добавлен ограниченный semantic report-facts маршрут для приватного ответа на доставленный заблокированный рейтинг владельцем или Артёмом. Оба могут дать обычное текстовое уточнение в рамках конкретной версии отчёта. Используется настроенный STANDARD model и существующий API budget ledger; один вызов на интерпретацию факта, без повторного router/reviewer вызова. Точные детерминированные сценарии сохраняют путь без модели.
- После проверки цитаты из текущего человеческого сообщения, issue, игрока/roster, исходных строк, хэша файла и ревизии локальный перерасчёт автоматически ставится в очередь. Факт, автор, выбранная классификация и модель записываются в журнал. Это **локальное изменение/пересчёт**, не публикация. Артём не получил право создавать профили, менять iiko, менять правила или публиковать рейтинг; публикация остаётся за владельцем.
- Идентификация различает уже учтённого игрока (`P<n>`) и отдельного активного участника из сохранённого roster, не попавшего в расчёт (`R<n>`). Неопределённость, устаревший отчёт, противоречивые данные или исчерпание лимита — отказ без применения; модель не должна угадывать личность.
- Сохранены неизменные действующие бюджеты/модельные настройки. Не увеличивались расходы, не менялись Production, Mini App, iiko, roster или данные турнира #132. Реальный Telegram smoke test и проверка live budget ledger ещё не выполнялись.
- Устаревшие утверждения в предыдущих разделах handover о том, что scoped dialogue Артёма отсутствует и локальный apply требует отдельного owner-only подтверждения, относятся к предыдущей версии до PR #89 и **заменены** текущим scoped fact workflow. Не трактовать это как предоставление Артёму общих полномочий.
- Следующие этапы: (1) ревью и интеграция PR #89 в целевую ветку; (2) безопасная проверка на staging/тестовом отчёте с живым Telegram и разрешённой моделью; (3) расширение единого семантического Agent Core за пределы rating clarification — склад, задачи, закупки, расписание и общие поручения; (4) read-only разбор #132 и дальнейшая приёмка только после проверки настроек Agent Core и существующего Mini App API deployment gate. Production deploy не выполнен.


### Дополнительная защита семантических фактов
- Перед локальным применением добавлена детерминированная проверка, что выбранное место действительно названо человеком (цифрой или русским порядковым числительным), классификация Entry подтверждена явной цитатой, а отдельный участник действительно обозначен как отдельный и незарегистрированный. Историческое имя нельзя применить без текущего утвердительного подтверждения. Это закрывает риск, когда модель извлекла правдоподобное, но не подтверждённое решение из контекста. Добавлены регрессионные тесты на положительные и отрицательные случаи.

- Дополнительная проверка перед применением: явная цитата человека должна подтверждать классификацию Entry; отдельный участник требует подтверждения, что он не зарегистрирован; номер места должен присутствовать в цитате цифрой или русским порядковым числительным; имя из предыдущего сообщения требует текущего утвердительного подтверждения. Синтетические регрессионные тесты добавлены. HEAD кода: 95d3cd07b2f02dddb5947dd981f607d5b7507171; CI после последнего изменения ожидается.

- Уточнено: отсутствие карты/номера в заказе само по себе не доказывает отсутствие профиля Mini App. Для unlinked_participant требуется явное подтверждение отсутствия профиля/аккаунта/регистрации; фраза «без карты» недостаточна. Добавлен отдельный регрессионный тест.

- Дополнительно запрещено применять модельную интерпретацию вопроса или неуверенного предположения как факт: имя, место, отдельный участник и классификация Entry должны быть утверждены в сообщении человека; вопросительные и неуверенные формулировки переводятся в уточнение. Добавлены тесты на «это Саша?», «это дубль?», «он на втором месте?» и «да, это он, но не уверен».

- CI #49124316336 выявил ошибку только в синтетическом тесте: тест передавал history как Python list, тогда как runtime хранит JSON-текст. Исправлен fixture; продуктовый код не менялся в этом fix. Новый CI ожидается.


### JACK Unified Semantic Core — первый блок после PR #89
- PR #89 merged into development integration branch `feature/jack62-deterministic-schedule`, squash merge `08c5d60ba3b22dd9c4ddb1bd901d8fba0216d628`. PR head `4435376571fdc8b7bf94c0af620049c4366607ec`: full CI (Ruff, Compile, Pytest, pip-audit, Playwright E2E) and combined regression both SUCCESS. No Production deployment.
- New branch `feature/jack-unified-semantic-core-20261213` starts from merge SHA. Next gap: Agent Core previously had iiko stock/sales reads but did not expose the existing JACK CONTROL supply forecast. Added read-only `supply_plan` tool, reusing Control.supply() and the existing deterministic forecast, filtering by product/supplier. Tool output explicitly marks planning_only/order_submission=false. Planner instructed to use this for «что заказать/докупить», inspect coverage and blockers, and may produce a local draft file through existing artifact tools; no supplier submission/payment. Existing forecast calculation and supplier policy are not changed.
- CI for this branch pending. No API budget, model config, iiko, supplier, Production or Mini App changes.

- Supply tool output hardened: separately ranks actionable recommendations and blocked lines, exposes catalog/stock timestamps and coverage, and returns only a whitelist of non-sensitive supplier policy fields. The raw supplier policy is not added to the control API response. The model cannot mistake a truncated blocker list or an unverified stock snapshot for a complete order list.

- Supplier search supports both internal supplier key and the approved display name; category/product queries also include the matching supplier basket. Agent output whitelists supplier fields and does not expose arbitrary contact fields from the policy object.

- Refactor before merge: the Agent Core supply tool no longer instantiates the HTTP Control adapter (whose constructor initializes/commits its own runtime). Stock reading and supply forecast are extracted as shared deterministic functions and reused by both Control and Agent Core, avoiding adapter duplication and preserving the same cache, supplier policy, and calculation. Tournament calendar remains optional; if unavailable, the forecast is explicitly a baseline without calendar split.

- The supply tool now reports whether a complete tournament calendar was actually available; if not, the planner must label its result as a baseline without tournament-day adjustment. Added helper-level regression for cached sales coverage, supplier directory, tournament-day split and the no-calendar baseline.

- CI #49126290181: Ruff caught two E701 formatting issues in the new helper regression test; corrected. Combined regression #49126290233 SUCCESS; E2E SUCCESS on the previous code head, full backend rerun pending.


## 13.12.2026 — актуальная контрольная точка после PR #90 (заменяет pending status выше)

- Интеграционная ветка: `feature/jack62-deterministic-schedule`; HEAD после PR #90: `11d445590159eeda43f8208d671481bf7c3b8d48`.
- PR #89 semantic rating clarification: merged, merge SHA `08c5d60ba3b22dd9c4ddb1bd901d8fba0216d628`; полный CI и combined regression SUCCESS.
- PR #90 read-only supply planning: merged, merge SHA `11d445590159eeda43f8208d671481bf7c3b8d48`; verified PR code HEAD `99d684e9a7524532bb5b1d107cb9af208b6b0b24`; CI #49126502102 (Ruff, Compile, full Pytest, pip-audit, Playwright E2E) SUCCESS; combined regression #49126502101 SUCCESS.
- Agent Core теперь имеет read-only tool `supply_plan`, доступный естественным языком для запросов о пополнении и закупке. Он переиспользует shared `read_stock_snapshot` и `build_supply_forecast`, общие с JACK CONTROL, поэтому расчёт не дублируется. Используются кэш iiko, покрытие продаж, каталог/остатки, подтверждённая supplier policy и доступный календарь турниров.
- Вывод ограничен: рекомендуемые позиции отдельно от blocked, timestamps, coverage, supplier routing, причины, whitelisted supplier fields. При недоступном/усечённом календаре явно `calendar_available=false`; Agent Core не должен утверждать, что учёл турнирную нагрузку.
- Tool строго read-only: `planning_only`, `order_submission=false`. Не создаёт заказ, не отправляет поставщику, не оплачивает и не пишет в iiko. Существующий artifact_render может подготовить локальный черновик по отдельному поручению; фактическая отправка поставщику не реализована.
- Никаких изменений Production, supplier policy, API budgets, model settings, iiko data, Mini App или roster не было. Live Telegram smoke test и реальная проверка iiko cache из Production не выполнялись; CI не означает Production acceptance.
- Предыдущая запись в разделе «JACK Unified Semantic Core — первый блок» о том, что CI PR #90 ожидается, историческая и заменена этой контрольной точкой.

### Следующий блок
1. Сверить effective Agent Core configuration и выполнить контролируемый staging/test Telegram smoke test без реальных рейтинговых/складских write actions.
2. Проверить естественные запросы владельца на живой модели и фактический API budget ledger.
3. Рационализировать budget scope для многошаговых уточнений по одному отчёту и продолжения миссий, сохраняя fast/local paths без платных вызовов.
4. Продолжить tool coverage: безопасный supplier order draft, inventory observation flow и remaining owner workflows. Реальная supplier submission/payment требует отдельного connector, credentials and explicit approval.
5. Турнир #132 остаётся без фактического изменения; сохраняются production/deployment gates из A8. Не объявлять Production readiness до серверной проверки.


### JACK API cost and contextual continuation — next block in development
- Follow-up clarification calls for the same blocked rating report now share one API mission budget key bound to job ID + revision and shared across authorized actors, rather than a fresh per-message/per-actor cap. Daily/monthly and role-specific budget limits remain active. Actual returned model and token usage are recorded alongside the interpreted fact/action.
- General Agent Core contextual continuations (replies to a delivered report/final) start at one FAST planning call rather than spending a separate FAST route call that cannot recognize a local workflow when context is present. The planner can escalate to STANDARD/REASONING/DEEP according to the existing policy. Exact local workflows remain free; new context-free goals retain route-stage recognition. This is a cost optimization, not a change to write permissions.
- CI pending; no Production, API budget ceiling, model settings or live data changed.

- Added regression coverage that a direct report reply and an unrelated owner goal routed from the report use a single FAST planner call rather than a redundant route call. The test verifies report context stays attached and no approval permissions are carried over.

- CI #49127712006 exposed one stale acceptance assertion in the legacy terminal-report test: it still expected the old `route` state. The implementation correctly enters `plan/fast`; updated the expected state and retained checks for context and no inherited write approval. Full CI rerun pending.

- CI #49127963917: полный Pytest — 1395 passed, 1 failed. Единственная ошибка — неверный ожидаемый tournament_id в новом synthetic test (fixture фактически #132); исправлено на 132. Combined regression уже SUCCESS; полный CI rerun pending.


## 13.12.2026 — актуальная контрольная точка после PR #91

- Integration branch feature/jack62-deterministic-schedule; HEAD f6e7d78aa45bd98998e58c299013790ad4bbda9d.
- PR #91 "JACK API efficiency: report-scoped budgets and contextual fast planning" merged (squash SHA f6e7d78aa45bd98998e58c299013790ad4bbda9d), code HEAD 99b6dbe4f2c692016995ef88198a58c102b10432.
- CI #49128412994: Ruff, Compile, полный Pytest (1396 passed), pip-audit, Playwright E2E — SUCCESS. Combined regression #49128413036 — SUCCESS.
- Уточнения по одному отчёту рейтинга используют общий mission budget key report-fact:<job_id>:<revision>, общий для владельца и Артёма. Действующие daily/monthly/role caps сохранены. В audit сохраняются requested/returned model, action, input/output/total tokens, facts, selections и resolution hash.
- Контекстные ответы на доставленный отчёт/финал предыдущей миссии идут сразу в FAST planner вместо отдельного route+plan вызова. Planner может эскалировать по действующей tier policy. Новые context-free goals продолжают проходить route recognition; точные local workflows остаются бесплатными. Отдельная report-facts классификация other сразу передаёт цель в FAST plan без повторного router call.
- Не менялись API budget ceilings, model settings, write permissions, approval gates, Production, Mini App, iiko или турнир #132. Реальный Telegram smoke test и live budget ledger ещё не проверены.
- Предыдущая запись в блоке «JACK API cost and contextual continuation — next block» о pending CI историческая и заменена этой контрольной точкой.

### Следующий доступный функциональный блок (историческая запись; реализован в PR #94)
- Естественно-языковое управление физическими пересчётами реализовано и объединено ниже по этому handover.
- Следующая контрольная точка: staging Telegram smoke test, сверка Agent Core effective config и live API budget. Production deploy остаётся закрытым до серверного подтверждения и отдельного разрешения.


### JACK natural-language inventory review (development)
- Added read-only inventory_review for pending/unresolved physical count reports, exposing task/report IDs, status, timestamps, product positions, reason and source-bound fingerprint. It omits employee actor/source chat/raw message.
- Added owner-only inventory_approve and inventory_cancel tools. Both require the current fingerprint from inventory_review and pass through the existing InventoryLedger owner_command. Approve only accepts pending, then the ledger rechecks age and SKU/store/unit binding; unresolved reports cannot be approved. Cancel preserves original source. Both modify only the internal physical observation ledger; never iiko. Both are write-effect tools and require the Agent Core approval gate; locally permitted only under existing local-write policy.
- CI pending. No Production, iiko, model setting or API budget changes.

- Privacy hardening: inventory_review now renders a strict whitelist of product/quantity/binding fields. It omits employee raw text, actor/source chat, and model-extraction source quotations; fingerprint still binds the private original record so stale changes are rejected.

- CI #49129489763: Ruff обнаружил один F841 (неиспользуемая переменная в synthetic inventory test); удалена. Combined regression также отказал на lint. Полный rerun CI pending.

- Combined regression #49130014190 выявил, что schema helper трактует второй аргумент I как optional flag: report_id/limit для inventory_review были ошибочно обязательными. Оба фильтра теперь optional; повторный CI pending.


## 13.12.2026 — inventory ledger integration merged
- Integration branch: feature/jack62-deterministic-schedule; HEAD 2451ba162b92e8a211daed89e497b4bc830f2667.
- PR #94 JACK inventory natural-language review merged at 2451ba162b92e8a211daed89e497b4bc830f2667. Final code HEAD 35715e85c7551759943119c842e1a9ede64fd9e6; CI #49130228683 (Ruff, Compile, full Pytest, pip-audit, Playwright E2E) SUCCESS; combined regression #49130228649 SUCCESS.
- Agent Core now has read-only inventory_review and owner-only inventory_approve/inventory_cancel. Approval requires a current SHA-256 fingerprint and only accepts pending reports; existing InventoryLedger rechecks age and SKU/store/unit binding. Cancel accepts pending/unresolved and preserves source. Both are write-effect tools behind the normal exact approval card and local-write policy; changes only the internal physical observation ledger, never iiko.
- The PR initially hit F841 and schema optional-argument issues; both were fixed before the merged head and the final full CI passed. Historical failures are not current blockers.
- No Production deploy, live inventory approval, iiko write, API budget or model setting change.

## Completed implementation block — natural-language follow-ups
- PR #98 merged at e7bea4b8b70e28929dcf88dde874d8c4685a415d; CI #49131040281 and combined regression #49131040395 SUCCESS.
- PR #101 merged at b7c328122dba110d353e7f50b820e26f053087d0; CI #49132088327 and combined regression #49132088358 SUCCESS.
- Ordinary-language follow-ups require neither reply_to_message nor a regex phrase marker. Context is attached only to the exact latest delivered final within 30 minutes and when no other non-terminal mission exists. create() independently strips implicit report context while another mission is active; explicit reply anchors remain intact. No prior approvals/write authority are inherited; new missions start at FAST plan with fresh approval for writes.


### Дополнительная защита контекста при активной миссии
- Проверка active mission применяется в двух местах: followup() не прикрепляет последний финал к новому no-reply сообщению; create() дополнительно удаляет любой неявный report context, который мог вернуть mission_context(). Явный reply_to_message сохраняет свой точный anchor.
- Активные миссии вычисляются одним запросом в followup() и используются как общий барьер для referential/no-reply маршрутизации.
- Регрессионный тест создаёт завершённый отчёт, затем другую активную plan-миссию, подменяет implicit report context и проверяет, что новое сообщение становится отдельной целью без контекста предыдущего отчёта. Никакие старые approvals не переносятся.


## 13.12.2026 — effective Agent Core preflight (rebased)
- Current integration HEAD before this block: b7c328122dba110d353e7f50b820e26f053087d0.
- Extended deploy/jack6-preflight.py to inspect the separate hjops-agent-worker.service process environment, rather than assuming JACK6 configuration is inherited from the Telegram bot process.
- The read-only report validates effective model tiers, effort, max output, explicit per-model rates, and mission/daily/monthly limits. It shows worker flags and credential presence only as booleans; never prints API keys or bot tokens.
- Added read-only HJOPS_FOUNDATION_DB aggregation for daily/monthly settled costs, unsettled reservations, call counts and model/endpoint totals. Mission keys and prompts are never queried or exposed. The existing operational DB summary remains read-only.
- Tests cover worker-vs-bot environment selection, config validation, budget aggregation, secret redaction and no database writes. Previous PR #100 head b42c565a4debb77c7bed964527c5b0b55287369a passed CI #49131865178 and combined regression #49131865180; this rebased PR reruns them on the current integration head.
- Live VPS preflight and Telegram smoke test have NOT been run in this chat: the preflight is intentionally root-only and read-only, and no VPS shell access is available here. No staging service restart, Telegram send, inference, iiko action or Production deploy was performed.
- Next: run the preflight on the isolated staging VPS, inspect the sanitized output, then perform a controlled Telegram smoke test in the dedicated test chat. Production remains closed.


## Read-only Telegram identity probe
- The JACK6 preflight supports an explicit --check-telegram flag. It performs only HTTPS GET /getMe using the dedicated test bot token from the main bot process environment and verifies HJOPS_EXPECTED_BOT_USERNAME.
- It does not call sendMessage, poll updates, remove webhooks, or expose the token. Without the flag no Telegram request is made. Output contains only status, bot numeric ID and username.
- This is an identity check, not an end-to-end Telegram smoke test. A controlled message round-trip still requires the isolated test chat and an owner/operator action.


- Added an opt-in, read-only Telegram getMe identity probe for the dedicated test bot. It verifies the configured expected username without sending messages or exposing the token. This remains a preflight identity check, not a message round-trip.


## 13.12.2026 — continuation of 02 JACK OPS & CONTROL 001 in new working chat
- PR #103 merged into development integration branch at 540adb772aeed639ee4a71154e9298501d998c70 (verified PR head 51cb38067481cf6e886514d2115b516b96ac2a37).
- PR CI #49133224058 and combined regression #49133224050 SUCCESS; post-merge combined regression #49137059481 SUCCESS.
- The previous effective worker configuration block PR #102 is merged at cdb0bdc818f049b4fd678c24f4d8b3980d1cbd62. PR #103 implements optional read-only Telegram getMe identity probe. It does not establish a message round-trip.
- Fresh live read-only worker audit completed successfully via the existing restricted private control runner, run #49137163863. All four OPS services active, live HEAD still 3c16b7a8e136fbdfe3402eca49132ad24995b61f; effective worker configuration validates and API ledger readable. Detailed operational metrics remain in private run logs.
- The live audit did not execute inference, send messages, change configuration, deploy, restart, write iiko, or publish ratings. The new getMe probe has not been executed against an isolated staging bot. No live acceptance of the new development HEAD.
- Two unsettled API ledger reservations observed; do not infer their age or release them without separate read-only reconciliation and applicable policy.
- Next: verify safe isolated staging path and dedicated bot identity; run controlled semantic dialogue acceptance and budget reconciliation. Continue missing Agent Core coverage and safe procurement draft workflow as applicable. Preserve current policy and model budget, no local model activation, no Production deployment without applicable gate. Mini App explicit-place API deployment remains a separate cross-system gate for partial rating upload.
- Prior pending CI and earlier integration SHA statements are historical. The new merge and audit replace the last checkpoint, not previous product decisions.


## 13.12.2026 — tournament #132 corrected; explicit partial publication approved; API release gate
- Owner supplied verified identity for the previously unlinked order. Local OPS job #9 revision 2 is saved and read-back confirmed: 16 participants, bank 9900, corrected participant place 7 / rating 570 / kills 1; only remaining blocker unknown_player at place 1. No personal data in this handover.
- First worker attempt rejected changed raw archive hash; fresh OLAP reconciliation confirmed 113 identical game rows, target order unchanged, 1 additional non-game row. Retried through existing guarded worker; run 49138743710 confirmed revision 2 and no write_wire or write_receipt.
- Owner explicitly approved publication of the other 15 participants, ignoring the unknown-profile participant for import only (retain original places and bank), and subsequent JACK chat reporting after verified publication. Also explicitly approved production Mini App API fix deployment. No approval to publish shifted places, alter roster, or widen scope.
- Current production API refuses explicit-place preview (run 49138743710). No rating write or success announcement performed.
- Mini App control runner live inventory and sudo allowlist verified in run 49138918107: live backend d16cc6f1540a34db03cb7f9f5d7aa306ebc63d4e, PostgreSQL and scheduler healthy. Runner hjmini authorized only status and backup, not deployment. No permission bypass. Original deployment script targets older R5.0 baseline and must not be used.
- Prepared separate minimal release script in hi_jack_club branch release/rating132-explicit-place-live-20261213, script commit f249d56d6b9f4637c1c878150fc3969ef020c332, path deploy/rating132-explicit-place-live.sh. Pinned backend target 3f2e679b63748d1693e6084eba20233a9c7f5f93; compared with live base: only normalized rating rows and corresponding tests differ in backend. PR #3 integration CI 49108191800 successful; no live deployment of this new script yet. It preserves current scope/config, backs up PostgreSQL, validates candidate contract and existing policy, recreates backend only and rolls back previous Compose config on error. Root operator on Mini App host must execute it; existing runner cannot.
- Next: verify script execution and backend SHA, explicit-place preview for 15 rows (places 2..16), then use the previously approved guarded publication and read-back. If OPS partial-publication capability is not live, use reviewed scoped OPS deployment/normal approval gates; do not bypass API validation. Send JACK announcements only after verified publication.

- Root operator attempted the deployment retrieval from `/root/MIMalex/hi_jack_club` on 14.12.2026. `git fetch origin release/rating132-explicit-place-live-20261213` reported remote ref not found; subsequent `git show <script-commit>:deploy/rating132-explicit-place-live.sh` reported path absent. GitHub API independently confirms the branch exists at commit `f249d56d6b9f4637c1c878150fc3969ef020c332`, and the script path exists (blob `f6ae5f86544ba069130fc67b39308023e20b1e7d`). Likely local `origin` URL/access mismatch; must inspect `git remote -v` / `git ls-remote origin` before retry. Failed `git show > file` likely truncated `/root/rating-fix.sh` to empty; `bash -n` on empty file is a no-op, not deployment. No Production change, API restart, rating import, or chat announcement is evidenced. Do not treat this as successful deploy.

- Follow-up diagnosis from root operator 14.12.2026: `git remote -v` returned no entries (no configured `origin`); `git rev-parse --show-toplevel` confirms working tree `/root/MIMalex/hi_jack_club`. Failed redirection left `/root/rating-fix.sh` as a zero-byte file. Therefore fetch failure is explained by absent remote configuration; do not run the empty file. Recovery: configure origin to `https://github.com/AIestimGRO/hi_jack_club.git`, fetch exact release branch to remote-tracking ref, verify SHA `f249d56d6b9f4637c1c878150fc3969ef020c332`, re-extract script, `test -s`, `bash -n`, then execute. Production remains unchanged pending successful script completion.


## 14.12.2026 — Production release and verified publication of tournament #132

### Production deployment
- Mini App backend explicit-place API fix was deployed by the owner from the guarded script. Target backend source: `3f2e679b63748d1693e6084eba20233a9c7f5f93`; script commit `f249d56d6b9f4637c1c878150fc3969ef020c332`. Owner terminal output confirmed `RATING_EXPLICIT_PLACE_DEPLOY_OK`. PostgreSQL backup: `/root/jackclub-backups/pre-rating-place-20261214-074708/database.dump`. Backend-only overlay; no migrations, frontend changes, or rating writes during deployment.
- OPS was deployed through the existing guarded wrapper at the approved integration branch HEAD `5f27b961f1e7d1c118aaa7c43a2ecdd43238f6a4` (not the isolated backport SHA). Deployment workflow `hj-vps-control` run 49241501827 SUCCESS. All four services active after deployment. The wrapper rejected the non-approved isolated backport target; no production change occurred from that rejected attempt.
- The production read-only preview accepted 15 profiles with explicit original places 2–16. It matched the calculation and did not write the rating.
- JACK developer/updater timers remain paused per the guarded hotfix procedure and the owner's prior development-pause instruction; do not silently re-enable them.

### Source reconciliation and guarded recalculation
- Job #9 / tournament 132 initially remained blocked at revision 2, with no write wire or receipt.
- First post-deploy prepare attempt failed safely because the stored raw-source baseline no longer matched the current parser/source hash. It made no rating write. A subsequent raw OLAP comparison proved: four new non-game rows only (Rioba pineapple, two classical-hookah rows, tea assortment); zero removed raw rows; all 113 game rows unchanged; target order rows unchanged; tournament rules hash unchanged. The new non-game rows were therefore incorporated into the correction baseline, with the original owner-confirmed order-to-profile correction preserved.
- Guarded worker recalculation then succeeded at revision 4. Final result: 16 participants in the calculation, bank 9,900; 15 active Mini App profiles imported with original places 2–16; one participant without an active profile remains in the overall calculation/bank/place 1 but is not created or imported. Corrected participant confirmed at place 7, 570 rating points, 1 knockout.
- API apply completed; read-back verified all 15 imported rows, their points/knockouts/original places, and zeroing of stale prior registrations in the delta. Job #9 final state `verified`, revision 4. Receipt schema v1, tournament 132, 15 rows, partner sync not scheduled.
- Successful workflow evidence: OPS deploy 49241501827; guarded prepare 49243970501; publish 49244314492; final read-only ranking/readback 49244626583. Chat delivery confirmed: owner receipt, EXPRESS ranking summary, and STAFF operational status all sent.
- No player phone numbers, Telegram IDs, or secrets recorded here.

### Superseded attempts / history
- Isolated backport PR #107 was closed unmerged after confirming the approved integration branch already contains the required partial-publication path; temporary release branches are not deployed.
- The first worker prepare attempt failed safely on stale source hash and was not a publication attempt. The raw baseline refresh was performed only after proving no game-row changes.

### Current point / next action
- Tournament #132 rating issue is complete and verified in Production; no further action on this tournament unless a new source correction is raised.
- Continue remaining JACK OPS backlog from the approved integration branch. Keep developer/updater timers paused until the owner explicitly resumes development or accepts the relevant automation release.


## 14.12.2026 — JACK6 post-deploy read-only preflight and procurement draft merge

### Actual Production read-only check
- Workflow `hj-vps-control` run 49292370203 completed SUCCESS. It ran the guarded `status` command and a sanitized read-only Python preflight; it did not send Telegram messages, change configuration, write application data or restart services.
- Deployed HEAD confirmed as `5f27b961f1e7d1c118aaa7c43a2ecdd43238f6a4`.
- Active services: `hi-jack-ops-agent-test.service`, `hjops-owner-worker.service`, `hjops-rating-worker.service`, `hjops-agent-worker.service`.
- Telegram identity GET `getMe` verified the configured `HJackAI_bot` identity. No test message was sent.
- Effective Agent Core profile is valid: FAST `gpt-6.2-sol/low`, STANDARD `gpt-6.2-sol/medium`, REASONING `gpt-6.2-sol/high`. Mission/daily/monthly ceilings remain 1/1/31 USD.
- Effective flags: Agent enabled; global agent writes disabled; owner local writes, deterministic workflows, review and auto-reasoning enabled; schedule creation remains under its separate owner-approved gate; rating and stage write flags disabled; files enabled.
- Legacy developer, dev-installer and updater timers are all inactive and disabled. Do not re-enable them as part of this work.
- Foundation ledger readable: 594 monthly calls, $3.214350 settled, $0.090328 reserved across 2 unsettled calls; daily $0.011230 settled. Mission DB contains terminal statuses only at the time of check; no active mission was reported. Aggregate records: 172 completed model calls, 102 completed agent steps, 5 failed steps, 1 expired step, 1 superseded step.
- This identity check is not a live interaction acceptance test. Real owner/private-chat smoke testing still requires an explicitly authorized test message.

### JACK6 supplier procurement draft — merged to integration
- PR #108 merged into `feature/jack62-deterministic-schedule` by squash. Code merge commit: `c32ee2e70fb73f3e4614aa4da949b615d77dc4c2`. The integration branch contains this code merge; subsequent commits are documentation-only (handover, supplier research and live-acceptance plan). The latest repository branch ref is the source of truth for the documentation HEAD.
- `supply_draft` creates a deterministic XLSX from the latest successful same-mission `supply_plan` result, maximum age 15 minutes; the exact result is reused, not fetched again.
- Supplier sheets include only positive calculated quantities with confirmed supplier routing. Unknown prices remain unknown; minimums are not padded; truncated or ambiguous inputs fail closed. Blocked rows and supplier checks are separate.
- `supply_draft_send` is restricted to the owner's private Telegram and requires a separate approval card. It is gated by local-write and files flags; it does not enable general agent writes.
- No supplier messages, order submission, stock reservation, iiko writes or payments are implemented.
- CI on final PR head, run 49295080268: SUCCESS — Ruff, compile, 1,415 backend tests, pip-audit and Playwright E2E. Combined regression on merge commit, run 49296080837: SUCCESS — 748 OPS tests, 158 JACK CLUB tests, compile and offline demo.
- Production remains at `5f27b961f1e7d1c118aaa7c43a2ecdd43238f6a4`. This feature is merged to integration but NOT deployed.

### Current continuation point
- Continue Agent Core development from code merge SHA `c32ee2e70fb73f3e4614aa4da949b615d77dc4c2` on `feature/jack62-deterministic-schedule`; later commits in this branch are documentation-only.
- Do not deploy this candidate to Production unless the owner explicitly requests a release. Keep all legacy developer/updater timers disabled.
- A real Telegram interaction smoke test remains pending explicit owner authorization; no live message has been sent during this work. Prepared owner-initiated test cases and safety boundaries in `docs/JACK6_LIVE_ACCEPTANCE_2026-12-14.md`; the plan is not executed.
- Actual supplier ordering remains blocked on approved supplier-specific integrations, access/credentials, product and packaging mappings, and a separate owner approval design.


## 14.12.2026 — Supplier integration discovery (research only; no access or orders)

- Strong candidate for the club's `Опттрейд`: official `tradebeer.ru` identifies ООО «Опттрейд», INN 5032318860, OGRN 1205000049814, and wholesale beverages. It exposes a public catalog plus a mobile/web ordering entry (`app.tradebeer.ru`). Official payment/delivery terms state that legal-entity work requires a contract and bank transfer; orders/delivery terms are coordinated with sales. No public customer API documentation was found on the official pages checked. Treat this as a likely match, not yet owner-confirmed.
- METRO has an official B2B customer area, business account, order tracking and M|Shop business ordering. The official public pages describe web/app ordering and B2B services but do not document a customer order API. A business card/account and authorized access are required.
- `Акваленд` remains unresolved: public search surfaces several unrelated similarly named companies (pool equipment, water delivery in other regions, and dissolved Moscow legal entities). No safe match to the club's supplier can be made from the name alone.
- No supplier credentials, tokens, cookies or account data were accessed or stored. No supplier messages, orders, browser sessions or API calls were made.
- Before supplier integration: owner confirms whether TradeBeer/ООО «Опттрейд» is the actual club supplier; provides the exact official site/legal entity/INN or a recent invoice for Акваленд; and arranges authorized API/portal access or supplier-provided integration documentation. Do not reverse-engineer private endpoints or submit orders without a separate owner-approved flow.


## 14.12.2026 — Owner-first Agent Core behavior (PR #109)

### Owner priority and superseded sequencing
- The owner explicitly reaffirmed that this direction is primarily about JACK's intelligence and behavior: understand ordinary messages from the first request (including typos and incomplete wording), execute the goal instead of merely answering/promising, use corrections, ask only necessary questions, and stop unnecessary notifications.
- Supplier expansion and Mini App feature work are deferred as development priorities until this behavior is accepted. Previously implemented procurement draft PR #108 remains in integration, not in Production. Existing access controls, model profiles, budgets, approval requirements, no automatic local-model fallback, and paused developer/updater timers remain unchanged.

### Implemented and merged
- PR #109 squash merge `834cb484f585c94c75887c0ddbec64d0229a9376` into `feature/jack62-deterministic-schedule`; final PR head `962c9c69c19c4dab2b608a783b0724e7deddea4b`. This is the latest Agent Core code merge, not a Production deployment.
- Removed ordinary mission-admission, tier/intent selection, clarification and waiting acknowledgements. Semantic final messages no longer append internal mission/status labels, routine cost/call metadata or raw successful-operation JSON. Required approvals, questions, exceptions and audit records stay. Legacy deterministic domain-specific reports may still include technical details.
- A supported referential question in a single active semantic read-only mission is retained without an extra acknowledgement. Context snapshot guard discards stale route/plan/review decisions under SQLite writer lock; no approval scope is silently changed. Arbitrary free-form amendments and local/write-in-progress workflows are not solved by this patch.
- With multiple active missions, bare confirmation cannot approve an older Agent Core card. While a quiet Agent Core mission runs without a card, bare yes/no cannot fall through to a legacy approval. Exact delivered reply/callback remains valid.
- With the existing review flag enabled, independent semantic review checks model-generated final answers even with no tool evidence or completed write receipts. A missing-evidence result can trigger one bounded replan under the existing step/model/budget caps; no automatic retry of uncertain writes. A later exact successful read can resolve an earlier failed read; original audit records retained. This can add a review API call to answers not previously reviewed; no cap or model setting changed.
- Owner corrections are to be applied in the current mission without unsolicited memory cards; permanent rule storage still requires explicit request and owner confirmation.
- Added 10 runtime regressions (real SQLite, mocked models/remote services), including separate receiver connection, quiet message count, exact approval, stale-context discard, no-tool promise review, recovery, and legacy approval fallback.
- Full final-head CI 49304052223 SUCCESS: Ruff, compile, 1,425 backend tests, pip-audit (no known vulnerabilities), Playwright E2E. Combined 49304052158 SUCCESS: 758 OPS, 158 JACK CLUB, offline demo. Initial earlier CI Ruff E701 in a new test fixed; no failed check on final PR head. Post-merge combined run 49304544581 SUCCESS on code merge SHA 834cb484f585c94c75887c0ddbec64d0229a9376.

### Actual read-only Production notification baseline
- Existing private `hj-vps-control` workflow `.github/workflows/jack-ops-readonly-worker-preflight-20261213.yml` extended at commit `ce895c230b1227937206a3eac016cadc7be9634c`; run 49303545083 SUCCESS. No new temporary workflow, no messages, no paid inference, no configuration/application data changes. Aggregate counts only, no message bodies, raw keys or player identifiers.
- Deployed OPS still `5f27b961f1e7d1c118aaa7c43a2ecdd43238f6a4`. Identity verified, developer/dev-installer/updater timers inactive/disabled.
- Rolling seven-day window: 135 delivered owner messages, of which 15 routine Agent Core acknowledgements (11 accepted, 2 waiting, 2 clarification), 11 final, 6 prompt, 34 JACK CLUB, 22 report/inventory, 2 staff/task, 1 owner-other, 44 other. These are counts, not a determination that every non-final message was unnecessary. The new behavior is not yet live, so no claimed reduction measured.

### Next continuation / acceptance
- `docs/JACK_AGENT_BEHAVIOR_ACCEPTANCE_2026-12-14.md` defines first-message, tool execution, question count, notification count, context and approval acceptance on representative natural Russian variants. Live-model evaluation and owner-private Telegram acceptance have not run. Mock tests do not establish live language accuracy.
- Continue P0: broaden semantic handling of free-form amendments while another mission is active without mixing contexts/approvals; ensure all parts of an actionable goal reach a tool or a concrete blocker; reduce remaining avoidable questions; make mandatory cards and deterministic reports human-readable. P1: safe durable preference retrieval/correction learning and classify/consolidate legacy owner notices without silencing critical alerts. Do not expand suppliers as a substitute for this work.
- Separate controlled Production release required; no deploy was authorized/executed in this phase. Keep legacy developer/updater timers disabled.


## 15.12.2026 — Contextual behavior block (PR #110)
- PR #110 squash merged at `49aca606c809133cf63a66b3fe8ce224a8168426`, final head `bdd28352a8dfce701622d470abadd23e887d386e`. Final head CI 49310662762 and combined regression 49310662799 SUCCESS; post-merge check not yet verified.
- Explicit corrections/additions and replies to original goals can amend a single active read mission; original-message anchoring distinguishes concurrent missions. Amended deterministic pure reads transition to existing FAST semantic planner retaining evidence and original definition in context. Unamended reads remain deterministic. Pending semantic writes can be superseded before approval; stale card snapshots are rejected under SQLite writer lock. Approved/executing writes and fixed non-read workflows are not silently changed. Original-goal assent is not approval. Five common write cards use Russian labels and exact values; older cards remain valid. Nine regression cases added (including parameterized before/after). No claim of arbitrary semantic amendment or live-model accuracy.
- Remaining priority: broaden safe dialogue/goal coverage and question reduction, durable approved knowledge retrieval and correction learning, legacy notifications and remaining reports/cards; then isolated live-model evaluation, owner-private Telegram acceptance and separately authorized Production release.
- Last documented deployed SHA remains `5f27b961f1e7d1c118aaa7c43a2ecdd43238f6a4`; not rechecked on server today. No deploy, paid inference, Telegram message, Mini App changes, permission/budget changes or developer timer activation in this phase.
