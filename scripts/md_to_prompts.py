"""Flow promptlari markdown faylini bot navbatiga qo'shadi: python scripts/md_to_prompts.py fayl.md

Fayl tuzilishi: "## <sana>: <Video nomi>" sarlavhasi, "**Sarlavha:** `...`", "**Tavsif:** `...`",
keyin "**N-sahna**" va ``` ichida prompt. Natija prompts/navbat.json ga (nomi bo'yicha takrorlanmasdan) qo'shiladi.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

QUEUE = Path(__file__).resolve().parent.parent / "prompts" / "navbat.json"


def parse(md: str) -> list[dict]:
    out = []
    for block in re.split(r"^## ", md, flags=re.M)[1:]:
        head = block.splitlines()[0]
        label, _, name = head.partition(":")
        scenes = re.findall(r"\*\*\d+-sahna\*\*[^\n]*\n```\n(.*?)\n```", block, flags=re.S)
        if not scenes:
            continue
        title = re.search(r"\*\*Sarlavha:\*\*\s*`([^`]+)`", block)
        desc = re.search(r"\*\*Tavsif:\*\*\s*`([^`]+)`", block)
        note = block.split("**Sarlavha:**")[0].splitlines()[1:]
        out.append({
            "name": re.sub(r"\s*[^\w\s?!'’.,-]+\s*$", "", name.strip()).strip() or name.strip(),
            "label": re.sub(r"-yan$", "-yanvar", re.sub(r"^\d+\.\s*", "", label.strip())),
            "title": title.group(1).strip() if title else "",
            "description": desc.group(1).strip() if desc else "",
            "note": " ".join(x.strip() for x in note if x.strip()),
            "scenes": [s.strip() for s in scenes],
        })
    return out


def main() -> None:
    items = json.loads(QUEUE.read_text()) if QUEUE.exists() else []
    names = {i["name"] for i in items}
    for path in sys.argv[1:]:
        for item in parse(Path(path).read_text(encoding="utf-8")):
            if item["name"] in names:
                items = [item if i["name"] == item["name"] else i for i in items]  # yangilangan matn
            else:
                items.append(item)
                names.add(item["name"])
    QUEUE.write_text(json.dumps(items, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"Navbatda {len(items)} ta video: " + ", ".join(i["name"] for i in items))


if __name__ == "__main__":
    main()
