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
from datetime import datetime, timedelta

from telegram import Update

from .bot import NoorBot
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


async def run() -> None:
    cfg = load_config()
    bot = NoorBot(cfg)
    app = bot.app
    await app.initialize()
    try:
        # 1) Telegram yangiliklari
        offset = bot.db.get("tg_offset", 0)
        updates = await app.bot.get_updates(offset=offset, timeout=0,
                                            allowed_updates=Update.ALL_TYPES)
        log.info("Yangi xabarlar: %d", len(updates))
        for upd in updates:
            msg = upd.effective_message
            log.info("Xabar: turi=%s, matn=%r", "tugma" if upd.callback_query else "xabar",
                     (msg.text or "")[:20] if msg and not upd.callback_query else "")
            bot.db.set("tg_offset", upd.update_id + 1)
            await app.process_update(upd)
        await bot.drain()
        if updates:
            # Telegram'ga o'qilganini bildiramiz.
            await app.bot.get_updates(offset=bot.db.get("tg_offset"), timeout=0)

        # 2) Jadval
        now = datetime.now(cfg.timezone)
        last_raw = bot.db.get("last_tick")
        last = datetime.fromisoformat(last_raw) if last_raw else now - timedelta(minutes=30)
        bot.db.set("last_tick", now.isoformat())
        if bot.owner_id:
            for hhmm in bot.post_times():
                if _due(last, now, hhmm):
                    log.info("Joylash vaqti: %s", hhmm)
                    await bot.job_post(None)
            # Kunlik videolar: belgilangan vaqtdan keyingi birinchi ishga tushishda, kuniga bir marta.
            h, m = map(int, cfg.draft_time.split(":"))
            today = now.date().isoformat()
            if (bot.db.get("auto", cfg.auto_default) and bot.db.get("draft_date") != today
                    and (now.hour, now.minute) >= (h, m)):
                bot.db.set("draft_date", today)
                await bot.daily_drafts()
            if now.weekday() == 6 and _due(last, now, "20:00"):
                await bot.send_report()
        await bot.drain()
    finally:
        await app.shutdown()


def main() -> None:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(run())


if __name__ == "__main__":
    main()
