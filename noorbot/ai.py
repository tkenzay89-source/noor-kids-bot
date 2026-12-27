"""Matn AI (Claude yoki Gemini): mavzu g'oyalari, video ssenariysi, haftalik tahlil."""
from __future__ import annotations

import json
from pathlib import Path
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
# Har videoda bir xil qahramonlar: tomoshabin ularni taniydi va kanalga bog'lanadi.
CHARACTERS = (
    "Recurring characters: Ali, a cheerful 6-year-old Muslim boy with a small white kufi cap "
    "and a light green tunic; Zahro, his 6-year-old sister in a modest soft pink hijab and "
    "long dress. Same look in every image."
)

# O'zbekcha Flow videolarining qahramonlari (2026-dekabr rejasi). Ko'rinishi har sahnada aynan shu so'zlar
# bilan yoziladi, shunda Flow (Veo) ularni bir xil chizadi. Kenzay boshqacha ko'rinish tanlasa, shu yerda o'zgartiriladi.
# Ko'rinish Kenzayning ssenariylar faylidagi (noor-kids-5-short.md) tavsif bilan bir xil.
UZ_KIDS = (
    "Umar: a 6-year-old boy with big brown eyes, white knitted skullcap and sage green tunic. "
    "Oysha: his 5-year-old little sister with a pink hijab and cream floral dress."
)
UZ_LANG = "Uzbek (Latin script, natural Tashkent pronunciation)"

META_SCHEMA = {
    "type": "object",
    "properties": {"title": {"type": "string"}, "description": {"type": "string"},
                   "tags": {"type": "array", "items": {"type": "string"}}},
    "required": ["title", "description", "tags"],
    "additionalProperties": False,
}

REPEAT_SCHEMA = {
    "type": "object",
    "properties": {"repeat": {"type": "boolean"}, "match": {"type": "string"}},
    "required": ["repeat", "match"],
}

WORDS_SCHEMA = {
    "type": "object",
    "properties": {"words": {"type": "array", "items": {"type": "object", "properties": {
        "word": {"type": "string"}, "start": {"type": "number"}, "end": {"type": "number"}},
        "required": ["word", "start", "end"]}}},
    "required": ["words"],
}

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

OMNI_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "description": {"type": "string"},
        "tags": {"type": "array", "items": {"type": "string"}},
        "narration": {"type": "string"},
        "scenes": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["title", "description", "tags", "narration", "scenes"],
    "additionalProperties": False,
}

FLOW_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "description": {"type": "string"},
        "tags": {"type": "array", "items": {"type": "string"}},
        "narration": {"type": "string"},
        "scenes": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["title", "description", "tags", "narration", "scenes"],
    "additionalProperties": False,
}

