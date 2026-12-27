# Noor Kids bot 🌙

Telegram orqali boshqariladigan AI yordamchi. U **Noor Kids** YouTube kanali uchun
muslim va muslima bolajonlarga shar'iy odob-axloqni o'rgatadigan **10-15 soniyalik** Shorts tayyorlaydi:

1. **Mavzu topadi**: kanalga mos, takrorlanmaydigan Shorts g'oyalarini beradi.
2. **Shorts video yasaydi**: ssenariyni Gemini yozadi, **Gemini Omni Flash** ovozli, harakatli 3D multfilm yaratadi
   (9:16, ~10 soniya, har videoda bir xil qahramonlar: Ali va Zahro). Zaxira rejim (`VIDEO_ENGINE=slides`):
   rasmlar + ElevenLabs ovozi.
3. **Siz belgilagan vaqtda YouTube'ga joylaydi** (masalan, har kuni 09:00 va 18:00 da).
4. **Har yakshanba hisobot yuboradi**: obunachilar, ko'rishlar, layk, izohlar, o'tgan haftaga solishtirish va kanalni o'stirish bo'yicha takliflar.

Bot faqat sizga (egasiga) javob beradi, boshqa odamlar undan foydalana olmaydi.

---

## O'zbekcha rejim (2026-dekabrdan)

Kanal tomoshabinlarining aksariyati O'zbekistondan, shuning uchun bot o'zbekcha videolarga o'tdi:

