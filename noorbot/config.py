"""Barcha sozlamalar .env faylidan o'qiladi."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()


def _req(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f".env faylida {name} to'ldirilmagan")
    return value


def _opt(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


@dataclass(frozen=True)
class Config:
    telegram_token: str
    owner_id: int
    anthropic_api_key: str
    claude_model: str
    elevenlabs_api_key: str
    elevenlabs_voice_id: str
    elevenlabs_model: str
    openai_api_key: str
    openai_image_model: str
    channel_name: str
    channel_language: str
    channel_topic: str
    timezone: ZoneInfo
    privacy_status: str
    made_for_kids: bool
    data_dir: Path
    youtube_token_file: Path
    background_music: Path | None
    default_post_times: list[str] = field(default_factory=list)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "noorbot.sqlite3"

    @property
    def videos_dir(self) -> Path:
        return self.data_dir / "videos"


def load_config() -> Config:
    data_dir = Path(_opt("DATA_DIR", "data")).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "videos").mkdir(exist_ok=True)
    music = _opt("BACKGROUND_MUSIC")
    return Config(
        telegram_token=_req("TELEGRAM_BOT_TOKEN"),
        owner_id=int(_req("TELEGRAM_OWNER_ID")),
        anthropic_api_key=_req("ANTHROPIC_API_KEY"),
        claude_model=_opt("CLAUDE_MODEL", "claude-opus-5-5"),
        elevenlabs_api_key=_req("ELEVENLABS_API_KEY"),
        elevenlabs_voice_id=_req("ELEVENLABS_VOICE_ID"),
        elevenlabs_model=_opt("ELEVENLABS_MODEL", "eleven_v3"),
        openai_api_key=_opt("OPENAI_API_KEY"),
        openai_image_model=_opt("OPENAI_IMAGE_MODEL", "gpt-image-1"),
        channel_name=_opt("CHANNEL_NAME", "Noor Kids"),
        channel_language=_opt("CHANNEL_LANGUAGE", "o'zbek tili (lotin yozuvi)"),
        channel_topic=_opt(
            "CHANNEL_TOPIC",
            "3-10 yoshli musulmon bolalar uchun: payg'ambarlar qissalari, qisqa duolar, "
            "odob-axloq, Allohning ne'matlari, arab harflari, namoz va tahorat asoslari",
        ),
        timezone=ZoneInfo(_opt("TIMEZONE", "Asia/Tashkent")),
        privacy_status=_opt("YOUTUBE_PRIVACY", "public"),
        made_for_kids=_opt("MADE_FOR_KIDS", "true").lower() in ("1", "true", "yes", "ha"),
        data_dir=data_dir,
        youtube_token_file=Path(_opt("YOUTUBE_TOKEN_FILE", str(data_dir / "youtube_token.json"))),
        background_music=Path(music) if music else None,
        default_post_times=[t for t in _opt("POST_TIMES", "09:00,18:00").split(",") if t.strip()],
    )
