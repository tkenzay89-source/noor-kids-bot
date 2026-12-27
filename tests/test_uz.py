"""O'zbekcha rejimni kalitlarsiz tekshiradi: python -m tests.test_uz

Telegram, Gemini va YouTube o'rniga soxta (mock) obyektlar ishlatiladi: hech narsa tashqariga yuborilmaydi.
"""
import asyncio
import json
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from noorbot import media, subs
from noorbot.bot import NoorBot
from noorbot.config import Config

TZ = ZoneInfo("Asia/Tashkent")


def make_cfg(tmp: Path) -> Config:
    (tmp / "videos").mkdir(parents=True, exist_ok=True)
    return Config(
        telegram_token="123456:TEST", owner_id=1, llm_provider="gemini", anthropic_api_key="",
        claude_model="x", gemini_api_key="test", gemini_text_model="x", gemini_image_model="x",
        image_provider="none", video_seconds="10-15", video_engine="omni",
        omni_model="x", omni_resolution="720p", video_language="English", brand="Noor Kids",
        elevenlabs_api_key="", elevenlabs_voice_id="", elevenlabs_model="x",
        openai_api_key="", openai_image_model="x", channel_name="Noor Kids",
        channel_language="uz", channel_topic="t", timezone=TZ,
        privacy_status="private", upload_mode="manual", quality_retries=0, made_for_kids=True, data_dir=tmp,
        youtube_token_file=tmp / "t.json", background_music=None,
        google_client_secret="", auto_default=True, draft_time="07:00", daily_videos=0,
        default_post_times=["13:00", "19:00"],
    )


def fake_clip(out: Path, color: str, seconds: int = 8) -> Path:
    """Flow'dan kelgandek 9:16 klip (rangli fon + ovoz)."""
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"color=c={color}:s=1080x1920:r=24:d={seconds}",
                    "-f", "lavfi", "-i", f"sine=frequency=330:duration={seconds}", "-shortest",
                    "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(out)], check=True)
    return out


class FakeAI:
    lang = "en"

    async def transcribe_words(self, path, planned):
        self.planned = planned
        words, t = [], 0.5
        for w in "Oyi nega yig‘layapsiz? Oyijon, men yordam beraman!".split():
            words.append({"word": w, "start": t, "end": t + 0.4})
            t += 0.6
        return words

    async def check_uz_video(self, path, script):
        return {"ok": True, "issues": "", "transcript": "Oyi nega yig'layapsiz"}

    async def write_meta(self, name, lines, transcript=""):
        return {"title": f"{name} 😢 | Noor Kids #shorts", "description": "Sinov tavsifi #NoorKids",
                "tags": ["bolalar multfilmi", "odob"]}

    async def same_lesson(self, topic, past):
        return topic == "Davom 0"  # kanalda bor deb hisoblaymiz

    async def find_ideas(self, count, recent, extra=""):
        self.extra = extra
        return [{"topic": f"Davom {i}", "hook": "..."} for i in range(count)]


class FakeYT:
    lang_override = ""

    def upload_titles(self):
        return []

    def ids_by_title(self):
        return {"Oyim nega yig'ladi 😢 | Noor Kids #shorts": "abc123XYZ00"}

    def video_result(self, yt_id):
        return {"youtube_id": yt_id, "title": "Oyim nega yig'ladi 😢 | Noor Kids #shorts",
                "published": "2026-12-25T14:00", "views": 640, "likes": 31,
                "avg_view_sec": 18, "avg_view_pct": 79, "subs_gained": 4, "shorts_feed_pct": 64}


def fake_update(text: str, said: list):
    async def reply_html(t, **kw):
        said.append(t)
    msg = SimpleNamespace(text=text, reply_html=reply_html, reply_text=reply_html)
    return SimpleNamespace(message=msg, effective_user=SimpleNamespace(id=1))


