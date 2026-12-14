import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI, Header, HTTPException
from alerts import create_alert, get_alerts
from config import SERVER_API_KEY
from config import HEARTBEAT_TIMEOUT

from database import (
    get_connection,
    init_database,
    set_setting,
    is_ai_restriction_enabled,
    delete_all_alerts,
    delete_alerts_for_lab
)

from models import (
    PCRegisterRequest,
    HeartbeatRequest,
    UserCreateRequest,
    CommandCreateRequest,
    CommandResultRequest
)
from models import GAME_PROCESSES, BROWSER_PROCESSES


# ============================================================
# STARTUP
# ============================================================

@asynccontextmanager
async def lifespan(_app: FastAPI):
    del _app
    init_database()
    task = asyncio.create_task(_mark_stale_pcs())
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def _mark_stale_pcs():
    while True:
        await asyncio.to_thread(mark_stale_pcs)
        await asyncio.sleep(max(1, min(HEARTBEAT_TIMEOUT, 15)))


def mark_stale_pcs():
    cutoff = datetime.now(timezone.utc).timestamp() - HEARTBEAT_TIMEOUT
    connection = get_connection()
    rows = connection.execute(
        "SELECT device_id, last_heartbeat FROM pcs "
        "WHERE status = 'ONLINE' AND last_heartbeat IS NOT NULL"
    ).fetchall()
    stale = []
    for row in rows:
        try:
            heartbeat_time = datetime.fromisoformat(
                row["last_heartbeat"].replace("Z", "+00:00")
            ).timestamp()
        except (TypeError, ValueError):
            heartbeat_time = 0
        if heartbeat_time < cutoff:
            stale.append(row["device_id"])
    if stale:
        connection.executemany(
            "UPDATE pcs SET status = 'OFFLINE' WHERE device_id = ?",
            [(device_id,) for device_id in stale],
        )
        connection.commit()
    connection.close()
    return len(stale)


app = FastAPI(
    title="College Lab Monitoring Server",
    version="1.0.0",
    lifespan=lifespan
)


# ============================================================
# API KEY VERIFICATION
# ============================================================

def verify_api_key(api_key: str):
    if api_key != SERVER_API_KEY:
        raise HTTPException(
            status_code=401,
            detail="Invalid API key"
        )


def command_device_exists(device_id: str):
    connection = get_connection()
    row = connection.execute(
        "SELECT id FROM pcs WHERE device_id = ?", (device_id,)
    ).fetchone()
    connection.close()
    return row is not None


# ============================================================
# COMMANDS
# ============================================================

@app.post("/api/commands")
def create_command_api(
    data: CommandCreateRequest,
    x_api_key: str = Header(...)
):
    verify_api_key(x_api_key)
    if not command_device_exists(data.device_id):
        raise HTTPException(status_code=404, detail="PC is not registered")

    from database import create_command
    connection = get_connection()
    pc = connection.execute(
        "SELECT device_id FROM pcs WHERE device_id = ?", (data.device_id,)
    ).fetchone()
    if data.alert_id is not None:
        alert = connection.execute(
            """SELECT device_id, alert_type, status, target_pid, target_process
               FROM alerts WHERE id = ?""", (data.alert_id,)
        ).fetchone()
        if not alert:
            connection.close()
            raise HTTPException(status_code=404, detail="Alert not found")
        if alert["device_id"] != pc["device_id"]:
            connection.close()
            raise HTTPException(status_code=409, detail="Alert/device mismatch")
        expected_type = (
            "GAME_DETECTED" if data.action == "CLOSE_GAME"
            else "RESTRICTED_WEBSITE"
        )
        if alert["alert_type"] != expected_type:
            connection.close()
            raise HTTPException(status_code=409, detail="Action/alert mismatch")
        if alert["target_pid"] != data.pid or (
            alert["target_process"] or "").lower() != data.process:
            connection.close()
            raise HTTPException(status_code=409, detail="PID/process mismatch")
        if alert["status"] not in {"NEW", "COMMAND_FAILED"}:
            connection.close()
            raise HTTPException(status_code=409, detail="Alert is already handled")
    connection.close()
    assert data.process is not None
    command = create_command(
        data.device_id,
        data.action,
        data.pid,
        data.process,
        data.alert_id
    )
    return {"success": True, "command_id": command["id"],
            "status": command.get("status", "PENDING"),
            "duplicate": command.get("status") != "PENDING"}


