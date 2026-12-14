import sqlite3
from datetime import datetime, timezone
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
DATABASE_FILE = BASE_DIR / "college_lab.db"


def get_connection():
    connection = sqlite3.connect(DATABASE_FILE)
    connection.row_factory = sqlite3.Row
    return connection


def init_database():

    connection = get_connection()
    cursor = connection.cursor()

    # ============================================================
    # PCs
    # ============================================================

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS pcs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            lab_name TEXT NOT NULL,
            pc_number TEXT NOT NULL,
            device_id TEXT NOT NULL UNIQUE,
            hostname TEXT,
            status TEXT DEFAULT 'OFFLINE',
            last_heartbeat TEXT,
            agent_version TEXT,
            approved INTEGER DEFAULT 0,
            created_at TEXT NOT NULL
        )
    """)

    # ============================================================
    # USERS
    # ============================================================

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            telegram_id TEXT NOT NULL UNIQUE,
            name TEXT,
            username TEXT,
            role TEXT NOT NULL DEFAULT 'FACULTY',
            assigned_lab TEXT,
            active INTEGER DEFAULT 1,
            created_at TEXT NOT NULL
        )
    """)

    # ============================================================
    # ALERTS
    # ============================================================

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id TEXT NOT NULL,
            alert_type TEXT NOT NULL,
            title TEXT NOT NULL,
            message TEXT NOT NULL,
            severity TEXT DEFAULT 'WARNING',
            status TEXT DEFAULT 'NEW',
            target_pid INTEGER,
            target_process TEXT,
            created_at TEXT NOT NULL
        )
    """)

    # ============================================================
    # SETTINGS
    # ============================================================

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS commands (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id TEXT NOT NULL,
            alert_id INTEGER,
            action TEXT NOT NULL,
            pid INTEGER NOT NULL,
            process TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'PENDING',
            result TEXT,
            created_at TEXT NOT NULL,
            completed_at TEXT
        )
    """)

    for column, definition in (
        ("target_pid", "INTEGER"),
        ("target_process", "TEXT"),
    ):
        try:
            cursor.execute(
                f"ALTER TABLE alerts ADD COLUMN {column} {definition}"
            )
        except sqlite3.OperationalError:
            pass

    try:
        cursor.execute(
            "ALTER TABLE commands ADD COLUMN alert_id INTEGER"
        )
    except sqlite3.OperationalError:
        pass

    # AI restriction default = ENABLED
    cursor.execute("""
        INSERT OR IGNORE INTO settings (key, value)
        VALUES ('ai_restriction', '1')
    """)

    connection.commit()
    connection.close()


# ============================================================
# SETTINGS
# ============================================================

def get_setting(key: str, default=None):

    connection = get_connection()
    cursor = connection.cursor()

    cursor.execute("""
        SELECT value
        FROM settings
        WHERE key = ?
    """, (key,))

    row = cursor.fetchone()

    connection.close()

    if not row:
        return default

    return row["value"]


def set_setting(key: str, value: str):

    connection = get_connection()
    cursor = connection.cursor()

    cursor.execute("""
        INSERT INTO settings (key, value)
        VALUES (?, ?)
        ON CONFLICT(key)
        DO UPDATE SET value = excluded.value
    """, (key, value))

    connection.commit()
    connection.close()


def is_ai_restriction_enabled():

    value = get_setting("ai_restriction", "1")

    return value == "1"


# ============================================================
# DELETE ALERT HISTORY
# ============================================================

def delete_all_alerts():

    connection = get_connection()
    cursor = connection.cursor()

    cursor.execute("DELETE FROM alerts")

    deleted_count = cursor.rowcount

    connection.commit()
    connection.close()

    return deleted_count


def delete_alerts_for_lab(lab_name: str):

    connection = get_connection()
    cursor = connection.cursor()

    cursor.execute("""
        DELETE FROM alerts
        WHERE device_id IN (
            SELECT device_id
            FROM pcs
            WHERE lab_name = ?
        )
    """, (lab_name,))

    deleted_count = cursor.rowcount

    connection.commit()
    connection.close()

    return deleted_count


# ============================================================
# COMMANDS
# ============================================================

def create_command(
    device_id: str,
    action: str,
    pid: int,
    process: str,
    alert_id: int | None = None,
):
    connection = get_connection()
    cursor = connection.cursor()
    now = datetime.now(timezone.utc).isoformat()

    # A command is idempotent while it is being delivered.  This prevents
    # repeated Telegram taps from queueing multiple kills for one alert.
    cursor.execute("""
        SELECT id, device_id, alert_id, action, pid, process, status
        FROM commands
        WHERE device_id = ? AND alert_id IS ? AND action = ? AND pid = ?
          AND process = ? AND status IN ('PENDING', 'RUNNING')
        ORDER BY id DESC LIMIT 1
    """, (device_id, alert_id, action, pid, process))
    existing = cursor.fetchone()
    if existing:
        connection.close()
        return dict(existing)

    cursor.execute("""
        INSERT INTO commands (
            device_id, alert_id, action, pid, process, status, created_at
        )
        VALUES (?, ?, ?, ?, ?, 'PENDING', ?)
    """, (device_id, alert_id, action, pid, process, now))

    command_id = cursor.lastrowid
    connection.commit()
    connection.close()
    return {"id": command_id, "status": "PENDING"}


def get_pending_commands(device_id: str):
    connection = get_connection()
    cursor = connection.cursor()
    cursor.execute("""
        SELECT id, device_id, alert_id, action, pid, process, status, created_at
        FROM commands
        WHERE device_id = ? AND status = 'PENDING'
        ORDER BY id ASC
    """, (device_id,))
    commands = [dict(row) for row in cursor.fetchall()]
    connection.close()
    return commands


def complete_command(command_id: int, success: bool, message: str | None):
    connection = get_connection()
    cursor = connection.cursor()
    now = datetime.now(timezone.utc).isoformat()
    status = "SUCCESS" if success else "FAILED"

    cursor.execute("""
        UPDATE commands
        SET status = ?, result = ?, completed_at = ?
        WHERE id = ? AND status = 'PENDING'
    """, (status, message, now, command_id))
    updated = cursor.rowcount
    if updated:
        cursor.execute("""
            UPDATE alerts
            SET status = ?
            WHERE id = (
                SELECT alert_id
                FROM commands
                WHERE id = ?
            )
        """, ("CLOSED" if success else "COMMAND_FAILED", command_id))
    connection.commit()
    connection.close()
    return updated > 0


def get_command(command_id: int):
    connection = get_connection()
    row = connection.execute(
        """SELECT id, device_id, alert_id, action, pid, process, status,
                  result, created_at, completed_at
           FROM commands WHERE id = ?""",
        (command_id,),
    ).fetchone()
    connection.close()
    return dict(row) if row else None