async def scenario(tmp: Path) -> None:
    cfg = make_cfg(tmp)
    bot = NoorBot(cfg)
    said: list[str] = []
    sent: list[dict] = []

    async def say(text, **kw):
        said.append(text)

    async def send_video_file(path, caption, reply_markup=None, **kw):
        sent.append({"path": path, "caption": caption})

    bot.say = say
    bot.send_video_file = send_video_file
    bot.ai = FakeAI()
    bot.yt = FakeYT()

    # Eski holat: inglizcha kutilayotgan Flow vazifasi va navbatdagi tayyor video.
    old_wait = bot.db.add_video("old", {"title": "Old", "description": "", "tags": []}, "x", status="flow_wait")
    old_q = bot.db.add_video("old2", {"title": "Old2", "description": "", "tags": []}, "y", status="queued")
    bot.db.set("post_times", ["13:00", "19:00"])

    # 1) Migratsiya
    bot.migrate_uz()
    assert bot.uzbek and bot.ai.lang == "uz" and bot.yt.lang_override == "uz"
    assert bot.post_times() == ["19:00"] and bot.post_every() == 2
    assert bot.db.get("auto") is False and bot.db.get("flow") is True
    assert bot.db.video(old_wait)["status"] == "deleted"
    assert bot.db.video(old_q)["status"] == "queued", "navbatdagi tayyor videoga tegilmasin"
    bot.migrate_uz()  # ikkinchi marta hech narsa o'zgartirmaydi
    print("✓ migratsiya")

    # 2) Kun ora
    today = datetime.now(TZ).date()
    assert bot.is_post_day(today)
    bot.db.set("last_post_day", today.isoformat())
    assert not bot.is_post_day(today) and not bot.is_post_day(today + timedelta(days=1))
    assert bot.is_post_day(today + timedelta(days=2))
    nxt = bot.next_post_text()
    assert nxt == f"{(today + timedelta(days=2)).strftime('%d.%m')} soat 19:00", nxt
    print("✓ kun ora 19:00, keyingi chiqish:", nxt)

    # job_post chiqish kuni bo'lmasa hech narsa qilmaydi
    uploaded = []

    async def upload(vid_id):
        uploaded.append(vid_id)
    bot.upload = upload
    await bot.job_post(None)
    assert not uploaded
    bot.db.set("last_post_day", (today - timedelta(days=2)).isoformat())
    await bot.job_post(None)
    assert uploaded == [old_q]
    comp = bot.db.add_video("COMPILATION", {"title": "To'plam", "description": "", "tags": []}, "c")
    before = bot.db.get("last_post_day")
    bot._mark_posted(bot.db.video(comp))
    assert bot.db.get("last_post_day") == before, "haftalik to'plam kun ora jadvalini surmasin"
    print("✓ joylash faqat chiqish kunida")

    # 3) /yangi + 3 ta sahna
    upd = fake_update("/yangi Oyim nega yig'ladi\nUmar: Oyi, nega yig'layapsiz?\nOyi: Piyoz to'g'rayapman.", said)
    await bot.cmd_yangi(upd, None)
    vid = bot.db.video(int(bot.db.get("flow_active")))
    assert vid["status"] == "flow_wait" and vid["topic"] == "Oyim nega yig'ladi"
    script = json.loads((Path(vid["path"]).parent / "script.json").read_text())
    assert script["need"] == 5 and len(script["lines"]) == 2, script["need"]
    folder = Path(vid["path"]).parent
    for i, color in enumerate(["0xF5C26B", "0x8BD3E6", "0xB8E0A0", "0xE6A0C8", "0xA0B8E6"], 1):
        fake_clip(folder / f"clip{i}.mp4", color)
    await bot.finish_flow(vid["id"])
    vid = bot.db.video(vid["id"])
    assert vid["status"] == "draft", vid["status"]
    assert vid["title"].startswith("Oyim nega yig'ladi"), vid["title"]
    assert bot.ai.planned == script["lines"], "Kenzayning gaplari subtitrga yordam bersin"
    dur = media.duration(Path(vid["path"]))
    assert 39.5 <= dur <= 40.5, dur
    probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries",
                            "stream=width,height", "-of", "csv=p=0", vid["path"]],
                           capture_output=True, text=True).stdout.strip()
    assert probe == "720,1280", probe
    assert sent and "✅ bossangiz chiqadi" in sent[-1]["caption"]
    print(f"✓ 5 ta sahna ulandi: {dur:.1f} s, {probe}, subtitr qo'yildi")
    demo = tmp.parent / "demo-uz.mp4"
    Path(vid["path"]).replace(demo)

    # 4) 3 kunlik natija
    bot.db.set_video_status(vid["id"], "uploaded",
                            uploaded_at=(datetime.now(timezone.utc) - timedelta(days=3, hours=1))
                            .isoformat(timespec="seconds"))
    bot.db.set("uz_since", (datetime.now(timezone.utc) - timedelta(days=5)).isoformat(timespec="seconds"))
    bot.db.set("results", [{"views": 200}, {"views": 260}, {"views": 180}])
    said.clear()
    await bot.check_results()
    assert bot.db.video(vid["id"])["youtube_id"] == "abc123XYZ00"
    assert said and "640" in said[-1] and "yana 2 ta" in said[-1] and "Tasmadan kelgani" in said[-1], said
    await bot.check_results()  # ikkinchi marta yubormaydi
    assert len(said) == 1
    await bot.continuation_ideas(vid["id"])
    assert "Umar va Oysha" in bot.ai.extra
    assert "Davom 0" not in said[-1] and "Davom 1" in said[-1], "takror mavzu tashlanishi kerak"
    print("✓ 3 kunlik natija:\n" + said[0].replace("<b>", "").replace("</b>", ""))

    # 5) Ssenariy faylidagi to'liq /yangi: yozuv, tayyor sarlavha/tavsif, alohida ovoz, har xil uzunlik
    said.clear()
    upd = fake_update("/yangi Bismillahni unutdi!\nOysha: To'xta, Umar!\nUmar: Voy! Bismillah demabman!\n"
                      "Yozuv: NIMANI UNUTDI? 😱\nYozuv: ENDI NIMA QILADI?\nYozuv: BISMILLAHI AVVALAHU VA AXIRAHU\n"
                      "Sarlavha: Bismillahni unutdi! 🍎 | Islomiy multfilm o'zbek tilida #shorts\n"
                      "Tavsif: Ovqatdan oldin Bismillah aytishni unutsak, nima deymiz? #bismillah\nOvoz: 3\nSahna: 3", said)
    await bot.cmd_yangi(upd, None)
    assert "3-sahna ovozini" in said[-1], said[-1]
    vid = bot.db.video(int(bot.db.get("flow_active")))
    folder = Path(vid["path"]).parent
    for i, (color, sec) in enumerate([("0xF5C26B", 5), ("0x8BD3E6", 8), ("0xB8E0A0", 8)], 1):
        fake_clip(folder / f"clip{i}.mp4", color, sec)
    # Kenzay yozgan ovoz (bu yerda 880 Hz signal)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=880:duration=4",
                    "-c:a", "libopus", str(folder / "voice.ogg")], check=True)
    await bot.finish_flow(vid["id"])
    vid = bot.db.video(vid["id"])
    assert vid["status"] == "draft", vid["status"]
    assert vid["title"] == "Bismillahni unutdi! 🍎 | Islomiy multfilm o'zbek tilida #shorts", vid["title"]
    assert vid["description"].startswith("Ovqatdan oldin Bismillah"), vid["description"]
    dur = media.duration(Path(vid["path"]))
    assert 20.5 <= dur <= 21.5, f"5+8+8 sahna to'liq ulanishi kerak: {dur}"
    # 3-sahna (13-21 s) ovozi: 880 Hz baland eshitilishi kerak
    vol = subprocess.run(["ffmpeg", "-v", "info", "-ss", "14", "-t", "3", "-i", vid["path"], "-af",
                          "bandpass=f=880:width_type=h:w=100,volumedetect", "-f", "null", "-"],
                         capture_output=True, text=True).stderr
    mean = float(vol.split("mean_volume:")[1].split("dB")[0])
    assert mean > -30, f"ovoz qo'yilmagan: {mean} dB"
    for t, name in [(2, "cap1"), (16, "cap3")]:
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(t), "-i", vid["path"], "-frames:v", "1",
                        str(tmp.parent / f"{name}.png")], check=True)
    assert "Ekrandagi yozuv" not in " ".join(said)
    print(f"✓ to'liq ssenariy: {dur:.1f} s, tayyor sarlavha, tepada yozuvsiz, 3-sahna ovozi ({mean:.0f} dB)")

    # 6) Kunlik tayyor promptlar (prompts/navbat.json)
    said.clear()
    q = bot.prompt_queue()
    assert q and q[0]["name"] == "Buvijonning ko'zoynagi qani?", [i["name"] for i in q]
    vid_id = await bot.send_daily_prompt()
    assert len(said) == 1 + len(q[0]["scenes"]), len(said)
    assert "Buvijonning ko&#x27;zoynagi qani?: 5-sahna" in said[-1] and "&quot;" in said[-1], said[-1][:80]
    sc = json.loads((Path(bot.db.video(vid_id)["path"]).parent / "script.json").read_text())
    assert sc["need"] == 5 and len(sc["lines"]) == 5 and sc["yt_title"].startswith("Buvijonning"), sc["lines"]
    assert bot.prompt_queue()[0]["name"] == "Yangi do'st", "yuborilgani qayta yuborilmasin"
    print(f"✓ kunlik prompt: {len(said)} xabar, {len(sc['lines'])} ta gap subtitr uchun")

    # 6) Subtitr: o'zbekcha belgilar
    ass = subs.build_ass([{"word": "Yigʻlama", "start": 0, "end": 0.5}])
    assert "YIG‘LAMA" in ass
    print("✓ subtitr o‘/g‘ harflari")


def main() -> None:
    tmp = Path(tempfile.mkdtemp()) / "data"
    tmp.mkdir()
    asyncio.run(scenario(tmp))
    print("Hammasi o'tdi. Namuna video:", tmp.parent / "demo-uz.mp4")


if __name__ == "__main__":
    main()
