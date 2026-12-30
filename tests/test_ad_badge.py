"""영상 우측 상단 '광고' 배지 오버레이 테스트.

실행: python3 -m unittest discover -s tests -v
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import make_media  # noqa: E402


def _overlay_alpha_bbox(env: dict[str, str] | None = None):
    """더미 오버레이를 만들어 화면 위쪽(0~600px) 알파 영역의 bbox 를 돌려준다."""
    with mock.patch.dict(os.environ, env or {}, clear=False):
        if env is None:
            os.environ.pop("AD_BADGE_ENABLED", None)
        with tempfile.TemporaryDirectory() as tmp:
            png = make_media.make_frame_overlay(Path(tmp) / "frame.png", disclosure="[광고] 테스트 문구")
            im = Image.open(png)
            return im.crop((0, 0, make_media.W, 600)).getchannel("A").getbbox()


class AdBadgeTests(unittest.TestCase):
    def test_badge_sits_in_top_right_safe_zone_by_default(self):
        bbox = _overlay_alpha_bbox()
        self.assertIsNotNone(bbox, "기본값에서는 '광고' 배지가 그려져야 합니다")
        left, top, right, _bottom = bbox
        self.assertGreater(left, make_media.W // 2, "배지는 화면 오른쪽 절반에 있어야 합니다")
        self.assertGreaterEqual(top, 140, "상단 여백이 너무 작으면 쇼츠·릴스 상단 UI에 가립니다")
        self.assertLessEqual(top, 170)
        right_margin = make_media.W - right
        self.assertGreaterEqual(right_margin, 40, "오른쪽 여백이 너무 작습니다")
        self.assertLessEqual(right_margin, 60)

    def test_badge_can_be_disabled_with_env(self):
        self.assertIsNone(_overlay_alpha_bbox({"AD_BADGE_ENABLED": "0"}))

    def test_bottom_disclosure_still_drawn(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AD_BADGE_ENABLED", None)
            with tempfile.TemporaryDirectory() as tmp:
                png = make_media.make_frame_overlay(Path(tmp) / "frame.png", disclosure="[광고] 테스트 문구")
                im = Image.open(png)
                lower = im.crop((0, 1200, make_media.W, make_media.H)).getchannel("A").getbbox()
        self.assertIsNotNone(lower, "하단 대가성 문구 바는 그대로 남아 있어야 합니다")


if __name__ == "__main__":
    unittest.main()
