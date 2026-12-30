"""잘 나가는 쇼츠 벤치마크 분석 테스트 (메타데이터 파싱·정렬·프롬프트 주입·graceful fallback).

실행: python3 -m unittest discover -s tests -v
"""
from __future__ import annotations

import contextlib
import io
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import benchmark  # noqa: E402
import config  # noqa: E402
import generate_content  # noqa: E402

PRODUCT = {
    "name": "[무료배송] 접이식 미니 선풍기",
    "memo": "책상 위에 두기 좋은 크기, 3단계 바람, USB 충전",
    "link": "https://link.coupang.com/a/example",
    "naver_link": "",
}


def _video(vid: str, title: str, views: int, duration: str = "PT25S", channel: str = "채널A", desc: str = "") -> dict:
    return {
        "id": vid,
        "snippet": {"title": title, "channelTitle": channel, "description": desc},
        "contentDetails": {"duration": duration},
        "statistics": {"viewCount": str(views)},
    }


def _item(vid: str, title: str, views: int, duration: int = 25, channel: str = "채널A", desc: str = "") -> dict:
    return {
        "id": vid,
        "title": title,
        "channel": channel,
        "views": views,
        "duration": duration,
        "description": desc,
        "url": f"https://www.youtube.com/shorts/{vid}",
    }


class _FakeRequest:
    def __init__(self, payload: dict):
        self.payload = payload

    def execute(self) -> dict:
        return self.payload


class _FakeYouTube:
    """search.list / videos.list 응답을 흉내 내는 가짜 유튜브 클라이언트."""

    def __init__(self, search_payload: dict, videos_payload: dict):
        self.search_payload = search_payload
        self.videos_payload = videos_payload
        self.calls: list[tuple[str, dict]] = []

    def search(self):
        outer = self

        class _Search:
            def list(self, **kwargs):
                outer.calls.append(("search.list", kwargs))
                return _FakeRequest(outer.search_payload)

        return _Search()

    def videos(self):
        outer = self

        class _Videos:
            def list(self, **kwargs):
                outer.calls.append(("videos.list", kwargs))
                return _FakeRequest(outer.videos_payload)

        return _Videos()


class _FakeHttpError(Exception):
    def __init__(self, status: int, body: str):
        super().__init__(body)
        self.resp = type("Resp", (), {"status": status})()


class ParseDurationTests(unittest.TestCase):
    def test_iso8601_durations(self):
        self.assertEqual(benchmark.parse_duration("PT45S"), 45)
        self.assertEqual(benchmark.parse_duration("PT1M5S"), 65)
        self.assertEqual(benchmark.parse_duration("PT3M"), 180)
        self.assertEqual(benchmark.parse_duration("PT1H2M3S"), 3723)
        self.assertEqual(benchmark.parse_duration("P1DT2H"), 93600)

    def test_invalid_duration_returns_none(self):
        self.assertIsNone(benchmark.parse_duration(""))
        self.assertIsNone(benchmark.parse_duration(None))
        self.assertIsNone(benchmark.parse_duration("abc"))


class FormatViewsTests(unittest.TestCase):
    def test_korean_compact_views(self):
        self.assertEqual(benchmark.format_views(987), "987")
        self.assertEqual(benchmark.format_views(9876), "9,876")
        self.assertEqual(benchmark.format_views(12345), "1.2만")
        self.assertEqual(benchmark.format_views(1_234_567), "123.5만")
        self.assertEqual(benchmark.format_views(120_000_000), "1.2억")
        self.assertEqual(benchmark.format_views(10_000), "1만")
        self.assertEqual(benchmark.format_views(None), "?")


class BuildSearchQueryTests(unittest.TestCase):
    def test_strips_brackets_and_hashtags(self):
        self.assertEqual(benchmark.build_search_query(PRODUCT), "접이식 미니 선풍기")
        self.assertEqual(benchmark.build_search_query({"name": "USB 선풍기 (화이트) #여름"}), "USB 선풍기")

    def test_falls_back_to_memo(self):
        self.assertEqual(benchmark.build_search_query({"name": "", "memo": "미니 선풍기"}), "미니 선풍기")


class ParseVideoItemTests(unittest.TestCase):
    def test_valid_video(self):
        item = benchmark.parse_video_item(_video("abc", "미니 선풍기 후기", 3200000, "PT27S", "꿀템채널", "설명입니다"))
        self.assertIsNotNone(item)
        self.assertEqual(item["id"], "abc")
        self.assertEqual(item["views"], 3200000)
        self.assertEqual(item["duration"], 27)
        self.assertEqual(item["channel"], "꿀템채널")
        self.assertEqual(item["url"], "https://www.youtube.com/shorts/abc")

    def test_drops_videos_longer_than_shorts_limit(self):
        self.assertIsNone(benchmark.parse_video_item(_video("len", "긴 영상", 100, "PT4M1S")))
        self.assertIsNone(benchmark.parse_video_item(_video("zero", "0초", 100, "PT0S")))

    def test_drops_video_without_title(self):
        self.assertIsNone(benchmark.parse_video_item(_video("x", "   ", 100)))

    def test_description_is_truncated(self):
        item = benchmark.parse_video_item(_video("d", "제목", 100, desc="가" * 400))
        self.assertLessEqual(len(item["description"]), benchmark.DESCRIPTION_MAX_CHARS + 1)
        self.assertTrue(item["description"].endswith("…"))


