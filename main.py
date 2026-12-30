#!/usr/bin/env python3
"""main.py — 방식 A 전체 파이프라인 (승인 화면 연동)

한 번 실행할 때 두 단계를 차례로 처리한다.

  ① 게시 단계 — 시트 '업로드상태'가 '승인됨'인 첫 상품
     · 미리보기(preview.json · docs/media)로 만들어 둔 영상·카드뉴스·문구를 그대로 쓴다
     · 유튜브 쇼츠 · 인스타 릴스/카드뉴스 · 스레드 게시 (설정된 채널만)
     · docs/links.json 에 상품 링크 버튼 추가 (테스트 행은 제외)
     · output/.../naver_clip_ready.txt 에 네이버 클립 복붙용 문안 저장
     · 구글 시트 '업로드상태' = '완료 (...)', '업로드일시' 기록
     · 미리보기 항목 정리 (게시가 끝났으므로 미리보기 영상·카드 삭제)

  ② 준비 단계 — 시트 '업로드상태'가 비어 있거나 '대기'인 첫 상품
     · 구글 드라이브에서 상품 사진(최대 4장) 내려받기
     · Claude API 로 15초 대본·쇼츠/인스타/스레드/네이버 클립 문구 생성
     · edge-tts 음성 + FFmpeg 9:16 릴스 영상 + Pillow 1080x1350 카드뉴스 생성
     · docs/media 에 미리보기 올리고 docs/preview.json 에 기록 (GitHub Pages 공개)
     · 구글 시트 '업로드상태' = '승인대기'  ← 승인 화면에서 [승인]을 눌러야 게시 단계로 넘어간다

- 승인된 상품도, 대기 중인 상품도 없으면 아무것도 하지 않고 정상 종료(코드 0)
- 도중에 오류가 나면 시트 '업로드상태'에 '오류: ...' 를 안전하게 남기고 코드 1로 종료
  → 원인을 고친 뒤 그 칸 글자를 '대기'로 되돌리면 다음 실행 때 다시 시도합니다.

시트 상태 흐름:  대기(빈칸 포함) → 승인대기 → 승인됨 → 완료   /   승인대기 → 보류
"""
from __future__ import annotations

import json
import re
import sys
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

from PIL import Image

import config
import fetch_product
import generate_content
import make_media
import preview_store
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


def _is_test_row(product: dict) -> bool:
    """번호가 TEST 로 시작하는 행은 게시 채널 설정 전에 쓰는 '테스트 행'으로 본다."""
    return str(product.get("no") or "").strip().upper().startswith("TEST")


def _save_cover(images: list[Path], card_paths: list[Path], slug: str) -> str:
    """링크 모음 페이지에 쓸 대표 썸네일을 docs/media 에 복사하고 상대 경로를 돌려준다."""
    config.MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    dest = config.MEDIA_DIR / f"{slug}_cover.jpg"
    if card_paths:
        with Image.open(card_paths[0]) as im:
            im.convert("RGB").save(dest, quality=90)
    else:
        with Image.open(images[0]) as im:
            make_media.cover_resize(im, 1080, 1350).save(dest, quality=90)
    return f"media/{dest.name}"


def _error_text(exc: BaseException) -> str:
    return re.sub(r"\s+", " ", str(exc)).strip()[:130] or exc.__class__.__name__


