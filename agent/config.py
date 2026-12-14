import os
from pathlib import Path

from dotenv import load_dotenv


PROJECT_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(PROJECT_ROOT / ".env")


SERVER_URL = os.getenv(
    "SERVER_URL",
    "http://127.0.0.1:8000"
).strip().rstrip("/")

SERVER_API_KEY = os.getenv(
    "SERVER_API_KEY",
    "CHANGE_THIS_SERVER_KEY"
).strip()

LAB_NAME = os.getenv("LAB_NAME", "LAB-1").strip()

PC_NUMBER = os.getenv("PC_NUMBER", "PC-01").strip()

AGENT_VERSION = os.getenv("AGENT_VERSION", "1.0.0").strip()

HEARTBEAT_INTERVAL = int(os.getenv("HEARTBEAT_INTERVAL", "15"))