import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path

from config import DB_PATH, SEASON_START

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id    INTEGER PRIMARY KEY,
    username   TEXT,
    first_name TEXT,
    first_seen TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS video_notes (
    message_id INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    sent_at    TEXT    NOT NULL,
    local_date TEXT    NOT NULL,
    PRIMARY KEY (message_id, user_id)
);

CREATE INDEX IF NOT EXISTS idx_notes_user_date
    ON video_notes(user_id, local_date);

CREATE TABLE IF NOT EXISTS streaks (
    user_id              INTEGER PRIMARY KEY,
    current_streak       INTEGER NOT NULL DEFAULT 0,
    best_streak          INTEGER NOT NULL DEFAULT 0,
    last_passed_date     TEXT,
    skip_used_month      TEXT,
    activity_streak      INTEGER NOT NULL DEFAULT 0,
    best_activity_streak INTEGER NOT NULL DEFAULT 0,
    last_active_date     TEXT,
    freeze_banked        INTEGER NOT NULL DEFAULT 0
);

-- Персональные часовые пояса, хранимые периодами: строка значит «с даты
-- since у участника действует пояс tz». Периодами, а не одним значением,
-- потому что люди переезжают: кружок июля надо считать по старому поясу,
-- иначе смена пояса переписывает прошлое.
CREATE TABLE IF NOT EXISTS user_timezones (
    user_id INTEGER NOT NULL,
    since   TEXT    NOT NULL,
    tz      TEXT    NOT NULL,
    PRIMARY KEY (user_id, since)
);

-- Паузы серии: болезнь, травма. Дни внутри паузы не оцениваются вовсе —
-- ни зачёт, ни пропуск, — поэтому серия не растёт и не рвётся. Границы
-- включительные. Отдельно от заморозок: те расходуются по штуке за день и
-- зарабатываются, а пауза — заявленное исключение с бюджетом.
CREATE TABLE IF NOT EXISTS streak_pauses (
    user_id INTEGER NOT NULL,
    start   TEXT    NOT NULL,
    until   TEXT    NOT NULL,
    reason  TEXT,
    created TEXT    NOT NULL,
    PRIMARY KEY (user_id, start)
);

CREATE TABLE IF NOT EXISTS claude_usage (
    day           TEXT    NOT NULL,
    user_id       INTEGER NOT NULL,
    input_tokens  INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    cost_usd      REAL    NOT NULL,
    created       TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS used_quotes (
    bucket TEXT NOT NULL,
    quote  TEXT NOT NULL,
    PRIMARY KEY (bucket, quote)
);
"""


def init_db() -> None:
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    with connect() as conn:
        conn.executescript(SCHEMA)
        # In-place миграция схемы для БД, созданных ранними версиями.
        # ALTER TABLE ... ADD COLUMN на SQLite мгновенный и не блокирует.
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(streaks)").fetchall()}
        for name, decl in (
            ("skip_used_month", "TEXT"),
            ("activity_streak", "INTEGER NOT NULL DEFAULT 0"),
            ("best_activity_streak", "INTEGER NOT NULL DEFAULT 0"),
            ("last_active_date", "TEXT"),
            ("freeze_banked", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if name not in cols:
                # name и decl — константы из кортежа выше, не пользовательский ввод.
                conn.execute(f"ALTER TABLE streaks ADD COLUMN {name} {decl}")


@contextmanager
def connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def upsert_user(
    user_id: int,
    username: str | None,
    first_name: str | None,
    *,
    update_first_name: bool = True,
) -> None:
    """Insert or refresh a user row.

    With `update_first_name=False`, leave first_name untouched for existing
    users — used by the Telethon backfill, where `first_name` is the caller's
    contact label, not the user's real profile name.
    """
    with connect() as conn:
        if update_first_name:
            conn.execute(
                """
                INSERT INTO users (user_id, username, first_name, first_seen)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    username = excluded.username,
                    first_name = excluded.first_name
                """,
                (user_id, username, first_name, datetime.utcnow().isoformat()),
            )
        else:
            conn.execute(
                """
                INSERT INTO users (user_id, username, first_name, first_seen)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    username = excluded.username
                """,
                (user_id, username, first_name, datetime.utcnow().isoformat()),
            )


def record_video_note(
    message_id: int, user_id: int, sent_at: datetime, local_date: date
) -> bool:
    """Returns True if inserted, False if already existed."""
    with connect() as conn:
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO video_notes (message_id, user_id, sent_at, local_date)
            VALUES (?, ?, ?, ?)
            """,
            (message_id, user_id, sent_at.isoformat(), local_date.isoformat()),
        )
        return cur.rowcount > 0


