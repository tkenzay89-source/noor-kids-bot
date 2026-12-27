"""Ovoz (ElevenLabs), rasm (OpenAI yoki zaxira) va video yig'ish (ffmpeg)."""
from __future__ import annotations

import base64
import json
import logging
import random
import os
import subprocess
import textwrap
from pathlib import Path

import httpx
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .config import Config

log = logging.getLogger(__name__)

W, H = 1080, 1920
FPS = 30
FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
    "/Library/Fonts/Arial Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
]
PALETTES = [
    ((255, 214, 165), (253, 255, 182)),
    ((202, 255, 191), (155, 246, 255)),
    ((160, 196, 255), (189, 178, 255)),
    ((255, 198, 255), (255, 173, 173)),
]


def _font(size: int) -> ImageFont.FreeTypeFont:
    for path in FONT_CANDIDATES:
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default(size)


def _run(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg xatosi: {proc.stderr[-800:]}")


def audio_duration(path: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
        capture_output=True, text=True, check=True,
    ).stdout
    return float(json.loads(out)["format"]["duration"])


# ---------------- Ovoz ----------------

_voice_cache: dict[str, str] = {}


def pick_voice(cfg: Config) -> str:
    """ELEVENLABS_VOICE_ID berilmasa, akkauntdagi ovozlardan mehribon ayol ovozini tanlaydi."""
    if cfg.elevenlabs_voice_id:
        return cfg.elevenlabs_voice_id
    if "id" in _voice_cache:
        return _voice_cache["id"]
    resp = httpx.get("https://api.elevenlabs.io/v1/voices",
                     headers={"xi-api-key": cfg.elevenlabs_api_key}, timeout=60)
    resp.raise_for_status()
    voices = resp.json().get("voices", [])
    if not voices:
        raise RuntimeError("ElevenLabs akkauntida ovoz topilmadi")

    def score(v: dict) -> int:
        labels = {k: str(val).lower() for k, val in (v.get("labels") or {}).items()}
        name = v.get("name", "").lower()
        return (
            (3 if labels.get("gender") == "female" else 0)
            + (2 if any(w in " ".join(labels.values()) for w in ("warm", "soft", "calm", "friendly")) else 0)
            + (2 if name.startswith(("sarah", "rachel", "matilda", "alice", "lily")) else 0)
            + (1 if v.get("category") == "premade" else 0)
        )

    best = max(voices, key=score)
    log.info("ElevenLabs ovozi tanlandi: %s (%s)", best.get("name"), best["voice_id"])
    _voice_cache["id"] = best["voice_id"]
    return best["voice_id"]


def tts(cfg: Config, text: str, out: Path) -> Path:
    url = f"https://api.elevenlabs.io/v1/text-to-speech/{pick_voice(cfg)}"
    resp = httpx.post(
        url,
        params={"output_format": "mp3_44100_128"},
        headers={"xi-api-key": cfg.elevenlabs_api_key, "accept": "audio/mpeg"},
        json={"text": text, "model_id": cfg.elevenlabs_model},
        timeout=120,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"ElevenLabs xatosi {resp.status_code}: {resp.text[:300]}")
    out.write_bytes(resp.content)
    return out


# ---------------- Rasm ----------------

def generate_image(cfg: Config, prompt: str, out: Path, seed_text: str,
                   reference: Path | None = None) -> Path:
    try:
        if cfg.image_provider == "gemini":
            return _gemini_image(cfg, prompt, out, reference)
        if cfg.image_provider == "openai":
            return _openai_image(cfg, prompt, out)
    except Exception as exc:  # rasm chiqmasa ham video to'xtamasin
        log.warning("Rasm generatsiyasi o'xshamadi, zaxira fon ishlatiladi: %s", exc)
    return fallback_image(out, seed_text)


def _gemini_image(cfg: Config, prompt: str, out: Path, reference: Path | None) -> Path:
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=cfg.gemini_api_key)
    contents: list = [prompt]
    if reference and reference.exists():
        # Birinchi sahna rasmi namuna: qahramonlar har sahnada bir xil ko'rinsin.
        contents = [
            Image.open(reference),
            "Use the attached image ONLY as the reference for the characters' faces, hair, "
            "clothes and the art style; keep them identical. New scene: " + prompt,
        ]
    resp = client.models.generate_content(
        model=cfg.gemini_image_model,
        contents=contents,
        config=types.GenerateContentConfig(
            response_modalities=["IMAGE"],
            image_config=types.ImageConfig(aspect_ratio="9:16"),
        ),
    )
    for cand in resp.candidates or []:
        for part in (cand.content.parts if cand.content else None) or []:
            if part.inline_data and part.inline_data.data:
                tmp = out.with_suffix(".raw")
                tmp.write_bytes(part.inline_data.data)
                _cover(Image.open(tmp)).save(out)
                tmp.unlink(missing_ok=True)
                return out
    raise RuntimeError("Gemini rasm qaytarmadi")


