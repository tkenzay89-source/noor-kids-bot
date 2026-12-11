"""Claude bilan ishlash: mavzu g'oyalari, video ssenariysi, haftalik tahlil."""
from __future__ import annotations

import json
import logging

import anthropic

from .config import Config

log = logging.getLogger(__name__)

SAFETY_RULES = """
Qat'iy qoidalar (bolalar uchun islomiy kontent):
- Ma'lumotlar faqat ishonchli, umumqabul qilingan manbalarga (Qur'on, sahih hadislar) asoslansin.
  Shubhali yoki uydirma rivoyatlarni ishlatma. Oyat yoki hadisni aniq bilmasang, keltirma.
- Payg'ambarlar, farishtalar, sahobalar va Alloh hech qachon rasmda tasvirlanmasin
  (yuz, gavda, siluet ham yo'q). Ularni faqat manzara, nur, tabiat, buyumlar orqali ko'rsat.
- Qo'rqituvchi, zo'ravon, siyosiy yoki mazhablararo bahsli mavzular yo'q.
- Til sodda, mehribon, 3-10 yoshli bolaga tushunarli.
"""

IMAGE_STYLE = (
    "cute soft 2D children's book illustration, warm pastel colors, rounded shapes, "
    "gentle lighting, no text, no letters, no watermark, vertical 9:16 composition"
)

IDEAS_SCHEMA = {
    "type": "object",
    "properties": {
        "ideas": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "topic": {"type": "string"},
                    "hook": {"type": "string"},
                },
                "required": ["topic", "hook"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["ideas"],
    "additionalProperties": False,
}

SCRIPT_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "description": {"type": "string"},
        "tags": {"type": "array", "items": {"type": "string"}},
        "scenes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "narration": {"type": "string"},
                    "caption": {"type": "string"},
                    "image_prompt": {"type": "string"},
                },
                "required": ["narration", "caption", "image_prompt"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["title", "description", "tags", "scenes"],
    "additionalProperties": False,
}

ADVICE_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "suggestions": {"type": "array", "items": {"type": "string"}},
        "next_topics": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["summary", "suggestions", "next_topics"],
    "additionalProperties": False,
}


class AIError(RuntimeError):
    pass


class AI:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.client = anthropic.AsyncAnthropic(api_key=cfg.anthropic_api_key)

    def _system(self) -> str:
        return (
            f"Sen \"{self.cfg.channel_name}\" YouTube kanalining kontent muharririsan.\n"
            f"Kanal mavzusi: {self.cfg.channel_topic}.\n"
            f"Video tili: {self.cfg.channel_language}.\n"
            f"{SAFETY_RULES}"
        )

    async def _json(self, prompt: str, schema: dict, effort: str = "medium") -> dict:
        response = await self.client.beta.messages.create(
            model=self.cfg.claude_model,
            max_tokens=16000,
            system=self._system(),
            messages=[{"role": "user", "content": prompt}],
            output_config={
                "effort": effort,
                "format": {"type": "json_schema", "schema": schema},
            },
            # Agar model so'rovni rad etsa, server avtomatik boshqa modelda qayta urinadi.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        if response.stop_reason == "refusal":
            raise AIError("Claude bu so'rovni rad etdi, boshqa mavzu tanlang.")
        if response.stop_reason == "max_tokens":
            raise AIError("Javob juda uzun chiqdi, qayta urinib ko'ring.")
        text = next((b.text for b in response.content if b.type == "text"), None)
        if text is None:
            raise AIError("Claude bo'sh javob qaytardi.")
        return json.loads(text)

    async def find_ideas(self, count: int, recent: list[str], extra: str = "") -> list[dict]:
        recent_txt = "\n".join(f"- {t}" for t in recent) or "(hali yo'q)"
        prompt = (
            f"Kanal uchun {count} ta yangi YouTube Shorts mavzusini taklif qil.\n"
            "Har biri 30-50 soniyalik bitta qisqa video uchun yetarli, aniq va qiziqarli bo'lsin. "
            "Bolalar va ota-onalar qidiradigan, mavsumga mos (hozirgi sana, yaqin bayramlar) "
            "mavzularni tanla.\n"
            f"Avval ishlatilgan mavzular (takrorlama):\n{recent_txt}\n"
            f"{extra}\n"
            "topic: mavzu nomi; hook: videoning birinchi 2 soniyasida aytiladigan qiziqtiruvchi gap."
        )
        data = await self._json(prompt, IDEAS_SCHEMA)
        return data["ideas"][:count]

    async def write_script(self, topic: str) -> dict:
        prompt = (
            f"Mavzu: {topic}\n\n"
            "Shu mavzuda 35-50 soniyalik vertikal YouTube Shorts ssenariysini yoz.\n"
            "- 5-7 ta sahna. Birinchi sahna kuchli savol yoki qiziq fakt bilan boshlansin.\n"
            "- narration: diktor o'qiydigan matn, sahna boshiga 1-2 qisqa gap.\n"
            "  Arabcha so'z yoki duo bo'lsa, lotin harflarida o'qilishini yoz (masalan: Bismillah).\n"
            "- caption: ekranda chiqadigan 2-6 so'zlik yozuv.\n"
            f"- image_prompt: rasm uchun INGLIZ tilida tavsif. Uslub: {IMAGE_STYLE}. "
            "Qoidalarga ko'ra payg'ambar, farishta, sahoba yuzi yoki gavdasi bo'lmasin; "
            "bolalar qahramon bo'lsa, ular odobli kiyingan bo'lsin.\n"
            "- Oxirgi sahna: qisqa xulosa va 'Obuna bo'ling' degan mehribon chaqiriq.\n"
            "- title: 60 belgidan qisqa, qiziq sarlavha, oxirida #shorts.\n"
            "- description: 2-3 gap + 3-5 xeshteg.\n"
            "- tags: 8-12 ta kalit so'z."
        )
        data = await self._json(prompt, SCRIPT_SCHEMA, effort="high")
        if not data["scenes"]:
            raise AIError("Ssenariyda sahnalar yo'q.")
        return data

    async def weekly_advice(self, stats: dict) -> dict:
        prompt = (
            "Quyida kanalning oxirgi 7 kunlik statistikasi (JSON). Uni tahlil qil va "
            "kanal egasiga o'zbek tilida, sodda qilib yoz:\n"
            "- summary: 3-4 gapda nima yaxshi, nima yomon.\n"
            "- suggestions: o'sish uchun 3-5 ta aniq, amaliy maslahat "
            "(sarlavha, birinchi 2 soniya, joylash vaqti, mavzu tanlash va h.k.).\n"
            "- next_topics: kelasi hafta uchun 5 ta mavzu.\n\n"
            f"{json.dumps(stats, ensure_ascii=False, indent=1)}"
        )
        return await self._json(prompt, ADVICE_SCHEMA, effort="high")
