"""YouTube Data API (yuklash, kanal ma'lumoti) va YouTube Analytics API."""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

from .config import Config

log = logging.getLogger(__name__)

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
]


REDIRECT = "http://localhost:8765/"


def _flow(cfg: Config):
    import json
    import os

    from google_auth_oauthlib.flow import Flow

    os.environ["OAUTHLIB_INSECURE_TRANSPORT"] = "1"  # faqat localhost qaytish manzili uchun
    return Flow.from_client_config(json.loads(cfg.google_client_secret), SCOPES,
                                   redirect_uri=REDIRECT, autogenerate_code_verifier=False)


def oauth_url(cfg: Config) -> str:
    url, _ = _flow(cfg).authorization_url(access_type="offline", prompt="consent")
    return url


def oauth_exchange(cfg: Config, response_url: str) -> None:
    flow = _flow(cfg)
    flow.fetch_token(authorization_response=response_url)
    creds = flow.credentials
    if not creds.refresh_token:
        raise RuntimeError("refresh_token kelmadi")
    cfg.youtube_token_file.parent.mkdir(parents=True, exist_ok=True)
    cfg.youtube_token_file.write_text(creds.to_json())
    cfg.youtube_token_file.chmod(0o600)


class YouTube:
    def __init__(self, cfg: Config):
        self.cfg = cfg

    def _creds(self) -> Credentials:
        path: Path = self.cfg.youtube_token_file
        if not path.exists():
            raise RuntimeError(
                f"{path} topilmadi. Avval scripts/get_youtube_token.py ni ishga tushiring."
            )
        creds = Credentials.from_authorized_user_file(str(path), SCOPES)
        if not creds.valid and creds.refresh_token:
            creds.refresh(Request())
            path.write_text(creds.to_json())
        return creds

    def _yt(self):
        return build("youtube", "v3", credentials=self._creds(), cache_discovery=False)

    def _analytics(self):
        return build("youtubeAnalytics", "v2", credentials=self._creds(), cache_discovery=False)

    lang_override = ""  # bot "uz" qiladi (o'zbekcha kanal rejimi)

    def _lang(self) -> str:
        if self.lang_override:
            return self.lang_override
        lang = self.cfg.video_language.lower() if self.cfg.video_engine == "omni" else "uz"
        return "en" if lang.startswith("english") else "uz" if lang.startswith(("uz", "o'z")) else "en"

    # ---------- yuklash ----------
    def upload(self, path: Path, title: str, description: str, tags: list[str]) -> str:
        body = {
            "snippet": {
                "title": title[:100],
                "description": description[:4900],
                "tags": tags[:15],
                "categoryId": "27",  # Education
                "defaultLanguage": self._lang(),
                "defaultAudioLanguage": self._lang(),
            },
            "status": {
                "privacyStatus": self.cfg.privacy_status,
                "selfDeclaredMadeForKids": self.cfg.made_for_kids,
                "containsSyntheticMedia": True,  # AI ovoz/rasm ishlatilgani haqida ochiq bildirish
            },
        }
        media = MediaFileUpload(str(path), mimetype="video/mp4", chunksize=8 * 1024 * 1024,
                                resumable=True)
        request = self._yt().videos().insert(part="snippet,status", body=body, media_body=media)
        response = None
        while response is None:
            _, response = request.next_chunk()
        video_id = response["id"]
        log.info("Yuklandi: %s", video_id)
        return video_id

    def upload_titles(self) -> list[str]:
        """Kanaldagi barcha videolar nomlari (takror mavzuni aniqlash uchun)."""
        yt = self._yt()
        ch = yt.channels().list(part="contentDetails", mine=True).execute()["items"][0]
        playlist = ch["contentDetails"]["relatedPlaylists"]["uploads"]
        titles: list[str] = []
        token = None
        for _ in range(20):
            resp = yt.playlistItems().list(part="snippet", playlistId=playlist, maxResults=50,
                                           pageToken=token).execute()
            titles += [item["snippet"]["title"] for item in resp.get("items", [])]
            token = resp.get("nextPageToken")
            if not token:
                break
        return titles

    def recent_publish_times(self, count: int = 10) -> list[datetime]:
        """Kanaldagi oxirgi videolarning chiqish vaqtlari (rejalashtirilganlari ham), UTC."""
        yt = self._yt()
        ch = yt.channels().list(part="contentDetails", mine=True).execute()["items"][0]
        playlist = ch["contentDetails"]["relatedPlaylists"]["uploads"]
        items = yt.playlistItems().list(part="contentDetails", playlistId=playlist,
                                        maxResults=count).execute().get("items", [])
        ids = ",".join(i["contentDetails"]["videoId"] for i in items)
        if not ids:
            return []
        out = []
        for v in yt.videos().list(part="snippet,status", id=ids).execute().get("items", []):
            stamp = v["status"].get("publishAt") or v["snippet"].get("publishedAt")
            if stamp:
                out.append(datetime.fromisoformat(stamp.replace("Z", "+00:00")))
        return out

    def ids_by_title(self, pages: int = 4) -> dict[str, str]:
        """Kanaldagi oxirgi videolar: {sarlavha: video_id} (qo'lda yuklanganlarini topish uchun)."""
        yt = self._yt()
        ch = yt.channels().list(part="contentDetails", mine=True).execute()["items"][0]
        playlist = ch["contentDetails"]["relatedPlaylists"]["uploads"]
        out: dict[str, str] = {}
        token = None
        for _ in range(pages):
            resp = yt.playlistItems().list(part="snippet", playlistId=playlist, maxResults=50,
                                           pageToken=token).execute()
            for item in resp.get("items", []):
                sn = item["snippet"]
                out.setdefault(sn["title"], sn["resourceId"]["videoId"])
            token = resp.get("nextPageToken")
            if not token:
                break
        return out

    def video_result(self, video_id: str) -> dict:
        """Bitta videoning natijasi: ko'rish, layk (hozirgi) va o'rtacha ko'rilish (Analytics, 1-2 kun kechikadi)."""
        items = self._yt().videos().list(part="snippet,statistics", id=video_id).execute().get("items", [])
        if not items:
            raise RuntimeError(f"Video topilmadi: {video_id}")
        v = items[0]
        stats = v["statistics"]
        published = datetime.fromisoformat(v["snippet"]["publishedAt"].replace("Z", "+00:00"))
        out = {"youtube_id": video_id, "title": v["snippet"]["title"],
               "published": published.isoformat(timespec="minutes"),
               "views": int(stats.get("viewCount", 0)), "likes": int(stats.get("likeCount", 0)),
               "avg_view_sec": None, "avg_view_pct": None, "subs_gained": None, "shorts_feed_pct": None}
        try:
            r = self._analytics().reports().query(
                ids="channel==MINE", startDate=published.date().isoformat(), endDate=date.today().isoformat(),
                metrics="averageViewDuration,averageViewPercentage,subscribersGained",
                filters=f"video=={video_id}").execute()
            row = (r.get("rows") or [None])[0]
            if row:
                out["avg_view_sec"], out["avg_view_pct"], out["subs_gained"] = row[0], round(row[1]), row[2]
        except Exception:
            log.exception("Video analitikasi olinmadi")
        try:  # "Tasmadan kelgani": ko'rishlarning qancha qismi Shorts tasmasidan
            r = self._analytics().reports().query(
                ids="channel==MINE", startDate=published.date().isoformat(), endDate=date.today().isoformat(),
                metrics="views", dimensions="insightTrafficSourceType", filters=f"video=={video_id}").execute()
            rows = r.get("rows") or []
            total = sum(row[1] for row in rows)
            if total:
                out["shorts_feed_pct"] = round(sum(row[1] for row in rows if row[0] == "SHORTS") * 100 / total)
        except Exception:
            log.exception("Trafik manbalari olinmadi")
        return out

    # ---------- statistika ----------
    def channel(self) -> dict:
        resp = self._yt().channels().list(part="snippet,statistics", mine=True).execute()
        items = resp.get("items", [])
        if not items:
            raise RuntimeError("Bu Google akkauntda YouTube kanal topilmadi.")
        item = items[0]
        stats = item["statistics"]
        return {
            "id": item["id"],
            "title": item["snippet"]["title"],
            "subscribers": int(stats.get("subscriberCount", 0)),
            "views": int(stats.get("viewCount", 0)),
            "videos": int(stats.get("videoCount", 0)),
        }

    def weekly(self, days: int = 7) -> dict:
        end = date.today() - timedelta(days=1)  # Analytics ma'lumoti 1-2 kun kechikadi
        start = end - timedelta(days=days - 1)
        metrics = ("views,likes,comments,shares,subscribersGained,subscribersLost,"
                   "estimatedMinutesWatched,averageViewDuration")
        api = self._analytics()

        def q(start_d: date, end_d: date) -> dict:
            r = api.reports().query(ids="channel==MINE", startDate=start_d.isoformat(),
                                    endDate=end_d.isoformat(), metrics=metrics).execute()
            headers = [h["name"] for h in r.get("columnHeaders", [])]
            row = (r.get("rows") or [[0] * len(headers)])[0]
            return dict(zip(headers, row))

        current = q(start, end)
        previous = q(start - timedelta(days=days), start - timedelta(days=1))

        top = api.reports().query(
            ids="channel==MINE", startDate=start.isoformat(), endDate=end.isoformat(),
            metrics="views,likes,comments,averageViewDuration", dimensions="video",
            sort="-views", maxResults=5,
        ).execute()
        top_rows = top.get("rows") or []
        titles = {}
        if top_rows:
            ids = ",".join(r[0] for r in top_rows)
            vids = self._yt().videos().list(part="snippet", id=ids).execute()
            titles = {v["id"]: v["snippet"]["title"] for v in vids.get("items", [])}
        top_videos = [
            {"title": titles.get(r[0], r[0]), "views": r[1], "likes": r[2], "comments": r[3],
             "avg_view_sec": r[4]}
            for r in top_rows
        ]
        return {
            "period": f"{start.isoformat()} — {end.isoformat()}",
            "this_week": current,
            "previous_week": previous,
            "top_videos": top_videos,
        }
