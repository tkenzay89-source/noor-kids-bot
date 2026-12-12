"""API kalitlarisiz video yig'ishni tekshiradi: python -m tests.test_video"""
import subprocess
import tempfile
from pathlib import Path
from zoneinfo import ZoneInfo

from noorbot import media
from noorbot.config import Config


def fake_tts(cfg, text, out: Path) -> Path:
    dur = max(1.5, len(text) / 15)
    subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", f"sine=frequency=440:duration={dur}",
                    str(out)], capture_output=True, check=True)
    return out


def main() -> None:
    media.tts = fake_tts
    tmp = Path(tempfile.mkdtemp())
    cfg = Config(
        telegram_token="x", owner_id=1, llm_provider="gemini", anthropic_api_key="",
        claude_model="x", gemini_api_key="", gemini_text_model="x", gemini_image_model="x",
        image_provider="none", video_seconds="10-15", video_engine="slides",
        omni_model="x", omni_resolution="720p", video_language="English", brand="Nurli Bolajon",
        elevenlabs_api_key="x", elevenlabs_voice_id="x", elevenlabs_model="x",
        openai_api_key="", openai_image_model="x", channel_name="Noor Kids",
        channel_language="uz", channel_topic="t", timezone=ZoneInfo("Asia/Tashkent"),
        privacy_status="private", upload_mode="manual", quality_retries=0, made_for_kids=True, data_dir=tmp,
        youtube_token_file=tmp / "t.json", background_music=None,
        google_client_secret="", auto_default=False, draft_time="07:00", daily_videos=0,
    )
    script = {"title": "Test #shorts", "scenes": [
        {"narration": "Bilasizmi, ovqatdan oldin nima deymiz?", "caption": "Ovqatdan oldin nima deymiz?", "image_prompt": "x"},
        {"narration": "Bismillah deymiz!", "caption": "Bismillah!", "image_prompt": "x"},
        {"narration": "Obuna bo'ling!", "caption": "Obuna bo'ling", "image_prompt": "x"},
    ]}
    out = media.build_video(cfg, script, tmp / "v")
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                            "stream=codec_type,width,height:format=duration", "-of", "csv=p=0",
                            str(out)], capture_output=True, text=True).stdout
    print(out, "\n", probe)
    assert "1080,1920" in probe


if __name__ == "__main__":
    main()