- Qahramonlar: **Umar** (6 yosh) va **Oysha** (5 yosh). Har video **5 ta 8 soniyalik** sahna, jami ~40 soniya (`/sahna N` bilan o'zgartiriladi, `/yangi` da `Sahna: N` qatori bitta video uchun).
- Sahnalarni Kenzay Google Flow'da tayyor ssenariylardan yasaydi va botga yuboradi:
  `/yangi Oyim nega yig'ladi` (ixtiyoriy: keyingi qatorlarda ssenariy gaplari), keyin 3 ta klip tartib bilan.
- `/yangi` xabariga ssenariy faylidagi (`noor-kids-5-short.md`) qo'shimchalarni ham yozish mumkin:
  `Yozuv: ...` (har sahnaga bittadan, ekran tepasida chiqadi), `Sarlavha: ...` va `Tavsif: ...` (aynan shular
  ishlatiladi), `Ovoz: 3` (shu sahna ovozini o'zingiz yozib, ovozli xabar qilib yuborasiz).
- Bot klip(lar)ni ulaydi, o'zbekcha rangli subtitr qo'yadi, AI bilan tekshiradi, o'zbekcha sarlavha/tavsif/teg
  yozadi va ✅ tugmasi bilan yuboradi. Video **faqat ✅ dan keyin** chiqadi.
- Jadval: **kun ora 1 ta video, 19:00** (Toshkent). `/kunora off` har kunga o'tkazadi. Chiqish kuni 10:00 da
  tasdiqlangan video bo'lmasa, bot eslatadi.
- Har video chiqqanidan **3 kun keyin** bot natijasini yuboradi (ko'rish, layk, o'rtacha ko'rilish) va oldingi
  videolar bilan solishtiradi: ko'rishlar, ko'rilgan qismi (%) va tasmadan kelgan ulush (%).
  Ko'rilgan qismi 70% dan yuqori bo'lsa "shu mavzuda yana 2 ta", 50% dan past bo'lsa "birinchi 2 soniyani
  o'zgartiring" deydi. Yaxshi ko'rilgan bo'lsa, "💡 Davomi uchun mavzular" tugmasi chiqadi.
- Bu sozlamalar holatga bir marta yoziladi (`migr_uz1`). Bot o'zi ssenariy yozmaydi (`/auto off`).

Tekshirish (kalitlarsiz): `python -m tests.test_uz`

## Bot buyruqlari

| Buyruq | Nima qiladi |
|---|---|
| `/ideas` yoki `/ideas 8` | Yangi mavzular. Har birining tagida "🎬 Video yasash" tugmasi bor |
| `/make Ovqatdan oldin Bismillah` | Shu mavzuda video yasaydi |
| `/queue` | Navbatdagi va tasdiq kutayotgan videolar |
| `/times 09:00 18:00` | Har kuni joylash vaqtlari (`/times off` o'chiradi) |
| `/auto on` / `/auto off` | Navbat bo'sh bo'lsa, bot o'zi video yasab joylaydi |
| `/stats` | Kanalning hozirgi holati |
| `/report` | Haftalik hisobotni hozir olish |

**Ish tartibi:** video tayyor bo'lgach, bot uni sizga Telegram'da yuboradi va 3 ta tugma chiqadi:
✅ **Navbatga** (belgilangan vaqtda joylanadi), 🚀 **Hozir joylash**, ❌ **O'chirish**.
Shunday qilib, har bir videoni joylashdan oldin ko'rib chiqasiz.

---

## Serversiz ishga tushirish (GitHub Actions) — eng oson yo'l

Bot GitHub'ning o'zida har 30 daqiqada (Toshkent vaqti 06:00–23:30) uyg'onadi: Telegram'dagi buyruqlarni bajaradi,
vaqti kelgan videoni tayyorlaydi va yuboradi, yakshanba kuni hisobot beradi. Server ham, karta ham kerak emas.
Kamchiligi: buyruqlarga javob 30 daqiqagacha kechikishi mumkin.

1. [Settings → Secrets → Actions → New secret](https://github.com/tkenzay89-source/noor-kids-bot/settings/secrets/actions/new):
   Name: `ENV_FILE`, Secret: kalitlar fayli matni (`TELEGRAM_BOT_TOKEN=...`, `GEMINI_API_KEY=...`, `ELEVENLABS_API_KEY=...` qatorlari).
2. Xuddi shunday ikkinchi secret: Name: `GOOGLE_CLIENT_SECRET_JSON`, Secret: Google Cloud → Credentials'dan
   yuklab olingan client JSON faylining to'liq matni.
3. [Actions → Noor Kids bot → Run workflow](https://github.com/tkenzay89-source/noor-kids-bot/actions/workflows/bot.yml)
   tugmasini bosing (birinchi marta qo'lda; keyin o'zi ishlaydi).
4. Telegram'da botga `/youtube` yozing, kelgan havola orqali kanalni ulang.

Holat (baza, YouTube ruxsati, tayyor videolar) `state` branch'ida bot tokeni bilan shifrlangan holda saqlanadi.

## Server bilan ishga tushirish (ixtiyoriy)

### 1. Kalitlarni oling

| Nima | Qayerdan | Majburiymi |
|---|---|---|
| Telegram bot token | @BotFather (✅ qilingan) | ha |
| Telegram ID raqamingiz | bot ishga tushgach, unga `/id` yozing | ha |
| Google AI Studio (Gemini) kaliti | [aistudio.google.com/apikey](https://aistudio.google.com/apikey). Ssenariy va rasmlar uchun. Rasm chizish uchun AI Studio'da billing yoqilgan bo'lishi kerak bo'lishi mumkin | ha |
| ElevenLabs kaliti va ovoz ID | [elevenlabs.io](https://elevenlabs.io) → API Keys; Voice Library'dan bolalarga yoqadigan ovoz tanlab, ID sini oling | ha |
| Claude yoki OpenAI kaliti | ixtiyoriy: `ANTHROPIC_API_KEY` qo'yilsa ssenariyni Claude yozadi | yo'q |
| Google OAuth `client_secret.json` | Google Cloud → APIs & Services → Credentials → Desktop client → Download JSON (✅ client yaratilgan) | ha |

Google Cloud'da **YouTube Data API v3** va **YouTube Analytics API** yoqilgan bo'lishi kerak (APIs & Services → Library).

### 2. YouTube'ga ruxsat (token) oling — o'z kompyuteringizda

```bash
git clone https://github.com/tkenzay89-source/noor-kids-bot.git
cd noor-kids-bot
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python scripts/get_youtube_token.py client_secret.json
```

Brauzer ochiladi: Noor Kids kanali bor Google akkauntni tanlang va ruxsat bering
("Google hasn't verified this app" chiqsa: **Advanced → Go to noor-kids-bot**).
Natijada `data/youtube_token.json` paydo bo'ladi. Uni hech kimga bermang.

### Google Cloud bepul serverga o'rnatish (tavsiya)

Google Cloud har oyda 1 ta **e2-micro** serverni bepul beradi (faqat `us-central1`, `us-west1`, `us-east1` regionlarida, 30 GB standard disk).

1. **Billing:** [console.cloud.google.com/billing](https://console.cloud.google.com/billing) da kartani ulang.
   Budgets & alerts bo'limida 1$ lik ogohlantirish qo'ying: kutilmagan to'lov bo'lsa xat keladi.
2. **OAuth ilovasini "In production" qiling:** Google Auth Platform → Audience → **Publish app**.
   Aks holda YouTube ruxsati har 7 kunda tugaydi.
3. **Server yarating:** Compute Engine → VM instances → **Create instance**:
   - Name: `noor-bot`, Region: `us-central1`, Machine type: **e2-micro**
   - Boot disk → Change: **Ubuntu 24.04 LTS (x86/64)**, disk turi **Standard persistent disk**, 30 GB
   - **Create** ni bosing.
4. Server qatoridagi **SSH** tugmasini bosing (brauzerda terminal ochiladi) va kiriting:
   ```bash
   ssh-keygen -t ed25519 -N "" -f ~/.ssh/id_ed25519 -q && cat ~/.ssh/id_ed25519.pub
   ```
   Chiqqan `ssh-ed25519 ...` qatorini nusxalang va GitHub'da
   [Deploy keys → Add deploy key](https://github.com/tkenzay89-source/noor-kids-bot/settings/keys/new)
   sahifasiga qo'ying (Title: `noor-bot`), **Add key**.
5. Yana SSH terminalida:
   ```bash
   ssh-keyscan github.com >> ~/.ssh/known_hosts 2>/dev/null
   git clone git@github.com:tkenzay89-source/noor-kids-bot.git && cd noor-kids-bot
   sudo bash deploy/gcp-install.sh
   ```
   Skript so'raydi: Telegram token, Gemini kaliti, ElevenLabs kaliti va ovoz ID, keyin
   `client_secret` JSON faylining ichini. So'ng havola beradi: uni oching, kanal akkauntini tanlang, ruxsat bering,
   ochilmagan `localhost` sahifasining manzilini nusxalab terminalga qo'ying.
6. Telegram'da botga **/start** yozing: birinchi yozgan odam bot egasi bo'ladi.

Yangilash: `cd ~/noor-kids-bot && git pull && sudo docker compose up -d --build`

### 3. Boshqa server (VPS) bo'lsa

Ubuntu 22.04/24.04, kamida **1 vCPU, 2 GB RAM, 20 GB disk** yetarli (oyiga ~5$).

### 4. Serverga o'rnating (Docker bilan, eng oson yo'l)

```bash
# serverda
sudo apt update && sudo apt install -y docker.io docker-compose-v2 git
git clone https://github.com/tkenzay89-source/noor-kids-bot.git
cd noor-kids-bot
cp .env.example .env
nano .env            # kalitlarni yozing
mkdir -p data
```

Kompyuteringizdan tokenni serverga ko'chiring:

```bash
scp data/youtube_token.json root@SERVER_IP:~/noor-kids-bot/data/
```

Ishga tushiring:

```bash
sudo docker compose up -d --build
sudo docker compose logs -f      # loglarni ko'rish (Ctrl+C bilan chiqish)
```

Telegram'da botga `/start` yozing. "✅ Bot ishga tushdi" xabari kelsa, hammasi joyida.

Yangilash: `git pull && sudo docker compose up -d --build`

### Docker'siz (systemd bilan)

```bash
sudo apt install -y python3-venv ffmpeg fonts-dejavu-core git
sudo useradd -r -m -d /opt/noor-kids-bot noorbot
sudo -u noorbot git clone https://github.com/tkenzay89-source/noor-kids-bot.git /opt/noor-kids-bot
cd /opt/noor-kids-bot
sudo -u noorbot python3 -m venv .venv
sudo -u noorbot .venv/bin/pip install -r requirements.txt
sudo -u noorbot cp .env.example .env && sudo -u noorbot nano .env
# data/youtube_token.json ni /opt/noor-kids-bot/data/ ga ko'chiring
sudo cp deploy/noorbot.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now noorbot
journalctl -u noorbot -f
```

---

## Muhim eslatmalar ⚠️

- **Google auditi.** Tekshiruvdan o'tmagan (unverified) ilova orqali API bilan yuklangan videolarni YouTube
  "private" qilib **qulflaydi**, ularni keyin public qilib bo'lmaydi. Shuning uchun standart rejim
  `UPLOAD_MODE=manual`: joylash vaqtida bot tayyor videoni sarlavha, tavsif va teglar bilan Telegram'ga
  yuboradi, siz YouTube ilovasidan 30 soniyada joylaysiz. Google'ning
  [YouTube API Services audit formasi](https://support.google.com/youtube/contact/yt_api_form) tasdiqlangach,
  `.env` da `UPLOAD_MODE=api` qiling: videolar o'zi public chiqadi.
- **Google OAuth ilovasi "In production" holatida bo'lsin** (Google Auth Platform → Audience → Publish app).
  "Testing" holatida YouTube tokeni har 7 kunda eskiradi.
- **Kunlik limit:** YouTube API standart kvotasi kuniga ~6 ta video yuklashga yetadi. Kuniga 1-3 ta Shorts uchun bemalol.
- **Bolalar uchun:** videolar "Made for kids" deb belgilanadi (`MADE_FOR_KIDS=true`). Bunda izohlar yopiladi va
  hisobotda izohlar 0 bo'lishi normal. AI ishlatilgani ham YouTube'ga ochiq bildiriladi.
- **Diniy to'g'rilik:** ssenariy yozishda AI'ga payg'ambarlar va farishtalarni tasvirlamaslik, faqat ishonchli
  manbalarga tayanish buyurilgan. Shunga qaramay, har bir videoni joylashdan oldin ko'rib chiqing,
  ayniqsa oyat va duolarni. `/auto on` ni faqat bunga ishonch hosil qilgandan keyin yoqing.
- **Kanal mavzusi va tili** `.env` dagi `CHANNEL_TOPIC` va `CHANNEL_LANGUAGE` da. Xohlasangiz o'zgartiring.
- **Fon musiqasi:** `data/music.mp3` qo'yib, `.env` da `BACKGROUND_MUSIC=/app/data/music.mp3` yozing
  (Docker'siz: `data/music.mp3`). Juda past ovozda qo'shiladi.

## Taxminiy xarajat (1 ta video)

- Gemini matn: deyarli bepul (bir necha sent)
- Gemini rasm: 3 ta rasm, ~0,1–0,2$
- ElevenLabs: ~15 soniya matn (Starter tarifi oyiga 100+ videoga yetadi)
- Server: oyiga ~5$

## Tekshirish (kalitlarsiz)

```bash
python -m tests.test_video   # ovoz va rasm o'rniga sinov fayllari bilan video yig'adi
```

## Tuzilishi

```
noorbot/
  bot.py      – Telegram buyruqlari, jadval (har kungi joylash, haftalik hisobot)
  ai.py       – Gemini/Claude: mavzular, ssenariy, haftalik tahlil
  media.py    – ElevenLabs ovoz, rasm, ffmpeg montaj (1080x1920)
  youtube.py  – yuklash, kanal statistikasi, Analytics
  db.py       – SQLite (data/noorbot.sqlite3)
scripts/get_youtube_token.py – bir martalik YouTube ruxsati
```