def _openai_image(cfg: Config, prompt: str, out: Path) -> Path:
    from openai import OpenAI

    client = OpenAI(api_key=cfg.openai_api_key)
    result = client.images.generate(
        model=cfg.openai_image_model, prompt=prompt, size="1024x1536", n=1
    )
    item = result.data[0]
    if getattr(item, "b64_json", None):
        raw = base64.b64decode(item.b64_json)
    else:
        raw = httpx.get(item.url, timeout=60).content
    tmp = out.with_suffix(".raw.png")
    tmp.write_bytes(raw)
    _cover(Image.open(tmp)).save(out)
    tmp.unlink(missing_ok=True)
    return out


def fallback_image(out: Path, seed_text: str) -> Path:
    """Kalit bo'lmasa: chiroyli rangli gradient fon (yulduzcha va doiralar bilan)."""
    rnd = random.Random(seed_text)
    top, bottom = rnd.choice(PALETTES)
    img = Image.new("RGB", (W, H), top)
    draw = ImageDraw.Draw(img)
    for y in range(H):
        t = y / H
        color = tuple(int(top[i] * (1 - t) + bottom[i] * t) for i in range(3))
        draw.line([(0, y), (W, y)], fill=color)
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    for _ in range(14):
        r = rnd.randint(40, 180)
        x, y = rnd.randint(0, W), rnd.randint(0, H)
        od.ellipse([x - r, y - r, x + r, y + r], fill=(255, 255, 255, rnd.randint(40, 90)))
    overlay = overlay.filter(ImageFilter.GaussianBlur(6))
    img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")
    img.save(out)
    return out


def _cover(img: Image.Image) -> Image.Image:
    img = img.convert("RGB")
    scale = max(W / img.width, H / img.height)
    img = img.resize((round(img.width * scale), round(img.height * scale)), Image.LANCZOS)
    left, top = (img.width - W) // 2, (img.height - H) // 2
    return img.crop((left, top, left + W, top + H))


def make_overlay(caption: str, out: Path, brand: str) -> Path:
    """Shaffof qatlam: pastda sarlavha, tepada kanal nomi (kattalashtirishdan ta'sirlanmaydi)."""
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)

    font = _font(88)
    lines = textwrap.wrap(caption.upper(), width=16)[:3]
    line_h = 108
    block_h = line_h * len(lines) + 60
    y0 = int(H * 0.74)
    d.rounded_rectangle([60, y0, W - 60, y0 + block_h], radius=48, fill=(0, 0, 0, 120))
    for i, line in enumerate(lines):
        tw = d.textlength(line, font=font)
        d.text(
            ((W - tw) / 2, y0 + 30 + i * line_h), line, font=font,
            fill=(255, 255, 255, 255), stroke_width=6, stroke_fill=(40, 40, 90, 255),
        )

    bfont = _font(46)
    bw = d.textlength(brand, font=bfont)
    d.rounded_rectangle([(W - bw) / 2 - 30, 90, (W + bw) / 2 + 30, 170], radius=40,
                        fill=(255, 255, 255, 200))
    d.text(((W - bw) / 2, 104), brand, font=bfont, fill=(30, 90, 60, 255))

    layer.save(out)
    return out


# ---------------- Video ----------------

