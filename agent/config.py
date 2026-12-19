"""Settings loaded from .env (never commit .env)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "")
    # Free tier is ~20 requests/day per model, so we rotate when one runs out.
    gemini_models: tuple[str, ...] = tuple(m.strip() for m in os.getenv(
        "GEMINI_MODELS", "gemini-3.5-flash,gemini-3-flash-preview,gemini-3.5-flash-lite,gemini-3.1-flash-lite").split(",") if m.strip())
    discord_token: str = os.getenv("DISCORD_TOKEN", "")
    discord_channel_id: str = os.getenv("DISCORD_CHANNEL_ID", "")
    discord_user_role_id: str = os.getenv("DISCORD_USER_ROLE_ID", "")
    service_account_file: Path = ROOT / os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "secrets/service_account.json")
    sheet_id: str = os.getenv("GOOGLE_SHEET_ID", "")

    # Control limits
    max_manager_steps: int = 8
    max_sub_steps: int = 4            # inventory / recipe agent steps per delegation
    max_llm_calls_per_task: int = 22
    max_replans: int = 2              # Policy: re-plan at most 2 rounds

    skills_dir: Path = ROOT / "skills"
    soul_path: Path = ROOT / "SOUL.md"
    db_path: Path = ROOT / "data" / "agent.db"
    quota_path: Path = ROOT / "data" / "quota.json"


SETTINGS = Settings()
