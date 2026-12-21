#!/usr/bin/env python3
"""main.py — 방식 A 전체 파이프라인을 순서대로 실행한다.

  ① 구글 시트에서 '업로드상태'가 빈 다음 상품 1개 읽기
  ② 구글 드라이브에서 상품 사진(최대 4장) 내려받기
  ③ Claude API 로 15초 대본·쇼츠/인스타/스레드/네이버 클립 문구 생성
  ④ edge-tts 음성 + FFmpeg 9:16 릴스 영상 + Pillow 1080x1350 카드뉴스 생성
  ⑤ 유튜브 쇼츠 · 인스타 릴스/카드뉴스 · 스레드 게시 (설정된 채널만)
  ⑥ docs/links.json 에 상품 링크 버튼 추가 (GitHub Pages 링크 모음 페이지)
  ⑦ output/naver_clip_ready.txt 에 네이버 클립 복붙용 문안 저장
  ⑧ 구글 시트 '업로드상태'·'업로드일시' 업데이트

- 새 상품이 없으면 아무것도 하지 않고 정상 종료(코드 0)
- 도중에 오류가 나면 시트 '업로드상태'에 '오류: ...' 를 안전하게 남기고 코드 1로 종료
  → 원인을 고친 뒤 그 칸 글자를 지우면 다음 실행 때 다시 시도합니다.
"""
from __future__ import annotations

import json
import re
import shutil
import sys
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

from PIL import Image

import config
import fetch_product
import generate_content
import make_media
import publish

KST = timezone(timedelta(hours=9))

CHANNEL_KO = {
    "youtube": "유튜브",
    "instagram_reels": "인스타릴스",
    "instagram_cards": "인스타카드",
    "threads": "스레드",
}


def _slug(product: dict) -> str:
    stamp = datetime.now(KST).strftime("%Y%m%d_%H%M%S")
    no = re.sub(r"[^0-9A-Za-z가-힣]+", "", str(product.get("no") or ""))[:6]
    return f"item_{stamp}" + (f"_{no}" if no else "")


def _copy_cover(images: list[Path], card_paths: list[Path], slug: str) -> str:
    """링크 모음 페이지에 쓸 대표 썸네일을 docs/media 에 복사하고 상대 경로를 돌려준다."""
    config.MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    dest = config.MEDIA_DIR / f"{slug}_cover.jpg"
    if card_paths:
        shutil.copy(card_paths[0], dest)
    else:
        with Image.open(images[0]) as im:
            make_media.cover_resize(im, 1080, 1350).save(dest, quality=90)
    return f"media/{dest.name}"


def _publish_public_media(
    slug: str,
    video_path: Path | None,
    card_paths: list[Path],
    need_public: bool,
) -> dict:
    """인스타그램·스레드가 내려받을 수 있게 docs/media 로 복사하고 공개 URL 을 만든다.
    (GitHub Pages 가 docs/ 폴더를 그대로 공개하므로 PUBLIC_MEDIA_BASE_URL + '/' + 파일명이 공개 주소가 된다)
    """
    result: dict = {"video": None, "cards": [], "copied": []}
    if not need_public:
        return result
    base = config.env("PUBLIC_MEDIA_BASE_URL").rstrip("/")
    if not base:
        return result
    config.MEDIA_DIR.mkdir(parents=True, exist_ok=True)

    if video_path:
        dest = config.MEDIA_DIR / f"{slug}_reels.mp4"
        shutil.copy(video_path, dest)
        result["copied"].append(dest)
        result["video"] = f"{base}/{dest.name}"

    for i, p in enumerate(card_paths, start=1):
        dest = config.MEDIA_DIR / f"{slug}_card_{i:02d}.jpg"
        shutil.copy(p, dest)
        result["copied"].append(dest)
        result["cards"].append(f"{base}/{dest.name}")

    return result


