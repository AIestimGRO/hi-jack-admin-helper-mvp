import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from ops_agent.manager import Manager


@pytest.mark.parametrize('overdue_count', [0, 1, 11])
def test_daily_digest_counts_and_orders_only_approved_open_tasks(overdue_count):
    now = datetime(2026, 1, 15, 8, tzinfo=timezone.utc)
    past = '2026-01-15 07:59:59'
    outbox = {}
    settings = SimpleNamespace(
        management_enabled=True, sending_enabled=True,
        owner_user_id=1, routine_chat_ids=(),
    )
    with closing(sqlite3.connect(':memory:')) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute(
            'CREATE TABLE work_items (id INTEGER PRIMARY KEY, status TEXT, '
            'priority TEXT, summary TEXT, source_chat_id INTEGER)'
        )

        def queue(key, chat_id, text, reply_to):
            outbox[key] = (chat_id, text)

        manager = Manager(settings, SimpleNamespace(conn=conn, queue=queue))

        def add_task(task_id, status, priority, due=None):
            conn.execute(
                'INSERT INTO work_items VALUES (?, ?, ?, ?, ?)',
                (task_id, status, priority, f'Synthetic task {task_id}', 2),
            )
            if due is not None:
                conn.execute(
                    'INSERT INTO task_details (item_id, due_at_utc) VALUES (?, ?)',
                    (task_id, due),
                )

        for task_id in range(1, overdue_count + 1):
            add_task(task_id, 'approved', 'low', past)
        add_task(101, 'approved', 'high', '2026-01-15 09:00:00')
        add_task(102, 'approved', 'high', '2026-01-15 08:00:00')
        add_task(103, 'approved', 'high')
        add_task(201, 'pending', 'high', past)
        add_task(202, 'done', 'high', past)
        manager.tick(now)

    chat_id, digest = outbox['routine:daily-digest:2026-01-15']
    assert chat_id == settings.owner_user_id
    lines = digest.splitlines()
    total = overdue_count + 3
    heading = f'Hi, Jack Ops — открытые утверждённые задачи: {total}'
    if overdue_count:
        heading += f' · просрочено: {overdue_count}'
    assert lines[0] == heading
    listed_ids = [int(line.split()[0][1:]) for line in lines if line.startswith('#')]
    expected_ids = list(range(overdue_count, 0, -1)) + [102, 101, 103]
    assert listed_ids == expected_ids[:10]
    assert '/task_proposals' not in digest
    if total > 10:
        assert lines[-1] == f'Показано 10 из {total}.'
