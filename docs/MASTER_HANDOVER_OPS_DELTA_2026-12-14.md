# HI, JACK — MASTER HANDOVER DELTA
Дата: 14.12.2026
Направления: 02 JACK OPS & CONTROL + Mini App API
Статус: подготовлено для консолидации в MASTER HANDOVER. Сам основной MASTER-файл в доступных текущему чату источниках не найден и не изменялся.

## Утверждённое решение владельца
- Для турнира #132 владелец подтвердил личность ранее не привязанного заказа и номер участника через рабочий чат; идентификация применена только к этому заказу.
- Владелец разрешил импортировать активные профили, игнорируя участника без активного профиля Mini App: он остаётся в полном расчёте, банке и исходном месте, но не создаётся и не импортируется. Сдвиг мест запрещён.
- Владелец разрешил Production-развёртывание API-исправления и последующую публикацию рейтинга с рассылкой Джека после проверки.

## Межсистемное изменение
1. Mini App backend: добавлена поддержка явного поля исходного места в частичных импортах рейтинга; старый трёхколоночный импорт остаётся совместимым. Production deploy выполнен владельцем 14.12.2026, backend target `3f2e679b63748d1693e6084eba20233a9c7f5f93`. Изменялись только backend нормализация рейтинговых строк и связанные тесты; миграций и frontend изменений не было.
2. JACK OPS: развёрнут утверждённый integration branch `feature/jack62-deterministic-schedule`, SHA `5f27b961f1e7d1c118aaa7c43a2ecdd43238f6a4`. Guarded deployment run 49241501827 SUCCESS; четыре основных сервиса active.
3. Правило частичной публикации: разрешена только при отсутствии иных блокирующих проблем, кроме `unknown_player`. `missing_card` и все остальные blocking issues продолжают блокировать публикацию. Расчёт, банк и места всегда учитывают всех участников; payload включает только активные профили и при частичном импорте содержит поле исходного места.
4. Турнир #132: final job #9 state `verified`, revision 4. Всего 16 участников в расчёте; банк 9 900. 15 активных профилей импортированы с исходными местами 2–16. Один участник без активного профиля сохранён в расчёте и месте 1, но не импортирован. Исправленный участник — место 7, 570 очков, 1 килл. API read-back подтвердил 15 строк, очки, киллы, места и очистку устаревших регистраций в delta.
5. Рассылка после успешного read-back подтверждена: owner receipt, EXPRESS ranking summary, STAFF operational status — все доставлены. Workflow runs: deploy 49241501827, prepare 49243970501, publish 49244314492, final read-back 49244626583.

## Source reconciliation
- После deploy parser/source hash отличался от ранее сохранённой базы. Перед повторным расчётом raw OLAP rows сверены: добавились только четыре неигровые строки; удалённых строк нет; 113 игровых строк и целевой заказ не изменились; hash правил турнира совпал. Baseline обновлён после этой проверки, owner-confirmed correction сохранён.
- Первая попытка prepare завершилась безопасным отказом до публикации; никаких рейтинговых записей не сделала.

## Production и ограничения
- Backend Mini App и JACK OPS обновлены. Никаких миграций БД Mini App не проводилось.
- Developer/updater timers JACK остаются paused согласно ранее принятой паузе разработки; не включать без отдельного решения владельца.
- Изолированный backport PR #107 закрыт unmerged: действующий approved integration branch уже содержал необходимую функциональность. Не считать его Production-релизом.
- В этот delta не включены номера телефонов, Telegram IDs, пароли, токены или иные персональные данные игроков.

## Следующая точка
- Рейтинг турнира #132 закрыт и подтверждён в Production.
- Продолжать оставшийся JACK OPS backlog от deployed integration SHA; возобновление developer/updater timers — отдельное решение владельца.

