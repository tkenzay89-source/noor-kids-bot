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
    llm_provider: str  # "claude" yoki "gemini"
    anthropic_api_key: str
    claude_model: str
    gemini_api_key: str
    gemini_text_model: str
    gemini_image_model: str
    image_provider: str  # "gemini", "openai" yoki "none"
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
    quality_retries: int  # AI tekshiruvi o'tmasa necha marta o'zi qayta yasaydi (har biri pulli)
    upload_mode: str  # "api": bot o'zi YouTube'ga yuklaydi; "manual": videoni Telegram'ga yuboradi
    made_for_kids: bool
    data_dir: Path
    youtube_token_file: Path
    background_music: Path | None
    google_client_secret: str  # client_secret JSON matni (Telegram orqali YouTube ulash uchun)
    video_seconds: str
    video_engine: str  # "omni": Gemini Omni haqiqiy multfilm; "slides": rasm + ovoz montaji
    omni_model: str
    omni_resolution: str
    video_language: str
    brand: str
    auto_default: bool
    draft_time: str
    daily_videos: int
    default_post_times: list[str] = field(default_factory=list)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "noorbot.sqlite3"

    @property
    def videos_dir(self) -> Path:
        return self.data_dir / "videos"


def _state_file(data_dir: Path, name: str) -> str:
    path = data_dir / name
    return path.read_text().strip() if path.is_file() else ""


def load_config() -> Config:
    data_dir = Path(_opt("DATA_DIR", "data")).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "videos").mkdir(exist_ok=True)
    music = _opt("BACKGROUND_MUSIC")
    anthropic_key = _opt("ANTHROPIC_API_KEY")
    gemini_key = _opt("GEMINI_API_KEY")
    openai_key = _opt("OPENAI_API_KEY")

    llm = _opt("LLM_PROVIDER", "auto").lower()
    if llm == "auto":
        llm = "claude" if anthropic_key else "gemini"
    if llm == "claude" and not anthropic_key:
        raise RuntimeError(".env: LLM_PROVIDER=claude, lekin ANTHROPIC_API_KEY bo'sh")
    if llm == "gemini" and not gemini_key:
        raise RuntimeError(".env faylida GEMINI_API_KEY yoki ANTHROPIC_API_KEY to'ldirilmagan")

    image = _opt("IMAGE_PROVIDER", "auto").lower()
    if image == "auto":
        image = "gemini" if gemini_key else "openai" if openai_key else "none"

    return Config(
        telegram_token=_req("TELEGRAM_BOT_TOKEN"),
        owner_id=int(_opt("TELEGRAM_OWNER_ID", "0") or 0),
        llm_provider=llm,
        anthropic_api_key=anthropic_key,
        claude_model=_opt("CLAUDE_MODEL", "claude-opus-5-5"),
        gemini_api_key=gemini_key,
        gemini_text_model=_opt("GEMINI_TEXT_MODEL", "gemini-3.8-flash"),
        gemini_image_model=_opt("GEMINI_IMAGE_MODEL", "gemini-3.1-flash-image"),
        image_provider=image,
        elevenlabs_api_key=_opt("ELEVENLABS_API_KEY"),
        elevenlabs_voice_id=_opt("ELEVENLABS_VOICE_ID"),
        elevenlabs_model=_opt("ELEVENLABS_MODEL", "eleven_v3"),
        openai_api_key=openai_key,
        openai_image_model=_opt("OPENAI_IMAGE_MODEL", "gpt-image-1"),
        channel_name=_opt("CHANNEL_NAME", "Noor Kids"),
        channel_language=_opt("CHANNEL_LANGUAGE", "o'zbek tili (lotin yozuvi)"),
        channel_topic=_opt(
            "CHANNEL_TOPIC",
            "3-10 yoshli muslim va muslima bolajonlarga shar'iy odob-axloqni o'rgatish: "
            "salomlashish, ota-onaga hurmat, ovqat va uyqu odobi, rostgo'ylik, poklik, "
            "kattalarni hurmat qilish, ulashish, kundalik qisqa duolar",
        ),
        timezone=ZoneInfo(_opt("TIMEZONE", "Asia/Tashkent")),
        privacy_status=_opt("YOUTUBE_PRIVACY", "public"),
        # data/ (shifrlangan holat) ichidagi fayllar .env dagidan ustun: ularni secret'ni o'zgartirmasdan almashtirsa bo'ladi.
        quality_retries=int(_opt("QUALITY_RETRIES", "0")),
        upload_mode=_state_file(data_dir, "upload_mode") or _opt("UPLOAD_MODE", "manual").lower(),
        made_for_kids=_opt("MADE_FOR_KIDS", "true").lower() in ("1", "true", "yes", "ha"),
        data_dir=data_dir,
        youtube_token_file=Path(_opt("YOUTUBE_TOKEN_FILE", str(data_dir / "youtube_token.json"))),
        background_music=Path(music) if music else None,
        google_client_secret=_state_file(data_dir, "client_secret.json") or _opt("GOOGLE_CLIENT_SECRET_JSON"),
        video_seconds=_opt("VIDEO_SECONDS", "10-15"),
        video_engine=_opt("VIDEO_ENGINE", "omni").lower(),
        omni_model=_opt("OMNI_MODEL", "gemini-omni-1.1-flash"),
        omni_resolution=_opt("OMNI_RESOLUTION", "720p"),
        video_language=_opt("VIDEO_LANGUAGE", "English"),
        brand=_opt("BRAND", "Nurli Bolajon"),
        auto_default=_opt("AUTO_MODE", "true").lower() in ("1", "true", "yes", "ha", "on"),
        draft_time=_opt("DRAFT_TIME", "07:00"),
        daily_videos=int(_opt("DAILY_VIDEOS", "0") or 0),
        default_post_times=[t for t in _opt("POST_TIMES", "09:00,18:00").split(",") if t.strip()],
    )