def count_for_day(user_id: int, day: date) -> int:
    with connect() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM video_notes WHERE user_id = ? AND local_date = ?",
            (user_id, day.isoformat()),
        ).fetchone()
        return row["c"]


def counts_for_day(day: date) -> list[sqlite3.Row]:
    with connect() as conn:
        return conn.execute(
            """
            SELECT u.user_id, u.username, u.first_name, COUNT(v.message_id) AS count
            FROM users u
            LEFT JOIN video_notes v
                ON v.user_id = u.user_id AND v.local_date = ?
            GROUP BY u.user_id
            ORDER BY count DESC
            """,
            (day.isoformat(),),
        ).fetchall()


def total_for_user(user_id: int) -> int:
    with connect() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM video_notes WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        return row["c"]


def get_streak(user_id: int) -> sqlite3.Row | None:
    with connect() as conn:
        return conn.execute(
            "SELECT * FROM streaks WHERE user_id = ?", (user_id,)
        ).fetchone()


def counts_by_day(user_id: int) -> dict[date, int]:
    """Подневные счётчики одного участника за текущий сезон."""
    with connect() as conn:
        rows = conn.execute(
            "SELECT local_date, COUNT(*) AS c FROM video_notes"
            " WHERE user_id = ? AND local_date >= ?"
            " GROUP BY local_date",
            (user_id, SEASON_START.isoformat()),
        ).fetchall()
    return {date.fromisoformat(r["local_date"]): r["c"] for r in rows}


def counts_by_day_all() -> dict[int, dict[date, int]]:
    """То же для всех сразу — один запрос вместо запроса на участника."""
    with connect() as conn:
        rows = conn.execute(
            "SELECT user_id, local_date, COUNT(*) AS c FROM video_notes"
            " WHERE local_date >= ?"
            " GROUP BY user_id, local_date",
            (SEASON_START.isoformat(),),
        ).fetchall()
    out: dict[int, dict[date, int]] = {}
    for r in rows:
        out.setdefault(r["user_id"], {})[date.fromisoformat(r["local_date"])] = r["c"]
    return out


def save_state(user_id: int, st) -> None:
    """Сохранить посчитанное состояние. `st` — streak_rules.StreakState.

    Таблица здесь — кэш для быстрых чтений (/top, сводка). Источник правды —
    video_notes: состояние всегда можно пересобрать реплеем.
    """
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO streaks (user_id, current_streak, best_streak,
                                 last_passed_date, skip_used_month,
                                 activity_streak, best_activity_streak,
                                 last_active_date, freeze_banked)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                current_streak = excluded.current_streak,
                best_streak = excluded.best_streak,
                last_passed_date = excluded.last_passed_date,
                skip_used_month = excluded.skip_used_month,
                activity_streak = excluded.activity_streak,
                best_activity_streak = excluded.best_activity_streak,
                last_active_date = excluded.last_active_date,
                freeze_banked = excluded.freeze_banked
            """,
            (
                user_id,
                st.current,
                st.best,
                st.last_passed.isoformat() if st.last_passed else None,
                st.amnesty_month,
                st.activity_current,
                st.activity_best,
                st.last_active.isoformat() if st.last_active else None,
                st.freeze_banked,
            ),
        )


def timezone_rows() -> list[sqlite3.Row]:
    """Все периоды поясов, от ранних к поздним."""
    with connect() as conn:
        return conn.execute(
            "SELECT user_id, since, tz FROM user_timezones ORDER BY user_id, since"
        ).fetchall()


def set_timezone_row(user_id: int, since: date, tz_name: str) -> None:
    """Записать период. Повторная запись на ту же дату перетирает пояс."""
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO user_timezones (user_id, since, tz) VALUES (?, ?, ?)
            ON CONFLICT(user_id, since) DO UPDATE SET tz = excluded.tz
            """,
            (user_id, since.isoformat(), tz_name),
        )


