"""voice_select.py — 상품 분위기에 맞는 무료 edge-tts 한국어 성우·속도·높낮이 자동 선택.

무료 edge-tts 한국어 성우 3명 (edge_tts.list_voices() 확인)
1. ko-KR-SunHiNeural              여성 · 밝고 친근      → 살림·뷰티·주방·계절·감성·생활꿀템
2. ko-KR-InJoonNeural             남성 · 힘 있고 신뢰감 → IT·전자기기·공구·차량·캠핑·운동
3. ko-KR-HyunsuMultilingualNeural 남성 · 차분하고 또박또박 → 비교·분석·정보성·국가지원금·절세·건강

흐름
- Claude(generate_content.py)가 대본을 쓰면서 상품명·특징메모·톤을 보고
  voice / voice_rate / voice_pitch / voice_reason 을 함께 고른다(기본: 상품별 자동 선택).
- 이 모듈은 그 값이 허용 목록·안전 범위 안에 있는지 검사하고, 이상하거나 범위를 벗어나면
  기계음 티가 나지 않는 안전한 기본값으로 클램핑·폴백한다.
- 환경변수 TTS_VOICE / TTS_RATE 가 'auto' 가 아닌 값으로 명시돼 있으면 예전처럼 그 고정값을
  우선한다(하위 호환). 비어 있으면 기본 동작은 상품별 자동 선택이다.
"""
from __future__ import annotations

import re
from typing import Any

import config

DEFAULT_VOICE = "ko-KR-SunHiNeural"

# 성우별 특징 — Claude 프롬프트 설명과 로그 문구에 함께 쓴다
VOICES: dict[str, dict[str, str]] = {
    "ko-KR-SunHiNeural": {
        "label": "여성 · 밝고 친근",
        "fit": "살림·뷰티·주방·계절·감성·생활꿀템",
    },
    "ko-KR-InJoonNeural": {
        "label": "남성 · 힘 있고 신뢰감",
        "fit": "IT·전자기기·공구·차량·캠핑·운동",
    },
    "ko-KR-HyunsuMultilingualNeural": {
        "label": "남성 · 차분하고 또박또박",
        "fit": "비교·분석·정보성·국가지원금·절세·건강",
    },
}

# 안전 범위 — 이 밖으로 나가면 기계음 티가 나므로 클램핑한다
RATE_MIN, RATE_MAX = 5, 18      # %
DEFAULT_RATE = "+12%"
PITCH_MIN, PITCH_MAX = -4, 5    # Hz
DEFAULT_PITCH = "+0Hz"

# 환경변수 TTS_RATE 로 사용자가 직접 고정할 때의 형식(예: +0%, +10%)
_RATE_RE = re.compile(r"^\s*([+-]?)\s*(\d{1,3})\s*%\s*$")
# 환경변수 허용 상한(너무 빠르면 알아듣기 어렵다)
_ENV_RATE_MIN, _ENV_RATE_MAX = 0, 25
_PITCH_RE = re.compile(r"^\s*([+-]?)\s*(\d{1,3})\s*(?:hz)?\s*$", re.IGNORECASE)


def _parse_rate(value: Any) -> int | None:
    """'+12%' / '12%' / '-5%' → 정수 퍼센트. 형식이 이상하면 None."""
    if value is None:
        return None
    match = _RATE_RE.match(str(value))
    if not match:
        return None
    sign = -1 if match.group(1) == "-" else 1
    return sign * int(match.group(2))


def _parse_pitch(value: Any) -> int | None:
    """'+3Hz' / '-2Hz' / '0Hz' / '3' → 정수 Hz. 형식이 이상하면 None."""
    if value is None:
        return None
    match = _PITCH_RE.match(str(value))
    if not match:
        return None
    sign = -1 if match.group(1) == "-" else 1
    return sign * int(match.group(2))


def _fmt_rate(pct: int) -> str:
    return f"{pct:+d}%"


def _fmt_pitch(hz: int) -> str:
    return f"{hz:+d}Hz"


def clamp_rate(value: Any) -> tuple[str, str]:
    """속도를 안전 범위(+5% ~ +18%)로 맞춘다. 돌려주는 값: (문자열, 상태)

    상태: 'auto'(범위 안 그대로) / 'clamped'(범위 밖이라 보정) / 'fallback'(형식 오류·누락 → 기본값)
    """
    pct = _parse_rate(value)
    if pct is None:
        return DEFAULT_RATE, "fallback"
    clamped = max(RATE_MIN, min(RATE_MAX, pct))
    if clamped != pct:
        return _fmt_rate(clamped), "clamped"
    return _fmt_rate(clamped), "auto"