## Дополнение 14.12.2026 — Mini App 2.0 совместимость результатов
- Production API explicit-place исправление подтверждено на backend SHA `3f2e679b63748d1693e6084eba20233a9c7f5f93`; partial OPS payload сохраняет исходные места.
- Для дальнейшего развития Mini App 2.0 подготовлен отдельный API contract PR #4 в `AIestimGRO/hi_jack_club`, ветка `feature/miniapp2-tournament-results-contract-20261214`, target `feature/miniapp-2-1-jack-id`. Он добавляет read-only authenticated `GET /api/tournaments/{id}/results/` поверх существующих `TournamentRegistration` записей и explicit-place parser с сохранением legacy 3-column import. Никакой новой таблицы/миграции: `place`, `points`, `knockouts`, `attended`, `payout` остаются в текущей модели.
- Цель: один источник данных для истории профиля, турнирных результатов, личной статистики и JACK RANK facts; потребителям запрещено вычислять место из позиции строки, так как частичная публикация сохраняет пропуски.
- PR #4 пока OPEN; CI повторяется после исправления тестового UserManager setup. Не считать этот endpoint объединённым или развёрнутым в Production до успешного CI/merge и отдельной приёмки. Не влияет на уже подтверждённый рейтинг #132.

- Дополнительно в PR #4 добавлен frontend helper `useTournamentResults(tournamentId)` в `@/hooks/tournaments`; это облегчает будущую интеграцию результатов в Mini App 2.0 без изменения существующих экранов. Все изменения остаются в открытом PR до прохождения CI; Production frontend/backend не менялись.

## Итоговая фиксация — 14.12.2026
- PR #4 `AIestimGRO/hi_jack_club` успешно объединён (squash) в development branch `feature/miniapp-2-1-jack-id`; merge SHA `ceaf8ea04e433b521b75201a7df2f601d449870f`.
- PR CI завершился успешно: frontend, integration Python 3.11/3.12 и isolated restore rehearsal Python 3.11/3.12.
- Включённый контракт: authenticated read-only `GET /api/tournaments/{id}/results/`, existing `TournamentRegistration` как единственный источник per-tournament результата, explicit original place с legacy-import compatibility, frontend hook `useTournamentResults(tournamentId)`.
- После merge запущены post-merge workflows (integration staging, dependency evidence, isolated restore); на момент записи они ещё выполнялись. Ветка разработки обновлена; Production deploy не выполнялся и Production не изменялся.


## Дополнение — приоритет поведения Agent Core, 14.12.2026
- Владелец подтвердил: первоочередная цель JACK OPS — понимание естественных поручений с первого сообщения, самостоятельное выполнение, использование уточнений и сокращение ненужных уведомлений. Расширение поставщиков и Mini App не подменяет этот этап.
- PR #109 объединён в integration, кодовый SHA `834cb484f585c94c75887c0ddbec64d0229a9376`. Технические подтверждения принятия/выбора/ожидания/уточнения удалены из обычного Agent Core диалога, сохранены обязательные карточки, ошибки и аудит; добавлены защита от устаревших решений при уточнении, защита от неявных согласований и ограниченный повтор анализа при недостаточности результата. Независимый review при включённом прежнем флаге также проверяет итог без инструментов и с квитанциями записи.
- CI final-head 49304052223 SUCCESS (1425 backend), combined 49304052158 SUCCESS (758 OPS, 158 JACK CLUB). Приёмка на живой модели и в Telegram не проведена. Production OPS остаётся `5f27b961f1e7d1c118aaa7c43a2ecdd43238f6a4`; никаких изменений Mini App, прав, моделей или таймеров.
- INFRA: существующий read-only VPS preflight дополнен агрегированной статистикой уведомлений (commit `ce895c230b1227937206a3eac016cadc7be9634c`, run 49303545083 SUCCESS). За 7 дней 135 доставленных владельцу сообщений, из них 15 технических промежуточных Agent Core, 11 итогов, 6 карточек; остальные источники требуют отдельной классификации. Содержимое сообщений не выгружалось.
- Подробности и оставшиеся ограничения в направлении OPS HANDOVER и `docs/JACK_AGENT_BEHAVIOR_ACCEPTANCE_2026-12-14.md`. Основной MASTER-файл не перезаписывался.


## 15.12.2026 — OPS behavior continuation
PR #110 merged into the approved integration branch at `49aca606c809133cf63a66b3fe8ce224a8168426`; both final-head CI runs 49310662762 and 49310662799 passed. Contextual amendments, read-workflow continuation and exact approval presentation improved; no cross-system contract, Mini App, model, budget or permission changes. Post-merge and real-model/Telegram acceptance not yet verified. Production remains at last documented `5f27b961f1e7d1c118aaa7c43a2ecdd43238f6a4`; no release authorized here. Next: finish behavior, durable confirmed knowledge, notification/report quality and live acceptance before separate release.
