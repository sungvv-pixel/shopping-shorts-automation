"""publish.py — 유튜브 쇼츠 · 인스타그램 릴스/카드뉴스 · 스레드(Threads) 업로드,
               링크 모음 페이지(docs/links.json) 갱신, 구글 시트 상태 기록,
               네이버 클립 '복붙용' 문안 파일 저장.

환경변수가 모두 채워진 채널만 실제로 업로드하고, 비어 있는 채널은 안전하게 건너뜁니다.

[채널별 필요한 Secrets]
- 유튜브 쇼츠 : YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET, YOUTUBE_REFRESH_TOKEN
                (선택) YOUTUBE_PRIVACY_STATUS = public(기본) / unlisted / private
                ※ YouTube Data API '유료 프로모션' 표시는 API로 켤 수 없어,
                  영상 설명의 [광고] 문구로 표시합니다. 필요하면 Studio에서 직접 체크하세요.
- 인스타그램 : INSTAGRAM_ACCOUNT_ID, INSTAGRAM_ACCESS_TOKEN
                ※ Instagram Graph API 는 '공개 인터넷 주소(URL)'의 이미지/영상을 직접 내려받습니다.
                  그래서 아래 주소가 꼭 필요합니다.
                  PUBLIC_MEDIA_BASE_URL = 예) https://아이디.github.io/저장소/media  (GitHub Pages)
- 스레드     : THREADS_USER_ID, THREADS_ACCESS_TOKEN
                ※ 스레드도 공개 URL 이 필요한데, 영상/이미지가 없으면 '글로만' 게시할 수 있습니다.
                (선택) THREADS_AI_LABEL=true → AI 생성 콘텐츠 라벨(is_made_with_ai) 자동 표시
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

import config

KST = timezone(timedelta(hours=9))
IG_API_VERSION = config.env("IG_API_VERSION", default="v21.0") or "v21.0"
THREADS_API_BASE = "https://graph.threads.net/v1.0"


def now_kst() -> datetime:
    return datetime.now(KST)


# ══════════════════════════════════════════════════════════════════════
# 1. 유튜브 쇼츠 (YouTube Data API v3)
# ══════════════════════════════════════════════════════════════════════
def youtube_configured() -> bool:
    return bool(
        config.env("YOUTUBE_CLIENT_ID")
        and config.env("YOUTUBE_CLIENT_SECRET")
        and config.env("YOUTUBE_REFRESH_TOKEN")
    )


def _youtube_service():
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    creds = Credentials(
        token=None,
        refresh_token=config.env("YOUTUBE_REFRESH_TOKEN", required=True),
        token_uri="https://oauth2.googleapis.com/token",
        client_id=config.env("YOUTUBE_CLIENT_ID", required=True),
        client_secret=config.env("YOUTUBE_CLIENT_SECRET", required=True),
        scopes=["https://www.googleapis.com/auth/youtube.upload"],
    )
    creds.refresh(Request())
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def upload_youtube_shorts(video_path: str | Path, youtube_meta: dict[str, Any]) -> str:
    """세로 영상(≤3분)을 유튜브 쇼츠로 업로드하고 주소를 돌려준다.
    제목/설명/태그는 generate_content.finalize_content 가 대가성 문구·링크·#Shorts 까지 채워 둔 값을 쓴다.
    """
    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaFileUpload

    privacy = config.env("YOUTUBE_PRIVACY_STATUS", default="public") or "public"
    if privacy not in ("public", "unlisted", "private"):
        privacy = "public"

    title = str(youtube_meta.get("title") or "추천템")[:100]
    description = str(youtube_meta.get("description") or "")
    tags = [str(t) for t in (youtube_meta.get("tags") or [])][:15]

    youtube = _youtube_service()
    body = {
        "snippet": {
            "title": title,
            "description": description,
            "tags": tags,
            "categoryId": config.env("YOUTUBE_CATEGORY_ID", default="22") or "22",
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False,
        },
    }
    media = MediaFileUpload(str(video_path), mimetype="video/mp4", chunksize=-1, resumable=True)

    response = None
    last_error: Exception | None = None
    for attempt in range(1, 6):
        try:
            request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
            while response is None:
                _, response = request.next_chunk()
            break
        except HttpError as exc:
            last_error = exc
            status_code = getattr(exc.resp, "status", 0)
            if status_code in (500, 502, 503, 504) and attempt < 5:
                time.sleep(2 ** attempt)
                continue
            raise RuntimeError(f"유튜브 업로드 실패: {exc}") from exc
        except Exception as exc:  # noqa: BLE001 - 네트워크 오류 재시도
            last_error = exc
            if attempt < 5:
                time.sleep(2 ** attempt)
                continue
            raise RuntimeError(f"유튜브 업로드 실패: {exc}") from exc

    if not response or "id" not in response:
        raise RuntimeError(f"유튜브 업로드 응답에 영상 ID가 없습니다. ({last_error})")
    video_id = response["id"]
    return f"https://www.youtube.com/shorts/{video_id}"


# ══════════════════════════════════════════════════════════════════════
# 2. 인스타그램 (Instagram Graph API) — 릴스 / 카드뉴스 캐러셀
# ══════════════════════════════════════════════════════════════════════
def instagram_configured() -> bool:
    return bool(config.env("INSTAGRAM_ACCOUNT_ID") and config.env("INSTAGRAM_ACCESS_TOKEN"))


def _ig_base() -> str:
    return f"https://graph.facebook.com/{IG_API_VERSION}"


def _ig_post(path: str, data: dict[str, Any]) -> dict[str, Any]:
    payload = dict(data)
    payload["access_token"] = config.env("INSTAGRAM_ACCESS_TOKEN", required=True)
    response = requests.post(f"{_ig_base()}/{path}", data=payload, timeout=60)
    if response.status_code >= 400:
        raise RuntimeError(f"Instagram API 오류({path}): {response.text[:400]}")
    return response.json()


def _ig_get(path: str, params: dict[str, Any]) -> dict[str, Any]:
    query = dict(params)
    query["access_token"] = config.env("INSTAGRAM_ACCESS_TOKEN", required=True)
    response = requests.get(f"{_ig_base()}/{path}", params=query, timeout=60)
    if response.status_code >= 400:
        raise RuntimeError(f"Instagram API 오류({path}): {response.text[:400]}")
    return response.json()


def _wait_instagram_container(creation_id: str, timeout: int = 300) -> None:
    """인스타가 공개 URL 의 미디어를 다 처리할 때까지 기다린다."""
    deadline = time.time() + timeout
    while True:
        info = _ig_get(creation_id, {"fields": "status_code,status"})
        code = str(info.get("status_code") or info.get("status") or "")
        if code == "FINISHED":
            return
        if code in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"인스타 미디어 처리 실패: {info}")
        if time.time() > deadline:
            raise RuntimeError(f"인스타 미디어 처리 시간 초과({timeout}초): {info}")
        time.sleep(5)


def _ig_permalink(media_id: str) -> str:
    try:
        info = _ig_get(media_id, {"fields": "permalink"})
        return str(info.get("permalink") or media_id)
    except Exception:  # noqa: BLE001
        return media_id


def compose_instagram_caption(instagram_meta: dict[str, Any]) -> str:
    caption = str(instagram_meta.get("caption") or "").strip()
    hashtags = " ".join(str(h) for h in (instagram_meta.get("hashtags") or []))
    full = f"{caption}\n\n{hashtags}".strip() if hashtags else caption
    return full[:2200]


def upload_instagram_reels(video_url: str, caption: str) -> str:
    """공개 URL 의 세로 영상을 인스타 릴스로 게시한다. (video_url 은 누구나 열람 가능해야 함)"""
    ig_user = config.env("INSTAGRAM_ACCOUNT_ID", required=True)
    container = _ig_post(
        f"{ig_user}/media",
        {
            "media_type": "REELS",
            "video_url": video_url,
            "caption": caption[:2200],
            "share_to_feed": "true",
        },
    )
    creation_id = container["id"]
    _wait_instagram_container(creation_id)
    published = _ig_post(f"{ig_user}/media_publish", {"creation_id": creation_id})
    return _ig_permalink(str(published["id"]))


def upload_instagram_carousel(image_urls: list[str], caption: str) -> str:
    """공개 URL 카드뉴스 이미지 여러 장을 인스타 캐러셀(넘겨보기)로 게시한다.
    ※ 이미지는 JPEG 권장, 비율 4:5(1080x1350)~1.91:1 사이여야 합니다. (카드뉴스는 4:5 로 맞춰 생성)
    """
    ig_user = config.env("INSTAGRAM_ACCOUNT_ID", required=True)
    if not image_urls:
        raise RuntimeError("인스타 캐러셀에 올릴 이미지 URL 이 없습니다.")
    children: list[str] = []
    for url in image_urls[:10]:
        child = _ig_post(
            f"{ig_user}/media",
            {"image_url": url, "is_carousel_item": "true"},
        )
        children.append(str(child["id"]))
    container = _ig_post(
        f"{ig_user}/media",
        {
            "media_type": "CAROUSEL",
            "children": ",".join(children),
            "caption": caption[:2200],
        },
    )
    creation_id = container["id"]
    _wait_instagram_container(creation_id)
    published = _ig_post(f"{ig_user}/media_publish", {"creation_id": creation_id})
    return _ig_permalink(str(published["id"]))


# ══════════════════════════════════════════════════════════════════════
# 3. 스레드 (Meta Threads API)
# ══════════════════════════════════════════════════════════════════════
def threads_configured() -> bool:
    return bool(config.env("THREADS_USER_ID") and config.env("THREADS_ACCESS_TOKEN"))


def _threads_post(path: str, data: dict[str, Any]) -> dict[str, Any]:
    payload = dict(data)
    payload["access_token"] = config.env("THREADS_ACCESS_TOKEN", required=True)
    response = requests.post(f"{THREADS_API_BASE}/{path}", data=payload, timeout=60)
    if response.status_code >= 400:
        raise RuntimeError(f"Threads API 오류({path}): {response.text[:400]}")
    return response.json()


def _threads_get(path: str, fields: str) -> dict[str, Any]:
    response = requests.get(
        f"{THREADS_API_BASE}/{path}",
        params={"fields": fields, "access_token": config.env("THREADS_ACCESS_TOKEN", required=True)},
        timeout=60,
    )
    if response.status_code >= 400:
        raise RuntimeError(f"Threads API 오류({path}): {response.text[:400]}")
    return response.json()


def _wait_threads_container(container_id: str, timeout: int = 300) -> None:
    """스레드가 미디어를 다 처리(FINISHED)할 때까지 기다린다. 글 전용 컨테이너는 바로 통과."""
    deadline = time.time() + timeout
    while True:
        info = _threads_get(container_id, "status,error_message")
        status = str(info.get("status") or "FINISHED").upper()
        if status == "FINISHED":
            return
        if status in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"스레드 미디어 처리 실패: {info}")
        if time.time() > deadline:
            raise RuntimeError(f"스레드 미디어 처리 시간 초과({timeout}초): {info}")
        time.sleep(5)


def upload_threads(text: str, video_url: str | None = None, image_urls: list[str] | None = None) -> str:
    """스레드에 게시한다.
    - video_url 이 있으면 → 영상 게시
    - image_urls 가 2장 이상이면 → 카드뉴스 캐러셀
    - image_urls 가 1장이면 → 이미지 게시
    - 둘 다 없으면 → 글만 게시 (공개 URL 없이도 가능)
    본문(text)은 인스타와 달리 링크가 클릭되며, 첫 번째 URL 이 링크 미리보기로 붙는다.
    """
    user_id = config.env("THREADS_USER_ID", required=True)
    text = (text or "").strip()[:500]
    if not text:
        raise RuntimeError("스레드에 올릴 본문이 비어 있습니다.")

    ai_flag = config.env("THREADS_AI_LABEL", default="false").lower() in ("1", "true", "yes")
    ai_param = {"is_made_with_ai": "true"} if ai_flag else {}

    if video_url:
        container = _threads_post(
            f"{user_id}/threads",
            {"media_type": "VIDEO", "video_url": video_url, "text": text, **ai_param},
        )
        container_id = str(container["id"])
        _wait_threads_container(container_id)
    elif image_urls and len(image_urls) > 1:
        children: list[str] = []
        for url in image_urls[:20]:
            child = _threads_post(
                f"{user_id}/threads",
                {"media_type": "IMAGE", "image_url": url, "is_carousel_item": "true"},
            )
            children.append(str(child["id"]))
        container = _threads_post(
            f"{user_id}/threads",
            {"media_type": "CAROUSEL", "children": ",".join(children), "text": text, **ai_param},
        )
        container_id = str(container["id"])
        _wait_threads_container(container_id)
    elif image_urls:
        container = _threads_post(
            f"{user_id}/threads",
            {"media_type": "IMAGE", "image_url": image_urls[0], "text": text, **ai_param},
        )
        container_id = str(container["id"])
        _wait_threads_container(container_id)
    else:
        container = _threads_post(
            f"{user_id}/threads",
            {"media_type": "TEXT", "text": text, **ai_param},
        )
        container_id = str(container["id"])
        _wait_threads_container(container_id)

    published = _threads_post(f"{user_id}/threads_publish", {"creation_id": container_id})
    media_id = str(published.get("id") or container_id)
    try:
        time.sleep(3)
        info = _threads_get(media_id, "permalink")
        return str(info.get("permalink") or media_id)
    except Exception:  # noqa: BLE001
        return media_id


# ══════════════════════════════════════════════════════════════════════
# 4. 프로필 링크 모음 페이지 (docs/links.json) 갱신
# ══════════════════════════════════════════════════════════════════════
def add_link(product: dict[str, Any], published: dict[str, str], slug: str, cover_rel_path: str = "") -> dict[str, Any]:
    """docs/links.json 맨 앞에 새 상품 버튼을 추가한다. (index.html 이 이 파일을 읽어 화면을 그림)"""
    path = config.LINKS_JSON
    path.parent.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = {}
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except json.JSONDecodeError:
            data = {}
    data.setdefault("title", "추천템 링크 모음")
    data.setdefault(
        "subtitle",
        "이 페이지의 링크는 쿠팡 파트너스·네이버 쇼핑 커넥트 활동의 일환으로 일정액의 수수료를 제공받을 수 있습니다.",
    )
    items = data.get("items") if isinstance(data.get("items"), list) else []

    url = str(product.get("link") or "").strip()
    naver_url = str(product.get("naver_link") or "").strip()
    item = {
        "id": slug,
        "name": product.get("name", ""),
        "memo": product.get("memo", ""),
        "url": url,
        "naver_url": naver_url,
        "image": cover_rel_path or "",
        "added": now_kst().strftime("%Y-%m-%d"),
        "youtube": published.get("youtube") or "",
        "instagram": published.get("instagram_reels") or published.get("instagram_cards") or "",
        "threads": published.get("threads") or "",
    }
    # 같은 상품(이름 또는 링크)이 이미 있으면 지우고 맨 위에 다시 넣는다
    filtered = []
    for it in items:
        if not isinstance(it, dict):
            continue
        if it.get("name") == item["name"]:
            continue
        if url and it.get("url") == url:
            continue
        filtered.append(it)
    filtered.insert(0, item)
    data["items"] = filtered[:100]
    data["updated"] = now_kst().strftime("%Y-%m-%d %H:%M")
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return item


# ══════════════════════════════════════════════════════════════════════
# 5. 구글 시트 상태 기록
# ══════════════════════════════════════════════════════════════════════
def update_sheet_status(product: dict[str, Any], status: str, set_time: bool = True, when_text: str | None = None) -> None:
    """'업로드상태' (그리고 성공 시 '업로드일시') 칸을 업데이트한다."""
    import fetch_product  # 순환 임포트 방지를 위해 함수 안에서 불러온다

    spreadsheet_id = config.env("SPREADSHEET_ID", required=True)
    sheet = config.sheet_name()
    when_text = when_text or now_kst().strftime("%Y-%m-%d %H:%M")

    data = [
        {
            "range": f"'{sheet}'!{product['status_col']}{product['row']}",
            "values": [[status[:250]]],
        }
    ]
    if set_time:
        data.append(
            {
                "range": f"'{sheet}'!{product['time_col']}{product['row']}",
                "values": [[when_text]],
            }
        )
    service = fetch_product.get_sheets_service()
    service.spreadsheets().values().batchUpdate(
        spreadsheetId=spreadsheet_id,
        body={"valueInputOption": "RAW", "data": data},
    ).execute()


# ══════════════════════════════════════════════════════════════════════
# 6. 네이버 클립 '복붙용' 문안 파일
#    (네이버 클립은 공식 업로드 API가 없어 자동 게시 대신 문안을 저장해 둔다)
# ══════════════════════════════════════════════════════════════════════
def write_naver_clip_ready(
    run_dir: str | Path,
    content: dict[str, Any],
    product: dict[str, Any],
    video_path: str | Path | None = None,
    card_paths: list[str | Path] | None = None,
) -> Path:
    """output/<실행폴더>/naver_clip_ready.txt 와 output/naver_clip_ready.txt(최신) 를 저장한다."""
    clip = content.get("naver_clip") or {}
    title = str(clip.get("title") or product.get("name") or "").strip()
    caption = str(clip.get("caption") or "").strip()
    tags = " ".join("#" + str(t).lstrip("#") for t in (clip.get("tags") or []) if str(t).strip())
    video_name = Path(video_path).name if video_path else "(영상 없음 — 카드뉴스만 생성됨)"
    card_names = ", ".join(Path(p).name for p in (card_paths or [])) or "(카드뉴스 없음)"

    text = f"""■ 네이버 클립에 올릴 내용 (아래에서 그대로 복사해서 붙여넣기)

