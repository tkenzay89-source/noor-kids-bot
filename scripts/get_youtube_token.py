"""Bir martalik: YouTube akkauntiga ruxsat olib, data/youtube_token.json yaratadi.

Kompyuterda (brauzer bor joyda):
    python scripts/get_youtube_token.py client_secret.json
Serverda (brauzer yo'q joyda):
    python scripts/get_youtube_token.py client_secret.json --console
  Havola chiqadi: uni telefon yoki kompyuterda oching, ruxsat bering. So'ng brauzer
  "localhost" sahifasini ocha olmaydi: o'sha sahifaning to'liq manzilini (address bar)
  nusxalab, terminalga qo'ying.
"""
import os
import sys
from pathlib import Path

from google_auth_oauthlib.flow import Flow, InstalledAppFlow

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
]


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    console = "--console" in sys.argv
    secret = Path(args[0] if args else "client_secret.json")
    out = Path(args[1] if len(args) > 1 else os.getenv("YOUTUBE_TOKEN_FILE", "data/youtube_token.json"))
    if not secret.exists():
        sys.exit(f"{secret} topilmadi. Google Cloud > Credentials dan Desktop client JSON'ni yuklab oling.")

    if console:
        # Desktop client "localhost" qaytish manzilini har qanday portda qabul qiladi.
        os.environ["OAUTHLIB_INSECURE_TRANSPORT"] = "1"
        flow = Flow.from_client_secrets_file(str(secret), SCOPES,
                                             redirect_uri="http://localhost:8765/")
        url, _ = flow.authorization_url(access_type="offline", prompt="consent")
        print("\n1) Shu havolani brauzerda oching va Noor Kids kanali akkauntini tanlang:\n")
        print(url)
        print("\n2) Ruxsat bergach, sahifa ochilmaydi (bu normal). Manzil satridagi to'liq "
              "havolani (http://localhost:8765/?...) nusxalab, shu yerga qo'ying:\n")
        response = input("> ").strip()
        flow.fetch_token(authorization_response=response)
        creds = flow.credentials
    else:
        flow = InstalledAppFlow.from_client_secrets_file(str(secret), SCOPES)
        creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")

    if not creds.refresh_token:
        sys.exit("refresh_token olinmadi. Qaytadan urinib ko'ring.")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(creds.to_json())
    out.chmod(0o600)
    print(f"✅ Tayyor: {out.resolve()}")
    print("Bu faylni hech kimga bermang va GitHub'ga yuklamang.")


if __name__ == "__main__":
    main()
