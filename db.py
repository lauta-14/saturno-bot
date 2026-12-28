import sqlite3
from datetime import date

DB_PATH = "asistente.db"

def init_db():
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                category TEXT DEFAULT 'Personal',
                subject TEXT,
                due_date TEXT NOT NULL,
                status TEXT DEFAULT 'pendiente',
                rolled_over INTEGER DEFAULT 0
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS daily_checkins (
                date TEXT PRIMARY KEY,
                completed_count INTEGER DEFAULT 0,
                pending_count INTEGER DEFAULT 0,
                notes TEXT
            )
        """)

def add_task(title: str, due_date: str, category: str = "Personal", subject: str = None):
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            "INSERT INTO tasks (title, category, subject, due_date) VALUES (?, ?, ?, ?)",
            (title, category, subject, due_date),
        )

def get_tasks_for_date(target_date: str):
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute(
            "SELECT * FROM tasks WHERE due_date = ? AND status = 'pendiente' ORDER BY category, id",
            (target_date,),
        ).fetchall()

def rollover_unfinished_tasks():
    """Pasa al día de hoy todo lo pendiente de días anteriores."""
    today = date.today().isoformat()
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """
            UPDATE tasks
            SET due_date = ?, rolled_over = rolled_over + 1
            WHERE due_date < ? AND status = 'pendiente'
            """,
            (today, today),
        )

def complete_task(task_id: int):
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("UPDATE tasks SET status = 'completada' WHERE id = ?", (task_id,))

def get_weekly_stats():
    """Devuelve cantidad de tareas completadas y pendientes en los últimos 7 días."""
    with sqlite3.connect(DB_PATH) as conn:
        completed = conn.execute(
            "SELECT COUNT(*) FROM tasks WHERE status = 'completada' AND due_date >= date('now', '-7 days')"
        ).fetchone()[0]
        pending = conn.execute(
            "SELECT COUNT(*) FROM tasks WHERE status = 'pendiente' AND due_date >= date('now', '-7 days')"
        ).fetchone()[0]
        return completed, pending