def scene_clip(image: Path, overlay: Path, audio: Path, out: Path, index: int) -> Path:
    dur = audio_duration(audio) + 0.35
    frames = int(dur * FPS) + 1
    # Sekin "Ken Burns" kattalashtirish; juft/toq sahnalarda yo'nalish almashadi.
    zoom = "min(zoom+0.0009,1.15)" if index % 2 == 0 else "if(eq(on,0),1.15,max(zoom-0.0009,1.0))"
    vf = (
        f"scale={W * 2}:{H * 2},"
        f"zoompan=z='{zoom}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={W}x{H}:fps={FPS},"
        "setsar=1"
    )
    _run([
        "ffmpeg", "-y", "-i", str(image), "-i", str(overlay), "-i", str(audio),
        "-filter_complex",
        f"[0:v]{vf}[bg];[bg][1:v]overlay=0:0:format=auto,format=yuv420p[v];"
        "[2:a]apad=pad_dur=0.35,aresample=44100[a]",
        "-map", "[v]", "-map", "[a]", "-t", f"{dur:.2f}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-r", str(FPS),
        "-c:a", "aac", "-b:a", "160k", "-ac", "2", str(out),
    ])
    return out


def concat(clips: list[Path], out: Path, music: Path | None) -> Path:
    listing = out.with_suffix(".txt")
    listing.write_text("".join(f"file '{c.resolve()}'\n" for c in clips))
    joined = out.with_suffix(".joined.mp4") if music else out
    _run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy",
          "-movflags", "+faststart", str(joined)])
    if music:
        # Fon ovozi juda past (bolalar kanallarida ko'pincha musiqasiz nashid yoki tabiat ovozi).
        _run([
            "ffmpeg", "-y", "-i", str(joined), "-stream_loop", "-1", "-i", str(music),
            "-filter_complex", "[1:a]volume=0.08[m];[0:a][m]amix=inputs=2:duration=first[a]",
            "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "160k",
            "-movflags", "+faststart", str(out),
        ])
        joined.unlink(missing_ok=True)
    listing.unlink(missing_ok=True)
    return out


def build_video(cfg: Config, script: dict, workdir: Path) -> Path:
    """Ssenariydan tayyor 9:16 mp4 yasaydi. Sinxron: alohida thread'da chaqiring."""
    workdir.mkdir(parents=True, exist_ok=True)
    clips = []
    for i, scene in enumerate(script["scenes"]):
        audio = tts(cfg, scene["narration"], workdir / f"s{i}.mp3")
        bg = generate_image(cfg, scene["image_prompt"], workdir / f"s{i}.png",
                            seed_text=f"{script['title']}-{i}",
                            reference=workdir / "s0.png" if i > 0 else None)
        overlay = make_overlay(scene["caption"], workdir / f"s{i}_text.png", cfg.channel_name)
        clips.append(scene_clip(bg, overlay, audio, workdir / f"s{i}.mp4", i))
    music = cfg.background_music if cfg.background_music and cfg.background_music.exists() else None
    final = concat(clips, workdir / "final.mp4", music)
    # Oraliq fayllarni tozalaymiz, faqat final.mp4 va muqova qoladi.
    for f in workdir.iterdir():
        if f.name not in ("final.mp4", "script.json"):
            f.unlink(missing_ok=True)
    return final


# ---------------- Gemini Omni: haqiqiy multfilm video ----------------

CHARACTER_PROMPTS = {
    "ali": ("Character reference sheet, full body, front view, plain soft cream background: Ali, a cheerful "
            "6-year-old Muslim boy with short black hair, big brown eyes, white crocheted kufi cap, light "
            "green long thobe, cute 3D Pixar-style cartoon, soft studio lighting, no text."),
    "zahro": ("Character reference sheet, full body, front view, plain soft cream background: Zahro, a sweet "
              "5-year-old Muslim girl with big brown eyes, soft pink hijab covering her hair, cream floral long "
              "dress, cute 3D Pixar-style cartoon, soft studio lighting, no text."),
    "mom": ("Character reference sheet, full body, front view, plain soft cream background: a young kind "
            "Muslim mother with fair light skin, long beige hijab, long cream dress, cute 3D Pixar-style "
            "cartoon, soft studio lighting, no text."),
}


def _omni_client(cfg: Config):
    from google import genai
    from google.genai import types

    return genai.Client(api_key=cfg.gemini_api_key,
                        http_options=types.HttpOptions(api_version="v1beta"))


