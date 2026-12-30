"""make_media.py — 음성(TTS) + 9:16 릴스 영상 + 1080x1350 인스타 카드뉴스 생성.

들어가는 것
- 상품 이미지(최대 4장), 나레이션 대본, 콘텐츠 dict(제목·자막·카드 문구)
나오는 것
- narration.mp3        : edge-tts 한국어 음성
- reels.mp4            : 1080x1920, 30fps, H.264/AAC 세로 영상
                         (이미지 줌인/팬 + 우측 상단 '광고' 배지 + 하단 대가성 문구 + 자막)
- cards/card_01.jpg... : 1080x1350 인스타 카드뉴스 4~6장

필요 프로그램: ffmpeg / ffprobe (PATH 에 있어야 함)
"""
from __future__ import annotations

import asyncio
import glob
import math
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

import config
import voice_select

# ── 규격 ───────────────────────────────────────────────────────────────
W, H = 1080, 1920            # 쇼츠·릴스 세로 영상
CARD_W, CARD_H = 1080, 1350  # 인스타 카드뉴스 (4:5)
FPS = 30

# 릴스 ‘안전 영역’: 인스타/유튜브 UI(캡션·버튼·상단 아이콘)가 가리는 곳을 피해 문구를 놓는다
AD_BADGE_RIGHT = 48                             # 우측 상단 '광고' 배지: 화면 오른쪽 여백
AD_BADGE_TOP = 150                              # 우측 상단 '광고' 배지: 화면 위쪽 여백
DISCLOSURE_BOTTOM_MARGIN = 340                  # 화면 맨 아래에서 이만큼 위에 문구 바
DISCLOSURE_BAR_H = 136

# 자막 (libass 는 SRT 를 PlayResY=288 기준으로 그린다)
SUB_FONTSIZE = 14            # ≈ 90px 높이 글자
SUB_OUTLINE = 2.5
SUB_MARGIN_PX = 560          # 화면 아래에서 자막 바닥까지 픽셀
SUB_PLAYRES_Y = 288

CARD_TEXT_BG = (17, 17, 20)
ACCENT = (255, 212, 0)       # 강조 노랑
WHITE = (255, 255, 255)


# ──────────────────────────────────────────────────────────────────────
# 폰트
# ──────────────────────────────────────────────────────────────────────
_BOLD_CANDIDATES = [
    "/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJKkr-Bold.otf",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
    "/System/Library/Fonts/AppleSDGothicNeo.ttc",
    "C:/Windows/Fonts/malgunbd.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansCJKkr-Regular.ttf",
]
_REGULAR_CANDIDATES = [
    "/usr/share/fonts/truetype/nanum/NanumGothic.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJKkr-Regular.otf",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/System/Library/Fonts/AppleSDGothicNeo.ttc",
    "C:/Windows/Fonts/malgun.ttf",
]

_font_cache: dict[tuple[int, bool, str], ImageFont.FreeTypeFont] = {}


def find_font_path(bold: bool = True) -> str:
    """한글을 그릴 수 있는 폰트 파일을 찾는다. (환경변수 FONT_PATH 우선)"""
    env_path = config.env("FONT_PATH")
    if env_path and Path(env_path).exists():
        return env_path
    candidates = (_BOLD_CANDIDATES if bold else _REGULAR_CANDIDATES) + (
        _REGULAR_CANDIDATES if bold else _BOLD_CANDIDATES
    )
    for path in candidates:
        if path and Path(path).exists():
            return path
    # 마지막으로 시스템 폰트 폴더에서 한글 폰트를 뒤져 본다
    patterns = [
        "/usr/share/fonts/**/*Nanum*Bold*.ttf",
        "/usr/share/fonts/**/*NanumGothic*.ttf",
        "/usr/share/fonts/**/*CJK*Bold*.*",
        "/usr/share/fonts/**/*CJK*kr*.*",
        "/usr/share/fonts/**/*CJK*KR*.*",
    ]
    for pattern in patterns:
        hits = sorted(glob.glob(pattern, recursive=True))
        if hits:
            return hits[0]
    raise RuntimeError(
        "한글 폰트를 찾지 못했습니다. Ubuntu 라면 'sudo apt-get install -y fonts-nanum fonts-noto-cjk' 를 "
        "실행하거나 FONT_PATH 환경변수에 폰트 파일 경로를 지정하세요."
    )