[영상 파일] {video_name}
[카드뉴스 이미지] {card_names}

[제목]
{title}

[설명]
{caption}

[태그]
{tags}

────────────────────────────────────────────
※ 네이버 클립은 공식 업로드 API가 없어 자동 게시되지 않습니다.
   폰에서 30초면 올릴 수 있어요.
   1) 네이버 앱(또는 NAVER 웹) → 클립 → + 만들기 → 위 영상 파일 선택
   2) 제목·설명·태그를 위에서 그대로 복사해 붙여넣기
   3) 설명에 대가성 문구가 들어갔는지 확인하고 게시
   ※ 대가성 문구가 빠지면 네이버 쇼핑 커넥트 운영정책 위반이 될 수 있습니다.
   ※ 영상 파일은 GitHub Actions 실행 결과의 'output-숫자' 아티팩트(zip)에서 내려받을 수 있습니다.
"""
    run_path = Path(run_dir) / "naver_clip_ready.txt"
    run_path.parent.mkdir(parents=True, exist_ok=True)
    run_path.write_text(text, encoding="utf-8")

    latest = config.OUTPUT_DIR / "naver_clip_ready.txt"
    latest.parent.mkdir(parents=True, exist_ok=True)
    latest.write_text(text, encoding="utf-8")
    return run_path