@app.get("/api/commands/pending/{device_id}")
def pending_commands(
    device_id: str,
    x_api_key: str = Header(...)
):
    verify_api_key(x_api_key)
    if not command_device_exists(device_id):
        raise HTTPException(status_code=404, detail="PC is not registered")

    from database import get_pending_commands
    commands = get_pending_commands(device_id)
    return {"success": True, "commands": commands}


@app.post("/api/commands/{command_id}/result")
def command_result(
    command_id: int,
    data: CommandResultRequest,
    x_api_key: str = Header(...)
):
    verify_api_key(x_api_key)
    from database import complete_command
    if not complete_command(command_id, data.success, data.message):
        raise HTTPException(status_code=404, detail="Pending command not found")
    return {"success": True, "command_id": command_id}


@app.get("/api/commands/{command_id}")
def command_status(command_id: int, x_api_key: str = Header(...)):
    verify_api_key(x_api_key)
    from database import get_command
    command = get_command(command_id)
    if not command:
        raise HTTPException(status_code=404, detail="Command not found")
    return {"success": True, "command": command}


# ============================================================
# HOME
# ============================================================

@app.get("/")
def home():
    return {
        "message": "College Lab Monitoring Server is running"
    }


# ============================================================
# HEALTH CHECK
# ============================================================

@app.get("/health")
def health():
    return {
        "status": "ok"
    }


# ============================================================
# PC REGISTRATION
# ============================================================