# ══════════════════════════════════════════════════════════════════════
# ① 게시 단계 — '승인됨' 상품을 미리보기 결과로 업로드한다
# ══════════════════════════════════════════════════════════════════════
def publish_approved(product: dict) -> int:
    print("=" * 62)
    print(f"✅ 승인된 상품 게시 시작 · {datetime.now(KST):%Y-%m-%d %H:%M:%S} (KST)")
    print("=" * 62)
    print(
        f"🛍️ {product['row']}행 · {product['name']} · 형식={product['format'] or '둘다(기본)'}"
    )

    entry = preview_store.find_preview(product["row"], product.get("no", ""))
    if not entry:
        short = "승인됨이지만 미리보기가 없습니다. 상태를 '대기'로 바꾸면 다시 만듭니다"
        print("❌", short, file=sys.stderr)
        try:
            publish.update_sheet_status(product, f"오류: {short}", set_time=False)
        except Exception as exc2:  # noqa: BLE001
            print("⚠️ 시트에 오류 상태를 기록하지 못했습니다:", exc2, file=sys.stderr)
        return 1

    slug = str(entry.get("id") or "")
    content = entry.get("content") or {}
    is_test_row = _is_test_row(product)
    run_dir = config.OUTPUT_DIR / slug
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "content.json").write_text(json.dumps(content, ensure_ascii=False, indent=2), encoding="utf-8")

    video_path = preview_store.local_media_path(entry, "video")
    card_paths: list[Path] = []
    for i in range(len(entry.get("cards") or [])):
        p = preview_store.local_media_path(entry, "card", i)
        if p is not None:
            card_paths.append(p)

    video_url = entry.get("video") or ""
    card_urls = [u for u in (entry.get("cards") or []) if u]
    if video_url and not video_path:
        print(f"⚠️ 미리보기 영상 파일이 없습니다: {video_url}", file=sys.stderr)
    if card_urls and not card_paths:
        print("⚠️ 미리보기 카드뉴스 파일이 없습니다.", file=sys.stderr)

    done: dict[str, str] = {}
    warnings: list[str] = []

    try:
        # 유튜브 쇼츠
        if video_path:
            if publish.youtube_configured():
                done["youtube"] = publish.upload_youtube_shorts(video_path, content.get("youtube") or {})
                print("✅ 유튜브 쇼츠 업로드:", done["youtube"])
            else:
                warnings.append("유튜브 설정 없음")
                print("⚠️ 유튜브 Secrets 가 없어 유튜브 업로드는 건너뜁니다.")
        else:
            warnings.append("릴스 형식 아님(유튜브 생략)")

        # 인스타그램 (릴스 + 카드뉴스 캐러셀) — 공개 URL 은 미리보기 Pages 주소를 쓴다
        if publish.instagram_configured():
            ig_caption = publish.compose_instagram_caption(content.get("instagram") or {})
            if video_path and video_url:
                done["instagram_reels"] = publish.upload_instagram_reels(video_url, ig_caption)
                print("✅ 인스타 릴스 업로드:", done["instagram_reels"])
            if card_paths and card_urls:
                done["instagram_cards"] = publish.upload_instagram_carousel(card_urls, ig_caption)
                print("✅ 인스타 카드뉴스 업로드:", done["instagram_cards"])
            if not video_url and not card_urls:
                warnings.append("공개 미리보기 URL 없음")
                print("⚠️ 공개 미리보기 URL 이 없어 인스타 업로드를 건너뜁니다.")
        else:
            warnings.append("인스타 설정 없음")
            print("⚠️ 인스타 Secrets 가 없어 인스타 업로드는 건너뜁니다.")

        # 스레드(Threads) — 영상 → 카드뉴스 캐러셀 → 글만 순서로 게시
        if publish.threads_configured():
            threads_video = video_url if video_path else None
            threads_images = card_urls if card_paths else None
            done["threads"] = publish.upload_threads(
                content.get("threads_text") or "", video_url=threads_video, image_urls=threads_images
            )
            print("✅ 스레드 게시:", done["threads"])
        else:
            warnings.append("스레드 설정 없음")
            print("⚠️ 스레드 Secrets 가 없어 스레드 게시는 건너뜁니다.")

        if not done and is_test_row:
            print("⚠️ 게시된 채널이 없습니다. (테스트 행이므로 실제 게시 없이 완료로 기록합니다)")
        elif not done:
            raise RuntimeError(
                "유튜브·인스타·스레드 중 게시된 채널이 하나도 없습니다. "
                "GitHub Secrets 에 최소 한 채널은 설정해 주세요."
            )

        # 링크 모음 페이지(docs/links.json)에 새 상품 버튼 추가 (테스트 행은 제외)
        if is_test_row:
            print("🧪 테스트 행이므로 docs/links.json(링크 모음 페이지)에는 추가하지 않습니다.")
        else:
            cover_file = config.MEDIA_DIR / f"{slug}_cover.jpg"
            cover_rel = f"media/{cover_file.name}" if cover_file.exists() else ""
            item = publish.add_link(product, done, slug, cover_rel)
            print(f"🔗 docs/links.json 에 '{item['name']}' 추가 (썸네일: {cover_rel or '없음'})")

        # 네이버 클립 복붙용 문안 저장
        clip_file = publish.write_naver_clip_ready(run_dir, content, product, video_path, card_paths)
        clip = content.get("naver_clip") or {}
        print("📝 네이버 클립 문안 저장:", clip_file)
        print(f"   ├ 제목: {clip.get('title', '')}")
        print(f"   ├ 태그: {' '.join('#' + t for t in (clip.get('tags') or []))}")
        print("   └ 설명:")
        for line in str(clip.get("caption", "")).splitlines():
            print("       " + line)

        # 구글 시트 상태 기록
        if done:
            channel_list = ", ".join(CHANNEL_KO.get(k, k) for k in done)
            status = f"완료 ({channel_list})"
        else:
            status = "완료 (게시 없음·테스트)"
        if warnings:
            status += " · 참고: " + ", ".join(warnings)
        publish.update_sheet_status(product, status, set_time=True)
        print(f"📋 시트 {product['row']}행 업로드상태 = {status}")

        # 게시가 끝났으니 미리보기 항목·영상·카드 정리 (썸네일은 링크 페이지용으로 남김)
        preview_store.remove_preview(slug)
        print("🧹 미리보기 정리 완료")
        print("🎉 승인된 상품 게시 완료!")
        return 0

    except Exception as exc:  # noqa: BLE001 - 어떤 오류든 시트에 안전하게 남긴다
        traceback.print_exc()
        short = _error_text(exc)
        if done:
            status = f"부분완료({', '.join(CHANNEL_KO.get(k, k) for k in done)}) / 오류: {short}"
        else:
            status = f"오류: {short}"
        try:
            publish.update_sheet_status(product, status, set_time=False)
            print(f"📋 시트 {product['row']}행에 상태 기록: {status}")
        except Exception as exc2:  # noqa: BLE001
            print("⚠️ 시트에 오류 상태를 기록하지 못했습니다:", exc2, file=sys.stderr)
        print("💡 원인을 고친 뒤 시트의 '업로드상태' 칸을 '대기'로 되돌리면 다시 시도합니다.", file=sys.stderr)
        return 1