def character_refs(cfg: Config) -> list[Path]:
    """Ali va Zahro rasmlari: doim repodagi tasdiqlangan rasmlar (assets/characters) ishlatiladi,
    shunda qahramonlarning ko'rinishi (teri rangi, yuzi, kiyimi) hech qachon o'zgarmaydi."""
    fixed = Path(__file__).resolve().parent.parent / "assets" / "characters"
    if all((fixed / f"{n}.png").exists() for n in CHARACTER_PROMPTS):
        return [fixed / f"{n}.png" for n in CHARACTER_PROMPTS]
    folder = cfg.data_dir / "characters"
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for name, prompt in CHARACTER_PROMPTS.items():
        path = folder / f"{name}.png"
        if not path.exists():
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=cfg.gemini_api_key)
            resp = client.models.generate_content(
                model=cfg.gemini_image_model, contents=prompt,
                config=types.GenerateContentConfig(
                    response_modalities=["IMAGE"],
                    image_config=types.ImageConfig(aspect_ratio="3:4")),
            )
            data = next((p.inline_data.data for c in resp.candidates or []
                         for p in (c.content.parts if c.content else []) or []
                         if p.inline_data and p.inline_data.data), None)
            if not data:
                raise RuntimeError(f"{name} rasmi chizilmadi")
            path.write_bytes(data)
        paths.append(path)
    return paths


def story_refs(cfg: Config, scenes: list[str]) -> list[Path]:
    """Ali va Zahro doim; Oyi rasmi faqat hikoyada bo'lsa (aks holda fonda paydo bo'lib qoladi)."""
    refs = character_refs(cfg)
    if not any("<IMAGE_REF_2>" in s for s in scenes):
        refs = refs[:2]
    return refs


def build_omni_video(cfg: Config, script: dict, workdir: Path) -> Path:
    """Gemini Omni Flash bilan ovozli 9:16 multfilm: 1-sahna yaratiladi, keyingilari shu videoni
    davom ettiradi (previous_interaction_id), natijada ~30 soniyalik bitta hikoya chiqadi."""
    workdir.mkdir(parents=True, exist_ok=True)
    scenes = script.get("scenes") or [script["video_prompt"]]
    refs = story_refs(cfg, scenes)
    ref_parts: list[dict] = [
        {"type": "image", "data": base64.b64encode(p.read_bytes()).decode(), "mime_type": "image/png"}
        for p in refs
    ]
    client = _omni_client(cfg)
    fmt = {"type": "video", "aspect_ratio": "9:16", "resolution": cfg.omni_resolution}
    prev_id = None
    clips: list[Path] = []
    for i, scene in enumerate(scenes):
        last_exc: Exception | None = None
        for attempt in range(2):
            try:
                kwargs = {"model": cfg.omni_model, "response_format": fmt,
                          "input": ref_parts + [{"type": "text", "text": scene}]}
                if prev_id:
                    kwargs["previous_interaction_id"] = prev_id
                interaction = client.interactions.create(**kwargs)
                video = interaction.output_video
                raw = base64.b64decode(video.data) if isinstance(video.data, str) else video.data
                break
            except Exception as exc:  # vaqtinchalik xato bo'lsa bir marta qayta urinamiz
                last_exc = exc
                log.warning("Omni %d-sahna, urinish %d xato: %s", i + 1, attempt + 1, exc)
        else:
            if clips:  # oldingi sahnalar tayyor bo'lsa, borini ishlatamiz
                log.warning("%d-sahna yaratilmadi, %d sahna bilan davom etamiz", i + 1, len(clips))
                break
            raise RuntimeError(f"Video yaratilmadi: {last_exc}")
        prev_id = interaction.id
        clip = workdir / f"omni{i + 1}.mp4"
        clip.write_bytes(raw)
        clips.append(clip)
    final = workdir / "final.mp4"
    _join_clips(clips, final)
    for c in clips:
        c.unlink(missing_ok=True)
    return final


def duration(path: Path) -> float:
    return _duration(path)


def _duration(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                          str(path)], capture_output=True, text=True, check=True).stdout
    return float(out.strip() or 0)


def _join_clips(clips: list[Path], final: Path, detect_whole: bool = True) -> None:
    """Davom ettirilgan klip butun videoni qaytarsa (oldingisidan ancha uzun), oxirgisini olamiz;
    aks holda har klip faqat davomi bo'ladi va ularni ketma-ket ulaymiz."""
    durs = [_duration(c) for c in clips]
    whole = detect_whole and len(clips) > 1 and durs[-1] > durs[0] + 3
    enc = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(final)]
    if len(clips) == 1 or whole:
        _run(["ffmpeg", "-y", "-i", str(clips[-1])] + enc)
        return
    inputs: list[str] = []
    for c in clips:
        inputs += ["-i", str(c)]
    n = len(clips)
    chain = "".join(f"[{i}:v:0][{i}:a:0]" for i in range(n)) + f"concat=n={n}:v=1:a=1[v][a]"
    _run(["ffmpeg", "-y"] + inputs + ["-filter_complex", chain, "-map", "[v]", "-map", "[a]"] + enc)


