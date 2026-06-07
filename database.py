"""SQLite database layer for expense tracker."""

import os
import sqlite3
from datetime import datetime, date
from zoneinfo import ZoneInfo
from contextlib import contextmanager

ATHENS_TZ = ZoneInfo("Europe/Athens")
DB_PATH = os.getenv("DB_PATH", "expenses.db")


class Database:
    def __init__(self, path: str = DB_PATH):
        self.path = path
        self._init_db()

    @contextmanager
    def get_conn(self):
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _init_db(self):
        with self.get_conn() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS expenses (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id     INTEGER NOT NULL,
                    username    TEXT NOT NULL,
                    amount      REAL NOT NULL,
                    description TEXT NOT NULL,
                    category    TEXT NOT NULL DEFAULT 'άλλο',
                    created_at  TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS budgets (
                    category    TEXT PRIMARY KEY,
                    amount      REAL NOT NULL,
                    start_date  TEXT,
                    end_date    TEXT,
                    is_daily    INTEGER NOT NULL DEFAULT 0
                );

                CREATE INDEX IF NOT EXISTS idx_expenses_date
                    ON expenses(created_at);
            """)
            # Migrate existing DB: add new columns if they don't exist
            for sql in [
                "ALTER TABLE budgets ADD COLUMN start_date TEXT",
                "ALTER TABLE budgets ADD COLUMN end_date TEXT",
                "ALTER TABLE budgets ADD COLUMN is_daily INTEGER NOT NULL DEFAULT 0",
            ]:
                try:
                    conn.execute(sql)
                except Exception:
                    pass

    def _now(self) -> str:
        return datetime.now(ATHENS_TZ).strftime("%Y-%m-%d %H:%M:%S")

    def _today(self) -> str:
        return datetime.now(ATHENS_TZ).strftime("%Y-%m-%d")

    def _month_start(self) -> str:
        now = datetime.now(ATHENS_TZ)
        return f"{now.year}-{now.month:02d}-01"

    def _week_start(self) -> str:
        now = datetime.now(ATHENS_TZ)
        start = now - __import__('datetime').timedelta(days=now.weekday())
        return start.strftime("%Y-%m-%d")

    # ── Expenses ──────────────────────────────────────────

    def add_expense(self, user_id: int, username: str, amount: float,
                    description: str, category: str) -> int:
        with self.get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO expenses (user_id, username, amount, description, category, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (user_id, username, amount, description, category, self._now())
            )
            return cur.lastrowid

    def delete_expense(self, expense_id: int):
        with self.get_conn() as conn:
            conn.execute("DELETE FROM expenses WHERE id = ?", (expense_id,))

    def update_expense(self, expense_id: int, amount: float = None,
                       description: str = None, category: str = None):
        fields, vals = [], []
        if amount is not None:
            fields.append("amount = ?")
            vals.append(amount)
        if description is not None:
            fields.append("description = ?")
            vals.append(description)
        if category is not None:
            fields.append("category = ?")
            vals.append(category)
        if not fields:
            return
        vals.append(expense_id)
        with self.get_conn() as conn:
            conn.execute(f"UPDATE expenses SET {', '.join(fields)} WHERE id = ?", vals)

    def get_expense_by_id(self, expense_id: int) -> dict | None:
        with self.get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM expenses WHERE id = ?", (expense_id,)
            ).fetchone()
            return dict(row) if row else None

    def get_last_expense(self, user_id: int) -> dict | None:
        with self.get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM expenses WHERE user_id = ? ORDER BY id DESC LIMIT 1",
                (user_id,)
            ).fetchone()
            return dict(row) if row else None

    def get_today_expenses(self) -> list[dict]:
        with self.get_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM expenses WHERE date(created_at) = ? ORDER BY created_at",
                (self._today(),)
            ).fetchall()
            return [dict(r) for r in rows]

    def get_today_total(self) -> float:
        with self.get_conn() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(amount), 0) as total FROM expenses WHERE date(created_at) = ?",
                (self._today(),)
            ).fetchone()
            return row['total']

    def get_month_total(self) -> float:
        with self.get_conn() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(amount), 0) as total FROM expenses WHERE date(created_at) >= ?",
                (self._month_start(),)
            ).fetchone()
            return row['total']

    def get_month_category_total(self, category: str) -> float:
        with self.get_conn() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(amount), 0) as total FROM expenses "
                "WHERE date(created_at) >= ? AND category = ?",
                (self._month_start(), category)
            ).fetchone()
            return row['total']

    def get_period_total(self, start_date: str, end_date: str = None) -> float:
        end = end_date or self._today()
        with self.get_conn() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(amount), 0) as total FROM expenses "
                "WHERE date(created_at) >= ? AND date(created_at) <= ?",
                (start_date, end)
            ).fetchone()
            return row['total']

    def get_period_category_total(self, category: str, start_date: str, end_date: str = None) -> float:
        end = end_date or self._today()
        with self.get_conn() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(amount), 0) as total FROM expenses "
                "WHERE date(created_at) >= ? AND date(created_at) <= ? AND category = ?",
                (start_date, end, category)
            ).fetchone()
            return row['total']

    def get_month_by_category(self) -> list[dict]:
        with self.get_conn() as conn:
            rows = conn.execute(
                "SELECT category, SUM(amount) as total FROM expenses "
                "WHERE date(created_at) >= ? GROUP BY category ORDER BY total DESC",
                (self._month_start(),)
            ).fetchall()
            return [dict(r) for r in rows]

    def get_month_by_person(self) -> list[dict]:
        with self.get_conn() as conn:
            rows = conn.execute(
                "SELECT username, SUM(amount) as total FROM expenses "
                "WHERE date(created_at) >= ? GROUP BY username ORDER BY total DESC",
                (self._month_start(),)
            ).fetchall()
            return [dict(r) for r in rows]

    def get_week_summary(self) -> list[dict]:
        with self.get_conn() as conn:
            rows = conn.execute("""
                SELECT
                    strftime('%d/%m', created_at) as day,
                    SUM(amount) as total
                FROM expenses
                WHERE date(created_at) >= date('now', '-6 days')
                GROUP BY date(created_at)
                ORDER BY date(created_at)
            """).fetchall()
            return [dict(r) for r in rows]

    def get_week_by_category(self) -> list[dict]:
        with self.get_conn() as conn:
            rows = conn.execute("""
                SELECT category, SUM(amount) as total
                FROM expenses
                WHERE date(created_at) >= date('now', '-6 days')
                GROUP BY category
                ORDER BY total DESC
            """).fetchall()
            return [dict(r) for r in rows]

    # ── Budgets ───────────────────────────────────────────

    def set_budget(self, category: str, amount: float,
                   start_date: str = None, end_date: str = None, is_daily: bool = False):
        with self.get_conn() as conn:
            conn.execute(
                "INSERT INTO budgets (category, amount, start_date, end_date, is_daily) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(category) DO UPDATE SET amount=excluded.amount, "
                "start_date=excluded.start_date, end_date=excluded.end_date, is_daily=excluded.is_daily",
                (category, amount, start_date, end_date, 1 if is_daily else 0)
            )

    def get_budget(self, category: str) -> float | None:
        row = self.get_budget_full(category)
        return row['amount'] if row else None

    def get_budget_full(self, category: str) -> dict | None:
        with self.get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM budgets WHERE category = ?", (category,)
            ).fetchone()
            return dict(row) if row else None
