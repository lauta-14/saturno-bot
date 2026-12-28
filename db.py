import os
from datetime import date, timedelta
import psycopg2
from psycopg2.extras import RealDictCursor
from dotenv import load_dotenv

load_dotenv()
DATABASE_URL = os.getenv("DATABASE_URL")

def get_conn():
    return psycopg2.connect(DATABASE_URL)

def init_db():
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS tasks (
                    id SERIAL PRIMARY KEY,
                    title TEXT NOT NULL,
                    category TEXT DEFAULT 'Personal',
                    subject TEXT,
                    due_date TEXT NOT NULL,
                    status TEXT DEFAULT 'pendiente',
                    rolled_over INTEGER DEFAULT 0
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS daily_checkins (
                    date TEXT PRIMARY KEY,
                    completed_count INTEGER DEFAULT 0,
                    pending_count INTEGER DEFAULT 0,
                    notes TEXT
                )
            """)

def add_task(title: str, due_date: str, category: str = "Personal", subject: str = None):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO tasks (title, category, subject, due_date) VALUES (%s, %s, %s, %s)",
                (title, category, subject, due_date),
            )

def get_tasks_for_date(target_date: str):
    with get_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT * FROM tasks WHERE due_date = %s AND status = 'pendiente' ORDER BY category, id",
                (target_date,),
            )
            return cur.fetchall()

def rollover_unfinished_tasks():
    """Pasa al día de hoy todo lo pendiente de días anteriores."""
    today = date.today().isoformat()
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE tasks
                SET due_date = %s, rolled_over = rolled_over + 1
                WHERE due_date < %s AND status = 'pendiente'
                """,
                (today, today),
            )

def complete_task(task_id: int):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("UPDATE tasks SET status = 'completada' WHERE id = %s", (task_id,))

def get_weekly_stats():
    """Devuelve cantidad de tareas completadas y pendientes en los últimos 7 días."""
    seven_days_ago = (date.today() - timedelta(days=7)).isoformat()
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM tasks WHERE status = 'completada' AND due_date >= %s",
                (seven_days_ago,),
            )
            completed = cur.fetchone()[0]
            cur.execute(
                "SELECT COUNT(*) FROM tasks WHERE status = 'pendiente' AND due_date >= %s",
                (seven_days_ago,),
            )
            pending = cur.fetchone()[0]
            return completed, pending