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
        ]:
            self.app.add_handler(CommandHandler(name, self._owner_only(fn)))
        self.app.add_handler(MessageHandler(
            filters.TEXT & filters.Regex(r"^https?://localhost"), self._owner_only(self.on_oauth_reply)))
        self.app.add_handler(MessageHandler(
            filters.VIDEO | filters.Document.VIDEO, self._owner_only(self.on_flow_clip)))
        self.app.add_handler(CallbackQueryHandler(self.on_button))
        # Tanilmagan har qanday xabar: egasiga yo'l-yo'riq beramiz ("youtube" kabi slashsiz yozilsa ham).
        self.app.add_handler(MessageHandler(filters.ALL, self._owner_only(self.on_other)))
        self.app.add_error_handler(self.on_error)
        self.app.post_init = self._post_init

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
        ideas = await self.ai.find_ideas(count, await self.all_lessons() + self.db.recent_topics())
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
        lines += ["", f"⏰ Joylash vaqtlari: {', '.join(self.post_times()) or 'yo`q'}"]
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
            await update.message.reply_text("Hozir video kutilmayapti. Flow rejimi: /flow")
            return
        media_obj = update.message.video or update.message.document
        clips = self._flow_clips(vid)
        target = Path(vid["path"]).parent / f"clip{len(clips) + 1}.mp4"
        f = await media_obj.get_file(read_timeout=120)
        await f.download_to_drive(target, read_timeout=300)
        clips = self._flow_clips(vid)
        need = len(json.loads((Path(vid["path"]).parent / "script.json").read_text())["scenes"])
        if len(clips) >= need:
            await update.message.reply_text(f"✅ #{vid['id']}: {len(clips)}/{need} qabul qilindi. "
                                            "Ulab, tekshiryapman...")
            self.spawn(self.finish_flow(vid["id"]))
        else:
            kb = InlineKeyboardMarkup([[InlineKeyboardButton(
                "🎬 Shu bilan yig'ish", callback_data=f"fdone:{vid['id']}")]])
            await update.message.reply_text(f"📥 #{vid['id']}: {len(clips)}/{need} qabul qilindi. "
                                            "Keyingisini yuboring.",
                                            reply_markup=kb)

    async def finish_flow(self, video_id: int) -> None:
        vid = self.db.video(video_id)
        if not vid or vid["status"] != "flow_wait":
            return
        self.db.set_video_status(video_id, "flow_build")
        workdir = Path(vid["path"]).parent
        script = json.loads((workdir / "script.json").read_text())
        try:
            path = await asyncio.to_thread(media.join_flow_clips, self._flow_clips(vid), Path(vid["path"]))
        except Exception as exc:
            log.exception("Flow videolarini ulashda xato")
            self.db.set_video_status(video_id, "flow_wait")
            await self.say(f"❌ Ulab bo'lmadi: <code>{html.escape(str(exc)[:300])}</code>")
            return
        note = ""
        if self.db.get("subs", True):
            try:
                planned = re.findall(r"ONLY \w+ speaks[^:]*:\s*[\"'](.+?)[\"']", " ".join(script["scenes"]))
                words = await self.ai.transcribe_words(path, planned)
                if len(words) >= 5:
                    tmp_out = path.with_name("subtitled.mp4")
                    await asyncio.to_thread(subs.burn, path, words, tmp_out)
                    tmp_out.replace(path)
                else:
                    note += "\n\nℹ️ Subtitr qo'shilmadi (so'zlar aniqlanmadi)."
            except Exception:
                log.exception("Subtitr qo'shishda xato")
                note += "\n\nℹ️ Subtitr qo'shilmadi (xato)."
        try:
            check = await self.ai.check_omni_video(path, script)
            if not check.get("ok"):
                note += f"\n\n⚠️ AI tekshiruvi: <i>{html.escape(str(check.get('issues', ''))[:400])}</i>"
        except Exception:
            log.exception("Flow videosini tekshirishda xato")
        for c in self._flow_clips(vid):
            c.unlink(missing_ok=True)
        self.db.set_video_status(video_id, "draft")
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Tasdiqlash", callback_data=f"q:{video_id}"),
             InlineKeyboardButton("🔁 Qayta (Flow)", callback_data=f"fredo:{video_id}")],
            [InlineKeyboardButton("❌ O'chirish", callback_data=f"del:{video_id}")],
        ])
        with open(path, "rb") as f:
            await self.app.bot.send_video(
                self.owner_id, f, caption=f"#{video_id} <b>{html.escape(script['title'])}</b>{note}",
                parse_mode=ParseMode.HTML, reply_markup=kb, supports_streaming=True, width=720, height=1280,
                read_timeout=300, write_timeout=300)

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
                self.spawn(self.generate(idea["topic"]))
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
            await self._send_flow_prompts(vid["id"], script)
            return
        if action == "q":
            self.db.set_video_status(vid["id"], "queued")
            await self._drop_buttons(q)
            await self.say(f"✅ #{vid['id']} tasdiqlandi. Belgilangan vaqtda joylanadi. "
                           f"Navbatda: {len(self.db.queue())} ta.")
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
                       "Auditoriya: <b>Ha, bolalar uchun</b> ni tanlang.")
        self.db.set_video_status(vid["id"], "uploaded",
                                 uploaded_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        self._archive(vid)
        self._cleanup(vid)

    async def job_post(self, ctx: ContextTypes.DEFAULT_TYPE) -> None:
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
                ideas = await self.ai.find_ideas(6, await self.all_lessons() + self.db.recent_topics())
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
            advice = await self.ai.weekly_advice({"channel": ch, **week})
        except Exception as exc:
            log.exception("Tahlil xatosi")
            await self.say(f"⚠️ Takliflar tayyorlanmadi: {html.escape(str(exc)[:300])}")
            return
        text = [f"🧠 <b>Tahlil</b>\n{html.escape(advice['summary'])}", "", "<b>💡 Takliflar:</b>"]
        text += [f"• {html.escape(s)}" for s in advice["suggestions"]]
        text += ["", "<b>📝 Kelasi hafta mavzulari:</b>"]
        text += [f"• {html.escape(t)}" for t in advice["next_topics"]]
        self.db.add_ideas([{"topic": t, "hook": ""} for t in advice["next_topics"]])
        text += ["", "(Bu mavzular g'oyalar ro'yxatiga qo'shildi.)"]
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