def load_font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont:
    path = find_font_path(bold)
    key = (size, bold, path)
    if key in _font_cache:
        return _font_cache[key]
    # .ttc(여러 글꼴 묶음)는 첫 번째 얼굴을 쓴다
    try:
        font = ImageFont.truetype(path, size=size, index=0)
    except Exception:  # noqa: BLE001
        font = ImageFont.truetype(path, size=size)
    _font_cache[key] = font
    return font


def subtitle_font_name() -> str:
    """libass force_style 에 넣을 폰트 패밀리 이름을 폰트 경로에서 추정한다."""
    env_name = config.env("SUB_FONT_NAME")
    if env_name:
        return env_name
    path = find_font_path(True).lower()
    if "nanum" in path:
        return "NanumGothic"
    if "notosanscjk" in path or "noto sans cjk" in path:
        return "Noto Sans CJK KR"
    return "sans-serif"


# ──────────────────────────────────────────────────────────────────────
# 이미지 도우미
# ──────────────────────────────────────────────────────────────────────
def _open_image(path: Path) -> Image.Image:
    im = Image.open(path)
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        bg = Image.new("RGB", im.size, (255, 255, 255))
        bg.paste(im, mask=im.split()[-1])
        return bg
    return im.convert("RGB")


def cover_resize(im: Image.Image, w: int, h: int) -> Image.Image:
    """비율 유지 + 가운데 크롭으로 w×h 를 꽉 채운다."""
    im = im.convert("RGB")
    iw, ih = im.size
    if iw == 0 or ih == 0:
        return Image.new("RGB", (w, h), (30, 30, 30))
    scale = max(w / iw, h / ih)
    nw, nh = max(w, int(round(iw * scale))), max(h, int(round(ih * scale)))
    im = im.resize((nw, nh), Image.LANCZOS)
    left = (nw - w) // 2
    top = (nh - h) // 2
    return im.crop((left, top, left + w, top + h))