def main() -> int:
    print("=" * 62)
    print(f"🛒 쇼핑 쇼츠 자동화 시작 · {datetime.now(KST):%Y-%m-%d %H:%M:%S} (KST)")
    print("=" * 62)

    # ① 다음 상품 읽기
    try:
        product = fetch_product.fetch_next_product()
    except Exception as exc:  # noqa: BLE001
        print("❌ 상품 정보를 읽지 못했습니다:", exc, file=sys.stderr)
        return 1

    if product is None:
        print("📭 업로드상태가 비어 있는 새 상품이 없습니다. 오늘은 그냥 종료합니다.")
        return 0

    print(
        f"🛍️ {product['row']}행 · {product['name']} · 형식={product['format'] or '둘다(기본)'} · "
        f"쿠팡링크={'있음' if product['link'] else '없음'} · 네이버링크={'있음' if product['naver_link'] else '없음'}"
    )

    # 번호가 TEST 로 시작하는 행은 게시 채널 설정 전에 만드는 '테스트 행'으로 본다.
    # (게시 채널이 하나도 없어도 영상·카드뉴스·네이버 클립 문안까지 끝까지 만들고,
    #  공개 링크 페이지(docs/links.json)에는 올리지 않는다)
    is_test_row = str(product.get("no") or "").strip().upper().startswith("TEST")

    disclosures = config.disclosures_for(product) or [config.DISCLOSURE_COUPANG]
    disc_text = config.disclosure_text(product)
    slug = _slug(product)
    run_dir = config.OUTPUT_DIR / slug
    run_dir.mkdir(parents=True, exist_ok=True)

    done: dict[str, str] = {}
    warnings: list[str] = []
    media_copies: list[Path] = []

    try:
        # ② 상품 사진 내려받기
        images = fetch_product.download_product_images(product["folder_id"], product["name"], run_dir / "images")
        print(f"🖼️ 상품 이미지 {len(images)}장 준비: {[p.name for p in images]}")

        # ③ AI 문구 생성
        content = generate_content.generate_content(product)
        (run_dir / "content.json").write_text(json.dumps(content, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"✍️ 나레이션: {content['narration']}")
        print(f"📌 대가성 문구({len(disclosures)}개): {' / '.join(disclosures)}")

        # ④ 음성·영상·카드뉴스 만들기
        formats = fetch_product.parse_formats(product["format"])
        video_path: Path | None = None
        card_paths: list[Path] = []
        if formats["reels"]:
            audio = make_media.synthesize_voice(content["narration"], run_dir / "narration.mp3")
            video_path = make_media.build_reels_video(
                images, audio, content, run_dir / "reels.mp4", disclosure=disc_text
            )
            print(f"🎬 릴스 영상 완성: {video_path.name} ({video_path.stat().st_size / 1024 / 1024:.1f} MB)")
        if formats["cards"]:
            card_paths = make_media.build_card_news(images, content, run_dir / "cards", disclosure=disc_text)
            print(f"🃏 카드뉴스 {len(card_paths)}장 완성: {[p.name for p in card_paths]}")

        # ⑤ 공개 미디어 준비 (인스타·스레드용) + 링크 페이지 썸네일
        cover_rel = "" if is_test_row else _copy_cover(images, card_paths, slug)
        need_public = publish.instagram_configured() or publish.threads_configured()
        public_urls = _publish_public_media(slug, video_path, card_paths, need_public)
        media_copies = public_urls["copied"]

        # ⑥ 유튜브 쇼츠
        if video_path:
            if publish.youtube_configured():
                done["youtube"] = publish.upload_youtube_shorts(video_path, content["youtube"])
                print("✅ 유튜브 쇼츠 업로드:", done["youtube"])
            else:
                warnings.append("유튜브 설정 없음")
                print("⚠️ 유튜브 Secrets 가 없어 유튜브 업로드는 건너뜁니다.")
        else:
            warnings.append("릴스 형식 아님(유튜브 생략)")

        # ⑦ 인스타그램 (릴스 + 카드뉴스 캐러셀)
        if publish.instagram_configured():
            ig_caption = publish.compose_instagram_caption(content["instagram"])
            if video_path and public_urls["video"]:
                done["instagram_reels"] = publish.upload_instagram_reels(public_urls["video"], ig_caption)
                print("✅ 인스타 릴스 업로드:", done["instagram_reels"])
            if card_paths and public_urls["cards"]:
                done["instagram_cards"] = publish.upload_instagram_carousel(public_urls["cards"], ig_caption)
                print("✅ 인스타 카드뉴스 업로드:", done["instagram_cards"])
            if not public_urls["video"] and not public_urls["cards"]:
                warnings.append("PUBLIC_MEDIA_BASE_URL 없음")
                print("⚠️ PUBLIC_MEDIA_BASE_URL 이 없어 인스타 업로드를 건너뜁니다. (인스타는 공개 URL 필수)")
        else:
            warnings.append("인스타 설정 없음")
            print("⚠️ 인스타 Secrets 가 없어 인스타 업로드는 건너뜁니다.")

        # ⑧ 스레드(Threads) — 영상 → 카드뉴스 캐러셀 → 글만 순서로 게시
        if publish.threads_configured():
            threads_video = public_urls["video"] if video_path else None
            threads_images = public_urls["cards"] if card_paths else None
            done["threads"] = publish.upload_threads(
                content["threads_text"], video_url=threads_video, image_urls=threads_images
            )
            print("✅ 스레드 게시:", done["threads"])
        else:
            warnings.append("스레드 설정 없음")
            print("⚠️ 스레드 Secrets 가 없어 스레드 게시는 건너뜁니다.")

        if not done and is_test_row:
            print("⚠️ 게시된 채널이 없습니다. (테스트 행이므로 게시는 건너뛰고 영상·카드뉴스·문안만 만듭니다)")
        elif not done:
            raise RuntimeError(
                "유튜브·인스타·스레드 중 게시된 채널이 하나도 없습니다. "
                "GitHub Secrets 에 최소 한 채널은 설정해 주세요."
            )

        # ⑨ 링크 모음 페이지(docs/links.json)에 새 상품 버튼 추가 (테스트 행은 공개 페이지에 올리지 않는다)
        if is_test_row:
            print("🧪 테스트 행이므로 docs/links.json(링크 모음 페이지)에는 추가하지 않습니다.")
        else:
            item = publish.add_link(product, done, slug, cover_rel)
            print(f"🔗 docs/links.json 에 '{item['name']}' 추가 (썸네일: {cover_rel})")

        # ⑩ 네이버 클립 복붙용 문안 저장 (공식 업로드 API가 없어 직접 올리도록)
        clip_file = publish.write_naver_clip_ready(run_dir, content, product, video_path, card_paths)
        clip = content["naver_clip"]
        print("📝 네이버 클립 문안 저장:", clip_file)
        print(f"   ├ 제목: {clip['title']}")
        print(f"   ├ 태그: {' '.join('#' + t for t in clip['tags'])}")
        print("   └ 설명:")
        for line in clip["caption"].splitlines():
            print("       " + line)

        # ⑪ 구글 시트 상태 기록
        if done:
            channel_list = ", ".join(CHANNEL_KO.get(k, k) for k in done)
            status = f"완료 ({channel_list})"
        else:
            status = "완료 (게시 없음·테스트)"
        if warnings:
            status += " · 참고: " + ", ".join(warnings)
        publish.update_sheet_status(product, status, set_time=True)
        print(f"📋 시트 {product['row']}행 업로드상태 = {status}")

        print("🎉 전체 파이프라인 완료!")
        return 0

    except Exception as exc:  # noqa: BLE001 - 어떤 오류든 시트에 안전하게 남긴다
        traceback.print_exc()
        short = re.sub(r"\s+", " ", str(exc)).strip()[:130] or exc.__class__.__name__
        if done:
            status = f"부분완료({', '.join(CHANNEL_KO.get(k, k) for k in done)}) / 오류: {short}"
        else:
            status = f"오류: {short}"
        try:
            publish.update_sheet_status(product, status, set_time=False)
            print(f"📋 시트 {product['row']}행에 상태 기록: {status}")
        except Exception as exc2:  # noqa: BLE001
            print("⚠️ 시트에 오류 상태를 기록하지 못했습니다:", exc2, file=sys.stderr)
        print("💡 원인을 고친 뒤 시트의 '업로드상태' 칸 글자를 지우면 다음 실행 때 다시 시도합니다.", file=sys.stderr)
        return 1

    finally:
        # 인스타·스레드가 내려받은 임시 공개 미디어는 게시가 끝나면 정리 (저장소 용량 절약)
        for path in media_copies:
            try:
                if path.exists():
                    path.unlink()
            except OSError:
                pass


if __name__ == "__main__":
    sys.exit(main())