class SelectTopShortsTests(unittest.TestCase):
    def test_sorts_by_views_desc_and_caps_per_channel(self):
        items = [
            _item("v1", "1위 채널A", 3_000_000, channel="A"),
            _item("v2", "2위 채널A", 2_000_000, channel="A"),
            _item("v3", "3위 채널A", 1_500_000, channel="A"),  # 채널당 2개 제한으로 탈락
            _item("v4", "4위 채널B", 1_000_000, channel="B"),
            _item("v1", "중복", 3_000_000, channel="A"),  # 같은 id 중복
            _item("v5", "5위 채널C", 500_000, channel="C"),
        ]
        picked = benchmark.select_top_shorts(items, limit=4)
        self.assertEqual([p["id"] for p in picked], ["v1", "v2", "v4", "v5"])

    def test_respects_limit(self):
        items = [_item(f"v{i}", f"제목{i}", 1000 - i, channel=f"C{i}") for i in range(10)]
        self.assertEqual(len(benchmark.select_top_shorts(items, limit=3)), 3)


class FetchTopShortsTests(unittest.TestCase):
    def _service(self):
        search = {"items": [{"id": {"videoId": "a"}}, {"id": {"videoId": "b"}}, {"id": {"videoId": "c"}}]}
        videos = {
            "items": [
                _video("a", "소형 선풍기 1", 500_000, "PT20S", "채널A"),
                _video("b", "책상 선풍기 2", 2_000_000, "PT35S", "채널B"),
                _video("c", "긴 영상", 9_000_000, "PT10M", "채널C"),  # 쇼츠 아님
            ]
        }
        return _FakeYouTube(search, videos)

    def test_queries_youtube_with_short_order_and_sorts_results(self):
        service = self._service()
        result = benchmark.fetch_top_shorts(PRODUCT, service=service, limit=5)
        self.assertEqual([r["id"] for r in result], ["b", "a"])
        name, search_kwargs = service.calls[0]
        self.assertEqual(name, "search.list")
        self.assertEqual(search_kwargs["q"], "접이식 미니 선풍기")
        self.assertEqual(search_kwargs["videoDuration"], "short")
        self.assertEqual(search_kwargs["order"], "viewCount")
        self.assertEqual(search_kwargs["type"], "video")
        self.assertEqual(service.calls[1][0], "videos.list")
        self.assertEqual(service.calls[1][1]["id"], "a,b,c")

    def test_empty_search_skips_videos_call(self):
        service = _FakeYouTube({"items": []}, {"items": []})
        self.assertEqual(benchmark.fetch_top_shorts(PRODUCT, service=service), [])
        self.assertEqual([c[0] for c in service.calls], ["search.list"])


class FormatBenchmarkBlockTests(unittest.TestCase):
    def test_block_contains_metadata_and_rules(self):
        items = [
            _item("a", "3초 만에 끝나는 선풍기 정리", 3_200_000, 27, "꿀템채널", "무소음 미니 선풍기"),
            _item("b", "책상 선풍기 고르는 법", 850_000, 45, "살림채널", ""),
        ]
        block = benchmark.format_benchmark_block(items)
        self.assertIn("잘 나가는 쇼츠 참고 자료", block)
        self.assertIn("3초 만에 끝나는 선풍기 정리", block)
        self.assertIn("무소음 미니 선풍기", block)
        self.assertIn("조회수 320만", block)
        self.assertIn("길이 27초", block)
        self.assertIn("평균 길이: 약 36초", block)
        self.assertIn("원본 문구 복사 금지", block)
        self.assertIn("초반 3초 후킹", block)
        self.assertIn("장면표", block)
        self.assertIn("댓글 CTA", block)
        self.assertIn("외부 데이터", block)  # 메타데이터 안 지시문 무시 안내

    def test_empty_items_returns_empty_string(self):
        self.assertEqual(benchmark.format_benchmark_block([]), "")