def notes_for_user(user_id: int) -> list[sqlite3.Row]:
    with connect() as conn:
        return conn.execute(
            "SELECT message_id, sent_at, local_date FROM video_notes WHERE user_id = ?",
            (user_id,),
        ).fetchall()


def set_note_local_date(message_id: int, user_id: int, local_date: date) -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE video_notes SET local_date = ? WHERE message_id = ? AND user_id = ?",
            (local_date.isoformat(), message_id, user_id),
        )


def add_pause(user_id: int, start: date, until: date, reason: str | None) -> None:
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO streak_pauses (user_id, start, until, reason, created)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(user_id, start) DO UPDATE SET
                until = excluded.until,
                reason = excluded.reason
            """,
            (user_id, start.isoformat(), until.isoformat(), reason,
             datetime.utcnow().isoformat()),
        )


def pauses_for_user(user_id: int) -> list[sqlite3.Row]:
    with connect() as conn:
        return conn.execute(
            "SELECT start, until, reason FROM streak_pauses"
            " WHERE user_id = ? ORDER BY start",
            (user_id,),
        ).fetchall()


def pauses_all() -> dict[int, list[tuple[date, date]]]:
    """Границы пауз по участникам — для реплея, без причин."""
    out: dict[int, list[tuple[date, date]]] = {}
    with connect() as conn:
        for r in conn.execute("SELECT user_id, start, until FROM streak_pauses"):
            out.setdefault(r["user_id"], []).append(
                (date.fromisoformat(r["start"]), date.fromisoformat(r["until"]))
            )
    return out


def shorten_pause(user_id: int, start: date, until: date) -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE streak_pauses SET until = ? WHERE user_id = ? AND start = ?",
            (until.isoformat(), user_id, start.isoformat()),
        )


def all_users() -> list[sqlite3.Row]:
    with connect() as conn:
        return conn.execute("SELECT * FROM users").fetchall()


def get_used_quotes(bucket: str) -> set[str]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT quote FROM used_quotes WHERE bucket = ?", (bucket,)
        ).fetchall()
        return {r["quote"] for r in rows}


def mark_quote_used(bucket: str, quote: str) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO used_quotes (bucket, quote) VALUES (?, ?)",
            (bucket, quote),
        )


def clear_used_quotes(bucket: str) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM used_quotes WHERE bucket = ?", (bucket,))


def counts_between(user_id: int, start: date, end: date) -> dict[date, int]:
    """Подневные счётчики участника за отрезок [start, end], включая края."""
    with connect() as conn:
        rows = conn.execute(
            "SELECT local_date, COUNT(*) AS c FROM video_notes"
            " WHERE user_id = ? AND local_date BETWEEN ? AND ?"
            " GROUP BY local_date",
            (user_id, start.isoformat(), end.isoformat()),
        ).fetchall()
    return {date.fromisoformat(r["local_date"]): r["c"] for r in rows}


def record_claude_usage(
    day: date, user_id: int, input_tokens: int, output_tokens: int, cost_usd: float
) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO claude_usage"
            " (day, user_id, input_tokens, output_tokens, cost_usd, created)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                day.isoformat(),
                user_id,
                input_tokens,
                output_tokens,
                cost_usd,
                datetime.now(timezone.utc).isoformat(),
            ),
        )


def claude_spent(day: date) -> float:
    """Сколько $ ушло на Claude за день — по всему чату."""
    with connect() as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(cost_usd), 0) AS s FROM claude_usage WHERE day = ?",
            (day.isoformat(),),
        ).fetchone()
        return row["s"]


def claude_requests(day: date, user_id: int) -> int:
    """Сколько вопросов человек задал Claude за день."""
    with connect() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM claude_usage WHERE day = ? AND user_id = ?",
            (day.isoformat(), user_id),
        ).fetchone()
        return row["c"]