# ══════════════════════════════════════════════════════════════════════
# ② 준비 단계 — '대기' 상품의 영상·카드뉴스·문구를 만들어 승인대기로 올린다
# ══════════════════════════════════════════════════════════════════════
def build_preview(product: dict) -> int:
    print("=" * 62)
    print(f"🛒 쇼핑 쇼츠 미리보기 생성 시작 · {datetime.now(KST):%Y-%m-%d %H:%M:%S} (KST)")
    print("=" * 62)
    print(
        f"🛍️ {product['row']}행 · {product['name']} · 형식={product['format'] or '둘다(기본)'} · "
        f"쿠팡링크={'있음' if product['link'] else '없음'} · 네이버링크={'있음' if product['naver_link'] else '없음'}"
    )

    is_test_row = _is_test_row(product)
    disclosures = config.disclosures_for(product) or [config.DISCLOSURE_COUPANG]
    disc_text = config.disclosure_text(product)
    slug = _slug(product)
    run_dir = config.OUTPUT_DIR / slug
    run_dir.mkdir(parents=True, exist_ok=True)

    try:
        # 상품 사진 내려받기
        images = fetch_product.download_product_images(product["folder_id"], product["name"], run_dir / "images")
        print(f"🖼️ 상품 이미지 {len(images)}장 준비: {[p.name for p in images]}")

        # AI 문구 생성
        content = generate_content.generate_content(product)
        (run_dir / "content.json").write_text(json.dumps(content, ensure_ascii=False, indent=2), encoding="utf-8")
        # 벤치마크로 참고한 인기 쇼츠 링크를 따로 저장 (사용자가 직접 눌러 보는 용도)
        refs = content.get("benchmark_refs") or []
        if refs:
            refs_path = run_dir / "benchmark_refs.json"
            refs_path.write_text(json.dumps(refs, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"🔗 벤치마크 참고 쇼츠 링크 {len(refs)}개 저장: {refs_path.name}")
            for ref in refs:
                print(
                    f"   - [조회수 {ref.get('views_text', '?')} · {ref.get('duration', 0)}초] "
                    f"{ref.get('title', '')} — {ref.get('url', '')}"
                )
        print(f"✍️ 나레이션: {content['narration']}")
        print(f"📌 대가성 문구({len(disclosures)}개): {' / '.join(disclosures)}")

        # 음성·영상·카드뉴스 만들기
        formats = fetch_product.parse_formats(product["format"])
        video_path: Path | None = None
        card_paths: list[Path] = []
        if formats["reels"]:
            audio = make_media.synthesize_voice(
                content["narration"],
                run_dir / "narration.mp3",
                voice=content.get("voice"),
                voice_rate=content.get("voice_rate"),
                voice_pitch=content.get("voice_pitch"),
                voice_reason=content.get("voice_reason"),
            )
            video_path = make_media.build_reels_video(
                images, audio, content, run_dir / "reels.mp4", disclosure=disc_text
            )
            print(f"🎬 릴스 영상 완성: {video_path.name} ({video_path.stat().st_size / 1024 / 1024:.1f} MB)")
        if formats["cards"]:
            card_paths = make_media.build_card_news(images, content, run_dir / "cards", disclosure=disc_text)
            print(f"🃏 카드뉴스 {len(card_paths)}장 완성: {[p.name for p in card_paths]}")

        # 링크 모음 페이지용 대표 썸네일 (테스트 행은 공개 페이지에 올리지 않으므로 생략)
        if not is_test_row:
            cover_rel = _save_cover(images, card_paths, slug)
            print(f"🔖 대표 썸네일 준비: {cover_rel}")

        # 승인 화면이 볼 미리보기를 GitHub Pages(docs/media · docs/preview.json)에 올리기
        entry = preview_store.save_preview(slug, product, content, video_path, card_paths)
        print(f"👀 미리보기 등록: {entry['video'] or '(영상 없음)'} · 카드 {len(entry['cards'])}장")

        # 네이버 클립 복붙용 문안 (실행 아티팩트에도 남는다)
        publish.write_naver_clip_ready(run_dir, content, product, video_path, card_paths)

        # 구글 시트 상태 → 승인대기 (외부 SNS에는 아직 올리지 않는다)
        publish.update_sheet_status(product, config.STATUS_PENDING_APPROVAL, set_time=False)
        print(f"📋 시트 {product['row']}행 업로드상태 = {config.STATUS_PENDING_APPROVAL}")
        print("🔔 승인 화면에서 [승인]을 누르면 다음 실행에서 게시됩니다.")
        return 0

    except Exception as exc:  # noqa: BLE001 - 어떤 오류든 시트에 안전하게 남긴다
        traceback.print_exc()
        short = _error_text(exc)
        status = f"오류: {short}"
        try:
            publish.update_sheet_status(product, status, set_time=False)
            print(f"📋 시트 {product['row']}행에 상태 기록: {status}")
        except Exception as exc2:  # noqa: BLE001
            print("⚠️ 시트에 오류 상태를 기록하지 못했습니다:", exc2, file=sys.stderr)
        print("💡 원인을 고친 뒤 시트의 '업로드상태' 칸을 '대기'로 되돌리면 다시 시도합니다.", file=sys.stderr)
        return 1


def main() -> int:
    print("=" * 62)
    print(f"🛒 쇼핑 쇼츠 자동화 시작 · {datetime.now(KST):%Y-%m-%d %H:%M:%S} (KST)")
    print("=" * 62)

    # ① 승인된 상품(승인됨) 먼저 게시
    try:
        approved = fetch_product.fetch_approved_product()
    except Exception as exc:  # noqa: BLE001
        print("❌ 상품 정보를 읽지 못했습니다:", exc, file=sys.stderr)
        return 1

    rc = 0
    if approved is not None:
        rc = publish_approved(approved)

    # ② 대기 중인 새 상품 1개는 미리보기만 만들어 승인대기로 올린다
    try:
        product = fetch_product.fetch_next_product()
    except Exception as exc:  # noqa: BLE001
        print("❌ 상품 정보를 읽지 못했습니다:", exc, file=sys.stderr)
        return 1

    if product is not None:
        rc2 = build_preview(product)
        rc = rc or rc2
    elif approved is None:
        print("📭 승인된 상품도, '대기' 상태의 새 상품도 없습니다. 오늘은 그냥 종료합니다.")

    return rc


if __name__ == "__main__":
    sys.exit(main())
