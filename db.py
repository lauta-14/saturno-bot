import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import psycopg2
from psycopg2.extras import RealDictCursor
from dotenv import load_dotenv

load_dotenv()
DATABASE_URL = os.getenv("DATABASE_URL")
TZ = ZoneInfo("America/Argentina/Buenos_Aires")


def today_ar() -> str:
    return datetime.now(TZ).date().isoformat()


def get_conn():
    return psycopg2.connect(DATABASE_URL)


def init_db():
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS tasks (
                    id SERIAL PRIMARY KEY,
                    chat_id BIGINT NOT NULL,
                    title TEXT NOT NULL,
                    category TEXT DEFAULT 'Personal',
                    subject TEXT,
                    due_date TEXT NOT NULL,
                    status TEXT DEFAULT 'pendiente',
                    rolled_over INTEGER DEFAULT 0,
                    remind_at TIMESTAMPTZ,
                    reminded BOOLEAN DEFAULT FALSE,
                    recurrence TEXT
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS daily_checkins (
                    chat_id BIGINT NOT NULL,
                    date TEXT NOT NULL,
                    completed_count INTEGER DEFAULT 0,
                    pending_count INTEGER DEFAULT 0,
                    notes TEXT,
                    PRIMARY KEY (chat_id, date)
                )
            """)


def add_task(
    chat_id: int,
    title: str,
    due_date: str,
    category: str = "Personal",
    subject: str = None,
    remind_at: datetime = None,
    recurrence: str = None,
) -> int:
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO tasks (chat_id, title, category, subject, due_date, remind_at, recurrence)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (chat_id, title, category, subject, due_date, remind_at, recurrence),
            )
            return cur.fetchone()[0]


def get_tasks_for_date(chat_id: int, target_date: str):
    with get_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT * FROM tasks
                WHERE chat_id = %s AND due_date = %s AND status = 'pendiente'
                ORDER BY remind_at NULLS LAST, category, id
                """,
                (chat_id, target_date),
            )
            return cur.fetchall()


def get_all_pending_tasks(chat_id: int):
    with get_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT id, title, category, subject, due_date, remind_at, recurrence
                FROM tasks
                WHERE chat_id = %s AND status = 'pendiente'
                ORDER BY due_date, remind_at NULLS LAST, id
                """,
                (chat_id,),
            )
            return cur.fetchall()


def get_upcoming_tasks(chat_id: int, days: int = 30):
    start_date = today_ar()
    end_date = (datetime.now(TZ).date() + timedelta(days=days)).isoformat()
    with get_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT * FROM tasks
                WHERE chat_id = %s AND status = 'pendiente'
                  AND due_date >= %s AND due_date <= %s
                ORDER BY due_date, remind_at NULLS LAST, id
                """,
                (chat_id, start_date, end_date),
            )
            return cur.fetchall()


def get_task_by_id(task_id: int):
    with get_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT * FROM tasks WHERE id = %s", (task_id,))
            return cur.fetchone()


def get_pending_reminders():
    with get_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT * FROM tasks
                WHERE status = 'pendiente'
                  AND remind_at IS NOT NULL
                  AND reminded = FALSE
                """
            )
            return cur.fetchall()


def mark_reminded(task_id: int):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE tasks SET reminded = TRUE WHERE id = %s", (task_id,))


def reschedule_reminder(task_id: int, next_remind_at: datetime, next_due_date: str):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE tasks
                SET remind_at = %s, due_date = %s, reminded = FALSE
                WHERE id = %s
                """,
                (next_remind_at, next_due_date, task_id),
            )


def rollover_unfinished_tasks(chat_id: int):
    """Pasa al día de hoy todo lo pendiente de días anteriores para un usuario."""
    today = today_ar()
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE tasks
                SET due_date = %s, rolled_over = rolled_over + 1
                WHERE chat_id = %s AND due_date < %s AND status = 'pendiente'
                """,
                (today, chat_id, today),
            )


def complete_task(chat_id: int, task_id: int) -> bool:
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE tasks SET status = 'completada' WHERE id = %s AND chat_id = %s",
                (task_id, chat_id),
            )
            return cur.rowcount > 0


def get_weekly_stats(chat_id: int):
    """Devuelve cantidad de tareas completadas y pendientes en los últimos 7 días."""
    seven_days_ago = (datetime.now(TZ).date() - timedelta(days=7)).isoformat()
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM tasks WHERE chat_id = %s AND status = 'completada' AND due_date >= %s",
                (chat_id, seven_days_ago),
            )
            completed = cur.fetchone()[0]
            cur.execute(
                "SELECT COUNT(*) FROM tasks WHERE chat_id = %s AND status = 'pendiente' AND due_date >= %s",
                (chat_id, seven_days_ago),
            )
            pending = cur.fetchone()[0]
            return completed, pending