def fit_with_blur_bg(im: Image.Image, w: int, h: int, darken: float = 0.42) -> Image.Image:
    """사진 전체가 잘리지 않게 얹고, 빈 곳은 흐린 배경으로 채운다."""
    bg = cover_resize(im, w, h).filter(ImageFilter.GaussianBlur(38))
    bg = ImageEnhance.Brightness(bg).enhance(darken)
    fg = im.convert("RGBA")
    scale = min(w / fg.width, h / fg.height)
    fw, fh = max(1, int(fg.width * scale)), max(1, int(fg.height * scale))
    fg = fg.resize((fw, fh), Image.LANCZOS)
    bg.paste(fg, ((w - fw) // 2, (h - fh) // 2), fg)
    return bg


def add_gradient(im: Image.Image, top_alpha: int, bottom_alpha: int) -> Image.Image:
    """세로 방향 검은 그라데이션 오버레이."""
    w, h = im.size
    grad = Image.new("L", (1, h))
    for y in range(h):
        t = y / max(1, h - 1)
        grad.putpixel((0, y), int(top_alpha + (bottom_alpha - top_alpha) * t))
    grad = grad.resize((w, h))
    dark = Image.new("RGB", (w, h), (0, 0, 0))
    return Image.composite(dark, im, grad.point(lambda a: a))


def wrap_text(text: str, font: ImageFont.FreeTypeFont, max_width: int) -> list[str]:
    """한글은 글자 단위로 줄바꿈하되, 가능하면 단어 경계를 지킨다."""
    lines: list[str] = []
    for paragraph in str(text or "").splitlines() or [""]:
        cur = ""
        for ch in paragraph:
            candidate = cur + ch
            if font.getlength(candidate) <= max_width or not cur:
                cur = candidate
                continue
            space = cur.rfind(" ")
            if space > 0 and len(cur) - space <= 12 and ch != " ":
                lines.append(cur[:space].rstrip())
                cur = cur[space + 1:] + ch
            else:
                lines.append(cur.rstrip())
                cur = ch.lstrip()
        if cur:
            lines.append(cur.rstrip())
    return lines or [""]


def draw_lines(
    draw: ImageDraw.ImageDraw,
    lines: list[str],
    font: ImageFont.FreeTypeFont,
    cx: int,
    top: int,
    fill: tuple[int, int, int] | tuple[int, int, int, int] = WHITE,
    line_gap: int = 10,
    stroke_width: int = 0,
    stroke_fill: tuple[int, int, int] = (0, 0, 0),
    align: str = "center",
    width: int = 0,
    x_left: int = 0,
) -> int:
    """여러 줄 글자를 그리고, 다음 줄이 시작할 y 좌표를 돌려준다."""
    y = top
    for line in lines:
        bbox = draw.textbbox((0, 0), line or " ", font=font)
        line_h = bbox[3] - bbox[1]
        if align == "center":
            x = cx - (bbox[2] - bbox[0]) / 2 - bbox[0]
        else:
            x = x_left - bbox[0]
        draw.text((x, y), line, font=font, fill=fill, stroke_width=stroke_width, stroke_fill=stroke_fill)
        y += line_h + line_gap
    return y


def draw_pill(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    text: str,
    font: ImageFont.FreeTypeFont,
    fill=(0, 0, 0, 180),
    text_fill=WHITE,
    radius: int = 24,
    stroke: int = 0,
):
    draw.rounded_rectangle(box, radius=radius, fill=fill, outline=text_fill if stroke else None, width=stroke)
    bbox = draw.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    x = box[0] + (box[2] - box[0] - tw) / 2 - bbox[0]
    y = box[1] + (box[3] - box[1] - th) / 2 - bbox[1]
    draw.text((x, y), text, font=font, fill=text_fill)


def _disclosure_lines(text: str, width: int, font_size: int):
    font = load_font(font_size, bold=False)
    lines = wrap_text(text, font, width - 72)
    line_gap = 6
    heights = []
    for ln in lines:
        bbox = font.getbbox(ln or " ")
        heights.append(bbox[3] - bbox[1])
    total_text_h = sum(heights) + line_gap * (len(lines) - 1)
    return font, lines, line_gap, total_text_h


def disclosure_bar_height(text: str, width: int = W, font_size: int = 26, min_height: int = 124) -> int:
    """대가성 문구 바의 높이(픽셀). 문구가 2줄(쿠팡+네이버)이면 바도 자동으로 커진다."""
    _font, _lines, _gap, total_text_h = _disclosure_lines(text, width, font_size)
    return max(min_height, total_text_h + 44)


def draw_disclosure(
    draw: ImageDraw.ImageDraw,
    width: int,
    y_bottom: int,
    text: str = config.DISCLOSURE,
    font_size: int = 26,
    min_height: int = 124,
) -> int:
    """y_bottom 을 바닥으로 하는 반투명 바 + 대가성 문구(자동 줄바꿈). 사용한 높이를 돌려준다."""
    font, lines, line_gap, total_text_h = _disclosure_lines(text, width, font_size)
    bar_h = max(min_height, total_text_h + 44)
    y_top = y_bottom - bar_h
    draw.rectangle([0, y_top, width, y_bottom], fill=(0, 0, 0, 185))
    y = y_top + (bar_h - total_text_h) // 2
    draw_lines(draw, lines, font, cx=width // 2, top=y, fill=(255, 255, 255), line_gap=line_gap)
    return bar_h


def draw_ad_badge(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    scale: float = 1.0,
    text: str = "[광고]",
    anchor: str = "left",
):
    """상단 광고 배지(반투명 어두운 바탕 + 흰색 굵은 글씨 + 얇은 테두리).

    anchor="right" 면 x 를 배지의 오른쪽 끝 좌표로 본다(우측 상단 배치용).
    그린 배지의 [왼쪽, 위, 오른쪽, 아래] 좌표를 돌려준다.
    """
    font = load_font(int(42 * scale), bold=True)
    bbox = draw.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    pad_x, pad_y = int(26 * scale), int(14 * scale)
    w, h = tw + pad_x * 2, th + pad_y * 2
    if anchor == "right":
        x = x - w
    draw.rounded_rectangle(
        [x, y, x + w, y + h], radius=int(18 * scale),
        fill=(0, 0, 0, 180), outline=(255, 255, 255, 170), width=max(1, int(2 * scale)),
    )
    draw.text((x + pad_x - bbox[0], y + pad_y - bbox[1]), text, font=font, fill=WHITE)
    return [x, y, x + w, y + h]


# ──────────────────────────────────────────────────────────────────────
# 음성 (edge-tts)
# ──────────────────────────────────────────────────────────────────────
def synthesize_voice(
    text: str,
    out_mp3: str | Path,
    voice: str | None = None,
    voice_rate: str | None = None,
    voice_pitch: str | None = None,
    voice_reason: str | None = None,
) -> Path:
    """edge-tts 로 한국어 나레이션 mp3 를 만든다. 실패하면 최대 3번 재시도.

    voice/voice_rate/voice_pitch 는 generate_content.py 가 상품 분위기에 맞게 고른 값이다.
    허용 목록·안전 범위를 벗어나거나 빠졌으면 voice_select.resolve 가 기본값으로 폴백·클램핑한다.
    선택된 성우·속도·높낮이·이유는 한 줄로 출력한다.
    """
    try:
        import edge_tts
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("edge-tts 패키지가 없습니다. requirements.txt 설치를 확인하세요.") from exc

    out_path = Path(out_mp3)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    chosen = voice_select.resolve(voice, voice_rate, voice_pitch, voice_reason)
    voice = chosen["voice"]
    rate = chosen["voice_rate"]
    pitch = chosen["voice_pitch"]
    clean_text = re.sub(r"\s+", " ", str(text or "")).strip()
    if not clean_text:
        raise RuntimeError("나레이션 대본이 비어 있어 음성을 만들 수 없습니다.")
    print("🎙️ " + voice_select.summary_line(chosen))

    async def _run():
        communicate = edge_tts.Communicate(clean_text, voice=voice, rate=rate, pitch=pitch)
        await communicate.save(str(out_path))

    last_error: Exception | None = None
    for attempt in range(1, 4):
        try:
            if out_path.exists():
                out_path.unlink()
            asyncio.run(_run())
            if out_path.exists() and out_path.stat().st_size > 2000:
                return out_path
            last_error = RuntimeError("edge-tts 응답이 비어 있음")
        except Exception as exc:  # noqa: BLE001 - 네트워크 오류 재시도
            last_error = exc
        print(f"⚠️ 음성 생성 실패({attempt}/3): {last_error}")
        time.sleep(2 * attempt)
    raise RuntimeError(f"edge-tts 음성 생성에 실패했습니다: {last_error}")


def audio_duration(path: str | Path) -> float:
    """ffprobe 로 오디오 길이(초)를 잰다."""
    result = subprocess.run(
        [
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", str(path),
        ],
        capture_output=True, text=True, check=True,
    )
    try:
        duration = float(result.stdout.strip())
    except ValueError as exc:
        raise RuntimeError(f"음성 길이를 읽지 못했습니다: {result.stdout!r}") from exc
    if duration <= 0:
        raise RuntimeError("음성 길이가 0초입니다.")
    return duration


# ──────────────────────────────────────────────────────────────────────
# 자막
# ──────────────────────────────────────────────────────────────────────
def plan_chunk_timings(chunks: list[str], total_duration: float, min_sec: float = 0.7) -> list[tuple[float, float]]:
    """자막 조각의 길이(글자 수)에 비례해 (시작, 끝) 시각을 배분한다."""
    chunks = [c for c in chunks if str(c).strip()]
    if not chunks:
        return []
    weights = [max(6, len(c)) for c in chunks]
    total_weight = sum(weights)
    timings: list[tuple[float, float]] = []
    t = 0.0
    for i, w in enumerate(weights):
        if i == len(chunks) - 1:
            end = total_duration
        else:
            end = t + max(min_sec, total_duration * w / total_weight)
        timings.append((t, max(t + min_sec * 0.5, end)))
        t = timings[-1][1]
    # 마지막 끝을 전체 길이에 맞춘다
    last_start = timings[-1][0]
    if last_start >= total_duration:
        # 너무 촘촘하면 전체를 비율대로 다시 계산
        timings = [(total_duration * a / total_weight, total_duration * b / total_weight)
                   for a, b in zip(_cumsum(weights)[:-1], _cumsum(weights)[1:])]
    else:
        timings[-1] = (last_start, total_duration)
    return timings


def _cumsum(values: list[int]) -> list[int]:
    out = [0]
    for v in values:
        out.append(out[-1] + v)
    return out


def _srt_time(seconds: float) -> str:
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def build_srt(chunks: list[str], timings: list[tuple[float, float]], out_path: str | Path) -> Path:
    lines: list[str] = []
    for i, (chunk, (start, end)) in enumerate(zip(chunks, timings), start=1):
        # 18자 넘는 자막은 가운데쯤에서 두 줄로 나눠 준다
        text = str(chunk).strip()
        if len(text) > 16:
            mid = len(text) // 2
            space = text.rfind(" ", 0, mid + 4)
            if space > 4:
                text = text[:space] + "\n" + text[space + 1:]
        lines.append(f"{i}\n{_srt_time(start)} --> {_srt_time(end)}\n{text}\n")
    out = Path(out_path)
    out.write_text("\n".join(lines), encoding="utf-8")
    return out


def _subtitle_style() -> str:
    margin_v = int(round(SUB_MARGIN_PX * SUB_PLAYRES_Y / H))
    return (
        f"FontName={subtitle_font_name()},Fontsize={SUB_FONTSIZE},Bold=1,"
        "PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,BackColour=&H80000000,"
        "BorderStyle=1,Outline=%.1f,Shadow=0,Alignment=2,"
        "MarginV=%d,MarginL=60,MarginR=60,WrapStyle=0" % (SUB_OUTLINE, margin_v)
    )


# ──────────────────────────────────────────────────────────────────────
# 9:16 릴스(쇼츠) 영상
# ──────────────────────────────────────────────────────────────────────
def make_frame_overlay(
    out_png: str | Path,
    disclosure: str = config.DISCLOSURE,
    ad_badge: bool | None = None,
) -> Path:
    """영상 위에 항상 얹히는 투명 PNG: 우측 상단 '광고' 배지 + 하단 대가성 문구.

    ad_badge 를 비우면 AD_BADGE_ENABLED 환경변수(기본 켜짐)를 따른다.
    """
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    if ad_badge is None:
        ad_badge = config.ad_badge_enabled()
    if ad_badge:
        draw_ad_badge(draw, W - AD_BADGE_RIGHT, AD_BADGE_TOP, scale=1.0, text="광고", anchor="right")
    draw_disclosure(draw, W, H - DISCLOSURE_BOTTOM_MARGIN, text=disclosure,
                    font_size=27, min_height=DISCLOSURE_BAR_H)
    out = Path(out_png)
    img.save(out)
    return out


def _render_segment(base_img: Path, duration: float, variant: int, out_mp4: Path) -> None:
    """정지 사진 1장을 duration 초짜리 줌인/줌아웃/팬 영상으로 만든다."""
    frames = max(2, int(round(duration * FPS)))
    zmax = 1.14
    zrate = (zmax - 1.0) / frames
    zfix = 1.08
    if variant % 3 == 0:      # 천천히 줌인
        zexpr = f"min(1+{zrate:.6f}*on,{zmax})"
        xexpr = "iw/2-(iw/zoom/2)"
        yexpr = "ih/2-(ih/zoom/2)"
    elif variant % 3 == 1:    # 천천히 줌아웃
        zexpr = f"max({zmax}-{zrate:.6f}*on,1.0)"
        xexpr = "iw/2-(iw/zoom/2)"
        yexpr = "ih/2-(ih/zoom/2)"
    else:                     # 고정 줌 + 좌→우 슬라이드
        zexpr = f"{zfix}"
        xexpr = f"(iw-iw/zoom)*(on/{frames})"
        yexpr = "ih/2-(ih/zoom/2)"
    vf = (
        f"zoompan=z='{zexpr}':x='{xexpr}':y='{yexpr}'"
        f":d={frames}:s={W}x{H}:fps={FPS},format=yuv420p"
    )
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-i", str(base_img),
        "-vf", vf,
        "-frames:v", str(frames),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
        "-pix_fmt", "yuv420p", "-r", str(FPS),
        str(out_mp4),
    ]
    subprocess.run(cmd, check=True, capture_output=True, text=True)


def build_reels_video(
    image_paths: list[str | Path],
    audio_path: str | Path,
    content: dict[str, Any],
    out_mp4: str | Path,
    disclosure: str = config.DISCLOSURE,
) -> Path:
    """상품 이미지 + 음성 + 자막으로 1080x1920 세로 영상을 조립한다."""
    if not image_paths:
        raise RuntimeError("릴스 영상을 만들 상품 이미지가 없습니다.")
    out_mp4 = Path(out_mp4)
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    work = out_mp4.parent / "_video_work"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)

    duration = audio_duration(audio_path)
    chunks = [str(s).strip() for s in (content.get("subtitles") or []) if str(s).strip()]
    if not chunks:
        chunks = [str(content.get("narration") or "").strip() or "상품 소개"]
    timings = plan_chunk_timings(chunks, duration)
    # 마지막 장면 뒤에 0.6초 여운을 붙인다
    chunks = list(chunks)
    timings = [(a, b) for a, b in timings]
    timings[-1] = (timings[-1][0], timings[-1][1] + 0.6)
    total = timings[-1][1]

    # 장면(자막)마다 사진을 번갈아 쓰며 세그먼트 생성
    seg_files: list[Path] = []
    for i, ((start, end), _chunk) in enumerate(zip(timings, chunks)):
        seg_duration = max(0.4, end - start)
        src = _open_image(Path(image_paths[i % len(image_paths)]))
        base = cover_resize(src, W, H)
        # 줌팬 흔들림을 줄이기 위해 2배 크기로 올려 둔다
        big = base.resize((W * 2, H * 2), Image.LANCZOS)
        base_path = work / f"base_{i:02d}.jpg"
        big.save(base_path, quality=92)
        seg_path = work / f"seg_{i:02d}.mp4"
        _render_segment(base_path, seg_duration, i, seg_path)
        seg_files.append(seg_path)

    # 세그먼트 이어 붙이기 (concat demuxer)
    list_file = work / "segments.txt"
    list_file.write_text("".join(f"file '{p.name}'\n" for p in seg_files), encoding="utf-8")
    photo = work / "photo.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
         "-i", list_file.name, "-c", "copy", photo.name],
        cwd=str(work), check=True, capture_output=True, text=True,
    )

    # 자막 파일
    srt = build_srt(chunks, [(a, b) for a, b in timings], work / "subs.srt")
    # 우측 상단 '광고' 배지 + 하단 문구 오버레이
    frame_png = make_frame_overlay(work / "frame.png", disclosure=disclosure)

    style = _subtitle_style()
    filter_complex = (
        f"[0:v][1:v]overlay=0:0:shortest=0[v0];"
        f"[v0]subtitles={srt.name}:force_style='{style}'[v]"
    )
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-i", photo.name,
        "-loop", "1", "-framerate", str(FPS), "-t", f"{total:.3f}", "-i", frame_png.name,
        "-i", str(Path(audio_path).resolve()),
        "-filter_complex", filter_complex,
        "-map", "[v]", "-map", "2:a",
        "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p", "-r", str(FPS),
        "-c:a", "aac", "-b:a", "128k", "-ar", "44100",
        "-movflags", "+faststart",
        "-t", f"{total:.3f}",
        str(out_mp4.resolve()),
    ]
    subprocess.run(cmd, cwd=str(work), check=True, capture_output=True, text=True)
    if not out_mp4.exists() or out_mp4.stat().st_size < 10_000:
        raise RuntimeError("릴스 영상 파일이 만들어지지 않았습니다.")
    shutil.rmtree(work, ignore_errors=True)
    return out_mp4


