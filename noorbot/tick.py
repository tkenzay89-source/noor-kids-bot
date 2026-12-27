"""Bir martalik ishga tushirish (GitHub Actions uchun, serversiz rejim).

Har chaqirilganda:
  1. Telegram'dagi yangi xabar va tugmalarni o'qib, bajaradi.
  2. Oxirgi ishga tushirishdan beri kelgan joylash vaqtlari bo'lsa, video joylaydi.
  3. Yakshanba 20:00 o'tgan bo'lsa, haftalik hisobot yuboradi.
Holat (baza, YouTube ruxsati, tayyor videolar) DATA_DIR papkasida qoladi.
"""
from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import time
from datetime import datetime, timedelta

from telegram import Update

from .bot import NoorBot
from . import media
from .config import load_config

log = logging.getLogger(__name__)

# GitHub cron kechikishi mumkin: bundan uzoqroq o'tib ketgan vaqtni o'tkazib yuboramiz.
MAX_CATCHUP = timedelta(hours=3)


def _due(last: datetime, now: datetime, hhmm: str) -> bool:
    h, m = map(int, hhmm.split(":"))
    for day in {last.date(), now.date()}:
        slot = datetime.combine(day, datetime.min.time(), now.tzinfo).replace(hour=h, minute=m)
        if last < slot <= now and now - slot <= MAX_CATCHUP:
            return True
    return False


def save_state() -> None:
    """Holatni GitHub'ga yozadi (faqat Actions ichida, STATE_PUSH_URL bo'lsa)."""
    if not os.environ.get("STATE_PUSH_URL"):
        return
    res = subprocess.run(["bash", "scripts/save_state.sh"], capture_output=True, text=True)
    if res.returncode:
        log.warning("Holat saqlanmadi (kod %s)", res.returncode)


async def run(loop_minutes: float = 0) -> None:
    """loop_minutes=0: bir marta ishlaydi. Aks holda shuncha daqiqa Telegram'ni jonli tinglaydi."""
    cfg = load_config()
    bot = NoorBot(cfg)
    app = bot.app
    await app.initialize()
    if not bot.db.get("migr_daily1"):  # egasi qarori: kuniga 1 ta video, 18:00 da
        bot.db.set("post_times", ["18:00"])
        bot.db.set("migr_daily1", True)
    if not bot.db.get("migr_flow2"):  # egasi qarori: Flow rejimi, kuniga 2 ta video (13:00 va 19:00)
        bot.db.set("flow", True)
        bot.db.set("post_times", ["13:00", "19:00"])
        bot.db.set("migr_flow2", True)
    if not bot.db.get("migr_ext3"):
        # 15-16 dekabr videolari bot tashqarisida yuklandi; 17-dekabrdagi #10 takror mavzu edi.
        done = {6: "UDoWEjkElB4", 7: "INsLsnpDVvE", 8: "H8UWiSIba7w", 9: "24sHnLftncM",
                11: "iGqM2Wy00j8"}
        for vid_id, yt_id in done.items():
            row = bot.db.video(vid_id)
            if row and row["status"] == "flow_wait":
                bot.db.set_video_status(vid_id, "uploaded", youtube_id=yt_id)
        for vid_id in (10,):
            row = bot.db.video(vid_id)
            if row and row["status"] == "flow_wait":
                bot.db.set_video_status(vid_id, "deleted")
                bot.db.set("draft_date", "")  # bugungi vazifalar yangi mavzu bilan qayta yasaladi
        bot.db.set("migr_ext3", True)
    bot.migrate_uz()  # egasi qarori (2026-dekabr): o'zbekcha, Umar va Oysha, kun ora 19:00
    try:  # bot tashqarisida qo'shilgan katta arxiv fayllari ham kichraytiriladi
        media.shrink_archive(cfg.data_dir / "archive")
    except Exception:
        log.exception("Arxivni kichraytirib bo'lmadi")
    deadline = time.monotonic() + loop_minutes * 60
    last_save = time.monotonic()
    try:
        while True:
            looping = time.monotonic() < deadline
            await _updates(bot, timeout=25 if looping else 0)
            if not looping:
                await bot.drain()
            await _schedule(bot, cfg)
            if not looping:
                break
            if time.monotonic() - last_save > 600:  # har 10 daqiqada holatni saqlab qo'yamiz
                await asyncio.to_thread(save_state)
                last_save = time.monotonic()
        await bot.drain()
    finally:
        await app.shutdown()