# ---------------- haftalik to'plam (oddiy uzun video, 16:9) ----------------
COMP_W, COMP_H, COMP_FPS = 1280, 720, 30
# Telegram bot 50 MB dan katta faylni yubora olmaydi: bitreytni shunga moslaymiz.
TELEGRAM_LIMIT_MB = 45


def _card(text_big: str, text_small: str, out: Path) -> None:
    """Sarlavha kartochkasi: yumshoq gradient fon, o'rtada matn (bepul, PIL bilan)."""
    top, bottom = (255, 244, 214), (214, 240, 222)
    img = Image.new("RGB", (COMP_W, COMP_H))
    px = img.load()
    for y in range(COMP_H):
        t = y / COMP_H
        row = tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
        for x in range(COMP_W):
            px[x, y] = row
    draw = ImageDraw.Draw(img)
    for text, size, y, color in ((text_big, 64, COMP_H * 0.40, (60, 90, 60)),
                                 (text_small, 36, COMP_H * 0.62, (110, 110, 90))):
        if not text:
            continue
        font = _font(size)
        lines = textwrap.wrap(text, width=int(COMP_W / (size * 0.55)))
        yy = y - (len(lines) - 1) * size * 0.6
        for line in lines:
            w = draw.textlength(line, font=font)
            draw.text(((COMP_W - w) / 2, yy), line, font=font, fill=color)
            yy += size * 1.2
    img.save(out)


def _card_clip(image: Path, seconds: float, out: Path) -> None:
    _run(["ffmpeg", "-y", "-loop", "1", "-t", f"{seconds}", "-i", str(image),
          "-f", "lavfi", "-t", f"{seconds}", "-i", "anullsrc=r=44100:cl=stereo",
          "-vf", f"scale={COMP_W}:{COMP_H},fps={COMP_FPS},format=yuv420p,fade=in:0:10,"
                 f"fade=out:st={seconds - 0.4}:d=0.4",
          "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-c:a", "aac", "-ar", "44100",
          "-ac", "2", "-shortest", str(out)])


def _wide_clip(src: Path, out: Path) -> None:
    """Vertikal Shorts'ni 16:9 ga: o'rtada video, yon tomonlarda xira kattalashtirilgan fon."""
    _run(["ffmpeg", "-y", "-i", str(src), "-filter_complex",
          f"[0:v]split[a][b];[a]scale={COMP_W}:{COMP_H}:force_original_aspect_ratio=increase,"
          f"crop={COMP_W}:{COMP_H},boxblur=20:2,eq=brightness=-0.05[bg];"
          f"[b]scale=-2:{COMP_H}[fg];[bg][fg]overlay=(W-w)/2:0,fps={COMP_FPS},format=yuv420p[v];"
          "[0:a]aresample=44100,aformat=channel_layouts=stereo[a2]",
          "-map", "[v]", "-map", "[a2]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
          "-c:a", "aac", "-ar", "44100", "-ac", "2", str(out)])