# ──────────────────────────────────────────────────────────────────────
# 인스타 카드뉴스 (1080x1350)
# ──────────────────────────────────────────────────────────────────────
def _card_base(im: Image.Image, mode: str) -> Image.Image:
    if mode == "cover":
        base = cover_resize(im, CARD_W, CARD_H)
        return add_gradient(base, 70, 215)
    if mode == "cta":
        base = cover_resize(im, CARD_W, CARD_H).filter(ImageFilter.GaussianBlur(18))
        base = ImageEnhance.Brightness(base).enhance(0.55)
        return add_gradient(base, 140, 190)
    # 중간 카드: 위쪽 사진 + 아래쪽 글자 패널
    card = Image.new("RGB", (CARD_W, CARD_H), CARD_TEXT_BG)
    photo_h = 760
    card.paste(cover_resize(im, CARD_W, photo_h), (0, 0))
    # 사진 아래쪽을 패널 색으로 자연스럽게 이어 준다
    grad = Image.new("L", (1, 120))
    for y in range(120):
        grad.putpixel((0, y), int(255 * (y / 119)))
    grad = grad.resize((CARD_W, 120))
    strip = Image.new("RGB", (CARD_W, 120), CARD_TEXT_BG)
    card.paste(strip, (0, photo_h - 120), grad)
    return card