async def _updates(bot: NoorBot, timeout: int) -> None:
    app = bot.app
    offset = bot.db.get("tg_offset", 0)
    try:
        updates = await app.bot.get_updates(offset=offset, timeout=timeout,
                                            allowed_updates=Update.ALL_TYPES,
                                            read_timeout=timeout + 10)
    except Exception as exc:  # tarmoq uzilishi: keyingi aylanishda qayta urinamiz
        log.warning("getUpdates xato: %s", exc)
        await asyncio.sleep(5)
        return
    if updates:
        log.info("Yangi xabarlar: %d", len(updates))
    for upd in updates:
        # Kod ochiq (public) bo'lgani uchun log'ga xabar matnini yozmaymiz.
        log.info("Xabar turi: %s", "tugma" if upd.callback_query else "xabar")
        bot.db.set("tg_offset", upd.update_id + 1)
        try:
            await app.process_update(upd)
        except Exception:
            log.exception("Xabarni bajarishda xato")


async def _schedule(bot: NoorBot, cfg) -> None:
    now = datetime.now(cfg.timezone)
    last_raw = bot.db.get("last_tick")
    last = datetime.fromisoformat(last_raw) if last_raw else now - timedelta(minutes=30)
    bot.db.set("last_tick", now.isoformat())
    if not bot.owner_id:
        return
    for hhmm in bot.post_times():
        if _due(last, now, hhmm):
            log.info("Joylash vaqti: %s", hhmm)
            await bot.job_post(None)
    # Kunlik videolar: belgilangan vaqtdan keyin, kuniga bir marta.
    h, m = map(int, cfg.draft_time.split(":"))
    today = now.date().isoformat()
    if (bot.db.get("auto", cfg.auto_default) and bot.db.get("draft_date") != today
            and (now.hour, now.minute) >= (h, m)):
        bot.db.set("draft_date", today)
        bot.spawn(bot.daily_drafts())
    # Har kuni DRAFT_TIME (07:00) dan keyin: navbatdagi tayyor Flow promptlari (kuniga bir marta).
    if (bot.uzbek and bot.db.get("daily_prompts", True) and bot.db.get("prompt_date") != today
            and (now.hour, now.minute) >= (h, m)):
        bot.db.set("prompt_date", today)
        bot.spawn(bot.send_daily_prompt())
    # Chiqish kuni 10:00 dan keyin: tasdiqlangan video yo'q bo'lsa eslatma (kuniga bir marta).
    if (bot.post_times() and now.hour >= 10 and bot.db.get("remind_date") != today
            and bot.is_post_day(now.date())):
        bot.db.set("remind_date", today)
        bot.spawn(bot.post_day_reminder())
    # 12:00 dan keyin: chiqqaniga 3 kun bo'lgan videolar natijasi (kuniga bir marta).
    if now.hour >= 12 and bot.db.get("results_date") != today:
        bot.db.set("results_date", today)
        bot.spawn(bot.check_results())
    # Yakshanba 10:00 dan keyin: haftalik to'plam (kuniga bir marta).
    if now.weekday() == 6 and now.hour >= 10 and bot.db.get("comp_date") != today:
        bot.db.set("comp_date", today)
        bot.spawn(bot.make_compilation())
    if now.weekday() == 6 and _due(last, now, "20:00"):
        bot.spawn(bot.send_report())


def main() -> None:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(run(float(os.environ.get("LOOP_MINUTES", "0"))))


if __name__ == "__main__":
    main()