def clamp_pitch(value: Any) -> tuple[str, str]:
    """높낮이를 안전 범위(-4Hz ~ +5Hz)로 맞춘다. 돌려주는 값: (문자열, 상태)"""
    hz = _parse_pitch(value)
    if hz is None:
        return DEFAULT_PITCH, "fallback"
    clamped = max(PITCH_MIN, min(PITCH_MAX, hz))
    if clamped != hz:
        return _fmt_pitch(clamped), "clamped"
    return _fmt_pitch(clamped), "auto"


def resolve(
    voice: Any = None,
    voice_rate: Any = None,
    voice_pitch: Any = None,
    voice_reason: Any = None,
) -> dict[str, str]:
    """상품용으로 고른 값 + 환경변수 고정값을 합쳐 실제 TTS 에 쓸 성우·속도·높낮이를 정한다.

    우선순위
    1) 환경변수 TTS_VOICE 가 'auto' 가 아닌 허용 성우면 → 그 고정 성우 (하위 호환)
    2) 콘텐츠의 voice 가 허용 목록에 있으면 → 그 성우 (상품별 자동 선택)
    3) 그 밖(누락·허용 목록 밖) → 기본값 ko-KR-SunHiNeural
    속도: 환경변수 TTS_RATE 가 유효하면 고정값 → 아니면 콘텐츠 voice_rate 를 +5~+18% 로 클램핑
    높낮이: 콘텐츠 voice_pitch 를 -4~+5Hz 로 클램핑 (누락·오류 → +0Hz)
    """
    notes: list[str] = []

    # ── 1. 성우 ──
    env_voice = config.env("TTS_VOICE")
    content_voice = str(voice or "").strip()
    content_reason = str(voice_reason or "").strip()

    if env_voice and env_voice.lower() != "auto" and env_voice in VOICES:
        chosen_voice = env_voice
        voice_source = "env"
        reason = f"TTS_VOICE 고정값 사용 · {content_reason}" if content_reason else "TTS_VOICE 고정값 사용"
    elif content_voice in VOICES:
        chosen_voice = content_voice
        voice_source = "auto"
        reason = content_reason or f"{VOICES[chosen_voice]['fit']} 분위기에 어울려 선택"
    else:
        chosen_voice = DEFAULT_VOICE
        voice_source = "fallback"
        if content_voice:
            reason = f"허용 목록에 없는 성우({content_voice})라 기본값 {DEFAULT_VOICE} 사용"
        else:
            reason = f"성우 값이 없어 기본값 {DEFAULT_VOICE} 사용"

    # ── 2. 속도 ──
    env_rate = config.env("TTS_RATE")
    env_rate_pct = _parse_rate(env_rate) if env_rate else None
    if env_rate and env_rate_pct is not None:
        clamped_env = max(_ENV_RATE_MIN, min(_ENV_RATE_MAX, env_rate_pct))
        rate = _fmt_rate(clamped_env)
        rate_source = "env"
        if clamped_env != env_rate_pct:
            notes.append(f"TTS_RATE {env_rate}→{rate} 보정")
    else:
        if env_rate:
            notes.append(f"TTS_RATE '{env_rate}' 형식 오류로 무시")
        rate, rate_source = clamp_rate(voice_rate)
        if rate_source == "clamped":
            notes.append(f"속도 {voice_rate}→{rate} 보정")
        elif rate_source == "fallback":
            notes.append(f"속도 기본값 {rate} 사용")

    # ── 3. 높낮이 ──
    pitch, pitch_source = clamp_pitch(voice_pitch)
    if pitch_source == "clamped":
        notes.append(f"높낮이 {voice_pitch}→{pitch} 보정")
    elif pitch_source == "fallback":
        notes.append(f"높낮이 기본값 {pitch} 사용")

    if notes:
        reason = f"{reason} ({' / '.join(notes)})" if reason else " / ".join(notes)

    return {
        "voice": chosen_voice,
        "voice_rate": rate,
        "voice_pitch": pitch,
        "voice_reason": reason,
        "voice_source": voice_source,
        "rate_source": rate_source,
        "pitch_source": pitch_source,
    }


def summary_line(chosen: dict[str, str]) -> str:
    """로그·출력용 한 줄 요약: 성우 · 속도 · 높낮이 · 이유"""
    voice = chosen.get("voice", DEFAULT_VOICE)
    label = VOICES.get(voice, {}).get("label", "알 수 없는 성우")
    rate = chosen.get("voice_rate", DEFAULT_RATE)
    pitch = chosen.get("voice_pitch", DEFAULT_PITCH)
    reason = chosen.get("voice_reason", "")
    return f"성우 {voice} ({label}) · 속도 {rate} · 높낮이 {pitch} · 이유: {reason}"