def _decorate_card_common(draw: ImageDraw.ImageDraw, index: int, total: int, disclosure: str = config.DISCLOSURE) -> int:
    """카드 공통 요소(광고 배지·페이지 번호·하단 대가성 문구). 사용한 바 높이를 돌려준다."""
    draw_ad_badge(draw, 48, 48, scale=0.95)
    # 페이지 표시 (오른쪽 위)
    pill_font = load_font(32, bold=True)
    text = f"{index}/{total}"
    bbox = draw.textbbox((0, 0), text, font=pill_font)
    tw = bbox[2] - bbox[0]
    draw_pill(draw, (CARD_W - 60 - tw - 44, 48, CARD_W - 48, 106), text, pill_font, radius=18)
    # 하단 대가성 문구
    return draw_disclosure(draw, CARD_W, CARD_H, text=disclosure, font_size=24, min_height=128)


def make_card_cover(im: Image.Image, card: dict[str, str], hook: str, index: int, total: int,
                    disclosure: str = config.DISCLOSURE) -> Image.Image:
    img = _card_base(im, "cover")
    draw = ImageDraw.Draw(img, "RGBA")
    bar_h = _decorate_card_common(draw, index, total, disclosure)

    margin = 76
    title_font = load_font(88, bold=True)
    body_font = load_font(44, bold=False)
    title_lines = wrap_text(card.get("title") or hook or "", title_font, CARD_W - margin * 2)
    body_lines = wrap_text(card.get("body") or "", body_font, CARD_W - margin * 2) if card.get("body") else []

    title_h = len(title_lines) * (88 + 14)
    body_h = len(body_lines) * (44 + 14) if body_lines else 0
    block_h = 58 + title_h + (18 + body_h if body_lines else 0)
    top = CARD_H - bar_h - block_h - 24

    # 노란 포인트 태그
    tag_font = load_font(38, bold=True)
    draw_pill(draw, (margin, top, margin + 300, top + 62), "오늘의 추천템", tag_font,
              fill=ACCENT, text_fill=(20, 20, 20), radius=16)
    y = top + 86
    y = draw_lines(draw, title_lines, title_font, cx=margin, top=y, fill=WHITE, line_gap=14,
                   stroke_width=4, stroke_fill=(0, 0, 0), align="left", x_left=margin)
    if body_lines:
        y += 10
        draw_lines(draw, body_lines, body_font, cx=margin, top=y, fill=(235, 235, 235), line_gap=14,
                   stroke_width=3, stroke_fill=(0, 0, 0), align="left", x_left=margin)
    return img


