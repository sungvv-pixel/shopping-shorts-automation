"""preview_store.py — 승인 화면이 읽는 미리보기 목록(docs/preview.json)과 공개 미리보기 파일을 관리한다.

흐름
- '대기' 상품을 생성하면 영상·카드뉴스를 docs/media 에 올리고, 그 정보를
  docs/preview.json 에 적는다. (GitHub Pages 로 공개되어 승인 화면이 읽는다)
- 승인 화면에서 승인되어 게시가 끝나면 preview.json 에서 그 항목을 지우고
  미리보기용 영상·카드 파일도 docs/media 에서 지운다. (링크 페이지 썸네일은 남김)
"""
from __future__ import annotations

import json
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import config

KST = timezone(timedelta(hours=9))


def _now_text() -> str:
    return datetime.now(KST).strftime("%Y-%m-%d %H:%M")


def _read() -> dict[str, Any]:
    path = config.PREVIEW_JSON
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("items"), list):
                return data
        except json.JSONDecodeError:
            pass
    return {"updated": "", "items": []}


def _write(data: dict[str, Any]) -> None:
    config.PREVIEW_JSON.parent.mkdir(parents=True, exist_ok=True)
    data["updated"] = _now_text()
    config.PREVIEW_JSON.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def save_preview(
    slug: str,
    product: dict[str, Any],
    content: dict[str, Any],
    video_path: str | Path | None,
    card_paths: list[str | Path],
) -> dict[str, Any]:
    """미리보기 파일을 docs/media 로 복사하고 preview.json 에 항목을 넣는다."""
    config.MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    base = config.public_media_base_url()

    video_url = ""
    video_name = ""
    if video_path:
        video_name = f"{slug}_reels.mp4"
        shutil.copy(video_path, config.MEDIA_DIR / video_name)
        video_url = f"{base}/media/{video_name}"

    card_urls: list[str] = []
    for i, p in enumerate(card_paths, start=1):
        name = f"{slug}_card_{i:02d}.jpg"
        shutil.copy(p, config.MEDIA_DIR / name)
        card_urls.append(f"{base}/media/{name}")

    entry: dict[str, Any] = {
        "id": slug,
        "row": product["row"],
        "no": product.get("no", ""),
        "name": product.get("name", ""),
        "memo": product.get("memo", ""),
        "format": product.get("format", ""),
        "created": _now_text(),
        "video": video_url,
        "cards": card_urls,
        "content": content,
    }

    data = _read()
    items = [it for it in data["items"] if isinstance(it, dict) and it.get("row") != product["row"]]
    items.insert(0, entry)
    data["items"] = items[:100]
    _write(data)
    return entry


def find_preview(row: int, no: str = "") -> dict[str, Any] | None:
    """행 번호(없으면 번호)로 미리보기 항목을 찾는다."""
    items = [it for it in _read().get("items", []) if isinstance(it, dict)]
    for it in items:
        if it.get("row") == row:
            return it
    if no:
        for it in items:
            if str(it.get("no", "")).strip() == no:
                return it
    return None


def _local_name(url: str) -> str:
    return str(url or "").rsplit("/", 1)[-1].split("?", 1)[0]


def local_media_path(entry: dict[str, Any], kind: str, index: int = 0) -> Path | None:
    """preview 항목의 공개 URL 에서 docs/media 안의 실제 파일 경로를 얻는다."""
    if kind == "video":
        name = _local_name(entry.get("video", ""))
    else:
        cards = entry.get("cards") or []
        if index >= len(cards):
            return None
        name = _local_name(cards[index])
    if not name:
        return None
    path = config.MEDIA_DIR / name
    return path if path.exists() else None


def remove_preview(slug: str, delete_media: bool = True) -> None:
    """미리보기 항목을 지우고, 영상·카드 파일도 docs/media 에서 지운다. (썸네일은 남김)"""
    data = _read()
    keep: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []
    for it in data["items"]:
        if isinstance(it, dict) and it.get("id") == slug:
            removed.append(it)
        else:
            keep.append(it)
    data["items"] = keep
    _write(data)

    if not delete_media:
        return
    for it in removed:
        names = [_local_name(it.get("video", ""))]
        names += [_local_name(u) for u in (it.get("cards") or [])]
        for name in names:
            if not name or name.endswith("_cover.jpg"):
                continue
            path = config.MEDIA_DIR / name
            try:
                if path.exists():
                    path.unlink()
            except OSError:
                pass
