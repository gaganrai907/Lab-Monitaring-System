from typing import Literal

from pydantic import BaseModel, field_validator, model_validator


GAME_PROCESSES = {
    "valorant.exe", "csgo.exe", "cs2.exe", "minecraft.exe",
    "robloxplayerbeta.exe", "fortnitelauncher.exe",
    "fortniteclient-win64-shipping.exe", "gta5.exe", "steam.exe",
    "epicgameslauncher.exe", "notepad.exe",
}
BROWSER_PROCESSES = {"chrome.exe", "msedge.exe", "firefox.exe"}


class PCRegisterRequest(BaseModel):
    lab_name: str
    pc_number: str
    device_id: str
    hostname: str
    agent_version: str = "1.0.0"


class HeartbeatRequest(BaseModel):
    device_id: str


class UserCreateRequest(BaseModel):
    telegram_id: str
    name: str
    username: str | None = None
    role: str = "FACULTY"
    assigned_lab: str | None = None


class CommandCreateRequest(BaseModel):
    device_id: str
    alert_id: int | None = None
    action: Literal["CLOSE_GAME", "CLOSE_BROWSER"]
    pid: int
    process: str | None = None
    process_name: str | None = None

    @field_validator("pid")
    @classmethod
    def validate_pid(cls, value: int):
        if value <= 0:
            raise ValueError("pid must be a positive integer")
        return value

    @field_validator("process", "process_name")
    @classmethod
    def normalize_process(cls, value: str | None):
        if value is None:
            return value
        value = value.strip().lower()
        if not value or "/" in value or "\\" in value:
            raise ValueError("process must be a process name")
        return value

    @model_validator(mode="after")
    def validate_process_for_action(self):
        if (
            self.process is not None
            and self.process_name is not None
            and self.process != self.process_name
        ):
            raise ValueError("process and process_name must match")
        if self.process is None:
            self.process = self.process_name
        if self.process is None:
            raise ValueError("process is required")
        allowed = (
            GAME_PROCESSES
            if self.action == "CLOSE_GAME"
            else BROWSER_PROCESSES
        )
        if self.process not in allowed:
            raise ValueError("process is not allowed for this action")
        return self


class CommandResultRequest(BaseModel):
    success: bool
    message: str | None = None