def make_card_point(im: Image.Image, card: dict[str, str], index: int, total: int,
                    disclosure: str = config.DISCLOSURE) -> Image.Image:
    img = _card_base(im, "middle")
    draw = ImageDraw.Draw(img, "RGBA")
    _decorate_card_common(draw, index, total, disclosure)

    margin = 76
    # 노란 짧은 강조선
    draw.rounded_rectangle([margin, 812, margin + 96, 824], radius=6, fill=ACCENT)
    title_font = load_font(64, bold=True)
    body_font = load_font(42, bold=False)
    title_lines = wrap_text(card.get("title") or "", title_font, CARD_W - margin * 2)[:2]
    body_lines = wrap_text(card.get("body") or "", body_font, CARD_W - margin * 2)[:4]
    y = 846
    y = draw_lines(draw, title_lines, title_font, cx=margin, top=y, fill=WHITE, line_gap=12,
                   align="left", x_left=margin)
    y += 14
    draw_lines(draw, body_lines, body_font, cx=margin, top=y, fill=(220, 220, 225), line_gap=12,
               align="left", x_left=margin)
    return img


def make_card_cta(im: Image.Image, card: dict[str, str], index: int, total: int,
                  disclosure: str = config.DISCLOSURE) -> Image.Image:
    img = _card_base(im, "cta")
    draw = ImageDraw.Draw(img, "RGBA")
    bar_h = _decorate_card_common(draw, index, total, disclosure)

    margin = 76
    title_font = load_font(78, bold=True)
    body_font = load_font(42, bold=False)
    title_lines = wrap_text(card.get("title") or "자세히 보기", title_font, CARD_W - margin * 2)
    body_lines = wrap_text(card.get("body") or "상품 정보는 프로필 링크에서 확인하세요.", body_font, CARD_W - margin * 2)

    title_h = len(title_lines) * (78 + 14)
    body_h = len(body_lines) * (42 + 14)
    block_h = title_h + 24 + body_h + 48 + 96
    top = max(160, (CARD_H - bar_h - block_h) // 2)
    y = draw_lines(draw, title_lines, title_font, cx=CARD_W // 2, top=top, fill=WHITE, line_gap=14,
                   stroke_width=4, stroke_fill=(0, 0, 0))
    y += 20
    y = draw_lines(draw, body_lines, body_font, cx=CARD_W // 2, top=y, fill=(235, 235, 235), line_gap=14)
    y += 40
    # 노란 ‘프로필 링크’ 버튼 모양
    btn_text = "프로필 링크에서 확인하기"
    btn_font = load_font(44, bold=True)
    bbox = draw.textbbox((0, 0), btn_text, font=btn_font)
    bw = bbox[2] - bbox[0] + 96
    bx0 = (CARD_W - bw) // 2
    draw.rounded_rectangle([bx0, y, bx0 + bw, y + 96], radius=48, fill=ACCENT)
    draw_pill(draw, (bx0, y, bx0 + bw, y + 96), btn_text, btn_font, fill=ACCENT, text_fill=(20, 20, 20), radius=48)
    return img


def build_card_news(
    image_paths: list[str | Path],
    content: dict[str, Any],
    out_dir: str | Path,
    disclosure: str = config.DISCLOSURE,
) -> list[Path]:
    """인스타 카드뉴스 1080x1350 이미지 여러 장을 만든다. (4~6장)"""
    if not image_paths:
        raise RuntimeError("카드뉴스를 만들 상품 이미지가 없습니다.")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("card_*.jpg"):
        old.unlink()

    cards = [c for c in (content.get("cards") or []) if isinstance(c, dict)]
    if len(cards) < 4:
        cards = list(cards) + [
            {"title": content.get("hook") or "추천템", "body": ""},
            {"title": "확인 포인트", "body": "자세한 내용은 상품 페이지에서 확인하세요."},
            {"title": "자세히 보기", "body": "상품 정보는 프로필 링크에서 확인하세요."},
        ]
    cards = cards[:6]
    total = len(cards)
    hook = str(content.get("hook") or "")

    saved: list[Path] = []
    for i, card in enumerate(cards, start=1):
        src = _open_image(Path(image_paths[(i - 1) % len(image_paths)]))
        if i == 1:
            img = make_card_cover(src, card, hook, i, total, disclosure)
        elif i == total:
            img = make_card_cta(src, card, i, total, disclosure)
        else:
            img = make_card_point(src, card, i, total, disclosure)
        path = out / f"card_{i:02d}.jpg"
        img.convert("RGB").save(path, quality=92, optimize=True)
        saved.append(path)
    return saved


# ──────────────────────────────────────────────────────────────────────
# 단독 확인용: 더미 이미지 + 무음 오디오로 영상·카드뉴스가 정상 생성되는지 점검
# ──────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    print("make_media 단독 점검을 시작합니다...")
    test_dir = config.OUTPUT_DIR / "_make_media_selftest"
    test_dir.mkdir(parents=True, exist_ok=True)
    # 더미 상품 이미지 3장 만들기
    dummy_imgs: list[Path] = []
    for i, color in enumerate([(200, 120, 90), (90, 140, 200), (110, 170, 120)], start=1):
        im = Image.new("RGB", (1200, 1200), color)
        d = ImageDraw.Draw(im)
        d.ellipse([300, 300, 900, 900], fill=(255, 255, 255))
        p = test_dir / f"dummy_{i}.jpg"
        im.save(p, quality=90)
        dummy_imgs.append(p)
    # 15초 무음 오디오(mp3) 만들기
    audio = test_dir / "dummy_voice.mp3"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
         "anullsrc=r=44100:cl=mono", "-t", "15", "-c:a", "libmp3lame", str(audio)],
        check=True,
    )
    demo_content = {
        "hook": "책상 위 작은 선풍기, 이렇게 생겼습니다.",
        "narration": "여름 책상 위에 두기 좋은 미니 선풍기입니다. 크기는 작지만 바람은 세 단계로 조절되고요. USB로 충전해서 들고 다니기 편합니다. 자세한 건 상품 페이지에서 확인하세요.",
        "subtitles": ["여름 책상 위 미니 선풍기", "3단계 바람 조절", "USB 충전으로 휴대 편리", "자세한 건 상품 페이지에서"],
        "cards": [
            {"title": "책상 위 미니 선풍기", "body": "작은 크기, 3단계 바람"},
            {"title": "3단계 바람", "body": "약·중·강으로 바람 세기를 고를 수 있습니다."},
            {"title": "USB 충전", "body": "충전해서 들고 다니기 편한 크기입니다."},
            {"title": "자세히 보기", "body": "상품 정보는 프로필 링크에서 확인하세요."},
        ],
    }
    video = build_reels_video(dummy_imgs, audio, demo_content, test_dir / "reels.mp4")
    print("✅ 영상:", video)
    cards = build_card_news(dummy_imgs, demo_content, test_dir / "cards")
    print("✅ 카드뉴스:", [str(c) for c in cards])