def build_compilation(cfg: Config, clips: list[tuple[Path, str]], workdir: Path) -> Path:
    """Haftaning Shorts videolarini bitta 4-5 daqiqalik videoga yig'adi. Pulli AI ishlatilmaydi."""
    workdir.mkdir(parents=True, exist_ok=True)
    parts: list[Path] = []
    intro = workdir / "intro.png"
    _card(f"{cfg.brand}", "This week's Islamic stories for kids", intro)
    parts.append(workdir / "p_intro.mp4")
    _card_clip(intro, 4, parts[-1])
    for i, (src, title) in enumerate(clips, 1):
        card = workdir / f"card{i}.png"
        _card(title, f"Story {i}", card)
        parts.append(workdir / f"p_card{i}.mp4")
        _card_clip(card, 2.5, parts[-1])
        parts.append(workdir / f"p_vid{i}.mp4")
        _wide_clip(src, parts[-1])
    outro = workdir / "outro.png"
    _card("Thank you for watching!", "Subscribe for a new story every day", outro)
    parts.append(workdir / "p_outro.mp4")
    _card_clip(outro, 6, parts[-1])

    joined = workdir / "joined.mp4"
    inputs: list[str] = []
    for p in parts:
        inputs += ["-i", str(p)]
    n = len(parts)
    chain = "".join(f"[{i}:v:0][{i}:a:0]" for i in range(n)) + f"concat=n={n}:v=1:a=1[v][a]"
    _run(["ffmpeg", "-y"] + inputs + ["-filter_complex", chain, "-map", "[v]", "-map", "[a]",
          "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-c:a", "aac", str(joined)])
    # Telegram chegarasiga sig'adigan bitreyt.
    total = _duration(joined)
    kbps = max(600, int(TELEGRAM_LIMIT_MB * 8192 / max(total, 1)) - 128)
    final = workdir / "final.mp4"
    _run(["ffmpeg", "-y", "-i", str(joined), "-c:v", "libx264", "-preset", "veryfast",
          "-b:v", f"{kbps}k", "-maxrate", f"{kbps}k", "-bufsize", f"{kbps * 2}k", "-pix_fmt", "yuv420p",
          "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(final)])
    for p in parts + [joined, intro, outro] + list(workdir.glob("card*.png")):
        p.unlink(missing_ok=True)
    return final


def _has_audio(path: Path) -> bool:
    return bool(subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "csv=p=0",
         str(path)], capture_output=True, text=True).stdout.strip())


def join_flow_clips(clips: list[Path], final: Path, voices: dict[int, Path] | None = None) -> Path:
    """Flow'dan kelgan sahnalarni bitta 720x1280 videoga ulaydi (ovozi yo'q klipga jimlik qo'shiladi).
    voices: {sahna_indeksi (0 dan): audio fayl} — odam yozgan ovoz shu sahnaga qo'yiladi, klipning o'z
    tovushi (xona shovqini) past ovozda qoladi."""
    work = final.parent
    voices = voices or {}
    vf = "scale=720:1280:force_original_aspect_ratio=increase,crop=720:1280,fps=30,format=yuv420p"
    enc = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-c:a", "aac", "-ar", "44100", "-ac", "2"]
    norm = "aresample=44100,aformat=channel_layouts=stereo"
    normed: list[Path] = []
    for i, c in enumerate(clips):
        out = work / f"n{i}.mp4"
        has_audio = _has_audio(c)
        cmd = ["ffmpeg", "-y", "-i", str(c)]
        if i in voices:
            cmd += ["-i", str(voices[i])]
            base = f"[0:a]{norm},volume=0.3[bg]" if has_audio else "anullsrc=r=44100:cl=stereo[bg]"
            graph = (f"{base};[1:a]{norm},adelay=250|250,apad[vo];"
                     "[bg][vo]amix=inputs=2:duration=first:normalize=0[a]") if has_audio else (
                     f"[1:a]{norm},adelay=250|250,apad[a]")
            cmd += ["-filter_complex", graph, "-vf", vf, "-map", "0:v:0", "-map", "[a]", "-shortest", *enc,
                    str(out)]
        else:
            if not has_audio:
                cmd += ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"]
            cmd += ["-vf", vf, "-af" if has_audio else "-shortest", *([norm] if has_audio else []),
                    "-map", "0:v:0", "-map", "0:a:0" if has_audio else "1:a:0", *enc, str(out)]
        _run(cmd)
        normed.append(out)
    # Flow sahnalari har doim alohida: qisqartirilgan sahnalar uzunligi har xil bo'lsa ham hammasi ulanadi.
    _join_clips(normed, final, detect_whole=False) if len(normed) > 1 else _run(
        ["ffmpeg", "-y", "-i", str(normed[0]), "-c", "copy", "-movflags", "+faststart", str(final)])
    for n in normed:
        n.unlink(missing_ok=True)
    return final


def shrink_archive(folder: Path, limit: int = 4_000_000) -> None:
    """Haftalik to'plam uchun saqlanadigan nusxalarni kichraytiradi (holat fayli 100 MB dan oshmasin)."""
    for f in folder.glob("*.mp4"):
        if f.stat().st_size <= limit:
            continue
        tmp = f.with_suffix(".small.mp4")
        _run(["ffmpeg", "-y", "-v", "error", "-i", str(f), "-c:v", "libx264", "-preset", "veryfast",
              "-crf", "30", "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", str(tmp)])
        stat = f.stat()
        tmp.replace(f)
        os.utime(f, (stat.st_atime, stat.st_mtime))  # 9 kunlik muddat buzilmasin

