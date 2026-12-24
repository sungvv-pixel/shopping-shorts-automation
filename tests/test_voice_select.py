"""성우 자동 선택(voice_select)·대본 생성 연동·edge-tts 호출 모의 테스트.

실행: python3 -m unittest discover -s tests -v
"""
from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import generate_content  # noqa: E402
import make_media  # noqa: E402
import voice_select  # noqa: E402

NO_ENV = {"TTS_VOICE": "", "TTS_RATE": ""}


def _resolve(voice=None, rate=None, pitch=None, reason=None):
    with mock.patch.dict(os.environ, NO_ENV):
        return voice_select.resolve(voice, rate, pitch, reason)


class VoiceSelectTests(unittest.TestCase):
    # ── 1. 3개 카테고리 매칭: 허용된 성우 3명은 그대로 유지 ──
    def test_three_voices_are_kept(self):
        cases = [
            ("ko-KR-SunHiNeural", "+14%", "+3Hz", "살림 꿀템이라 밝은 여성 성우"),
            ("ko-KR-InJoonNeural", "+11%", "-1Hz", "IT 가전이라 신뢰감 남성 성우"),
            ("ko-KR-HyunsuMultilingualNeural", "+6%", "-2Hz", "절세 정보라 차분한 남성 성우"),
        ]
        for voice, rate, pitch, reason in cases:
            with self.subTest(voice=voice):
                out = _resolve(voice, rate, pitch, reason)
                self.assertEqual(out["voice"], voice)
                self.assertEqual(out["voice_rate"], rate)
                self.assertEqual(out["voice_pitch"], pitch)
                self.assertEqual(out["voice_reason"], reason)
                self.assertEqual(out["voice_source"], "auto")

    # ── 2. 누락·허용 목록 밖 성우 → 기본값(ko-KR-SunHiNeural) 폴백 ──
    def test_missing_voice_falls_back_to_default(self):
        out = _resolve(None, None, None, None)
        self.assertEqual(out["voice"], "ko-KR-SunHiNeural")
        self.assertEqual(out["voice_rate"], "+12%")
        self.assertEqual(out["voice_pitch"], "+0Hz")
        self.assertEqual(out["voice_source"], "fallback")
        self.assertIn("기본값", out["voice_reason"])

    def test_unknown_voice_falls_back_to_default(self):
        out = _resolve("ko-KR-UnknownNeural", "+10%", "+1Hz", "테스트")
        self.assertEqual(out["voice"], "ko-KR-SunHiNeural")
        self.assertEqual(out["voice_source"], "fallback")
        self.assertIn("허용 목록에 없는", out["voice_reason"])

    # ── 3. 속도 클램핑 (+5% ~ +18%) ──
    def test_rate_clamped(self):
        cases = {
            "+50%": "+18%",
            "+19%": "+18%",
            "+18%": "+18%",
            "+5%": "+5%",
            "+0%": "+5%",
            "-30%": "+5%",
            "12%": "+12%",
            "빠르게": "+12%",
            "": "+12%",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                out = _resolve("ko-KR-SunHiNeural", raw, "+0Hz", "테스트")
                self.assertEqual(out["voice_rate"], expected)
        self.assertEqual(_resolve("ko-KR-SunHiNeural", "+50%", "+0Hz")["rate_source"], "clamped")
        self.assertEqual(_resolve("ko-KR-SunHiNeural", "빠르게", "+0Hz")["rate_source"], "fallback")

    # ── 4. 높낮이 클램핑 (-4Hz ~ +5Hz) ──
    def test_pitch_clamped(self):
        cases = {
            "+20Hz": "+5Hz",
            "+6Hz": "+5Hz",
            "+5Hz": "+5Hz",
            "+0Hz": "+0Hz",
            "0Hz": "+0Hz",
            "+3hz": "+3Hz",
            "-2Hz": "-2Hz",
            "-10Hz": "-4Hz",
            "-5Hz": "-4Hz",
            "높게": "+0Hz",
            "": "+0Hz",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                out = _resolve("ko-KR-InJoonNeural", "+10%", raw, "테스트")
                self.assertEqual(out["voice_pitch"], expected)
        self.assertEqual(_resolve("ko-KR-InJoonNeural", "+10%", "+20Hz")["pitch_source"], "clamped")
        self.assertEqual(_resolve("ko-KR-InJoonNeural", "+10%", "높게")["pitch_source"], "fallback")

    def test_extreme_values_are_clamped_with_note(self):
        out = _resolve("ko-KR-SunHiNeural", "+999%", "-99Hz", "밝은 꿀템")
        self.assertEqual(out["voice_rate"], "+18%")
        self.assertEqual(out["voice_pitch"], "-4Hz")
        self.assertIn("보정", out["voice_reason"])

    # ── 5. 환경변수 하위 호환 ──
    def test_env_voice_fixed_overrides_auto(self):
        with mock.patch.dict(os.environ, {"TTS_VOICE": "ko-KR-InJoonNeural", "TTS_RATE": ""}):
            out = voice_select.resolve("ko-KR-SunHiNeural", "+14%", "+3Hz", "밝은 살림템")
        self.assertEqual(out["voice"], "ko-KR-InJoonNeural")
        self.assertEqual(out["voice_source"], "env")
        # 속도·높낮이는 콘텐츠 자동 선택 유지
        self.assertEqual(out["voice_rate"], "+14%")
        self.assertEqual(out["voice_pitch"], "+3Hz")

    def test_env_voice_auto_means_per_product_auto(self):
        with mock.patch.dict(os.environ, {"TTS_VOICE": "auto", "TTS_RATE": "auto"}):
            out = voice_select.resolve("ko-KR-HyunsuMultilingualNeural", "+6%", "-2Hz", "차분한 정보")
        self.assertEqual(out["voice"], "ko-KR-HyunsuMultilingualNeural")
        self.assertEqual(out["voice_source"], "auto")
        self.assertEqual(out["voice_rate"], "+6%")
        self.assertEqual(out["rate_source"], "auto")

    def test_env_rate_fixed_and_invalid_env_voice_ignored(self):
        with mock.patch.dict(os.environ, {"TTS_VOICE": "ko-KR-NopeNeural", "TTS_RATE": "+0%"}):
            out = voice_select.resolve("ko-KR-InJoonNeural", "+11%", "+0Hz", "IT 제품")
        self.assertEqual(out["voice"], "ko-KR-InJoonNeural")  # 이상한 환경변수는 무시하고 자동 선택
        self.assertEqual(out["voice_rate"], "+0%")             # 사용자가 TTS_RATE 로 고정한 값 존중
        self.assertEqual(out["rate_source"], "env")

    # ── 6. 로그 한 줄 요약 ──
    def test_summary_line(self):
        out = _resolve("ko-KR-HyunsuMultilingualNeural", "+7%", "-2Hz", "절세 정보라 차분하게")
        line = voice_select.summary_line(out)
        self.assertIn("ko-KR-HyunsuMultilingualNeural", line)
        self.assertIn("+7%", line)
        self.assertIn("-2Hz", line)
        self.assertIn("절세 정보라 차분하게", line)


class GenerateContentVoiceTests(unittest.TestCase):
    def test_prompt_and_schema_include_voice_fields(self):
        props = generate_content.SAVE_TOOL["input_schema"]["properties"]
        required = generate_content.SAVE_TOOL["input_schema"]["required"]
        for key in ("voice", "voice_rate", "voice_pitch", "voice_reason"):
            self.assertIn(key, props)
            self.assertIn(key, required)
        self.assertEqual(set(props["voice"]["enum"]), set(voice_select.VOICES))
        for name in voice_select.VOICES:
            self.assertIn(name, generate_content.SYSTEM_PROMPT)

    def test_finalize_content_applies_voice_and_clamps(self):
        raw = {
            "voice": "ko-KR-InJoonNeural",
            "voice_rate": "+40%",
            "voice_pitch": "-12Hz",
            "voice_reason": "전자기기라 신뢰감 있는 남성 성우",
            "hook": "후킹 문장입니다.",
            "narration": "테스트 나레이션 문장입니다. 자세한 내용은 상품 페이지에서 확인하세요.",
            "subtitles": ["테스트 나레이션", "자세한 내용은 확인"],
            "cards": [
                {"title": "표지", "body": "본문"},
                {"title": "포인트1", "body": "본문"},
                {"title": "포인트2", "body": "본문"},
                {"title": "자세히 보기", "body": "링크에서 확인"},
            ],
            "youtube": {"title": "테스트", "description": "설명", "tags": ["테스트"]},
            "instagram": {"caption": "캡션", "hashtags": ["#테스트"]},
            "threads_text": "스레드 본문입니다.",
            "naver_clip": {"title": "제목", "caption": "설명", "tags": ["태그"]},
        }
        with mock.patch.dict(os.environ, NO_ENV):
            content = generate_content.finalize_content(raw, {"name": "테스트 상품", "link": "https://example.com"})
        self.assertEqual(content["voice"], "ko-KR-InJoonNeural")
        self.assertEqual(content["voice_rate"], "+18%")
        self.assertEqual(content["voice_pitch"], "-4Hz")
        self.assertIn("전자기기라", content["voice_reason"])

    def test_finalize_content_missing_voice_uses_safe_default(self):
        raw = {
            "hook": "후킹", "narration": "나레이션입니다. 자세한 내용은 상품 페이지에서 확인하세요.",
            "subtitles": ["나레이션입니다", "자세한 내용은 확인"],
            "cards": [{"title": "a", "body": "b"}] * 4,
            "youtube": {"title": "t", "description": "d", "tags": []},
            "instagram": {"caption": "c", "hashtags": []},
            "threads_text": "threads",
            "naver_clip": {"title": "t", "caption": "c", "tags": []},
        }
        with mock.patch.dict(os.environ, NO_ENV):
            content = generate_content.finalize_content(raw, {"name": "무명 상품", "link": "https://example.com"})
        self.assertEqual(content["voice"], "ko-KR-SunHiNeural")
        self.assertEqual(content["voice_rate"], "+12%")
        self.assertEqual(content["voice_pitch"], "+0Hz")


class SynthesizeVoiceTests(unittest.TestCase):
    def test_synthesize_voice_passes_resolved_params_and_logs(self):
        calls = []

        class FakeCommunicate:
            def __init__(self, text, voice=None, rate=None, pitch=None, **kwargs):
                calls.append({"text": text, "voice": voice, "rate": rate, "pitch": pitch})

            async def save(self, path):
                Path(path).write_bytes(b"\xff\xfb" + b"\x00" * 4000)

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, NO_ENV), \
                mock.patch("edge_tts.Communicate", FakeCommunicate):
            out_path = Path(tmp) / "narration.mp3"
            buf = io.StringIO()
            with redirect_stdout(buf):
                result = make_media.synthesize_voice(
                    "안녕하세요 테스트 나레이션입니다.",
                    out_path,
                    voice="ko-KR-HyunsuMultilingualNeural",
                    voice_rate="+6%",
                    voice_pitch="-2Hz",
                    voice_reason="절세 정보라 차분하게",
                )
        self.assertEqual(result, out_path)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["voice"], "ko-KR-HyunsuMultilingualNeural")
        self.assertEqual(calls[0]["rate"], "+6%")
        self.assertEqual(calls[0]["pitch"], "-2Hz")
        log = buf.getvalue()
        self.assertIn("ko-KR-HyunsuMultilingualNeural", log)
        self.assertIn("+6%", log)
        self.assertIn("-2Hz", log)
        self.assertIn("절세 정보라 차분하게", log)

    def test_synthesize_voice_extreme_values_get_clamped(self):
        calls = []

        class FakeCommunicate:
            def __init__(self, text, voice=None, rate=None, pitch=None, **kwargs):
                calls.append({"voice": voice, "rate": rate, "pitch": pitch})

            async def save(self, path):
                Path(path).write_bytes(b"\xff\xfb" + b"\x00" * 4000)

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, NO_ENV), \
                mock.patch("edge_tts.Communicate", FakeCommunicate):
            buf = io.StringIO()
            with redirect_stdout(buf):
                make_media.synthesize_voice(
                    "극단값 테스트입니다.", Path(tmp) / "a.mp3",
                    voice="이상한성우", voice_rate="+200%", voice_pitch="+30Hz",
                )
        self.assertEqual(calls[0]["voice"], "ko-KR-SunHiNeural")
        self.assertEqual(calls[0]["rate"], "+18%")
        self.assertEqual(calls[0]["pitch"], "+5Hz")


if __name__ == "__main__":
    unittest.main()
