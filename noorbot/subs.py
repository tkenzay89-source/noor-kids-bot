"""Bolalar uchun rangli, katta subtitrlar: har bir so'z o'z rangida, aytilayotgan so'z kattalashadi."""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path

# ASS ranglari BGR tartibida: sariq, pushti, havorang, yashil, to'q sariq
PALETTE = ["&H00E6FF&", "&HC896FF&", "&HFFE632&", "&H78FF8C&", "&H3CA0FF&"]
FONT = "Fredoka Kids"
FONTS_DIR = Path(__file__).resolve().parent.parent / "assets" / "fonts"
SIZE = 88
MAX_W = 640  # ekran kengligi 720, chetlariga sig'sin


def _chunks(words: list[dict], max_words: int = 3, gap: float = 0.55, max_chars: int = 18) -> list[list[dict]]:
    out: list[list[dict]] = []
    cur: list[dict] = []
    for w in words:
        # Fredoka'da "ʻ" (U+02BB) yo'q: o'zbekcha o‘/g‘ uchun "‘" ishlatamiz.
        text = w["word"].strip().replace("\u02bb", "\u2018").replace("`", "\u2018")
        if not text:
            continue
        w = {**w, "word": text}
        too_long = sum(len(x["word"]) + 1 for x in cur) + len(text) > max_chars
        pause = cur and w["start"] - cur[-1]["end"] > gap
        ends = cur and cur[-1]["word"][-1] in ".?!"
        if cur and (len(cur) >= max_words or too_long or pause or ends):
            out.append(cur)
            cur = []
        cur.append(w)
    if cur:
        out.append(cur)
    return out


def _t(sec: float) -> str:
    sec = max(sec, 0.0)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


# Shriftda emoji yo'q: ekrandagi yozuvdan olib tashlanadi (aks holda bo'sh kvadrat chiqadi).
_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D]+")
CAPTION_SIZE = 74


def clean_caption(text: str) -> str:
    text = _EMOJI.sub("", text).replace("\u02bb", "\u2018").replace("`", "\u2018")
    return re.sub(r"\s+", " ", text).strip().upper()


def _caption_events(captions: list[tuple[float, float, str]]) -> list[str]:
    """Ssenariydagi "Ekrandagi yozuv": har sahna davomida tepada katta oq yozuv."""
    out = []
    for start, end, text in captions:
        text = clean_caption(text)
        if not text or end <= start:
            continue
        rows = [text]
        if len(text) > 16 and " " in text:  # uzun yozuv ikki qatorga bo'linadi (o'rtaga yaqin bo'shliqdan)
            mid = min((i for i, c in enumerate(text) if c == " "), key=lambda i: abs(i - len(text) / 2))
            rows = [text[:mid], text[mid + 1:]]
        longest = max(len(r) for r in rows)
        size = min(CAPTION_SIZE, int(MAX_W / (longest * 0.60 * 1.05)))
        out.append(f"Dialogue: 1,{_t(start)},{_t(end)},Top,,0,0,0,,{{\\fs{size}\\fad(150,150)}}"
                   + "\\N".join(rows))
    return out


def build_ass(words: list[dict], height: int = 1280, width: int = 720,
              captions: list[tuple[float, float, str]] | None = None) -> str:
    head = (
        "[Script Info]\nScriptType: v4.00+\n"
        f"PlayResX: {width}\nPlayResY: {height}\nWrapStyle: 2\n\n"
        "[V4+ Styles]\n"
        "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,"
        "Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,"
        "MarginV,Encoding\n"
        f"Style: Kids,{FONT},{SIZE},&H00FFFFFF,&H00FFFFFF,&H00642A1E,&H96000000,-1,0,0,0,100,100,1,0,1,8,4,2,40,40,"
        f"{int(height * 0.22)},1\n"
        f"Style: Top,{FONT},{CAPTION_SIZE},&H00FFFFFF,&H00FFFFFF,&H00642A1E,&H96000000,-1,0,0,0,100,100,1,0,1,8,4,8,"
        f"40,40,{int(height * 0.08)},1\n\n"
        "[Events]\nFormat: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text\n"
    )
    events: list[list] = []
    color_i = 0
    for chunk in _chunks(words):
        base = []
        for w in chunk:
            base.append(PALETTE[color_i % len(PALETTE)])
            color_i += 1
        for i, w in enumerate(chunk):
            start = w["start"]
            end = chunk[i + 1]["start"] if i + 1 < len(chunk) else w["end"] + 0.35
            chars = sum(len(x["word"]) for x in chunk) + len(chunk) - 1
            size = min(SIZE, int(MAX_W / (chars * 0.60 * 1.12)))
            parts = []
            for j, x in enumerate(chunk):
                tag = f"{{\\c{base[j]}\\fs{size}\\fscx{112 if j == i else 100}\\fscy{112 if j == i else 100}}}"
                parts.append(tag + x["word"].upper())
            if i == 0:  # birinchi so'zdan oldin ham ko'rinsin
                start = max(start - 0.12, 0)
            events.append([start, end, " ".join(parts)])
    for a, b in zip(events, events[1:]):  # ikki satr bir vaqtda ko'rinib qolmasin
        a[1] = min(a[1], b[0])
    lines = [f"Dialogue: 0,{_t(a)},{_t(b)},Kids,,0,0,0,,{text}" for a, b, text in events if b > a]
    lines += _caption_events(captions or [])
    return head + "\n".join(lines) + "\n"


def burn(video: Path, words: list[dict], out: Path,
         captions: list[tuple[float, float, str]] | None = None) -> None:
    """Subtitrni videoga yopishtiradi (vaqtinchalik papkada ishlaydi, boshqa fayl qoldirmaydi)."""
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        (work / "subs.ass").write_text(build_ass(words, captions=captions), encoding="utf-8")
        fonts = work / "fonts"
        fonts.mkdir()
        for ttf in FONTS_DIR.glob("*.ttf"):
            shutil.copy2(ttf, fonts / ttf.name)
        proc = subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(video.resolve()), "-vf", "ass=subs.ass:fontsdir=fonts",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
             "-c:a", "copy", "-movflags", "+faststart", str(out.resolve())],
            capture_output=True, text=True, cwd=work)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr[-800:])