class BuildRefsTests(unittest.TestCase):
    def test_refs_keep_url_title_views_duration_channel(self):
        items = [_item("abc123", "미니 선풍기 1위", 3_200_000, 27, "꿀템채널")]
        refs = benchmark.build_refs(items)
        self.assertEqual(
            refs,
            [
                {
                    "title": "미니 선풍기 1위",
                    "url": "https://www.youtube.com/shorts/abc123",
                    "views": 3_200_000,
                    "views_text": "320만",
                    "duration": 27,
                    "channel": "꿀템채널",
                }
            ],
        )

    def test_refs_log_lists_clickable_links(self):
        refs = benchmark.build_refs([_item("abc123", "미니 선풍기 1위", 3_200_000, 27, "꿀템채널")])
        log = benchmark.format_refs_log(refs)
        self.assertIn("https://www.youtube.com/shorts/abc123", log)
        self.assertIn("미니 선풍기 1위", log)
        self.assertIn("320만", log)


class GetBenchmarkBlockTests(unittest.TestCase):
    def _env(self, **values):
        env = {k: v for k, v in os.environ.items() if k not in ("BENCHMARK_ENABLED", "BENCHMARK_MAX_RESULTS")}
        env.update(values)
        return mock.patch.dict(os.environ, env, clear=True)

    def test_disabled_by_env(self):
        for flag in ("0", "false", "no", "off", "OFF"):
            with self._env(BENCHMARK_ENABLED=flag):
                self.assertFalse(config.benchmark_enabled())
                with mock.patch.object(benchmark, "fetch_top_shorts") as fetch:
                    out = benchmark.get_benchmark_block(PRODUCT)
                self.assertEqual(out, "")
                fetch.assert_not_called()

    def test_enabled_by_default(self):
        with self._env():
            self.assertTrue(config.benchmark_enabled())

    def test_returns_block_when_api_works(self):
        items = [_item("a", "미니 선풍기 1위", 3_200_000, 27, "꿀템채널")]
        with self._env(), mock.patch("publish.youtube_configured", return_value=True), mock.patch.object(
            benchmark, "fetch_top_shorts", return_value=items
        ) as fetch:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                block = benchmark.get_benchmark_block(PRODUCT)
        self.assertIn("미니 선풍기 1위", block)
        self.assertIn("조회수 320만", block)
        self.assertIn("📊 벤치마크", buf.getvalue())
        fetch.assert_called_once_with(PRODUCT)

    def test_get_benchmark_also_returns_ref_links_for_user(self):
        items = [_item("vid123", "미니 선풍기 1위", 3_200_000, 27, "꿀템채널")]
        with self._env(), mock.patch("publish.youtube_configured", return_value=True), mock.patch.object(
            benchmark, "fetch_top_shorts", return_value=items
        ):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                block, refs = benchmark.get_benchmark(PRODUCT)
        self.assertIn("미니 선풍기 1위", block)
        self.assertEqual(refs[0]["url"], "https://www.youtube.com/shorts/vid123")
        self.assertEqual(refs[0]["views_text"], "320만")
        self.assertEqual(refs[0]["duration"], 27)
        self.assertEqual(refs[0]["channel"], "꿀템채널")
        self.assertIn("https://www.youtube.com/shorts/vid123", buf.getvalue())

    def test_failure_returns_empty_block_and_no_refs(self):
        with self._env(), mock.patch("publish.youtube_configured", return_value=True), mock.patch.object(
            benchmark, "fetch_top_shorts", side_effect=RuntimeError("boom")
        ):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(benchmark.get_benchmark(PRODUCT), ("", []))

    def test_skips_without_youtube_oauth(self):
        with self._env(), mock.patch("publish.youtube_configured", return_value=False), mock.patch.object(
            benchmark, "fetch_top_shorts"
        ) as fetch:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                block = benchmark.get_benchmark_block(PRODUCT)
        self.assertEqual(block, "")
        fetch.assert_not_called()
        self.assertIn("유튜브 OAuth 설정이 없어", buf.getvalue())

    def test_graceful_fallback_on_insufficient_scope(self):
        err = _FakeHttpError(403, '{"error": {"errors": [{"reason": "insufficientPermissions"}], "message": "Request had insufficient authentication scopes."}}')
        with self._env(), mock.patch("publish.youtube_configured", return_value=True), mock.patch.object(
            benchmark, "fetch_top_shorts", side_effect=err
        ):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                block = benchmark.get_benchmark_block(PRODUCT)  # 예외를 올리지 않아야 한다
        self.assertEqual(block, "")
        self.assertIn("youtube.readonly", buf.getvalue())
        self.assertIn("기존 방식으로 대본을 계속", buf.getvalue())

    def test_graceful_fallback_on_quota_and_network_errors(self):
        quota = _FakeHttpError(403, "quotaExceeded: The request cannot be completed because you have exceeded your quota.")
        with self._env(), mock.patch("publish.youtube_configured", return_value=True), mock.patch.object(
            benchmark, "fetch_top_shorts", side_effect=quota
        ):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(benchmark.get_benchmark_block(PRODUCT), "")
        self.assertIn("할당량", buf.getvalue())

        with self._env(), mock.patch("publish.youtube_configured", return_value=True), mock.patch.object(
            benchmark, "fetch_top_shorts", side_effect=ConnectionError("network down")
        ):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(benchmark.get_benchmark_block(PRODUCT), "")
        self.assertIn("network down", buf.getvalue())

    def test_empty_result_returns_empty_block(self):
        with self._env(), mock.patch("publish.youtube_configured", return_value=True), mock.patch.object(
            benchmark, "fetch_top_shorts", return_value=[]
        ):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(benchmark.get_benchmark_block(PRODUCT), "")
        self.assertIn("찾지 못해", buf.getvalue())


