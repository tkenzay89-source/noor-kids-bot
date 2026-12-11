"""Bir martalik: YouTube akkauntiga ruxsat olib, data/youtube_token.json yaratadi.

Kompyuteringizda (brauzer bor joyda) ishga tushiring:
    python scripts/get_youtube_token.py client_secret.json
So'ng data/youtube_token.json faylini serverdagi data/ papkaga ko'chiring.
"""
import sys
from pathlib import Path

from google_auth_oauthlib.flow import InstalledAppFlow

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
]


def main() -> None:
    secret = Path(sys.argv[1] if len(sys.argv) > 1 else "client_secret.json")
    if not secret.exists():
        sys.exit(f"{secret} topilmadi. Google Cloud > Credentials dan Desktop client JSON'ni yuklab oling.")
    flow = InstalledAppFlow.from_client_secrets_file(str(secret), SCOPES)
    # access_type=offline + prompt=consent: refresh_token albatta beriladi.
    creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")
    out = Path("data/youtube_token.json")
    out.parent.mkdir(exist_ok=True)
    out.write_text(creds.to_json())
    print(f"✅ Tayyor: {out.resolve()}")
    print("Bu faylni hech kimga bermang va GitHub'ga yuklamang.")


if __name__ == "__main__":
    main()
