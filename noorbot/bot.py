"""Telegram bot: kanalni to'liq boshqarish. Faqat egasi (TELEGRAM_OWNER_ID) foydalana oladi."""
from __future__ import annotations

import asyncio
import html
import json
import logging
import re
import shutil
from datetime import datetime, time as dtime, timedelta, timezone
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from . import media, subs
from .ai import AI, AIError
from .config import Config, load_config
from .db import DB
from .youtube import YouTube, oauth_exchange, oauth_url

log = logging.getLogger(__name__)

HELP = """<b>Noor Kids boshqaruv boti</b> 🌙

<b>O'zbekcha video (Umar va Oysha)</b>
/yangi &lt;nom&gt; — yangi video boshlash. Keyin Flow'da yasagan sahnalarni (standart 5 ta, har biri 8 s)
  tartib bilan yuborasiz. Boshqa son kerak bo'lsa: <i>Sahna: 3</i> qatori.
/sahna 5 — har videoda nechta sahna (standart 5, jami ~40 soniya)
/promptlar — navbatdagi tayyor promptlar (bot har kuni bittasini yuboradi)
  Keyingi qatorlarga (ixtiyoriy): ssenariy gaplari (<i>Umar: ...</i>), <i>Sarlavha: ...</i>, <i>Tavsif: ...</i>, <i>Ovoz: 3</i> (3-sahna ovozini o'zingiz
  yozib yuborasiz).
/kunora on|off — videolar kun ora chiqadi (on) yoki har kuni (off)

<b>Mavzu va video</b>
/ideas [soni] — kanalga mos yangi mavzular (standart 5 ta)
/make &lt;mavzu&gt; — shu mavzuda Shorts video yasash
/queue — navbatdagi va tasdiq kutayotgan videolar

<b>Joylash vaqti</b>
/times 09:00 18:00 — har kuni shu vaqtlarda navbatdan bittadan video joylanadi
/times — hozirgi vaqtlarni ko'rish
/auto on|off — har kuni bot o'zi mavzu topib video yasab, tasdiqlashga yuboradi
/youtube — YouTube kanalini ulash
/flow on|off — yarim avtomatik: bot Flow uchun sahnalarni yozadi, siz videolarni botga tashlaysiz (bepul)

<b>Hisobot</b>
/stats — kanal hozirgi holati
/report — haftalik hisobot va takliflar (har yakshanba 20:00 da o'zi keladi)
"""

COMPILATION = "COMPILATION"  # haftalik to'plam yozuvining "topic" qiymati
# Tayyor Flow promptlari navbati (repoda): bot har kuni bittasini Telegram'ga yuboradi.
PROMPT_QUEUE = Path(__file__).resolve().parent.parent / "prompts" / "navbat.json"
TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")



class RepeatTopic(Exception):
    """Mavzu avval chiqqan video bilan bir xil."""


_STOP = {"islamic", "cartoon", "for", "kids", "nurli", "bolajon", "shorts", "the", "a", "an",
         "and", "with", "your", "you", "to", "of", "is", "in", "on", "when", "be"}


def _words(title: str) -> set[str]:
    main = title.split("|")[0].lower()
    out = set()
    for w in re.findall(r"[a-z]+", main):
        if w in _STOP:
            continue
        for suf in ("ing", "s", "e"):
            if w.endswith(suf) and len(w) > len(suf) + 2:
                w = w[: -len(suf)]
        out.add(w[:5])
    return out


_YANGI_KEYS = {"sarlavha": "title", "tavsif": "description", "yozuv": "captions", "ovoz": "voice_scene",
               "sahna": "scenes"}


def parse_yangi(body: str) -> dict:
    """/yangi xabari: 1-qator nom, keyin gaplar ("Umar: ...") va ixtiyoriy kalitli qatorlar:
    "Sarlavha: ...", "Tavsif: ...", "Yozuv: ..." (har sahnaga bittadan, tartib bilan), "Ovoz: 3"."""
    lines = [x.strip() for x in body.splitlines() if x.strip()]
    out = {"name": lines[0] if lines else "", "lines": [], "captions": [], "title": "", "description": "",
           "voice_scene": 0, "scenes": 0}
    for line in lines[1:]:
        key, sep, value = line.partition(":")
        field = _YANGI_KEYS.get(re.sub(r"[^a-z]", "", key.lower())) if sep else None
        value = value.strip().strip("`").strip()
        if field == "captions":
            out["captions"].append(value)
        elif field in ("voice_scene", "scenes"):
            digits = re.findall(r"\d+", value)
            out[field] = min(int(digits[0]), 10) if digits else 0
        elif field:
            out[field] = value
        else:
            out["lines"].append(line)
    return out


def is_repeat(title: str, past: list[str]) -> bool:
    """Yangi nom avvalgi videolardan biriga juda o'xshasa True."""
    new = _words(title)
    if not new:
        return False
    for old_title in past:
        old = _words(old_title)
        if old and len(new & old) / len(new | old) >= 0.6:
            return True
    return False


