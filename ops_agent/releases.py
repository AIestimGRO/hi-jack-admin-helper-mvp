"""Owner-approval state machine for pinned releases; no shell or Git calls."""

from __future__ import annotations

import re


_ACTIVE = ("check_pending", "awaiting_approval", "approved", "installing")
_SHA = re.compile(r"[0-9a-f]{40}")


class ReleaseDesk:
    def __init__(self, settings, store) -> None:
        self.settings = settings
        self.store = store
        store.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS release_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_update_id INTEGER NOT NULL UNIQUE,
                requested_by INTEGER NOT NULL,
                status TEXT NOT NULL CHECK(status IN (
                    'check_pending','awaiting_approval','approved','installing',
                    'succeeded','failed','cancelled','up_to_date')),
                candidate_sha TEXT,
                previous_sha TEXT,
                result TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            """
        )

    def _audit(self, action: str) -> None:
        self.store.conn.execute(
            "INSERT INTO audit(event_type,actor_user_id) VALUES(?,?)",
            (action, self.settings.owner_user_id),
        )

    def request(self, update_id: int) -> str:
        if not self.settings.updates_enabled:
            return "🔒 Обновление через Telegram отключено. Технические обновления — в ChatGPT."
        current = self.store.conn.execute(
            "SELECT id,status FROM release_requests WHERE status IN (?,?,?,?) "
            "ORDER BY id DESC LIMIT 1", _ACTIVE,
        ).fetchone()
        if current:
            return f"🔄 Обновление #{current['id']} уже обрабатывается ({current['status']}). /update_status"
        cursor = self.store.conn.execute(
            "INSERT INTO release_requests(source_update_id,requested_by,status) "
            "VALUES(?,?,'check_pending')",
            (update_id, self.settings.owner_user_id),
        )
        self._audit("release_check_requested")
        return f"🔎 Проверяю новый релиз GitHub (запрос #{cursor.lastrowid}). Подожди уведомления."

    def status(self) -> str:
        if not self.settings.updates_enabled:
            return "🔒 Обновление через Telegram отключено. /health — состояние рабочих сервисов."
        row = self.store.conn.execute(
            "SELECT id,status,candidate_sha,result FROM release_requests ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if not row:
            return "Обновлений пока не запрашивали. Нажми «🔄 Обновления»."
        short = (row["candidate_sha"] or "")[:12]
        return f"🚀 Релиз #{row['id']} · {row['status']} {short}\n{row['result']}".strip()

    def decide(self, command: str, request_id: int) -> str:
        if not self.settings.updates_enabled:
            return "Обновления выключены."
        if command == "confirm":
            cursor = self.store.conn.execute(
                "UPDATE release_requests SET status='approved',updated_at=CURRENT_TIMESTAMP "
                "WHERE id=? AND status='awaiting_approval' AND candidate_sha IS NOT NULL",
                (request_id,),
            )
            if cursor.rowcount:
                self._audit("release_approved")
                return f"✅ Релиз #{request_id} одобрен. Отдельная служба выполнит проверку и установку."
            return "Этот релиз больше не ожидает подтверждения. /update_status"
        if command == "cancel":
            cursor = self.store.conn.execute(
                "UPDATE release_requests SET status='cancelled',updated_at=CURRENT_TIMESTAMP "
                "WHERE id=? AND status IN ('check_pending','awaiting_approval')",
                (request_id,),
            )
            if cursor.rowcount:
                self._audit("release_cancelled")
                return "❌ Запрос обновления отменён."
            return "Отмена невозможна: релиз уже обрабатывается или завершён."
        return "Неизвестная команда обновления."

    def preview(self, request_id: int, sha: str, description: str) -> bool:
        if not _SHA.fullmatch(sha):
            raise ValueError("Invalid candidate SHA")
        cursor = self.store.conn.execute(
            "UPDATE release_requests SET candidate_sha=?,status='awaiting_approval',"
            "updated_at=CURRENT_TIMESTAMP WHERE id=? AND status='check_pending'",
            (sha, request_id),
        )
        if not cursor.rowcount:
            return False
        self.store.queue(
            f"release-preview:{request_id}", self.settings.owner_user_id,
            f"🚀 Доступен проверяемый релиз #{request_id}\n"
            f"Коммит: {sha[:12]}\n"
            f"Изменение: {description[:220]}\n\n"
            "Установка начнётся только после твоего подтверждения.",
            markup={"inline_keyboard": [[
                {"text": "🚀 Установить", "callback_data": f"hj:release:confirm:{request_id}"},
                {"text": "❌ Отмена", "callback_data": f"hj:release:cancel:{request_id}"},
            ]]},
        )
        return True

    def finish(self, request_id: int, status: str, detail: str) -> None:
        if status not in {"succeeded", "failed", "up_to_date"}:
            raise ValueError("Invalid final status")
        self.store.conn.execute(
            "UPDATE release_requests SET status=?,result=?,updated_at=CURRENT_TIMESTAMP "
            "WHERE id=? AND status NOT IN ('cancelled','succeeded','failed','up_to_date')",
            (status, detail[:500], request_id),
        )
        self.store.queue(
            f"release-result:{request_id}", self.settings.owner_user_id,
            f"{'✅' if status in {'succeeded','up_to_date'} else '⚠️'} "
            f"Обновление #{request_id}: {detail[:450]}",
        )