CHECK_SCHEMA = {
    "type": "object",
    "properties": {"transcript": {"type": "string"}, "ok": {"type": "boolean"},
                   "issues": {"type": "string"}},
    "required": ["transcript", "ok", "issues"],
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
        # Bot bazadagi "lang" sozlamasiga qarab buni "uz" qiladi (o'zbekcha kanal rejimi).
        self.lang = "uz" if cfg.video_language.lower().startswith(("uz", "o'z")) else "en"
        self.scene_count = 5  # o'zbekcha videoda nechta 8 soniyalik sahna (bot bazadagi sozlamadan o'rnatadi)
        if cfg.llm_provider == "claude":
            self.client = anthropic.AsyncAnthropic(api_key=cfg.anthropic_api_key)
        else:
            from google import genai

            self.gemini = genai.Client(api_key=cfg.gemini_api_key)

    @property
    def uzbek(self) -> bool:
        return self.lang == "uz"

    @property
    def uz_seconds(self) -> str:
        return f"{self.scene_count * 8 - 4}-{self.scene_count * 8}"

    @property
    def video_language(self) -> str:
        if self.uzbek:
            return "o'zbek tili (lotin yozuvi)"
        return self.cfg.video_language if self.cfg.video_engine == "omni" else self.cfg.channel_language

    def _system(self) -> str:
        return (
            f"Sen \"{self.cfg.channel_name}\" YouTube kanalining kontent muharririsan.\n"
            f"Kanal mavzusi: {self.cfg.channel_topic}.\n"
            f"Video tili: {self.video_language}. "
            "Kanal egasiga ko'rinadigan mavzu nomlari o'zbek tilida bo'lsin.\n"
            f"{SAFETY_RULES}"
        )

    async def _json(self, prompt: str, schema: dict, effort: str = "medium") -> dict:
        if self.cfg.llm_provider == "gemini":
            return await self._gemini_json(prompt, schema)
        return await self._claude_json(prompt, schema, effort)

    async def _gemini_json(self, prompt: str, schema: dict) -> dict:
        from google.genai import types

        response = await self.gemini.aio.models.generate_content(
            model=self.cfg.gemini_text_model,
            contents=prompt,
            config=types.GenerateContentConfig(
                system_instruction=self._system(),
                response_mime_type="application/json",
                response_json_schema=schema,
            ),
        )
        if not response.text:
            raise AIError("Gemini javob bermadi (xavfsizlik filtri bo'lishi mumkin). "
                          "Boshqa mavzu tanlang.")
        return json.loads(response.text)

    async def _claude_json(self, prompt: str, schema: dict, effort: str) -> dict:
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

    async def same_lesson(self, topic: str, past: list[str]) -> bool:
        """Yangi mavzu avvalgi videolardan biri bilan bir xil odob/duo haqidami?"""
        if not past:
            return False
        past_txt = "\n".join(f"- {t}" for t in past)
        prompt = (
            "Bolalar kanalida quyidagi videolar allaqachon bor:\n"
            f"{past_txt}\n\nYangi mavzu: {topic}\n"
            "Agar yangi mavzu shulardan biri bilan asosan BIR XIL odob yoki duoni o'rgatsa "
            "(boshqa so'zlar, boshqa vaziyat yoki boshqa sarlavha bo'lsa ham), repeat=true, "
            "match=o'sha video. Aks holda repeat=false, match=''."
        )
        data = await self._json(prompt, REPEAT_SCHEMA, effort="low")
        return bool(data.get("repeat"))

    async def find_ideas(self, count: int, recent: list[str], extra: str = "") -> list[dict]:
        recent_txt = "\n".join(f"- {t}" for t in recent) or "(hali yo'q)"
        prompt = (
            f"Kanal uchun {count} ta yangi YouTube Shorts mavzusini taklif qil.\n"
            f"Har biri {self.uz_seconds if self.uzbek else self.cfg.video_seconds} soniyalik bitta qisqa video "
            "uchun: bitta aniq "
            "odob yoki bitta qisqa duo, bolalarga qiziq kundalik vaziyat orqali. "
            "Bolalar va ota-onalar qidiradigan, mavsumga mos (hozirgi sana, yaqin bayramlar) "
            "mavzularni tanla.\n"
            f"Avval ishlatilgan mavzular (takrorlama, boshqa so'zlar bilan ham bir xil odob/duoni "
            f"qayta taklif qilma):\n{recent_txt}\n"
            f"{extra}\n"
            "topic: mavzu nomi; hook: videoning birinchi 2 soniyasida aytiladigan qiziqtiruvchi gap."
        )
        data = await self._json(prompt, IDEAS_SCHEMA)
        return data["ideas"][:count]

    async def write_omni_script(self, topic: str) -> dict:
        """Gemini Omni uchun ~30 soniyalik, 3 sahnali to'liq hikoya (har sahna ~10 s, bitta davomli video)."""
        lang = self.cfg.video_language
        brand = self.cfg.brand
        prompt = (
            f"Topic: {topic}\n\n"
            f"Write ONE ~30-second vertical YouTube Short (Islamic cartoon for kids) in {lang}: a complete little "
            "story from beginning to end, told in exactly 3 scenes of ~10 seconds that continue one another.\n"
            "Story shape (like our best video 'Helping Mom'): scene 1 = hook + small everyday problem or situation "
            "(a child notices something, makes a mistake, or has a choice); scene 2 = the child does the right "
            "Islamic manner, a family member reacts warmly; scene 3 = happy ending, then a child looks at the "
            "camera and says the lesson in one short sentence, everyone smiles and waves goodbye.\n"
            "Characters (refer to them ONLY with these tags, and in every scene say 'keep faces, fair light skin, "
            "hair and clothes exactly identical to the reference images'): <IMAGE_REF_0> = Ali, 6-year-old boy, "
            "fair light skin, white kufi, light green thobe; <IMAGE_REF_1> = Zahro, his 5-year-old little sister, "
            "fair light skin, soft pink hijab, cream floral dress; <IMAGE_REF_2> = Mom, fair light skin, beige "
            "hijab, long cream dress (only if the story needs her). Use 2-3 characters. No dad, no other people.\n"
            "Dialogue: no narrator; the characters talk to each other. Per scene at most 2 short lines, total "
            "about 35-50 words. Short, simple, common English words; Arabic phrases in simple Latin letters and "
            "never with English endings (no 'Allah's').\n"
            "Return:\n"
            "- scenes: exactly 3 detailed ENGLISH prompts for an AI video model, one per scene. Scene 1 starts with "
            "'Cute colorful 3D Pixar-style Islamic cartoon for young children, vertical 9:16, about 10 seconds'. "
            "Scenes 2 and 3 start with 'Continue the same video seamlessly for about 10 more seconds, same "
            "style, same place unless the story moves, same characters'. Each scene: ONE continuous shot, no cuts "
            "inside the scene, gentle camera; and a strict SPEECH TIMELINE in seconds, e.g. '0-2s: no speech, ... "
            "2-4s: ONLY Ali speaks, facing the camera in a medium close-up, his lips move: \"...\" — everyone "
            "else keeps their mouth closed. 5-8s: ONLY Mom speaks ...'. Never two voices at once; the speaker's "
            "face is clearly visible; non-speakers keep mouths closed. Voices (say it in every scene): Ali = high "
            "sweet voice of a real 6-year-old little boy; Zahro = very high, tiny, sweet voice of a real "
            "5-year-old little girl (NEVER an adult woman's voice); Mom = warm gentle young woman's voice; all "
            f"speak native {lang} (for English: clear standard American English), slowly and clearly, every word "
            "pronounced correctly. Soft cheerful background music; 'Bright clean animation, no text or letters "
            "on screen.' Never show prophets, angels or sacred figures.\n"
            "- narration: all spoken lines of the whole video in order, one per line as 'Speaker: text'.\n"
            f"- title: like '<Lesson in {lang}> <emoji> | Islamic Cartoon for Kids | {brand} #Shorts' "
            "(max 90 chars).\n"
            f"- description: 1-2 sentences in {lang} + hashtags #{brand.replace(' ', '')} #MuslimKids "
            "#IslamicCartoon #IslamForKids #KidsShorts.\n"
            "- tags: 8-12 keywords."
        )
        data = await self._json(prompt, OMNI_SCHEMA, effort="high")
        data["scenes"] = [x for x in data.get("scenes", []) if x.strip()][:3]
        if not data["scenes"]:
            raise AIError("Ssenariyda sahnalar yo'q.")
        data["video_prompt"] = "\n\n".join(f"SCENE {i + 1}: {x}" for i, x in enumerate(data["scenes"]))
        return data

    async def write_flow_script(self, topic: str) -> dict:
        """Google Flow (Veo) uchun mustaqil 8 soniyalik sahnalar: egasi ularni Flow'ga qo'yadi."""
        if self.uzbek:
            return await self._write_flow_script_uz(topic)
        brand = self.cfg.brand
        prompt = (
            f"Topic: {topic}\n\n"
            "Write ONE ~32-second vertical YouTube Short (Islamic cartoon for kids) in English as a complete "
            "little story in exactly 4 scenes of 8 seconds: 1 = hook / small problem, 2 = the right Islamic "
            "manner, 3 = warm reaction / happy result, 4 = both children look at the camera, one says the lesson "
            "in one short sentence, the other says 'Bye-bye, friends!' and they wave.\n"
            "Each scene is generated SEPARATELY in Google Flow (Veo), so every scene prompt must be fully "
            "self-contained and start with: 'Cute colorful 3D Pixar-style Islamic cartoon for young children, "
            "vertical portrait framing, 8 seconds, one continuous shot, no text, no numbers, no captions on screen.' Then the setting (same place in "
            "all scenes, described the same way), then ALWAYS these exact character descriptions: 'Ali: 6-year-old "
            "boy, fair light skin, short black hair, big brown eyes, white crocheted kufi cap, light green long "
            "thobe. Zahro: his 5-year-old little sister, fair light skin, big brown eyes, soft pink hijab, cream "
            "floral long dress.' (Mom only if really needed: 'Mom: young kind mother, fair light skin, beige "
            "hijab, long cream dress' — she may speak with a warm gentle young woman's voice.) Then a strict "
            "timeline in seconds: at most 1-2 short spoken lines per scene, 'ONLY <name> speaks' with a medium "
            "close-up on the speaker, others keep mouths closed; voices: Ali = high sweet voice of a real 6-year-"
            "old boy, Zahro = very high tiny sweet voice of a real 5-year-old little girl (never an adult "
            "woman), clear American English. End with 'Soft cheerful background music.' Max 110 words per scene. "
            "Short simple words; Arabic phrases in simple Latin letters, never with English endings. Never show "
            "prophets, angels or sacred figures.\n"
            "Return scenes (4 prompts), narration (all lines in order, 'Speaker: text' per line), "
            f"title like '<Lesson> <emoji> | Islamic Cartoon for Kids | {brand} #Shorts' (max 90 chars), "
            f"description (1-2 sentences + #{brand.replace(' ', '')} #MuslimKids #IslamicCartoon #IslamForKids "
            "#KidsShorts), tags (8-12)."
        )
        data = await self._json(prompt, FLOW_SCHEMA, effort="high")
        data["scenes"] = [x for x in data.get("scenes", []) if x.strip()][:4]
        if not data["scenes"]:
            raise AIError("Ssenariyda sahnalar yo'q.")
        data["video_prompt"] = "\n\n".join(f"SCENE {i + 1}: {x}" for i, x in enumerate(data["scenes"]))
        return data

    async def _write_flow_script_uz(self, topic: str) -> dict:
        """O'zbekcha: Umar va Oysha, N ta 8 soniyalik sahna (standart 5 ta, jami ~40 s)."""
        n = self.scene_count
        shape = ("1 = hook / small everyday problem, 2 = the problem grows or the child hesitates, 3 = the child "
                 "remembers or learns the right Islamic manner, 4 = the child does it and a family member reacts "
                 "warmly, 5 = happy ending, then a child looks at the camera and says the lesson in one short "
                 "sentence" if n >= 5 else
                 "1 = hook / small everyday problem, 2 = the child does the right Islamic manner and a family "
                 "member reacts warmly, last = happy ending, a child says the lesson to the camera")
        prompt = (
            f"Mavzu: {topic}\n\n"
            f"Write ONE ~{n * 8}-second vertical YouTube Short (Islamic cartoon for Uzbek kids) whose spoken lines "
            f"are in {UZ_LANG}: a complete little story that explains the topic well, in exactly {n} scenes of "
            f"8 seconds: {shape}.\n"
            "Each scene is generated SEPARATELY in Google Flow (Veo), so every scene prompt must be fully "
            "self-contained, written in ENGLISH (only the spoken lines are Uzbek, in quotes), and start with: "
            "'Cute colorful 3D Pixar-style Islamic cartoon for young children, vertical portrait framing, "
            "8 seconds, one continuous shot, no text, no numbers, no captions on screen.' Then the setting "
            "(an Uzbek family home or courtyard; same place in all scenes, described the same way), then ALWAYS "
            f"these exact character descriptions: '{UZ_KIDS}' (Mom only if really needed: 'Oyi: young kind "
            "Uzbek mother, fair light skin, beige hijab, long cream dress' — warm gentle young woman's voice.) "
            "Then a strict timeline in seconds: at most 1-2 short spoken lines per scene, 'ONLY <name> speaks' "
            "with a medium close-up on the speaker, others keep mouths closed; voices: Umar = high sweet voice "
            "of a real 6-year-old boy, Oysha = very high tiny sweet voice of a real 5-year-old little girl "
            "(never an adult woman); they speak native Uzbek slowly and clearly. End with 'Soft cheerful "
            "background music.' Max 110 words per scene. Spoken lines: short, simple everyday Uzbek words a "
            "5-year-old understands; Arabic phrases as Uzbeks say them (Bismillah, Alhamdulillah, Assalomu "
            "alaykum). Never show prophets, angels or sacred figures.\n"
            f"Return scenes ({n} prompts), narration (all spoken lines in order, 'Ism: matn' per line), "
            f"title in Uzbek like '<Qiziq savol yoki dars> <emoji> | {self.cfg.brand} #shorts' (max 90 chars), "
            "description (1-2 Uzbek sentences + #NoorKids #bolalaruchun #multfilm #odob #shorts), "
            "tags (8-12, Uzbek)."
        )
        data = await self._json(prompt, FLOW_SCHEMA, effort="high")
        data["scenes"] = [x for x in data.get("scenes", []) if x.strip()][:n]
        if not data["scenes"]:
            raise AIError("Ssenariyda sahnalar yo'q.")
        data["video_prompt"] = "\n\n".join(f"SCENE {i + 1}: {x}" for i, x in enumerate(data["scenes"]))
        return data

    async def write_meta(self, name: str, lines: list[str], transcript: str = "") -> dict:
        """Kenzay o'zi yozgan ssenariy uchun YouTube sarlavha, tavsif va teglar (o'zbekcha)."""
        prompt = (
            f"YouTube Shorts (bolalar uchun islomiy multfilm, qahramonlar Umar va Oysha) nomi: {name}\n"
            f"Ssenariy qatorlari:\n" + ("\n".join(lines) or "(berilmagan)") + "\n"
            f"Videoda eshitilgan matn: {transcript or '(yo`q)'}\n\n"
            "O'zbek tilida (lotin) yoz:\n"
            f"- title: videoning nomini saqlab, qiziq qilib, 1 ta emoji va oxirida '| {self.cfg.brand} #shorts' "
            "(90 belgidan oshmasin).\n"
            "- description: 1-2 sodda gap (ota-onaga qaratilgan, videodagi odobni aytadi) + "
            "#NoorKids #bolalaruchun #multfilm #odob #shorts.\n"
            "- tags: 8-12 ta o'zbekcha kalit so'z (bolalar multfilmi, odob, islomiy multfilm, ...)."
        )
        return await self._json(prompt, META_SCHEMA, effort="low")

    async def transcribe_words(self, path: Path, planned: list[str]) -> list[dict]:
        """Videodagi har bir so'zning vaqtini aniqlaydi (subtitr uchun)."""
        import subprocess
        import tempfile

        from google.genai import types
        with tempfile.TemporaryDirectory() as tmp:
            mp3 = Path(tmp) / "a.mp3"
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", "16000",
                            "-c:a", "libmp3lame", "-b:a", "64k", str(mp3)], check=True)
            audio = mp3.read_bytes()
        hint = "\n".join(f"- {line}" for line in planned)
        prompt = (
            f"Transcribe every spoken word of this kids cartoon audio ({UZ_LANG if self.uzbek else 'English'}, "
            "children's voices). "
            "Return each word with its start and end time in seconds from the start of the audio, as precisely "
            "as possible (to 0.05 s). Ignore music. If planned lines are given below, use their exact spelling "
            "for the words you hear (Arabic phrases like Bismillah, Alhamdulillah keep this spelling), but list "
            "only what is really said, in order, and never repeat a word that is said once. Uzbek words are "
            "written in standard Uzbek Latin spelling (o', g', sh, ch).\n"
            f"Planned lines:\n{hint}")
        response = await self.gemini.aio.models.generate_content(
            model=self.cfg.gemini_text_model,
            contents=[types.Part.from_bytes(data=audio, mime_type="audio/mp3"), prompt],
            config=types.GenerateContentConfig(
                response_mime_type="application/json", response_json_schema=WORDS_SCHEMA))
        words = json.loads(response.text or '{"words": []}')["words"]
        return sorted(words, key=lambda w: w["start"])

    async def check_uz_video(self, path: Path, script: dict) -> dict:
        """O'zbekcha Flow videosi: gaplar, talaffuz, bolalar ovozi va sahnalar uzilmasligi."""
        from google.genai import types

        planned = script.get("narration") or "(not given: judge only what you hear)"
        prompt = (
            f"You are a strict quality checker for a kids cartoon made of {script.get('need') or self.scene_count} "
            "separately generated "
            "8-second scenes. Spoken language: Uzbek (Latin). Main characters: Umar (6-year-old boy) and Oysha "
            "(5-year-old girl); family members (Oyi = mother, Dada = father, Buvi = grandmother) and pets may "
            f"also appear.\nPlanned speech:\n{planned}\n\n"
            + (f"Scene {script['voice_scene']} has a voice recorded by a real person and added afterwards: do "
               "not report its lip sync or that it sounds like a real human; only check that the words are "
               "clear and correct.\n\n" if script.get("voice_scene") else "")
            + "Big white captions at the top of the frame and "
            "colorful kids subtitles in the lower part of the frame are INTENTIONAL: never report "
            "them as a problem. Check: (1) each line is voiced by the right character and only the speaker's "
            "lips move; (2) no two voices overlap; (3) transcribe every word and compare with the planned lines "
            "(if given): no missing, extra or garbled words; (4) the Uzbek sounds natural, like a native "
            "speaker (not Turkish, Kazakh, Russian or a foreign accent; o', g', q, x, h pronounced correctly); "
            "(5) children sound like real small children (the girl not like an adult woman); (6) Umar and "
            "Oysha look the same in all scenes (face, skin tone, clothes); (7) no on-screen text or letters "
            "other than the captions and subtitles; (8) nothing inappropriate for small Muslim children. "
            "ok=true only if all pass. transcript: what is actually heard. "
            "issues: short Uzbek list of problems (quote wrong words)."
        )
        response = await self.gemini.aio.models.generate_content(
            model=self.cfg.gemini_text_model,
            contents=[types.Part.from_bytes(data=path.read_bytes(), mime_type="video/mp4"), prompt],
            config=types.GenerateContentConfig(
                response_mime_type="application/json", response_json_schema=CHECK_SCHEMA),
        )
        return json.loads(response.text or '{"ok": true, "issues": "", "transcript": ""}')

    async def check_omni_video(self, path: Path, script: dict) -> dict:
        """Tayyor videoni Gemini ko'radi: gapirayotgan qahramon va lab harakati to'g'rimi."""
        from google.genai import types

        from .media import story_refs
        refs = story_refs(self.cfg, script.get("scenes") or [script["video_prompt"]])
        prompt = (
            "You are a strict quality checker for a 10-second kids cartoon. Planned speech:\n"
            f"{script['narration']}\n\nPlanned scene:\n{script['video_prompt']}\n\n"
            "Colorful kids subtitles burned into the lower part of the frame are INTENTIONAL: never report "
            "them as burnt-in text or as a problem. "
            "Watch the video and check: (1) every spoken line is voiced by the right speaker; "
            "(2) the lips of the character who speaks move only during their own line, nobody else's lips "
            "move, and narrator lines are not lip-synced by a character; (3) no two voices overlap; "
            "(4) no jarring scene cuts that confuse who is speaking; (5) transcribe every spoken word and "
            "compare with the planned lines: no missing, extra, garbled or wrong words; (6) every word is "
            "pronounced correctly and clearly, like a native speaker of the planned language (no wrong "
            "stress, swallowed sounds, robotic or foreign accent; Arabic phrases like Bismillah, "
            "Alhamdulillah, Assalamu alaikum pronounced properly); (7) children's lines sound like real "
            "small children (a little girl must NOT sound like an adult woman, a little boy not like a man); "
            "(8) Ali and Zahro look exactly like the two reference images (same face, fair light skin tone, "
            "clothes) — no darker or tanned skin. Be strict on (5)-(8). "
            "ok=true only if all pass. transcript: what is actually heard. "
            "issues: short English list of problems (quote mispronounced words)."
        )
        response = await self.gemini.aio.models.generate_content(
            model=self.cfg.gemini_text_model,
            contents=[types.Part.from_bytes(data=r.read_bytes(), mime_type="image/png")
                      for r in refs] + [
                types.Part.from_bytes(data=path.read_bytes(), mime_type="video/mp4"),
                "The two images above are the reference look of Ali and Zahro.\n" + prompt],
            config=types.GenerateContentConfig(
                response_mime_type="application/json", response_json_schema=CHECK_SCHEMA),
        )
        return json.loads(response.text or '{"ok": true, "issues": ""}')

    async def write_script(self, topic: str) -> dict:
        prompt = (
            f"Mavzu: {topic}\n\n"
            f"Shu mavzuda {self.cfg.video_seconds} soniyalik vertikal YouTube Shorts ssenariysini yoz.\n"
            "- Faqat 3 ta sahna, jami 25-35 so'z (sekin, mehribon o'qilganda "
            f"{self.cfg.video_seconds} soniya).\n"
            "- 1-sahna: qiziq savol yoki vaziyat (Ali yoki Zahro nima qilsin?). "
            "2-sahna: to'g'ri odob va sababi (bo'lsa, qisqa duo). "
            "3-sahna: bir jumlali xulosa va 'Obuna bo'ling!'.\n"
            "- narration: diktor o'qiydigan matn, sahna boshiga 1-2 juda qisqa gap.\n"
            "  Arabcha so'z yoki duo bo'lsa, lotin harflarida o'qilishini yoz (masalan: Bismillah).\n"
            "- caption: ekranda chiqadigan 2-6 so'zlik yozuv.\n"
            f"- image_prompt: rasm uchun INGLIZ tilida tavsif. Uslub: {IMAGE_STYLE}. {CHARACTERS} "
            "Qoidalarga ko'ra payg'ambar, farishta, sahoba yuzi yoki gavdasi bo'lmasin; "
            "bolalar qahramon bo'lsa, ular odobli kiyingan bo'lsin.\n"
            "- title: 60 belgidan qisqa, qiziq sarlavha, oxirida #shorts.\n"
            "- description: 2-3 gap + 3-5 xeshteg.\n"
            "- tags: 8-12 ta kalit so'z."
        )
        data = await self._json(prompt, SCRIPT_SCHEMA, effort="high")
        if not data["scenes"]:
            raise AIError("Ssenariyda sahnalar yo'q.")
        return data

    async def weekly_advice(self, stats: dict, past: list[str] | None = None) -> dict:
        past_txt = "\n".join(f"- {t}" for t in (past or [])) or "(yo'q)"
        prompt = (
            "Quyida kanalning oxirgi 7 kunlik statistikasi (JSON). Uni tahlil qil va "
            "kanal egasiga o'zbek tilida, sodda qilib yoz:\n"
            "- summary: 3-4 gapda nima yaxshi, nima yomon.\n"
            "- suggestions: o'sish uchun 3-5 ta aniq, amaliy maslahat "
            "(sarlavha, birinchi 2 soniya, joylash vaqti, mavzu tanlash va h.k.).\n"
            "- next_topics: kelasi hafta uchun 5 ta YANGI mavzu"
            + (" (qahramonlar Umar va Oysha, qiziq kundalik vaziyat orqali)" if self.uzbek else "") + ". "
            "Quyidagi ro'yxatdagi videolar kanalda allaqachon bor yoki navbatda: ular bilan bir xil odob yoki "
            "duoni (boshqa so'zlar yoki boshqa tilda bo'lsa ham) qayta taklif qilma.\n"
            f"Avvalgi videolar:\n{past_txt}\n\n"
            f"Statistika:\n{json.dumps(stats, ensure_ascii=False, indent=1)}"
        )
        return await self._json(prompt, ADVICE_SCHEMA, effort="high")