class NoorBot:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.db = DB(cfg.db_path)
        self.ai = AI(cfg)
        self.yt = YouTube(cfg)
        self.gen_lock = asyncio.Lock()
        self.tasks: set[asyncio.Task] = set()
        self.app = Application.builder().token(cfg.telegram_token).build()
        # /id hammaga ochiq: egasi o'z raqamini bilib olishi uchun.
        self.app.add_handler(CommandHandler("id", self.cmd_id))
        for name, fn in [
            ("start", self.cmd_help), ("help", self.cmd_help), ("ideas", self.cmd_ideas),
            ("make", self.cmd_make), ("queue", self.cmd_queue), ("times", self.cmd_times),
            ("auto", self.cmd_auto), ("stats", self.cmd_stats), ("report", self.cmd_report),
            ("youtube", self.cmd_youtube), ("flow", self.cmd_flow), ("subs", self.cmd_subs),
            ("yangi", self.cmd_yangi), ("new", self.cmd_yangi), ("kunora", self.cmd_kunora),
            ("sahna", self.cmd_sahna), ("promptlar", self.cmd_promptlar),
        ]:
            self.app.add_handler(CommandHandler(name, self._owner_only(fn)))
        self.app.add_handler(MessageHandler(
            filters.TEXT & filters.Regex(r"^https?://localhost"), self._owner_only(self.on_oauth_reply)))
        self.app.add_handler(MessageHandler(
            filters.VIDEO | filters.Document.VIDEO, self._owner_only(self.on_flow_clip)))
        self.app.add_handler(MessageHandler(
            filters.VOICE | filters.AUDIO | filters.Document.AUDIO, self._owner_only(self.on_flow_voice)))
        self.app.add_handler(CallbackQueryHandler(self.on_button))
        # Tanilmagan har qanday xabar: egasiga yo'l-yo'riq beramiz ("youtube" kabi slashsiz yozilsa ham).
        self.app.add_handler(MessageHandler(filters.ALL, self._owner_only(self.on_other)))
        self.app.add_error_handler(self.on_error)
        self.app.post_init = self._post_init
        self.apply_lang()

    # ---------------- o'zbekcha kanal rejimi ----------------
    @property
    def uzbek(self) -> bool:
        return self.db.get("lang") == "uz"

    def scene_count(self) -> int:
        return max(1, min(10, int(self.db.get("scene_count", 5) or 5)))

    def apply_lang(self) -> None:
        """Bazadagi "lang" sozlamasini AI va YouTube qismlariga yetkazadi."""
        self.ai.scene_count = self.scene_count()
        if self.uzbek:
            self.ai.lang = "uz"
            self.yt.lang_override = "uz"

    def migrate_uz(self) -> None:
        """Bir martalik: kanal o'zbekchaga o'tadi (Kenzayning 2026-dekabr rejasi).
        Kun ora 1 ta video 19:00 da, Umar va Oysha, 8 soniyalik sahnalar (/sahna), bot o'zi ssenariy yozmaydi
        (Kenzay tayyor ssenariylardan Flow'da sahna yasab, /yangi bilan yuboradi)."""
        if self.db.get("migr_uz1"):
            return
        self.db.set("lang", "uz")
        self.db.set("flow", True)
        self.db.set("auto", False)
        self.db.set("post_times", ["19:00"])
        self.db.set("post_every", 2)
        self.db.set("uz_since", datetime.now(timezone.utc).isoformat(timespec="seconds"))
        # Hali yasalmagan inglizcha Flow vazifalari bekor qilinadi (tayyor videolar va navbatga tegilmaydi).
        self.db.conn.execute("UPDATE videos SET status='deleted' WHERE status='flow_wait'")
        self.db.conn.commit()
        self.db.set("flow_active", 0)
        self.db.set("migr_uz1", True)
        self.apply_lang()
        log.info("O'zbekcha rejimga o'tildi")

    def post_every(self) -> int:
        return max(1, int(self.db.get("post_every", 1) or 1))

    def is_post_day(self, day) -> bool:
        """Kun ora rejimida: oxirgi chiqqan kundan beri kamida post_every kun o'tganmi."""
        last = self.db.get("last_post_day")
        if self.post_every() <= 1 or not last:
            return True
        return (day - datetime.fromisoformat(last).date()).days >= self.post_every()

    def next_post_text(self) -> str:
        times = self.post_times()
        if not times:
            return "o'chirilgan"
        now = datetime.now(self.cfg.timezone)
        for add in range(0, 8):
            day = (now + timedelta(days=add)).date()
            if not self.is_post_day(day):
                continue
            for t in times:
                h, m = map(int, t.split(":"))
                if add or (now.hour, now.minute) < (h, m):
                    return f"{day.strftime('%d.%m')} soat {t}"
        return "—"

    # ---------------- yordamchi ----------------
    def spawn(self, coro) -> None:
        """Uzoq ishni fonda boshlaydi (bir martalik rejimda drain() kutib oladi)."""
        task = asyncio.get_running_loop().create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def drain(self) -> None:
        while self.tasks:
            await asyncio.gather(*list(self.tasks), return_exceptions=True)

    @property
    def owner_id(self) -> int:
        return self.cfg.owner_id or int(self.db.get("owner_id", 0) or 0)

    def _owner_only(self, fn):
        async def wrapper(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
            uid = update.effective_user.id if update.effective_user else 0
            if not self.owner_id and fn == self.cmd_help:
                # TELEGRAM_OWNER_ID berilmagan: birinchi /start yozgan odam egasi bo'ladi.
                self.db.set("owner_id", uid)
                log.warning("Bot egasi sifatida %s saqlandi", uid)
                await update.message.reply_html(
                    f"🔐 Siz bot egasi sifatida saqlandingiz (ID: <code>{uid}</code>). "
                    "Endi bot faqat sizga javob beradi.")
            if uid != self.owner_id:
                log.info("Begona foydalanuvchi xabari e'tiborsiz qoldirildi")
                return
            await fn(update, ctx)
        return wrapper

    async def say(self, text: str, **kw) -> None:
        await self.app.bot.send_message(self.owner_id, text, parse_mode=ParseMode.HTML,
                                        disable_web_page_preview=True, **kw)

    def post_times(self) -> list[str]:
        return self.db.get("post_times", self.cfg.default_post_times)

    def schedule_jobs(self) -> None:
        jq = self.app.job_queue
        for job in jq.get_jobs_by_name("post"):
            job.schedule_removal()
        for t in self.post_times():
            h, m = map(int, t.split(":"))
            jq.run_daily(self.job_post, time=dtime(h, m, tzinfo=self.cfg.timezone), name="post")
        if not jq.get_jobs_by_name("drafts"):
            h, m = map(int, self.cfg.draft_time.split(":"))
            jq.run_daily(self.job_drafts, time=dtime(h, m, tzinfo=self.cfg.timezone), name="drafts")
        if not jq.get_jobs_by_name("weekly"):
            # PTB: 0 = yakshanba
            jq.run_daily(self.job_weekly, time=dtime(20, 0, tzinfo=self.cfg.timezone),
                         days=(0,), name="weekly")

    async def _post_init(self, app: Application) -> None:
        self.schedule_jobs()
        await app.bot.set_my_commands([
            ("ideas", "Yangi mavzular"), ("make", "Video yasash"), ("queue", "Navbat"),
            ("times", "Joylash vaqtlari"), ("auto", "Avtomatik rejim"),
            ("stats", "Kanal holati"), ("report", "Haftalik hisobot"), ("help", "Yordam"),
        ])
        if self.owner_id:
            await self.say("✅ Bot ishga tushdi. /help — buyruqlar ro'yxati.")
        else:
            log.warning("Egasi hali yo'q: Telegram'da botga /start yozing.")

    # ---------------- buyruqlar ----------------
    async def cmd_id(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        uid = update.effective_user.id
        if self.owner_id and uid != self.owner_id:
            return
        await update.message.reply_html(f"Sizning Telegram ID raqamingiz: <code>{uid}</code>")

    async def cmd_help(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        await update.message.reply_html(HELP)

    async def cmd_ideas(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        count = 5
        if ctx.args and ctx.args[0].isdigit():
            count = max(1, min(10, int(ctx.args[0])))
        await update.message.reply_text("🔎 Mavzular izlanmoqda...")
        ideas = await self.new_ideas(count)
        ids = self.db.add_ideas(ideas)
        for idea_id, idea in zip(ids, ideas):
            kb = InlineKeyboardMarkup([[InlineKeyboardButton(
                "🎬 Video yasash", callback_data=f"make:{idea_id}")]])
            await update.message.reply_html(
                f"💡 <b>{html.escape(idea['topic'])}</b>\n<i>{html.escape(idea['hook'])}</i>",
                reply_markup=kb,
            )

    async def cmd_make(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        topic = " ".join(ctx.args).strip()
        if not topic:
            await update.message.reply_text("Mavzuni yozing. Masalan: /make Ovqatdan oldin Bismillah")
            return
        self.spawn(self.generate(topic))

    async def cmd_queue(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        q, d = self.db.queue(), self.db.drafts()
        lines = [f"<b>Navbatda ({len(q)}):</b>"]
        lines += [f"{i}. #{v['id']} {html.escape(v['title'])}" for i, v in enumerate(q, 1)] or ["—"]
        lines += ["", f"<b>Tasdiq kutmoqda ({len(d)}):</b>"]
        lines += [f"#{v['id']} {html.escape(v['title'])}" for v in d] or ["—"]
        lines += ["", f"⏰ Joylash vaqtlari: {', '.join(self.post_times()) or 'yo`q'}"
                      f"{' (kun ora)' if self.post_every() > 1 else ''}",
                  f"Keyingi chiqish: {self.next_post_text()}"]
        await update.message.reply_html("\n".join(lines))

    async def cmd_times(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not ctx.args:
            await update.message.reply_text(
                f"Hozirgi vaqtlar: {', '.join(self.post_times()) or 'yo`q'} "
                f"({self.cfg.timezone.key}).\nO'zgartirish: /times 09:00 18:00\n"
                "O'chirish: /times off")
            return
        if ctx.args[0].lower() == "off":
            times: list[str] = []
        else:
            times = []
            for raw in ctx.args:
                m = TIME_RE.match(raw.strip(","))
                if not m:
                    await update.message.reply_text(f"Noto'g'ri vaqt: {raw}. Format: 18:30")
                    return
                times.append(f"{int(m.group(1)):02d}:{m.group(2)}")
            times = sorted(set(times))
        self.db.set("post_times", times)
        self.schedule_jobs()
        await update.message.reply_text(
            f"✅ Saqlandi: {', '.join(times) or 'avtomatik joylash o`chirildi'}")

    async def cmd_auto(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if ctx.args and ctx.args[0].lower() in ("on", "off"):
            self.db.set("auto", ctx.args[0].lower() == "on")
        state = "yoqilgan ✅" if self.db.get("auto", self.cfg.auto_default) else "o'chirilgan ⏸"
        await update.message.reply_text(
            f"Avtomatik rejim {state}.\nYoqilganda bot har kuni {self.cfg.draft_time} da o'zi mavzu "
            "topadi, video yasaydi va sizga yuboradi. Siz ✅ bosganlari belgilangan vaqtda joylanadi.")

    async def cmd_flow(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if ctx.args and ctx.args[0].lower() in ("on", "off"):
            self.db.set("flow", ctx.args[0].lower() == "on")
        if self.db.get("flow", False):
            await update.message.reply_text(
                "Flow rejimi yoqilgan ✅ Har kuni bot mavzu topib, Google Flow uchun 4 ta sahna matnini "
                "yuboradi. Siz Flow'da (Veo 3.1 Lite, 9:16) yasab, 4 ta videoni tartib bilan shu yerga "
                "tashlaysiz. Bot ularni ulab, tasdiqlashga yuboradi. O'chirish: /flow off")
        else:
            await update.message.reply_text("Flow rejimi o'chirilgan: videolarni bot o'zi (pullik) yasaydi. "
                                             "Yoqish: /flow on")

    async def cmd_subs(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if ctx.args and ctx.args[0].lower() in ("on", "off"):
            self.db.set("subs", ctx.args[0].lower() == "on")
        if self.db.get("subs", True):
            await update.message.reply_text("Rangli subtitr yoqilgan ✅ Bot Flow videolariga bolalar uchun "
                                            "rangli yozuv qo'shadi. O'chirish: /subs off")
        else:
            await update.message.reply_text("Subtitr o'chirilgan. Yoqish: /subs on")

    # ---------------- kunlik tayyor promptlar ----------------
    def prompt_queue(self) -> list[dict]:
        """Hali yuborilmagan tayyor promptlar (prompts/navbat.json tartibida)."""
        try:
            items = json.loads(PROMPT_QUEUE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        sent = set(self.db.get("prompts_sent", []) or [])
        return [i for i in items if i.get("name") and i.get("scenes") and i["name"] not in sent]

    async def cmd_promptlar(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        q = self.prompt_queue()
        lines = [f"📋 Navbatdagi tayyor promptlar: {len(q)} ta (har kuni {self.cfg.draft_time} da bittadan)."]
        lines += [f"{n}. {i['name']}" for n, i in enumerate(q, 1)]
        await update.message.reply_text("\n".join(lines))

    async def send_daily_prompt(self) -> int | None:
        """Navbatdagi videoning promptlarini yuboradi va kliplarni kutadigan vazifa ochadi (/yangi kabi)."""
        queue = self.prompt_queue()
        if not queue:
            if self.db.get("prompts_empty_said") != datetime.now(self.cfg.timezone).date().isoformat():
                self.db.set("prompts_empty_said", datetime.now(self.cfg.timezone).date().isoformat())
                await self.say("📋 Bugun uchun tayyor prompt yo'q: navbat tugadi. Yangi promptlar qo'shilgach "
                               "ertasi kuni ertalab keladi.")
            return None
        item = queue[0]
        need = len(item["scenes"])
        lines = re.findall(r"says?[^\"]{0,40}in Uzbek[^\"]*:\s*\"([^\"]+)\"|"
                           r"(?:whispers|answers|asks)[^\"]{0,40}in Uzbek[^\"]*:\s*\"([^\"]+)\"",
                           " ".join(item["scenes"]))
        planned = [a or b for a, b in lines]
        workdir = self.cfg.videos_dir / ("flow-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
        workdir.mkdir(parents=True, exist_ok=True)
        script = {"title": item["name"], "description": "", "tags": [], "own": True, "need": need,
                  "narration": "\n".join(planned), "lines": planned, "scenes": item["scenes"], "captions": [],
                  "yt_title": item.get("title", ""), "yt_description": item.get("description", ""),
                  "voice_scene": 0}
        (workdir / "script.json").write_text(json.dumps(script, ensure_ascii=False, indent=2))
        video_id = self.db.add_video(item["name"], script, str(workdir / "final.mp4"), status="flow_wait")
        active = self.db.video(int(self.db.get("flow_active", 0) or 0))
        waiting = active is not None and active["status"] == "flow_wait"
        if not waiting:  # oldingi video kliplari hali kelmagan bo'lsa, kliplar avval o'shanga boradi (tartib bilan)
            self.db.set("flow_active", video_id)
        sent = list(self.db.get("prompts_sent", []) or [])
        self.db.set("prompts_sent", sent + [item["name"]])
        await self.say(
            f"🎬 #{video_id} <b>Bugungi video: {html.escape(item['name'])}</b>\n\n"
            f"Google Flow'da <b>9:16, 8 soniya</b>, Umar va Oysha rasmlarini namuna (reference) qilib qo'shing. "
            f"Quyidagi {need} ta sahnani alohida yasang va {need} ta klipni tartib bilan shu yerga yuboring: "
            "bot ularni ulaydi, subtitr qo'yadi va ✅ uchun sizga ko'rsatadi."
            + (f"\n\nℹ️ {html.escape(item['note'])}" if item.get("note") else "")
            + (f"\n\n⏳ Avval #{active['id']} <b>{html.escape(active['topic'])}</b> kliplarini kutyapman, "
               "keyin shu videoniki." if waiting else ""))
        for i, scene in enumerate(item["scenes"], 1):
            await self.say(f"<b>{html.escape(item['name'])}: {i}-sahna</b> (bosib nusxalang):\n"
                           f"<code>{html.escape(scene)}</code>")
        return video_id

    async def cmd_sahna(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if ctx.args and ctx.args[0].isdigit() and 1 <= int(ctx.args[0]) <= 10:
            self.db.set("scene_count", int(ctx.args[0]))
            self.apply_lang()
        n = self.scene_count()
        await update.message.reply_text(
            f"Har videoda {n} ta sahna (har biri 8 soniya, jami ~{n * 8} soniya).\nO'zgartirish: /sahna 5")

    async def cmd_kunora(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if ctx.args and ctx.args[0].lower() in ("on", "off"):
            self.db.set("post_every", 2 if ctx.args[0].lower() == "on" else 1)
        mode = "kun ora ✅" if self.post_every() > 1 else "har kuni"
        await update.message.reply_text(
            f"Videolar {mode} chiqadi ({', '.join(self.post_times()) or 'vaqt belgilanmagan'}).\n"
            f"Keyingi chiqish: {self.next_post_text()}.\nO'zgartirish: /kunora on yoki /kunora off")

    async def cmd_yangi(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        """Kenzayning o'z ssenariysi: nom (+ ixtiyoriy gaplar), keyin 3 ta Flow sahnasi."""
        text = (update.message.text or "").split(maxsplit=1)
        body = text[1].strip() if len(text) > 1 else ""
        if not body:
            await update.message.reply_html(
                "Video nomini yozing. Masalan:\n<code>/yangi Oyim nega yig'ladi</code>\n\n"
                "Ixtiyoriy: keyingi qatorlarga ssenariydagi gaplarni yozing (subtitr aniqroq chiqadi):\n"
                "<code>/yangi Oyim nega yig'ladi\nUmar: ...\nOysha: ...</code>")
            return
        parsed = parse_yangi(body)
        name, planned = parsed["name"], parsed["lines"]
        workdir = self.cfg.videos_dir / ("flow-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
        workdir.mkdir(parents=True, exist_ok=True)
        need = parsed["scenes"] or self.scene_count()
        script = {"title": name, "description": "", "tags": [], "own": True, "need": need,
                  "narration": "\n".join(planned), "lines": planned, "scenes": [],
                  "captions": parsed["captions"], "yt_title": parsed["title"],
                  "yt_description": parsed["description"], "voice_scene": parsed["voice_scene"]}
        (workdir / "script.json").write_text(json.dumps(script, ensure_ascii=False, indent=2))
        video_id = self.db.add_video(name, script, str(workdir / "final.mp4"), status="flow_wait")
        self.db.set("flow_active", video_id)
        await update.message.reply_html(
            f"🎬 #{video_id} <b>{html.escape(name)}</b> boshlandi.\n"
            f"Flow'da yasagan <b>{need} ta sahnani</b> (har biri 8 soniya, 9:16) tartib bilan shu yerga yuboring: "
            + ", ".join(f"{i}-sahna" for i in range(1, need + 1))
            + ". Bot ularni ulaydi, o'zbekcha subtitr qo'yadi va sizga ko'rsatadi."
            + self._yangi_summary(script))

    @staticmethod
    def _yangi_summary(script: dict) -> str:
        out = []
        if script["lines"]:
            out.append(f"🗣 Gaplar: {len(script['lines'])} ta")
        if script["yt_title"]:
            out.append(f"📌 Sarlavha: {html.escape(script['yt_title'])}")
        if script["yt_description"]:
            out.append("📝 Tavsif saqlandi")
        if script["voice_scene"]:
            out.append(f"🎙 {script['voice_scene']}-sahna ovozini alohida yuborasiz (ovozli xabar yoki audio fayl)")
        return ("\n\n" + "\n".join(out)) if out else ""

    async def make_flow_task(self, topic: str, avoid_repeat: bool = False) -> int | None:
        """Flow rejimi: sahna matnlarini egasiga yuboradi, videolarni kutadi."""
        try:
            script = await self.ai.write_flow_script(topic)
        except Exception as exc:
            log.exception("Flow ssenariysida xato")
            await self.say(f"❌ Ssenariy yozilmadi: <code>{html.escape(str(exc)[:300])}</code>")
            return None
        if avoid_repeat and is_repeat(script.get("title", ""),
                                  self.db.past_titles() + await self.channel_titles()):
            log.info("Takror mavzu tashlab ketildi")
            raise RepeatTopic()
        workdir = self.cfg.videos_dir / ("flow-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
        workdir.mkdir(parents=True, exist_ok=True)
        (workdir / "script.json").write_text(json.dumps(script, ensure_ascii=False, indent=2))
        video_id = self.db.add_video(topic, script, str(workdir / "final.mp4"), status="flow_wait")
        self.db.set("flow_active", video_id)
        await self._send_flow_prompts(video_id, script)
        return video_id

    async def _send_flow_prompts(self, video_id: int, script: dict) -> None:
        n = len(script["scenes"])
        await self.say(
            f"🎬 #{video_id} Bugungi mavzu: <b>{html.escape(script['title'])}</b>\n\n"
            "Google Flow'da: <b>New project</b> → model <b>Veo 3.1 – Lite</b>, <b>9:16</b>, 1 ta. "
            f"Quyidagi {n} ta sahnani alohida-alohida yasang (har biri ~10 kredit), keyin {n} ta videoni "
            "tartib bilan shu yerga yuboring.")
        for i, scene in enumerate(script["scenes"], 1):
            await self.say(f"<b>{i}-sahna</b> (bosib nusxalang):\n<code>{html.escape(scene)}</code>")

    def _flow_clips(self, vid) -> list[Path]:
        folder = Path(vid["path"]).parent
        return sorted(folder.glob("clip*.mp4"), key=lambda p: int(p.stem[4:]))

    async def on_flow_clip(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        vid = self.db.video(int(self.db.get("flow_active", 0) or 0))
        if not vid or vid["status"] != "flow_wait":
            # Kuniga 2 ta bo'lsa: navbatdagi (eng eski) kutilayotgan Flow vazifasi.
            vid = self.db.conn.execute(
                "SELECT * FROM videos WHERE status='flow_wait' ORDER BY id LIMIT 1").fetchone()
            if vid:
                self.db.set("flow_active", vid["id"])
        if not vid or vid["status"] != "flow_wait":
            await update.message.reply_html(
                "Hozir video kutilmayapti. Avval nomini yozing, masalan: "
                "<code>/yangi Oyim nega yig'ladi</code>, keyin sahnalarni yuboring.")
            return
        media_obj = update.message.video or update.message.document
        clips = self._flow_clips(vid)
        target = Path(vid["path"]).parent / f"clip{len(clips) + 1}.mp4"
        f = await media_obj.get_file(read_timeout=120)
        await f.download_to_drive(target, read_timeout=300)
        clips = self._flow_clips(vid)
        sc = json.loads((Path(vid["path"]).parent / "script.json").read_text())
        need = sc.get("need") or len(sc["scenes"])
        if len(clips) >= need and sc.get("voice_scene") and not self._voice_file(vid):
            await update.message.reply_text(
                f"📥 #{vid['id']}: {len(clips)}/{need} sahna qabul qilindi. Endi {sc['voice_scene']}-sahna "
                "ovozini yuboring (ovozli xabar yoki audio fayl).")
        elif len(clips) >= need:
            await update.message.reply_text(f"✅ #{vid['id']}: {len(clips)}/{need} qabul qilindi. "
                                            "Ulab, tekshiryapman...")
            self.spawn(self.finish_flow(vid["id"]))
        else:
            kb = InlineKeyboardMarkup([[InlineKeyboardButton(
                "🎬 Shu bilan yig'ish", callback_data=f"fdone:{vid['id']}")]])
            await update.message.reply_text(f"📥 #{vid['id']}: {len(clips)}/{need} qabul qilindi. "
                                            "Keyingisini yuboring.",
                                            reply_markup=kb)

    @staticmethod
    def _voice_file(vid) -> Path | None:
        return next(iter(sorted(Path(vid["path"]).parent.glob("voice.*"))), None)

    async def on_flow_voice(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        """Odam yozgan ovoz (masalan, duo): ssenariydagi "Ovoz: N" sahnasiga qo'yiladi."""
        vid = self.db.video(int(self.db.get("flow_active", 0) or 0))
        sc = (json.loads((Path(vid["path"]).parent / "script.json").read_text())
              if vid and vid["status"] == "flow_wait" else {})
        if not sc.get("voice_scene"):
            await update.message.reply_html(
                "Ovoz hozir kutilmayapti. Biror sahnaga o'zingiz yozgan ovozni qo'ymoqchi bo'lsangiz, "
                "/yangi xabariga <code>Ovoz: 3</code> qatorini qo'shing.")
            return
        m = update.message
        media_obj = m.voice or m.audio or m.document
        ext = ".ogg" if m.voice else Path(getattr(media_obj, "file_name", "") or "a.mp3").suffix or ".mp3"
        old = self._voice_file(vid)
        if old:
            old.unlink()
        f = await media_obj.get_file(read_timeout=120)
        await f.download_to_drive(Path(vid["path"]).parent / f"voice{ext}", read_timeout=300)
        need = sc.get("need") or self.scene_count()
        clips = self._flow_clips(vid)
        if len(clips) >= need:
            await m.reply_text(f"🎙 #{vid['id']}: ovoz qabul qilindi. Ulab, tekshiryapman...")
            self.spawn(self.finish_flow(vid["id"]))
        else:
            await m.reply_text(f"🎙 #{vid['id']}: {sc['voice_scene']}-sahna ovozi qabul qilindi. "
                               f"Sahnalar: {len(clips)}/{need}, keyingisini yuboring.")

    async def finish_flow(self, video_id: int) -> None:
        vid = self.db.video(video_id)
        if not vid or vid["status"] != "flow_wait":
            return
        self.db.set_video_status(video_id, "flow_build")
        workdir = Path(vid["path"]).parent
        script = json.loads((workdir / "script.json").read_text())
        clips = self._flow_clips(vid)
        voices = {}
        voice = self._voice_file(vid)
        if voice and script.get("voice_scene") and int(script["voice_scene"]) <= len(clips):
            voices[int(script["voice_scene"]) - 1] = voice
        try:
            starts, t = [], 0.0
            for c in clips:
                d = await asyncio.to_thread(media.duration, c)
                starts.append((t, t + d))
                t += d
            path = await asyncio.to_thread(media.join_flow_clips, clips, Path(vid["path"]), voices)
        except Exception as exc:
            log.exception("Flow videolarini ulashda xato")
            self.db.set_video_status(video_id, "flow_wait")
            await self.say(f"❌ Ulab bo'lmadi: <code>{html.escape(str(exc)[:300])}</code>")
            return
        note = ""
        dur = await asyncio.to_thread(media.duration, path)
        plan = int(script.get("need") or len(clips)) * 8
        if self.uzbek and not plan - 4.5 <= dur <= plan + 1:
            note += f"\n\nℹ️ Uzunligi {dur:.0f} soniya (reja: {plan - 4}–{plan} s)."
        # Kenzayning qarori (27-dekabr): tepadagi "Ekrandagi yozuv" qo'yilmaydi, faqat pastdagi subtitr qoladi.
        # "Yozuv:" qatorlari baribir qabul qilinadi (gap deb hisoblanmasligi uchun), lekin videoga yozilmaydi.
        captions = [(a, b, text) for (a, b), text in zip(starts, script.get("captions") or [])
                    if text and self.db.get("top_captions", False)]
        words: list[dict] = []
        if self.db.get("subs", True):
            try:
                planned = script.get("lines") or re.findall(
                    r"ONLY \w+ speaks[^:]*:\s*[\"'](.+?)[\"']", " ".join(script["scenes"]))
                words = await self.ai.transcribe_words(path, planned)
                if len(words) < 5:
                    words = []
                    note += "\n\nℹ️ Subtitr qo'shilmadi (so'zlar aniqlanmadi)."
            except Exception:
                log.exception("Subtitr uchun so'zlar aniqlanmadi")
                note += "\n\nℹ️ Subtitr qo'shilmadi (xato)."
        if words or captions:
            try:
                tmp_out = path.with_name("subtitled.mp4")
                await asyncio.to_thread(subs.burn, path, words, tmp_out, captions)
                tmp_out.replace(path)
            except Exception:
                log.exception("Subtitr qo'shishda xato")
                note += "\n\nℹ️ Yozuvlar qo'shilmadi (xato)."
        transcript = ""
        try:
            check = await (self.ai.check_uz_video(path, script) if self.uzbek
                           else self.ai.check_omni_video(path, script))
            transcript = str(check.get("transcript", ""))
            if not check.get("ok"):
                note += f"\n\n⚠️ AI tekshiruvi: <i>{html.escape(str(check.get('issues', ''))[:400])}</i>"
        except Exception:
            log.exception("Flow videosini tekshirishda xato")
        if script.get("own"):  # Kenzayning ssenariysi: sarlavha, tavsif, teglarni AI yozadi
            try:
                meta = await self.ai.write_meta(script["title"], script.get("lines", []), transcript)
                script.update(meta)
                # Ssenariyda tayyor sarlavha/tavsif bo'lsa, aynan o'shalar ishlatiladi (AI faqat teglarni yozadi).
                script.update({k: script[f"yt_{k}"] for k in ("title", "description") if script.get(f"yt_{k}")})
            except Exception:
                log.exception("Sarlavha yozilmadi")
                script.update(title=script.get("yt_title") or f"{script['title']} | {self.cfg.brand} #shorts",
                              description=script.get("yt_description")
                              or f"{script['title']}. #NoorKids #bolalaruchun #multfilm #odob #shorts",
                              tags=["bolalar multfilmi", "odob", "islomiy multfilm", "Noor Kids"])
            (workdir / "script.json").write_text(json.dumps(script, ensure_ascii=False, indent=2))
            self.db.conn.execute("UPDATE videos SET title=?, description=?, tags=? WHERE id=?",
                                 (script["title"], script["description"],
                                  json.dumps(script["tags"], ensure_ascii=False), video_id))
            self.db.conn.commit()
        for c in self._flow_clips(vid) + ([voice] if voice else []):
            c.unlink(missing_ok=True)
        self.db.set_video_status(video_id, "draft")
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Tasdiqlash", callback_data=f"q:{video_id}"),
             InlineKeyboardButton("🔁 Qayta (Flow)", callback_data=f"fredo:{video_id}")],
            [InlineKeyboardButton("❌ O'chirish", callback_data=f"del:{video_id}")],
        ])
        when = f"\n\n⏰ ✅ bossangiz chiqadi: {self.next_post_text()}" if self.uzbek else ""
        await self.send_video_file(
            path, caption=f"#{video_id} <b>{html.escape(script['title'])}</b>{note}{when}",
            reply_markup=kb, width=720, height=1280)

    async def send_video_file(self, path: Path, caption: str, reply_markup=None,
                              width: int = 720, height: int = 1280) -> None:
        with open(path, "rb") as f:
            await self.app.bot.send_video(
                self.owner_id, f, caption=caption, parse_mode=ParseMode.HTML, reply_markup=reply_markup,
                supports_streaming=True, width=width, height=height, read_timeout=300, write_timeout=300)

    async def cmd_stats(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        ch = await asyncio.to_thread(self.yt.channel)
        await update.message.reply_html(
            f"📺 <b>{html.escape(ch['title'])}</b>\n"
            f"👥 Obunachilar: {ch['subscribers']:,}\n"
            f"👁 Ko'rishlar: {ch['views']:,}\n🎞 Videolar: {ch['videos']}")

    async def on_other(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        text = (update.message.text or "").strip().lstrip("/").lower() if update.message else ""
        aliases = {"youtube": self.cmd_youtube, "help": self.cmd_help, "start": self.cmd_help,
                   "queue": self.cmd_queue, "stats": self.cmd_stats, "report": self.cmd_report,
                   "flow": self.cmd_flow, "subs": self.cmd_subs}
        if text.split(" ")[0] in aliases:
            ctx.args = text.split()[1:]
            await aliases[text.split(" ")[0]](update, ctx)
        elif update.message:
            await update.message.reply_text("Tushunmadim 🙂 Buyruqlar ro'yxati: /help")

    async def cmd_youtube(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.cfg.google_client_secret:
            await update.message.reply_text(
                "GOOGLE_CLIENT_SECRET_JSON sozlanmagan. Google Cloud'dagi client JSON'ni sozlamalarga qo'shing.")
            return
        url = oauth_url(self.cfg)
        await update.message.reply_html(
            "1) Shu havolani oching va Noor Kids kanali akkauntini tanlang, hamma joyda ruxsat bering:\n"
            f"<a href=\"{html.escape(url)}\">YouTube'ni ulash</a>\n\n"
            "2) Oxirida sahifa ochilmaydi (bu normal). Brauzerning manzil satridagi "
            "<code>http://localhost...</code> havolani to'liq nusxalab, shu yerga yuboring.")

    async def on_oauth_reply(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        try:
            await asyncio.to_thread(oauth_exchange, self.cfg, update.message.text.strip())
            ch = await asyncio.to_thread(self.yt.channel)
        except Exception as exc:
            log.exception("YouTube ulashda xato")
            await update.message.reply_html(
                f"❌ Ulanmadi: <code>{html.escape(str(exc)[:300])}</code>\n/youtube ni qaytadan bosing.")
            return
        await update.message.reply_html(
            f"✅ YouTube ulandi: <b>{html.escape(ch['title'])}</b> ({ch['subscribers']} obunachi)")

    async def cmd_report(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        await update.message.reply_text("📊 Hisobot tayyorlanmoqda...")
        await self.send_report()

    # ---------------- tugmalar ----------------
    async def on_button(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        q = update.callback_query
        if update.effective_user.id != self.owner_id:
            return
        try:
            await q.answer()  # 15 daqiqadan eski tugma bosilishida xato beradi, e'tibor bermaymiz
        except Exception:
            pass
        action, _, arg = q.data.partition(":")
        if action == "make":
            idea = self.db.idea(int(arg))
            if idea:
                self.db.mark_idea_used(idea["id"])
                self.spawn(self.make_flow_task(idea["topic"]) if self.db.get("flow", False)
                           else self.generate(idea["topic"]))
            return
        if action == "cont":
            await self._drop_buttons(q)
            self.spawn(self.continuation_ideas(int(arg)))
            return
        vid = self.db.video(int(arg))
        if not vid:
            return
        if action == "fdone":
            await self._drop_buttons(q)
            self.spawn(self.finish_flow(vid["id"]))
            return
        if action == "fredo":
            await self._drop_buttons(q)
            Path(vid["path"]).unlink(missing_ok=True)
            self.db.set_video_status(vid["id"], "flow_wait")
            self.db.set("flow_active", vid["id"])
            script = json.loads((Path(vid["path"]).parent / "script.json").read_text())
            if script.get("own"):
                await self.say(f"🔁 #{vid['id']}: {script.get('need') or self.scene_count()} ta sahnani qaytadan "
                               "tartib bilan yuboring."
                               + (f" {script['voice_scene']}-sahna ovozini ham qayta yuboring."
                                  if script.get("voice_scene") else ""))
            else:
                await self._send_flow_prompts(vid["id"], script)
            return
        if action == "q":
            self.db.set_video_status(vid["id"], "queued")
            await self._drop_buttons(q)
            await self.say(f"✅ #{vid['id']} tasdiqlandi. Belgilangan vaqtda joylanadi. "
                           f"Navbatda: {len(self.db.queue())} ta. Keyingi chiqish: {self.next_post_text()}.")
        elif action == "now":
            await self._drop_buttons(q)
            await self.upload(vid["id"])
        elif action in ("redo", "new"):
            self.db.set_video_status(vid["id"], "deleted")
            await self._drop_buttons(q)
            self._cleanup(vid)
            if action == "redo":
                await self.say(f"🔁 #{vid['id']} qayta yasalmoqda...")
                self.spawn(self.generate(vid["topic"]))
            else:
                await self.say("🆕 Yangi mavzuda video yasalmoqda...")
                self.spawn(self.make_auto_draft())
        elif action == "del":
            self.db.set_video_status(vid["id"], "deleted")
            await self._drop_buttons(q)
            self._cleanup(vid)
            await self.say(f"🗑 #{vid['id']} bekor qilindi.")

    @staticmethod
    async def _drop_buttons(q) -> None:
        try:
            await q.edit_message_reply_markup(None)
        except Exception:
            pass

    def _archive(self, vid) -> None:
        """Joylangan Shorts'ni haftalik to'plam uchun 9 kun saqlab turadi."""
        if vid["topic"] == COMPILATION:
            return
        folder = self.cfg.data_dir / "archive"
        folder.mkdir(parents=True, exist_ok=True)
        src = Path(vid["path"])
        if src.exists():
            shutil.copy2(src, folder / f"{vid['id']}.mp4")
            try:
                media.shrink_archive(folder)
            except Exception:
                log.exception("Arxivni kichraytirib bo'lmadi")
        old = datetime.now().timestamp() - 9 * 86400
        for f in folder.glob("*.mp4"):
            if f.stat().st_mtime < old:
                f.unlink(missing_ok=True)

    async def make_compilation(self) -> None:
        """Yakshanba: haftaning videolaridan 4-5 daqiqalik to'plam (pulli AI ishlatilmaydi)."""
        since = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat(timespec="seconds")
        folder = self.cfg.data_dir / "archive"
        if self.uzbek:  # o'zbekcha to'plamga inglizcha (Ali va Zahro) videolar aralashmasin
            since = max(since, self.db.get("uz_since") or "")
        clips = [(folder / f"{v['id']}.mp4", (v["title"] or v["topic"]).split("|")[0].strip())
                 for v in self.db.uploaded_since(since) if v["topic"] != COMPILATION]
        clips = [c for c in clips if c[0].exists()]
        if len(clips) < 3:
            await self.say(f"📼 Haftalik to'plam uchun video kam ({len(clips)} ta), bu hafta o'tkazib yuboraman.")
            return
        await self.say(f"📼 Haftalik to'plam tayyorlanmoqda ({len(clips)} ta video)...")
        workdir = self.cfg.videos_dir / ("comp-" + datetime.now().strftime("%Y%m%d"))
        try:
            path = await asyncio.to_thread(media.build_compilation, self.cfg, clips, workdir)
        except Exception as exc:
            log.exception("To'plam yasashda xato")
            await self.say(f"❌ To'plam yasalmadi: <code>{html.escape(str(exc)[:300])}</code>")
            return
        brand = self.cfg.brand
        stories = "\n".join(f"{i}. {t}" for i, (_, t) in enumerate(clips, 1))
        meta = {
            "title": f"Bolalar uchun islomiy multfilmlar 🌙 {len(clips)} ta odob hikoyasi | {brand}",
            "description": (f"Shu haftaning Umar va Oysha haqidagi hikoyalari:\n{stories}\n\n"
                            "Har kun ora yangi multfilm! #NoorKids #bolalaruchun #multfilm #odob "
                            "#islomiymultfilm"),
            "tags": ["bolalar multfilmi", "islomiy multfilm", "odob", "bolalar uchun", "o'zbekcha multfilm",
                     "Umar va Oysha", brand],
        } if self.uzbek else {
            "title": f"Islamic Cartoons for Kids 🌙 {len(clips)} Stories About Good Manners | {brand}",
            "description": (f"This week's Islamic stories for kids with Ali and Zahro:\n{stories}\n\n"
                            f"A new story every day! #{brand.replace(' ', '')} #MuslimKids "
                            "#IslamicCartoon #IslamForKids #KidsCartoon"),
            "tags": ["islamic cartoon", "islamic cartoon for kids", "muslim kids", "good manners",
                     "islamic stories for kids", "kids cartoon", brand],
        }
        video_id = self.db.add_video(COMPILATION, meta, str(path), status="draft")
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("✅ Hozir joylash", callback_data=f"now:{video_id}"),
                                    InlineKeyboardButton("❌ O'chirish", callback_data=f"del:{video_id}")]])
        with open(path, "rb") as f:
            await self.app.bot.send_video(
                self.owner_id, f, caption=f"#{video_id} 📼 <b>{html.escape(meta['title'])}</b>\n\n"
                f"{html.escape(stories)}", parse_mode=ParseMode.HTML, reply_markup=kb,
                supports_streaming=True, width=1280, height=720, read_timeout=600, write_timeout=600)

    def _cleanup(self, vid) -> None:
        """Joylangan videoning fayllarini o'chiradi: saqlanadigan holat kichik bo'lsin."""
        folder = Path(vid["path"]).parent
        if folder.is_dir() and folder.parent == self.cfg.videos_dir:
            for f in folder.iterdir():
                f.unlink(missing_ok=True)
            folder.rmdir()

    # ---------------- asosiy jarayonlar ----------------
    async def generate(self, topic: str, auto_queue: bool = False) -> int | None:
        if self.gen_lock.locked():
            await self.say("⏳ Oldingi video hali tayyorlanmoqda, tugagach boshlayman...")
        async with self.gen_lock:
            await self.say(f"🎬 Video tayyorlanmoqda: <b>{html.escape(topic)}</b>\n"
                           "(ssenariy → 30 soniyalik multfilm, 3-6 daqiqa)")
            try:
                omni = self.cfg.video_engine == "omni"
                script = await (self.ai.write_omni_script(topic) if omni
                                else self.ai.write_script(topic))
                stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
                workdir = self.cfg.videos_dir / stamp
                workdir.mkdir(parents=True, exist_ok=True)
                (workdir / "script.json").write_text(
                    json.dumps(script, ensure_ascii=False, indent=2))
                builder = media.build_omni_video if omni else media.build_video
                path = await asyncio.to_thread(builder, self.cfg, script, workdir)
                if omni:
                    path = await self._omni_quality(script, workdir, path)
            except AIError as exc:
                await self.say(f"⚠️ {html.escape(str(exc))}")
                return None
            except Exception as exc:
                log.exception("Video yasashda xato")
                await self.say(f"❌ Video yasashda xato: <code>{html.escape(str(exc)[:500])}</code>")
                return None

        status = "queued" if auto_queue else "draft"
        video_id = self.db.add_video(topic, script, str(path), status=status)
        kb = None if auto_queue else InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Tasdiqlash", callback_data=f"q:{video_id}"),
             InlineKeyboardButton("🔁 Qayta yasash", callback_data=f"redo:{video_id}")],
            [InlineKeyboardButton("🆕 Boshqa mavzu", callback_data=f"new:{video_id}"),
             InlineKeyboardButton("❌ O'chirish", callback_data=f"del:{video_id}")],
        ])
        caption = (f"#{video_id} <b>{html.escape(script['title'])}</b>\n\n"
                   f"{html.escape(script['description'][:700])}")
        with open(path, "rb") as f:
            await self.app.bot.send_video(
                self.owner_id, f, caption=caption, parse_mode=ParseMode.HTML,
                reply_markup=kb, supports_streaming=True, width=1080, height=1920,
                read_timeout=300, write_timeout=300,
            )
        return video_id

    async def _omni_quality(self, script: dict, workdir: Path, path: Path) -> Path:
        """Videoni AI tekshiradi. Pulni tejash uchun o'zi qayta yasamaydi (QUALITY_RETRIES=0):
        muammo bo'lsa egasiga yozadi, u 🔁 ni bosib qayta yasatishi mumkin."""
        retries = self.cfg.quality_retries
        for attempt in range(retries + 1):
            try:
                check = await self.ai.check_omni_video(path, script)
            except Exception:
                log.exception("Video sifatini tekshirishda xato")
                return path
            if check.get("ok"):
                return path
            issues = str(check.get("issues", ""))[:600]
            log.info("Sifat tekshiruvi o'tmadi (%d): %s", attempt + 1, issues)
            if attempt == retries:
                await self.say(f"⚠️ AI tekshiruvi kamchilik topdi: <i>{html.escape(issues)}</i>\n"
                               "Ko'rib chiqing: yoqsa ✅, yoqmasa 🔁 ni bosing.")
                return path
            await self.say(f"🔁 Sifat tekshiruvidan o'tmadi ({html.escape(issues[:200])}), qayta yasayapman...")
            fix = "\n\nPrevious attempt had these problems, avoid them strictly: " + issues
            retry = dict(script, video_prompt=script["video_prompt"] + fix,
                         scenes=[x + fix for x in script.get("scenes", [])])
            retry_dir = workdir / f"retry{attempt + 1}"
            try:
                new_path = await asyncio.to_thread(media.build_omni_video, self.cfg, retry, retry_dir)
            except Exception:
                log.exception("Qayta yasashda xato")
                return path
            path = workdir / "final.mp4"
            new_path.replace(path)
            shutil.rmtree(retry_dir, ignore_errors=True)
        return path

    async def upload(self, video_id: int) -> None:
        vid = self.db.video(video_id)
        if self.cfg.upload_mode != "api":
            await self.send_for_manual_upload(vid)
            return
        await self.say(f"⬆️ #{video_id} YouTube'ga yuklanmoqda...")
        try:
            yt_id = await asyncio.to_thread(
                self.yt.upload, Path(vid["path"]), vid["title"], vid["description"],
                json.loads(vid["tags"] or "[]"),
            )
        except Exception as exc:
            log.exception("Yuklashda xato")
            self.db.set_video_status(video_id, "failed", error=str(exc)[:1000])
            await self.say(f"❌ #{video_id} yuklanmadi: <code>{html.escape(str(exc)[:500])}</code>")
            return
        self.db.set_video_status(video_id, "uploaded", youtube_id=yt_id,
                                 uploaded_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        self._mark_posted(vid)
        self._archive(vid)
        self._cleanup(vid)
        await self.say(f"✅ Joylandi: https://youtube.com/shorts/{yt_id}")

    async def send_for_manual_upload(self, vid) -> None:
        """Audit tasdiqlanguncha: videoni egasiga yuboradi, u YouTube ilovasidan joylaydi."""
        tags = json.loads(vid["tags"] or "[]")
        with open(vid["path"], "rb") as f:
            await self.app.bot.send_video(
                self.owner_id, f, supports_streaming=True, width=1080, height=1920,
                caption=f"📲 #{vid['id']} joylash vaqti! YouTube ilovasida + → Short → shu videoni tanlang.",
                read_timeout=300, write_timeout=300,
            )
        await self.say(f"<b>Sarlavha</b> (bosib nusxalang):\n<code>{html.escape(vid['title'])}</code>")
        await self.say(f"<b>Tavsif:</b>\n<code>{html.escape(vid['description'])}</code>\n\n"
                       f"<b>Teglar:</b>\n<code>{html.escape(', '.join(tags))}</code>\n\n"
                       "Auditoriya: <b>Ha, bolalar uchun</b> ni tanlang."
                       + ("\nVideo tili: <b>O'zbek</b>." if self.uzbek else ""))
        self.db.set_video_status(vid["id"], "uploaded",
                                 uploaded_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        self._mark_posted(vid)
        self._archive(vid)
        self._cleanup(vid)

    def _mark_posted(self, vid) -> None:
        """Kun ora jadvali uchun chiqqan kunni belgilaydi. Haftalik to'plam hisobga olinmaydi:
        aks holda yakshanba to'plami keyingi Shorts'ni bir kunga surib yuboradi."""
        if vid["topic"] == COMPILATION:
            return
        self.db.set("last_post_day", datetime.now(self.cfg.timezone).date().isoformat())

    async def job_post(self, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.is_post_day(datetime.now(self.cfg.timezone).date()):
            log.info("Kun ora rejimi: bugun chiqish kuni emas")
            return
        queue = self.db.queue()
        if queue:
            await self.upload(queue[0]["id"])
            return
        try:  # video bot tashqarisida (rejalashtirib) yuklangan bo'lsa, ogohlantirmaymiz
            now = datetime.now(timezone.utc)
            times = await asyncio.to_thread(self.yt.recent_publish_times)
            if any(abs((t - now).total_seconds()) <= 90 * 60 for t in times):
                log.info("Shu vaqt uchun video kanalda bor")
                return
        except Exception:
            log.exception("Kanal tekshirilmadi")
        drafts = self.db.drafts()
        if drafts:
            await self.say(f"⏰ Joylash vaqti keldi, lekin tasdiqlangan video yo'q. "
                           f"Tasdiq kutayotgan videolar: {len(drafts)} ta. Ularni ko'rib, ✅ ni bosing.")
        else:
            await self.say("⏰ Joylash vaqti keldi, lekin tasdiqlangan video yo'q.")

    async def channel_titles(self) -> list[str]:
        """YouTube kanaldagi video nomlari; kuniga bir marta yangilanadi, xatoda eski ro'yxat."""
        today = datetime.now().date().isoformat()
        cache = self.db.get("yt_titles", {}) or {}
        if cache.get("date") != today:
            try:
                titles = await asyncio.to_thread(self.yt.upload_titles)
                cache = {"date": today, "titles": titles}
                self.db.set("yt_titles", cache)
            except Exception:
                log.exception("Kanal videolari ro'yxati olinmadi")
        return [t.split("|")[0].strip() for t in cache.get("titles", [])
                if "прямом эфире" not in t]

    async def sync_uploaded(self) -> None:
        """Bot tashqarisida YouTube'ga yuklangan vazifalarni 'uploaded' deb belgilaydi."""
        try:
            titles = set(await asyncio.to_thread(self.yt.upload_titles))
        except Exception:
            log.exception("Kanal ro'yxati olinmadi")
            return
        self.db.set("yt_titles", {"date": datetime.now().date().isoformat(),
                                  "titles": sorted(titles)})
        rows = self.db.conn.execute(
            "SELECT id, title FROM videos WHERE status IN ('flow_wait','flow_build','draft')"
        ).fetchall()
        for row in rows:
            if row["title"] and row["title"] in titles:
                self.db.set_video_status(row["id"], "uploaded")
                log.info("Video %s kanalda bor: uploaded", row["id"])

    async def all_lessons(self) -> list[str]:
        """Bot yasagan videolar + kanaldagi barcha videolar (takrorlamaslik uchun)."""
        seen: set[str] = set()
        out = []
        for t in self.db.past_lessons() + [f"YouTube: {t}" for t in await self.channel_titles()]:
            if t not in seen:
                seen.add(t)
                out.append(t)
        return out

    async def make_auto_draft(self) -> int | None:
        """Bot o'zi mavzu tanlaydi, video yasaydi va egasiga tasdiqlashga yuboradi."""
        for _ in range(4):
            idea = self.db.next_unused_idea()
            if not idea:
                ideas = await self.new_ideas(6)
                self.db.add_ideas(ideas)
                idea = self.db.next_unused_idea()
            if not idea:
                await self.say("⚠️ Yangi mavzu topilmadi.")
                return None
            self.db.mark_idea_used(idea["id"])
            try:
                if await self.ai.same_lesson(idea["topic"], await self.all_lessons()):
                    log.info("Takror mavzu tashlab ketildi")
                    continue
            except Exception:
                log.exception("Takror tekshiruvi ishlamadi")
            if not self.db.get("flow", False):
                return await self.generate(idea["topic"])
            try:
                return await self.make_flow_task(idea["topic"], avoid_repeat=True)
            except RepeatTopic:
                continue
        await self.say("⚠️ Yangi (takrorlanmaydigan) mavzu topilmadi.")
        return None

    async def post_day_reminder(self) -> None:
        """Chiqish kuni ertalab: tasdiqlangan video yo'q bo'lsa eslatadi (o'zbekcha rejimda)."""
        if not self.uzbek or self.db.queue() or not self.post_times():
            return
        drafts = len(self.db.drafts())
        await self.say(f"⏰ Bugun soat {self.post_times()[0]} da video chiqishi kerak, lekin tasdiqlangan "
                       "video yo'q. " + (f"Tasdiq kutayotganlar: {drafts} ta, ko'rib ✅ ni bosing."
                                         if drafts else "Sahnalarni /yangi bilan yuboring."))

    async def check_results(self) -> None:
        """Chiqqanidan 3 kun o'tgan videolarning natijasini egasiga yuboradi."""
        since = self.db.get("uz_since") or ""
        now = datetime.now(timezone.utc)
        ready = (now - timedelta(days=3)).isoformat(timespec="seconds")
        oldest = (now - timedelta(days=10)).isoformat(timespec="seconds")
        checked = set(self.db.get("checked_ids", []) or [])
        rows = [r for r in self.db.conn.execute(
            "SELECT * FROM videos WHERE status='uploaded' AND topic!=? AND uploaded_at<=? AND uploaded_at>=? "
            "AND uploaded_at>=? ORDER BY id", (COMPILATION, ready, oldest, since)).fetchall()
            if r["id"] not in checked]
        if not rows:
            return
        by_title: dict[str, str] = {}
        if any(not r["youtube_id"] for r in rows):
            try:
                by_title = await asyncio.to_thread(self.yt.ids_by_title)
            except Exception:
                log.exception("Kanal ro'yxati olinmadi")
                return  # ertaga qayta urinamiz
        results = self.db.get("results", []) or []
        for row in rows:
            yt_id = row["youtube_id"] or self._match_title(row["title"] or "", by_title)
            checked.add(row["id"])
            self.db.set("checked_ids", sorted(checked))
            if not yt_id:
                await self.say(f"📈 #{row['id']} <b>{html.escape(row['title'] or row['topic'])}</b>: 3 kun "
                               "o'tdi, lekin kanalda shu nomli video topilmadi (nomi o'zgartirilganmi?).")
                continue
            if not row["youtube_id"]:
                self.db.set_video_status(row["id"], "uploaded", youtube_id=yt_id)
            try:
                res = await asyncio.to_thread(self.yt.video_result, yt_id)
            except Exception as exc:
                log.exception("Natija olinmadi")
                checked.discard(row["id"])
                self.db.set("checked_ids", sorted(checked))
                await self.say(f"❌ #{row['id']} natijasi olinmadi: <code>{html.escape(str(exc)[:200])}</code>")
                continue
            res.update(id=row["id"], topic=row["topic"])
            text, kw = self.result_message(res, results)
            await self.say(text, **kw)
            results.append(res)
            self.db.set("results", results[-60:])

    @staticmethod
    def _match_title(title: str, by_title: dict[str, str]) -> str:
        if title in by_title:
            return by_title[title]
        main = title.split("|")[0].strip().lower()
        for t, vid in by_title.items():
            if main and t.split("|")[0].strip().lower() == main:
                return vid
        return ""

    def result_message(self, res: dict, previous: list[dict]) -> tuple[str, dict]:
        views = [r["views"] for r in previous if r.get("views") is not None]
        median = sorted(views)[len(views) // 2] if views else None
        pct = res.get("avg_view_pct")
        compare = f" Ko'rishlar o'rtachasi: {median} 👁." if median is not None else ""
        # Ssenariylar faylidagi qoida: ko'rilgan qismi 70% dan yuqori bo'lsa shu mavzuda yana 2 ta,
        # 50% dan past bo'lsa birinchi 2 soniyani o'zgartirish.
        if pct is not None and pct > 70:
            verdict, good = (f"🔥 Ko'rilgan qismi {pct}% (70% dan yuqori): shu mavzuda yana 2 ta video "
                             f"qiling.{compare}"), True
        elif pct is not None and pct < 50:
            verdict, good = (f"📉 Ko'rilgan qismi {pct}% (50% dan past): keyingi videolarda birinchi 2 "
                             f"soniyani o'zgartiring.{compare}"), False
        elif pct is not None:
            verdict, good = f"Ko'rilgan qismi {pct}%: o'rtacha natija.{compare}", False
        elif median is None:
            verdict, good = "Bu birinchi o'lchov: keyingi videolar shu bilan solishtiriladi.", True
        elif res["views"] >= max(median * 1.3, median + 20):
            verdict, good = (f"🔥 Yaxshi ko'rildi: o'rtachadan ({median} 👁) ancha ko'p. "
                             "Shu mavzuni davom ettirish tavsiya qilinadi."), True
        elif res["views"] < median * 0.7:
            verdict, good = f"📉 O'rtachadan ({median} 👁) kam ko'rildi.", False
        else:
            verdict, good = f"O'rtacha natija (o'rtacha {median} 👁).", False
        lines = [f"📈 <b>3 kunlik natija</b>: #{res['id']} {html.escape(res['title'])}",
                 f"https://youtube.com/shorts/{res['youtube_id']}",
                 f"👁 Ko'rishlar: <b>{res['views']}</b>   👍 Layklar: {res['likes']}"]
        if res.get("avg_view_sec") is not None:
            lines.append(f"⏱ Ko'rilgan qismi: <b>{res['avg_view_pct']}%</b> ({res['avg_view_sec']} s)"
                         f"   👥 Yangi obunachi: {res['subs_gained']}")
        if res.get("shorts_feed_pct") is not None:
            lines.append(f"📲 Tasmadan kelgani: <b>{res['shorts_feed_pct']}%</b>")
        lines += ["", verdict]
        kb = None
        if good:
            kb = InlineKeyboardMarkup([[InlineKeyboardButton(
                "💡 Davomi uchun mavzular", callback_data=f"cont:{res['id']}")]])
        return "\n".join(lines), {"reply_markup": kb} if kb else {}

    async def _only_new(self, ideas: list[dict], past: list[str]) -> list[dict]:
        """Kanalda bor, navbatda turgan yoki avval taklif qilingan mavzu bilan bir xil odob/duoni
        o'rgatadigan g'oyalarni tashlab yuboradi (AI har birini alohida solishtiradi)."""
        known = past + self.db.recent_topics()
        out: list[dict] = []
        for idea in ideas:
            try:
                if await self.ai.same_lesson(idea["topic"], known + [i["topic"] for i in out]):
                    log.info("Takror g'oya tashlab ketildi")
                    continue
            except Exception:
                log.exception("Takror tekshiruvi ishlamadi")
            out.append(idea)
        return out

    async def new_ideas(self, count: int, extra: str = "") -> list[dict]:
        """Faqat yangi (takrorlanmaydigan) g'oyalar: kerakli sondan ko'proq so'rab, takrorlarini olib tashlaydi."""
        past = await self.all_lessons()
        ideas = await self.ai.find_ideas(count + 3, past + self.db.recent_topics(), extra=extra)
        return (await self._only_new(ideas, past))[:count]

    async def continuation_ideas(self, video_id: int) -> None:
        vid = self.db.video(video_id)
        if not vid:
            return
        try:
            ideas = await self.new_ideas(
                3, extra=(f"\"{vid['title']}\" videosi yaxshi ko'rildi. Shu mavzuning davomi yoki shunga o'xshash "
                       "vaziyatlar bo'lgan, Umar va Oysha ishtirokidagi mavzularni taklif qil."))
        except Exception as exc:
            log.exception("Davom mavzulari topilmadi")
            await self.say(f"❌ Mavzular topilmadi: <code>{html.escape(str(exc)[:200])}</code>")
            return
        self.db.add_ideas(ideas)
        text = ["💡 <b>Davomi uchun mavzular</b> (ssenariysini yozib, Flow'da yasang va /yangi bilan yuboring):"]
        text += [f"• <b>{html.escape(i['topic'])}</b> — <i>{html.escape(i['hook'])}</i>" for i in ideas]
        await self.say("\n".join(text))

    async def daily_drafts(self) -> None:
        """Har kuni joylash vaqtlari soniga teng video tayyorlab, tasdiqlashga yuboradi."""
        await self.sync_uploaded()
        need = self.cfg.daily_videos or len(self.post_times()) or 1
        # Faqat tasdiq/klip kutayotgan yangi vazifalar hisobga olinadi. Navbatdagi tayyor videolar
        # hisobga olinmaydi: Kenzay oldindan video yasab qo'ysa ham bugungi promptlar kelaveradi.
        # 1 kundan eski, javobsiz qolgan qoralamalar hisobga olinmaydi.
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=20)).isoformat(timespec="seconds")
        fresh = [d for d in self.db.drafts()
                 if (d["created_at"] or "") >= cutoff and d["topic"] != COMPILATION]
        fresh += [v for v in self.db.conn.execute(
            "SELECT * FROM videos WHERE status IN ('flow_wait','flow_build') AND created_at>=?",
            (cutoff,)).fetchall()]
        need -= len(fresh)
        if need <= 0:
            return
        await self.say(f"🌅 Bugungi {need} ta video tayyorlanmoqda. Tayyor bo'lgach ko'rib chiqing.")
        for _ in range(need):
            await self.make_auto_draft()

    async def job_drafts(self, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if self.db.get("auto", self.cfg.auto_default):
            await self.daily_drafts()

    async def job_weekly(self, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        await self.send_report()

    async def send_report(self) -> None:
        try:
            ch = await asyncio.to_thread(self.yt.channel)
            week = await asyncio.to_thread(self.yt.weekly)
        except Exception as exc:
            log.exception("Statistika olinmadi")
            await self.say(f"❌ Statistika olinmadi: <code>{html.escape(str(exc)[:500])}</code>")
            return
        prev = self.db.last_snapshot()
        self.db.add_snapshot(ch["subscribers"], ch["views"], ch["videos"])
        cur, old = week["this_week"], week["previous_week"]

        def row(label: str, key: str) -> str:
            a, b = float(cur.get(key, 0) or 0), float(old.get(key, 0) or 0)
            diff = f" ({(a - b) / b * 100:+.0f}%)" if b else ""
            return f"{label}: <b>{a:,.0f}</b>{diff}"

        net_subs = int(cur.get("subscribersGained", 0)) - int(cur.get("subscribersLost", 0))
        lines = [
            f"📊 <b>Haftalik hisobot</b> — {week['period']}",
            f"👥 Obunachilar: <b>{ch['subscribers']:,}</b> (hafta: {net_subs:+d})",
            row("👁 Ko'rishlar", "views"),
            row("👍 Layklar", "likes"),
            row("💬 Izohlar", "comments"),
            row("🔁 Ulashishlar", "shares"),
            row("⏱ Ko'rilgan daqiqalar", "estimatedMinutesWatched"),
            f"🎞 Joylangan videolar (bot orqali): "
            f"{len(self.db.uploaded_since(week['period'].split(' ')[0]))}",
        ]
        if prev:
            lines.append(f"(Oxirgi hisobotdan beri obunachilar: "
                         f"{ch['subscribers'] - prev['subscribers']:+d})")
        if week["top_videos"]:
            lines += ["", "<b>🏆 Eng ko'p ko'rilganlar:</b>"]
            for i, v in enumerate(week["top_videos"], 1):
                lines.append(f"{i}. {html.escape(v['title'][:60])} — {v['views']} 👁, "
                             f"{v['likes']} 👍, o'rtacha {v['avg_view_sec']} s")
        await self.say("\n".join(lines))

        try:
            past = await self.all_lessons()
            advice = await self.ai.weekly_advice({"channel": ch, **week}, past)
            advice["next_topics"] = [i["topic"] for i in await self._only_new(
                [{"topic": t, "hook": ""} for t in advice["next_topics"]], past)]
        except Exception as exc:
            log.exception("Tahlil xatosi")
            await self.say(f"⚠️ Takliflar tayyorlanmadi: {html.escape(str(exc)[:300])}")
            return
        text = [f"🧠 <b>Tahlil</b>\n{html.escape(advice['summary'])}", "", "<b>💡 Takliflar:</b>"]
        text += [f"• {html.escape(s)}" for s in advice["suggestions"]]
        text += ["", "<b>📝 Kelasi hafta mavzulari:</b>"]
        text += [f"• {html.escape(t)}" for t in advice["next_topics"]] or ["(yangi mavzu topilmadi)"]
        self.db.add_ideas([{"topic": t, "hook": ""} for t in advice["next_topics"]])
        text += ["", "(Bu mavzular kanalda oldin bo'lmagan, g'oyalar ro'yxatiga qo'shildi.)"]
        await self.say("\n".join(text))

    async def on_error(self, update: object, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        log.exception("Xato", exc_info=ctx.error)
        try:
            await self.say(f"❌ Xato: <code>{html.escape(str(ctx.error)[:500])}</code>")
        except Exception:
            pass


def main() -> None:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    bot = NoorBot(load_config())
    bot.app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