@app.post("/api/pcs/register")
def register_pc(
    data: PCRegisterRequest,
    x_api_key: str = Header(...)
):
    verify_api_key(x_api_key)

    now = datetime.now(timezone.utc).isoformat()

    connection = get_connection()
    cursor = connection.cursor()

    cursor.execute("""
        SELECT id
        FROM pcs
        WHERE device_id = ?
    """, (data.device_id,))

    existing_pc = cursor.fetchone()

    if existing_pc:

        cursor.execute("""
            UPDATE pcs
            SET
                lab_name = ?,
                pc_number = ?,
                hostname = ?,
                agent_version = ?,
                status = 'ONLINE',
                last_heartbeat = ?
            WHERE device_id = ?
        """, (
            data.lab_name,
            data.pc_number,
            data.hostname,
            data.agent_version,
            now,
            data.device_id
        ))

        connection.commit()
        connection.close()

        return {
            "success": True,
            "message": "PC already registered",
            "device_id": data.device_id
        }

    cursor.execute("""
        INSERT INTO pcs (
            lab_name,
            pc_number,
            device_id,
            hostname,
            status,
            last_heartbeat,
            agent_version,
            approved,
            created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        data.lab_name,
        data.pc_number,
        data.device_id,
        data.hostname,
        "ONLINE",
        now,
        data.agent_version,
        1,
        now
    ))

    connection.commit()
    connection.close()

    return {
        "success": True,
        "message": "PC registered successfully",
        "device_id": data.device_id
    }


# ============================================================
# PC HEARTBEAT
# ============================================================

@app.post("/api/pcs/heartbeat")
def heartbeat(
    data: HeartbeatRequest,
    x_api_key: str = Header(...)
):
    verify_api_key(x_api_key)

    now = datetime.now(timezone.utc).isoformat()

    connection = get_connection()
    cursor = connection.cursor()

    cursor.execute("""
        SELECT id
        FROM pcs
        WHERE device_id = ?
    """, (data.device_id,))

    pc = cursor.fetchone()

    if not pc:
        connection.close()

        raise HTTPException(
            status_code=404,
            detail="PC is not registered"
        )

    cursor.execute("""
        UPDATE pcs
        SET
            status = 'ONLINE',
            last_heartbeat = ?
        WHERE device_id = ?
    """, (
        now,
        data.device_id
    ))

    connection.commit()
    connection.close()

    return {
        "success": True,
        "status": "ONLINE",
        "time": now
    }


# ============================================================
# GET ALL PCs
# ============================================================

@app.get("/api/pcs")
def get_all_pcs(
    x_api_key: str = Header(...)
):
    verify_api_key(x_api_key)

    connection = get_connection()
    cursor = connection.cursor()

    cursor.execute("""
        SELECT
            id,
            lab_name,
            pc_number,
            device_id,
            hostname,
            status,
            last_heartbeat,
            agent_version,
            approved
        FROM pcs
        ORDER BY lab_name, pc_number
    """)

    pcs = [dict(row) for row in cursor.fetchall()]

    connection.close()

    return {
        "count": len(pcs),
        "pcs": pcs
    }


# ============================================================
# CREATE USER
# ============================================================

@app.post("/api/users")
def create_user(
    data: UserCreateRequest,
    x_api_key: str = Header(...)
):
    verify_api_key(x_api_key)

    connection = get_connection()
    cursor = connection.cursor()

    cursor.execute("""
        SELECT id
        FROM users
        WHERE telegram_id = ?
    """, (data.telegram_id,))

    existing_user = cursor.fetchone()

    if existing_user:
        connection.close()

        raise HTTPException(
            status_code=409,
            detail="User already exists"
        )

    now = datetime.now(timezone.utc).isoformat()

    cursor.execute("""
        INSERT INTO users (
            telegram_id,
            name,
            username,
            role,
            assigned_lab,
            active,
            created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (
        data.telegram_id,
        data.name,
        data.username,
        data.role,
        data.assigned_lab,
        1,
        now
    ))

    connection.commit()
    connection.close()

    return {
        "success": True,
        "message": "User created successfully",
        "telegram_id": data.telegram_id,
        "role": data.role
    }


# ============================================================
# GET ALL ACTIVE USERS
# ============================================================

@app.get("/api/users")
def get_users(
    x_api_key: str = Header(...)
):
    verify_api_key(x_api_key)

    connection = get_connection()
    cursor = connection.cursor()

    cursor.execute("""
        SELECT
            id,
            telegram_id,
            name,
            username,
            role,
            assigned_lab,
            active,
            created_at
        FROM users
        WHERE active = 1
        ORDER BY id ASC
    """)

    users = [dict(row) for row in cursor.fetchall()]

    connection.close()

    return {
        "success": True,
        "count": len(users),
        "users": users
    }


# ============================================================
# GET SINGLE USER
# ============================================================

@app.get("/api/users/{telegram_id}")
def get_user(
    telegram_id: str,
    x_api_key: str = Header(...)
):
    verify_api_key(x_api_key)

    connection = get_connection()
    cursor = connection.cursor()

    cursor.execute("""
        SELECT
            id,
            telegram_id,
            name,
            username,
            role,
            assigned_lab,
            active
        FROM users
        WHERE telegram_id = ?
    """, (telegram_id,))

    user = cursor.fetchone()

    connection.close()

    if not user:
        raise HTTPException(
            status_code=404,
            detail="User not found"
        )

    return {
        "success": True,
        "user": dict(user)
    }


# ============================================================
# CREATE ALERT
# ============================================================

@app.post("/api/alerts")
def create_alert_api(
    data: dict,
    x_api_key: str = Header(...)
):
    verify_api_key(x_api_key)

    required_fields = [
        "device_id",
        "alert_type",
        "title",
        "message"
    ]

    for field in required_fields:
        if field not in data:
            raise HTTPException(
                status_code=400,
                detail=f"Missing field: {field}"
            )

    connection = get_connection()
    device = connection.execute(
        "SELECT device_id FROM pcs WHERE device_id = ?",
        (data["device_id"],),
    ).fetchone()
    connection.close()
    if not device:
        raise HTTPException(status_code=404, detail="PC is not registered")

    # --------------------------------------------------------
    # AI RESTRICTION CHECK
    # --------------------------------------------------------

    alert_type = data["alert_type"]
    target_pid = data.get("target_pid")
    target_process = str(data.get("target_process", "")).strip().lower()
    if (target_pid is None and target_process) or (
        target_pid is not None and not target_process
    ):
        raise HTTPException(status_code=400, detail="PID and process must be supplied together")
    if target_pid is not None:
        try:
            target_pid = int(target_pid)
        except (TypeError, ValueError) as error:
            raise HTTPException(status_code=400, detail="Invalid target PID") from error
        allowed = (
            GAME_PROCESSES if alert_type == "GAME_DETECTED"
            else BROWSER_PROCESSES if alert_type == "RESTRICTED_WEBSITE"
            else set()
        )
        if target_pid <= 0 or target_process not in allowed:
            raise HTTPException(status_code=400, detail="Invalid alert target process")

    if alert_type == "RESTRICTED_WEBSITE":

        message_text = (
            str(data.get("message", ""))
            + " "
            + str(data.get("title", ""))
        ).lower()

        ai_keywords = [
            "chatgpt",
            "openai",
            "gemini",
            "claude",
            "copilot",
            "perplexity"
        ]

        is_ai_alert = any(
            keyword in message_text
            for keyword in ai_keywords
        )

        if is_ai_alert and not is_ai_restriction_enabled():

            return {
                "success": True,
                "ignored": True,
                "message": "AI restriction is disabled"
            }

    # --------------------------------------------------------
    # CREATE ALERT
    # --------------------------------------------------------

    alert_id = create_alert(
        device_id=data["device_id"],
        alert_type=data["alert_type"],
        title=data["title"],
        message=data["message"],
        severity=data.get("severity", "WARNING"),
        target_pid=target_pid,
        target_process=target_process or None
    )

    return {
        "success": True,
        "alert_id": alert_id,
        "message": "Alert created successfully"
    }


@app.post("/api/alerts/{alert_id}/status")
def update_alert_status(
    alert_id: int,
    data: dict,
    x_api_key: str = Header(...)
):
    verify_api_key(x_api_key)
    status = str(data.get("status", "")).upper()
    if status not in {"IGNORED", "CLOSED"}:
        raise HTTPException(status_code=400, detail="Invalid alert status")

    connection = get_connection()
    cursor = connection.cursor()
    cursor.execute(
        "UPDATE alerts SET status = ? WHERE id = ?",
        (status, alert_id)
    )
    updated = cursor.rowcount
    connection.commit()
    connection.close()

    if not updated:
        raise HTTPException(status_code=404, detail="Alert not found")

    return {"success": True, "alert_id": alert_id, "status": status}


# ============================================================
# GET ALERTS
# ============================================================

@app.get("/api/alerts")
def get_alerts_api(
    x_api_key: str = Header(...)
):
    verify_api_key(x_api_key)

    alerts = get_alerts()

    return {
        "count": len(alerts),
        "alerts": alerts
    }


# ============================================================
# DELETE ALL ALERT HISTORY
# ============================================================

@app.delete("/api/alerts")
def delete_alert_history(
    x_api_key: str = Header(...)
):
    verify_api_key(x_api_key)

    deleted_count = delete_all_alerts()

    return {
        "success": True,
        "deleted_count": deleted_count,
        "message": "Alert history deleted successfully"
    }


# ============================================================
# DELETE ALERT HISTORY FOR LAB
# ============================================================

@app.delete("/api/alerts/lab/{lab_name}")
def delete_lab_alert_history(
    lab_name: str,
    x_api_key: str = Header(...)
):
    verify_api_key(x_api_key)

    deleted_count = delete_alerts_for_lab(lab_name)

    return {
        "success": True,
        "lab_name": lab_name,
        "deleted_count": deleted_count,
        "message": "Lab alert history deleted successfully"
    }


# ============================================================
# GET AI RESTRICTION STATUS
# ============================================================

@app.get("/api/settings/ai-restriction")
def get_ai_restriction(
    x_api_key: str = Header(...)
):
    verify_api_key(x_api_key)

    enabled = is_ai_restriction_enabled()

    return {
        "success": True,
        "enabled": enabled
    }


# ============================================================
# UPDATE AI RESTRICTION
# ============================================================

@app.post("/api/settings/ai-restriction")
def update_ai_restriction(
    data: dict,
    x_api_key: str = Header(...)
):
    verify_api_key(x_api_key)

    if "enabled" not in data:
        raise HTTPException(
            status_code=400,
            detail="Missing field: enabled"
        )

    enabled = bool(data["enabled"])

    set_setting(
        "ai_restriction",
        "1" if enabled else "0"
    )

    return {
        "success": True,
        "enabled": enabled,
        "message": (
            "AI restriction enabled"
            if enabled
            else "AI restriction disabled"
        )
    }