class PromptInjectionTests(unittest.TestCase):
    def _raw(self, hook: str = "책상 위 미니 선풍기") -> dict:
        return {
            "hook": hook,
            "narration": "여름 책상 위에 두기 좋은 미니 선풍기입니다. 자세한 건 상품 페이지에서 확인하세요.",
            "subtitles": ["미니 선풍기", "3단계 바람", "USB 충전"],
            "cards": [{"title": "미니 선풍기", "body": "3단계 바람"}],
            "youtube": {"description": "미니 선풍기입니다.", "tags": ["선풍기"]},
            "instagram": {"caption": "미니 선풍기", "hashtags": ["#선풍기"]},
            "threads_text": "미니 선풍기",
            "naver_clip": {"title": "미니 선풍기", "caption": "미니 선풍기", "tags": ["선풍기"]},
        }

    def test_user_prompt_includes_benchmark_block_when_present(self):
        block = benchmark.format_benchmark_block([_item("a", "인기 쇼츠 제목", 1_200_000, 30, "채널A", "설명")])
        prompt = generate_content._build_user_prompt(PRODUCT, benchmark_block=block)
        self.assertIn("[잘 나가는 쇼츠 참고 자료", prompt)
        self.assertIn("인기 쇼츠 제목", prompt)
        self.assertIn("13. 위 [잘 나가는 쇼츠 참고 자료]", prompt)
        self.assertIn("그대로 옮기지 말고", prompt)

    def test_user_prompt_unchanged_without_block(self):
        prompt = generate_content._build_user_prompt(PRODUCT)
        self.assertNotIn("잘 나가는 쇼츠 참고 자료", prompt)
        self.assertNotIn("13. 위", prompt)

    def test_generate_content_injects_block_and_reuses_it_on_retry(self):
        block = "BENCHMARK-BLOCK-SENTINEL"
        refs = [
            {
                "title": "미니 선풍기 1위",
                "url": "https://www.youtube.com/shorts/vid123",
                "views": 3_200_000,
                "views_text": "320만",
                "duration": 27,
                "channel": "꿀템채널",
            }
        ]
        calls: list[dict] = []

        def fake_call(product, extra_note="", benchmark_block=""):
            calls.append({"extra_note": extra_note, "benchmark_block": benchmark_block})
            # 첫 초안에 금지 표현을 넣어 재생성을 유도한다
            return self._raw(hook="제가 써봤는데 최고예요" if len(calls) == 1 else "책상 위 미니 선풍기")

        with mock.patch.object(generate_content.benchmark, "get_benchmark", return_value=(block, refs)) as get_bench, \
                mock.patch.object(generate_content, "_call_claude", side_effect=fake_call), \
                mock.patch.object(generate_content, "finalize_content", return_value={"ok": True, "disclosures": []}):
            result = generate_content.generate_content(PRODUCT)

        get_bench.assert_called_once_with(PRODUCT)
        self.assertEqual(result["ok"], True)
        # 참고한 쇼츠 링크 목록이 결과물(content.json·preview.json)에 함께 저장된다
        self.assertEqual(result["benchmark_refs"], refs)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["benchmark_block"], block)
        self.assertEqual(calls[1]["benchmark_block"], block)  # 재시도에도 같은 참고 자료
        self.assertNotEqual(calls[1]["extra_note"], "")

    def test_generate_content_works_when_benchmark_returns_empty(self):
        calls: list[dict] = []

        def fake_call(product, extra_note="", benchmark_block=""):
            calls.append({"benchmark_block": benchmark_block})
            return self._raw()

        with mock.patch.object(generate_content.benchmark, "get_benchmark", return_value=("", [])), \
                mock.patch.object(generate_content, "_call_claude", side_effect=fake_call), \
                mock.patch.object(generate_content, "finalize_content", return_value={"ok": True, "disclosures": []}):
            result = generate_content.generate_content(PRODUCT)
        self.assertEqual(calls, [{"benchmark_block": ""}])
        self.assertEqual(result["benchmark_refs"], [])


if __name__ == "__main__":
    unittest.main()
