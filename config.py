"""config.py — 여러 모듈이 함께 쓰는 설정값 모음.

환경변수는 GitHub 저장소의 Settings → Secrets and variables → Actions 에서
등록한 값이 자동으로 들어옵니다. (README.md 의 'Secrets 표' 참고)
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

# ── 경로 ──────────────────────────────────────────────────────────────
ROOT_DIR = Path(__file__).resolve().parent
DOCS_DIR = ROOT_DIR / "docs"
MEDIA_DIR = DOCS_DIR / "media"          # GitHub Pages 로 공개되는 미디어 폴더
LINKS_JSON = DOCS_DIR / "links.json"    # 인스타·스레드 프로필 링크 모음 데이터
OUTPUT_DIR = ROOT_DIR / "output"        # 실행 결과물 보관 (깃에 올라가지 않음)

# ── 공정위 대가성 문구 (고정, 문장을 임의로 바꾸지 말 것) ────────────────
# 쿠팡 파트너스: 쿠팡 파트너스 운영정책이 요구하는 표준 문구
DISCLOSURE_COUPANG = (
    "[광고] 이 포스팅은 쿠팡 파트너스 활동의 일환으로, "
    "이에 따른 일정액의 수수료를 제공받습니다."
)
# 네이버 쇼핑 커넥트: 네이버 공식 안내 문구(원문 그대로) 앞에 [광고] 표시
DISCLOSURE_NAVER = (
    "[광고] 이 포스팅은 네이버 쇼핑 커넥트 활동의 일환으로, "
    "판매 발생 시 수수료를 제공받습니다."
)
# 기본값(쿠팡). 하위 호환용으로 이름 유지
DISCLOSURE = DISCLOSURE_COUPANG

# ── 구글 시트 컬럼명 (README 와 반드시 동일) ────────────────────────────
SHEET_HEADERS = [
    "번호",
    "상품명",
    "특징메모(1줄)",
    "파트너스링크",
    "네이버커넥트링크",
    "사진폴더ID",
    "형식(릴스/카드)",
    "업로드상태",
    "업로드일시",
]


def env(name: str, default: str | None = None, required: bool = False) -> str:
    """환경변수를 읽는다. 빈 문자열은 '없음'으로 취급한다."""
    value = os.environ.get(name, "")
    value = value.strip() if isinstance(value, str) else value
    if not value:
        if required:
            raise RuntimeError(
                f"필수 설정값 {name} 이(가) 비어 있습니다. "
                "GitHub 저장소의 Settings → Secrets and variables → Actions 에서 확인하세요."
            )
        return (default or "").strip()
    return value


def sheet_name() -> str:
    """구글 시트의 탭 이름 (기본값: 상품)."""
    return env("SHEET_NAME", default="상품")


def max_images() -> int:
    """상품당 가져올 최대 사진 수."""
    try:
        return max(1, min(6, int(env("MAX_IMAGES", default="4"))))
    except ValueError:
        return 4


def has_links(product: dict[str, Any]) -> tuple[bool, bool]:
    """상품에 쿠팡 파트너스 링크 / 네이버 쇼핑 커넥트 링크가 있는지."""
    coupang = bool(str(product.get("link") or "").strip())
    naver = bool(str(product.get("naver_link") or "").strip())
    return coupang, naver


def disclosures_for(product: dict[str, Any]) -> list[str]:
    """상품에 설정된 제휴 링크에 맞는 대가성 문구를 고른다.
    - 쿠팡 링크만 → 쿠팡 파트너스 문구
    - 네이버 링크만 → 네이버 쇼핑 커넥트 문구
    - 둘 다 → 두 문구 모두
    """
    coupang, naver = has_links(product)
    found: list[str] = []
    if coupang:
        found.append(DISCLOSURE_COUPANG)
    if naver:
        found.append(DISCLOSURE_NAVER)
    return found


def disclosure_text(product: dict[str, Any]) -> str:
    """영상·카드 하단에 넣을 대가성 문구(여러 개면 줄바꿈으로 연결)."""
    found = disclosures_for(product)
    if not found:
        # 링크가 비어 있어도 광고 표시는 기본값으로 유지한다
        return DISCLOSURE_COUPANG
    return "\n".join(found)
