"""generate_content.py — Claude API 로 15초 대본·제목·해시태그·카드뉴스·스레드·네이버 클립 문구를 만든다.

환경변수
- ANTHROPIC_API_KEY : Anthropic Console 에서 발급한 API 키 (필수)
- ANTHROPIC_MODEL   : 사용할 모델 (기본 claude-sonnet-5-5)
- PUBLIC_LINKS_URL  : 인스타·스레드 프로필 링크 페이지 주소 (캡션 안내문에 사용, 선택)
- BENCHMARK_ENABLED : 잘 나가는 쇼츠 벤치마크 분석(기본 켜짐, 0/false/no/off 면 끔)

참고 자료
- 벤치마크(인기 쇼츠 메타데이터)가 있으면 프롬프트에 참고 자료 블록으로 넣고,
  참고한 쇼츠 링크 목록은 결과물(content.json·preview.json)의 benchmark_refs 에 함께 저장한다.

지켜야 할 규칙(프롬프트에 강제 + 코드에서 한 번 더 검사)
1. 직접 써본 것처럼 쓰는 거짓 경험담 금지
2. 과장·허위 수치·효능 단정 금지
3. 시트에 없는 사실(가격·스펙·인증 등) 지어내기 금지
4. 대가성 문구 자동 포함 — 상품에 적힌 제휴 링크에 따라 자동 분기:
   - 파트너스링크(쿠팡)만 있으면 → 쿠팡 파트너스 문구
   - 네이버커넥트링크만 있으면 → 네이버 쇼핑 커넥트 문구
   - 둘 다 있으면 → 두 문구 모두
"""
from __future__ import annotations

import json
import os
import re
from typing import Any

import benchmark
import config
import voice_select

DEFAULT_MODEL = "claude-sonnet-5-5"

# 성우 자동 선택 안내 (voice_select.VOICES 가 단일 원본)
VOICE_GUIDE = "\n".join(
    f"   - {name} ({info['label']}): {info['fit']}"
    for name, info in voice_select.VOICES.items()
)

SYSTEM_PROMPT = f"""너는 한국어 쇼핑 숏폼(유튜브 쇼츠·인스타그램 릴스·카드뉴스·스레드·네이버 클립) 카피라이터다.
아래 [절대 규칙]을 어떤 상황에서도 어기지 마라.

[절대 규칙]
1. 거짓 경험담 금지: "제가 써봤는데", "직접 사용해보니", "며칠 써봤더니", "내돈내산" 처럼
   네가 직접 써본 것처럼 쓰지 마라. 정보 전달·상황 제안·질문·비교 기준 제시 형식으로만 쓴다.
2. 과장·허위 금지: "최고", "1위", "완벽", "100%", "무조건", "역대급", "국내 유일" 같은
   최상급·단정 표현, 근거 없는 수치와 순위, 효능·치료·다이어트 보장, 의학적 주장을 쓰지 마라.
3. 시트에서 받은 정보(상품명·특징메모)에 없는 사실(가격, 할인율, 스펙, 재질, 인증, 배송, 후기 수)을
   지어내지 마라. 모르면 언급하지 않는다. 애매하면 "상품 페이지에서 확인하세요"라고 안내한다.
4. 타인의 리뷰·사진을 본 것처럼 쓰지 마라.
5. 대가성 문구는 코드가 상품의 제휴 링크에 맞춰 자동으로 붙인다. 직접 쓸 때도 아래 문장을
   한 글자도 바꾸지 말고 그대로 쓴다(코드가 붙이므로 결과물 본문에는 넣지 않아도 된다):
   - 쿠팡 파트너스: {config.DISCLOSURE_COUPANG}
   - 네이버 쇼핑 커넥트: {config.DISCLOSURE_NAVER}
6. 말투는 담백한 한국어 존댓말(~해요/~합니다). 이모지와 특수문자는 남발하지 않는다.
7. 출력은 반드시 지정한 저장 도구(save_shorts_content)를 호출해서만 한다. 도구 호출 없이 일반 텍스트로 답하지 않는다.
8. 성우 자동 선택: 상품명·특징메모·대본 톤을 보고 무료 한국어 성우 3명 중 가장 어울리는 한 명을 voice 로 고른다.
{VOICE_GUIDE}
   - voice_rate 는 "+5%" ~ "+18%" 사이에서 고른다: 밝은 후킹·살림 꿀템은 "+14%"~"+16%", IT·전자기기·리뷰는 "+10%"~"+12%", 차분한 비교·정보성은 "+5%"~"+8%".
   - voice_pitch 는 "-4Hz" ~ "+5Hz" 사이에서 고른다: 밝고 귀여운 꿀템은 "+3Hz"~"+4Hz", 신뢰감·차분한 설명은 "-2Hz"~"-3Hz", 기본은 "+0Hz". 과하게 틀면 로봇처럼 들리니 절대 과장하지 않는다.
   - voice_reason 에는 그 성우·속도·높낮이를 고른 이유를 한 줄(40자 이내)로 적는다."""

# 『직접 써봤다』는 식의 표현·과장 표현을 걸러 내기 위한 검사 목록
BANNED_PHRASES = [
    "써봤", "써보니", "사용해보니", "사용해 봤", "내돈내산", "먹어봤", "입어봤", "신어봤",
    "최고", "1위", "100%", "무조건", "완벽", "역대급", "국내 유일", "업계 1위",
    "부작용 없", "완치", "치료", "다이어트 보장",
]

# 구조화 출력(도구 호출) 스키마 — 모델이 표 형태의 JSON 을 안정적으로 만들게 한다
SAVE_TOOL = {
    "name": "save_shorts_content",
    "description": "쇼츠·릴스·카드뉴스·스레드·네이버 클립에 쓸 최종 콘텐츠를 저장한다.",
    # Sonnet 5.5 부터는 강제 도구 호출 대신 auto + strict 도구를 쓴다.
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": {
            "voice": {
                "type": "string",
                "enum": list(voice_select.VOICES.keys()),
                "description": "상품 분위기에 어울리는 무료 한국어 성우 1명. 위 [성우 자동 선택] 기준에 따라 고른다.",
            },
            "voice_rate": {
                "type": "string",
                "description": "나레이션 말 속도. '+5%' ~ '+18%' 사이 정수 퍼센트 (예: '+15%').",
            },
            "voice_pitch": {
                "type": "string",
                "description": "목소리 높낮이. '-4Hz' ~ '+5Hz' 사이 (예: '+3Hz', '-2Hz', '+0Hz').",
            },
            "voice_reason": {
                "type": "string",
                "description": "성우·속도·높낮이를 그렇게 고른 이유 한 줄 (40자 이내)",
            },
            "hook": {
                "type": "string",
                "description": "첫 2초에 시선을 끄는 후킹 한 문장 (25자 이내)",
            },
            "narration": {
                "type": "string",
                "description": "15초 분량 나레이션 전체. 한국어 약 70~95자, 한 번에 자연스럽게 읽히게. 대가성 문구는 넣지 않는다(화면 하단에 항상 표시됨).",
            },
            "subtitles": {
                "type": "array",
                "description": "나레이션을 순서대로 4~7개 장면 자막으로 나눈 것. 각 10자 이내(띄어쓰기 포함, 영상 한 줄에 꽉 차게 들어가야 함), 다 합치면 narration 과 같은 내용.",
                "items": {"type": "string"},
            },
            "cards": {
                "type": "array",
                "description": "인스타·스레드 카드뉴스 4~6장. 첫 장은 표지(짧은 제목), 중간은 핵심 포인트 2~4장, 마지막 장은 안내(CTA).",
                "items": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string", "description": "카드 제목 (20자 이내)"},
                        "body": {"type": "string", "description": "카드 본문 2~3줄 (60자 이내)"},
                    },
                    "required": ["title", "body"],
                    "additionalProperties": False,
                },
            },
            "youtube": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "쇼츠 제목 40자 이내. #Shorts 는 코드가 붙이므로 쓰지 않는다."},
                    "description": {"type": "string", "description": "설명 본문 2~4줄. 대가성 문구와 링크, #Shorts 는 코드가 붙인다."},
                    "tags": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "검색 태그 8~12개 (# 없이)",
                    },
                },
                "required": ["title", "description", "tags"],
                "additionalProperties": False,
            },
            "instagram": {
                "type": "object",
                "properties": {
                    "caption": {"type": "string", "description": "캡션 본문 3~5줄. 첫 줄이 후킹. 대가성 문구는 코드가 붙인다."},
                    "hashtags": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "해시태그 8~12개 (# 포함)",
                    },
                },
                "required": ["caption", "hashtags"],
                "additionalProperties": False,
            },
            "threads_text": {
                "type": "string",
                "description": "스레드(Threads) 게시물용 짧은 후킹 본문 2~4줄, 180자 이내. 첫 줄이 궁금증 유발. 링크·대가성 문구·해시태그는 코드가 붙이므로 쓰지 않는다.",
            },
            "naver_clip": {
                "type": "object",
                "description": "네이버 클립에 직접 올릴 때 복붙할 제목·설명·태그 (네이버 클립은 자동 업로드 API가 없어 파일로 저장해 둔다).",
                "properties": {
                    "title": {"type": "string", "description": "네이버 클립 제목 30자 이내. 검색될 핵심 단어 포함."},
                    "caption": {"type": "string", "description": "클립 설명 2~3줄. 대가성 문구는 코드가 붙인다."},
                    "tags": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "네이버 클립 태그 8~12개 (# 없이)",
                    },
                },
                "required": ["title", "caption", "tags"],
                "additionalProperties": False,
            },
        },
        "required": [
            "voice", "voice_rate", "voice_pitch", "voice_reason",
            "hook", "narration", "subtitles", "cards", "youtube", "instagram",
            "threads_text", "naver_clip",
        ],
        "additionalProperties": False,
    },
}


def _model_name() -> str:
    return config.env("ANTHROPIC_MODEL", default=DEFAULT_MODEL) or DEFAULT_MODEL


def _build_user_prompt(product: dict[str, Any], benchmark_block: str = "") -> str:
    memo = product.get("memo") or "(적혀 있지 않음)"
    channels = []
    if str(product.get("link") or "").strip():
        channels.append("쿠팡 파트너스 링크")
    if str(product.get("naver_link") or "").strip():
        channels.append("네이버 쇼핑 커넥트 링크")
    channel_text = ", ".join(channels) or "(링크 정보 없음)"
    prompt = (
        "다음 상품으로 유튜브 쇼츠(15초 세로 영상), 인스타그램 릴스·카드뉴스, 스레드 게시물, 네이버 클립 문안을 만들어 주세요.\n\n"
        f"- 상품명: {product.get('name', '')}\n"
        f"- 특징 메모: {memo}\n"
        f"- 연결된 제휴 채널: {channel_text}\n"
        "- 타깃: 스마트폰으로 숏폼을 보는 30~50대 한국 소비자\n"
        "- 영상 길이: 약 15초 (나레이션은 초당 약 5~6글자 속도로 읽힙니다)\n"
    )
    if benchmark_block:
        # 잘 나가는 쇼츠 메타데이터 참고 자료 (benchmark.py 가 만들어 준 블록)
        prompt += "\n" + benchmark_block + "\n"
    prompt += (
        "\n요청 사항:\n"
        "1. hook 은 첫 2초에 궁금증을 남기는 한 문장으로.\n"
        "2. narration 은 정보 전달 중심의 담백한 존댓말 15초 분량. 특징 메모에 없는 사실은 절대 지어내지 마세요.\n"
        "3. subtitles 는 narration 을 장면 순서대로 4~7개로 나눈 자막(장면표). 각 10자 이내(띄어쓰기 포함, 한 줄에 들어가야 함). 단어나 숫자 중간에서 끊지 마세요.\n"
        "4. cards 는 카드뉴스 4~6장(표지 1 + 핵심 포인트 + 마지막 안내장).\n"
        "5. youtube.title 은 검색될 만한 핵심 단어 포함, 40자 이내. youtube.description 은 2~4줄.\n"
        "6. instagram.caption 은 첫 줄이 후킹인 3~5줄. 링크는 캡션에 넣지 말고 '프로필 링크' 안내만.\n"
        "7. threads_text 는 180자 이내의 짧은 후킹 본문 2~4줄 (링크·대가성 문구는 코드가 붙임).\n"
        "8. naver_clip 은 네이버 클립용 제목(30자 이내)·설명(2~3줄)·태그 8~12개.\n"
        "9. 대가성 문구·링크·#Shorts·해시태그는 코드가 자동으로 붙이니 넣지 않아도 됩니다.\n"
        "10. 직접 써본 것처럼 쓰지 말 것, 과장·허위 수치 금지 — 위 [절대 규칙]을 다시 한번 지켜 주세요.\n"
        "11. 반드시 save_shorts_content 도구를 호출해 결과를 저장하세요. 텍스트만으로 답하지 마세요.\n"
        "12. voice 는 상품 분위기에 맞는 성우 1명(위 [성우 자동 선택] 기준), voice_rate 는 +5%~+18%, "
        "voice_pitch 는 -4Hz~+5Hz 범위에서 대본 톤에 맞게 고르고, voice_reason 에 한 줄로 이유를 적으세요."
    )
    if benchmark_block:
        prompt += (
            "\n13. 위 [잘 나가는 쇼츠 참고 자료]가 있으면 그 규칙대로 반영하세요: "
            "초반 3초 후킹 패턴(hook·첫 장면), 권장 길이와 장면표(subtitles) 구성, 장점 부각 포인트, "
            "마지막 장면·카드의 질문형 댓글 CTA. 단, 제목·설명 문구는 그대로 옮기지 말고 "
            "이 상품에 맞는 새로운 문장으로 써야 하며, 참고 자료의 수치·가격·스펙은 절대 쓰지 마세요."
        )
    return prompt


def _call_claude(product: dict[str, Any], extra_note: str = "", benchmark_block: str = "") -> dict[str, Any]:
    try:
        import anthropic
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("anthropic 패키지가 없습니다. requirements.txt 설치를 확인하세요.") from exc

    api_key = config.env("ANTHROPIC_API_KEY", required=True)
    client = anthropic.Anthropic(api_key=api_key)
    user_prompt = _build_user_prompt(product, benchmark_block=benchmark_block)
    if extra_note:
        user_prompt += "\n\n[추가 주의] " + extra_note

    # Claude Sonnet 5.5 부터는 강제 도구 호출(tool_choice type "tool"/"any")이 400 오류로 거부된다.
    # → tool_choice auto + strict 도구(strict: true) 조합으로 바꿨고, thinking 은 기본(adaptive) 대신
    #   between_tools 로 두어 응답 전 추론을 끈다(빠르고 저렴). max_tokens 는 thinking 블록까지 감안해 4000.
    message = client.messages.create(
        model=_model_name(),
        max_tokens=4000,
        system=SYSTEM_PROMPT,
        tools=[SAVE_TOOL],
        tool_choice={"type": "auto"},
        thinking={"type": "between_tools"},
        messages=[{"role": "user", "content": user_prompt}],
    )

    # 1순위: 도구 호출 결과
    for block in message.content:
        if getattr(block, "type", "") == "tool_use" and getattr(block, "name", "") == "save_shorts_content":
            return dict(block.input)

    # 2순위(예비): 텍스트로 JSON 이 온 경우를 대비해 파싱 시도
    text = "\n".join(getattr(b, "text", "") for b in message.content if getattr(b, "type", "") == "text")
    match = re.search(r"\{.*\}", text, flags=re.S)
    if match:
        try:
            return json.loads(match.group(0))
        except json.JSONDecodeError:
            pass
    raise RuntimeError("Claude 응답에서 콘텐츠 JSON 을 찾지 못했습니다.")


# ──────────────────────────────────────────────────────────────────────
# 후처리(코드에서 규칙을 강제로 보장)
# ──────────────────────────────────────────────────────────────────────
def split_subtitles(text: str, max_len: int = 18, min_chunks: int = 3) -> list[str]:
    """긴 문장을 자막 한 줄(기본 18자 이내)로 나눈다. 문장부호 우선, 없으면 길이 기준."""
    text = re.sub(r"\s+", " ", (text or "").strip())
    if not text:
        return []
    # 1차: 문장부호(.,?!~) 기준으로 쪼갠 뒤 길면 다시 길이 기준으로
    pieces = [p.strip() for p in re.split(r"(?<=[.!?~])\s+", text) if p.strip()]
    chunks: list[str] = []
    for piece in pieces:
        if len(piece) <= max_len:
            chunks.append(piece)
            continue
        rest = piece
        while len(rest) > max_len:
            cut = rest.rfind(",", 0, max_len + 1)
            if cut < max_len // 2:
                cut = rest.rfind(" ", 0, max_len + 1)
            if cut < max_len // 2:
                cut = max_len
            chunks.append(rest[:cut].strip().rstrip(","))
            rest = rest[cut:].strip()
        if rest:
            chunks.append(rest)

    # 너무 짧은 조각(4자 미만)은 앞 조각에 붙인다
    merged: list[str] = []
    for c in chunks:
        if merged and len(c) < 4 and len(merged[-1]) + len(c) + 1 <= max_len + 2:
            merged[-1] = merged[-1] + " " + c
        else:
            merged.append(c)

    # 장면이 너무 적으면(max_len 늘려서) 최소 min_chunks 개로 나눠 본다
    if len(merged) < min_chunks and len(text) >= min_chunks * 8:
        target = max(max_len, -(-len(text) // min_chunks))
        merged = split_subtitles(text, max_len=min(26, target), min_chunks=0)
    return merged


def _find_banned_phrases(text: str) -> list[str]:
    return [p for p in BANNED_PHRASES if p in text]


# 영상 자막 한 줄에 들어가는 글자 수 (글자 높이 약 90px, 좌우 여백 60px → 약 10.6자)
MAX_SUBTITLE_CHARS = 11


def _clean_text(value: Any) -> str:
    """모델이 문자열 안에 '\\n' 처럼 두 번 이스케이프한 줄바꿈을 진짜 줄바꿈으로 고친다."""
    text = str(value or "")
    return text.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\t", " ").strip()


def _split_long_subtitle(text: str, max_len: int = MAX_SUBTITLE_CHARS) -> list[str]:
    """한 줄 자막이 너무 길면 공백(띄어쓰기)에서만 나눈다. 숫자·단어 중간에서 끊지 않는다."""
    text = text.strip()
    if len(text) <= max_len:
        return [text]
    tokens = text.split()
    if len(tokens) < 2:
        return [text]
    best: tuple[int, list[str]] | None = None
    for i in range(1, len(tokens)):
        left = " ".join(tokens[:i])
        right = " ".join(tokens[i:])
        if len(left) <= max_len and len(right) <= max_len:
            balance = abs(len(left) - len(right))
            if best is None or balance < best[0]:
                best = (balance, [left, right])
    if best:
        return best[1]
    parts: list[str] = []
    cur = ""
    for tok in tokens:
        cand = f"{cur} {tok}".strip()
        if cur and len(cand) > max_len:
            parts.append(cur)
            cur = tok
        else:
            cur = cand
    if cur:
        parts.append(cur)
    return parts


def _clean_hashtags(tags: list[str], extra: list[str], limit: int = 15) -> list[str]:
    out: list[str] = []
    for raw in list(tags or []) + extra:
        tag = re.sub(r"\s+", "", str(raw or "").strip())
        if not tag:
            continue
        if not tag.startswith("#"):
            tag = "#" + tag
        if tag not in out:
            out.append(tag)
    return out[:limit]


def _clean_tags(tags: list[str], limit: int = 12) -> list[str]:
    """네이버 클립 태그: '#' 없는 단어 목록."""
    out: list[str] = []
    for raw in tags or []:
        tag = re.sub(r"\s+", "", str(raw or "").strip()).lstrip("#")
        if tag and tag not in out:
            out.append(tag)
    return out[:limit]


def _link_lines(product: dict[str, Any]) -> list[str]:
    """설명·캡션에 넣을 제휴 링크 줄 (있는 것만)."""
    lines: list[str] = []
    link = str(product.get("link") or "").strip()
    naver_link = str(product.get("naver_link") or "").strip()
    if link:
        lines.append(f"👉 쿠팡 상품 링크: {link}")
    if naver_link:
        lines.append(f"👉 네이버 쇼핑 링크: {naver_link}")
    return lines


def finalize_content(raw: dict[str, Any], product: dict[str, Any]) -> dict[str, Any]:
    """모델 출력에 대가성 문구·링크·#Shorts·해시태그를 코드로 강제로 채워 넣는다."""
    link = str(product.get("link") or "").strip()
    naver_link = str(product.get("naver_link") or "").strip()
    links_url = config.env("PUBLIC_LINKS_URL")

    disclosures = config.disclosures_for(product) or [config.DISCLOSURE_COUPANG]
    disc_text = "\n".join(disclosures)
    link_lines = _link_lines(product)

    hook = _clean_text(raw.get("hook"))
    narration = _clean_text(raw.get("narration"))
    if not narration:
        raise RuntimeError("생성된 나레이션이 비어 있습니다.")

    subtitles = [_clean_text(s) for s in (raw.get("subtitles") or []) if _clean_text(s)]
    if len(subtitles) < 2:
        subtitles = split_subtitles(narration)
    # 한 줄을 넘는 자막은 띄어쓰기에서만 나눈다 (두 줄로 잘리거나 숫자가 끊기지 않게)
    fitted: list[str] = []
    for s in subtitles:
        parts = _split_long_subtitle(s)
        if len(parts) > 1:
            print(f"⚠️ 한 줄을 넘는 자막을 나눔: '{s}' → {parts}")
        fitted.extend(parts)
    subtitles = fitted

    # ── 유튜브 ──
    yt_raw = raw.get("youtube") or {}
    yt_title = re.sub(r"\s*#\s*Shorts\s*", " ", _clean_text(yt_raw.get("title"))).strip()
    yt_title = yt_title.replace("#Shorts", "").strip() or (product.get("name") or "추천템")
    yt_title = yt_title[:92].strip() + " #Shorts"

    yt_desc_parts = [_clean_text(yt_raw.get("description")), disc_text]
    yt_desc_parts.extend(link_lines)
    if links_url:
        yt_desc_parts.append(f"👉 더 많은 추천템 모음: {links_url}")
    yt_desc_parts.append("#Shorts #광고")
    yt_description = "\n\n".join(p for p in yt_desc_parts if p)

    yt_tags_raw = yt_raw.get("tags") or []
    yt_tags: list[str] = []
    for t in list(yt_tags_raw) + ["Shorts", "광고", "쿠팡파트너스", "네이버쇼핑커넥트"]:
        t = re.sub(r"^#", "", str(t or "").strip())
        if t and t not in yt_tags:
            yt_tags.append(t)
    yt_tags = yt_tags[:15]

    # ── 인스타그램 ──
    ig_raw = raw.get("instagram") or {}
    ig_caption_body = _clean_text(ig_raw.get("caption"))
    ig_parts = [ig_caption_body]
    if links_url:
        ig_parts.append(f"상품 정보와 링크는 프로필의 링크 모음에서 확인하세요.\n{links_url}")
    else:
        ig_parts.append("상품 정보와 링크는 프로필 링크에서 확인하세요.")
    ig_parts.append(disc_text)
    ig_caption = "\n\n".join(p for p in ig_parts if p)[:2200]
    ig_extras = ["#광고", "#쿠팡파트너스", "#추천템"] + (["#네이버쇼핑커넥트"] if naver_link else [])
    ig_hashtags = _clean_hashtags(ig_raw.get("hashtags") or [], ig_extras)

    # ── 스레드(Threads) ── 글자 수 제한 500자, 첫 URL 이 링크 미리보기가 된다
    threads_body = _clean_text(raw.get("threads_text")) or hook or narration
    threads_hook = threads_body.splitlines()[0].strip() if threads_body else ""
    threads_extra_tail = "\n".join(link_lines + [disc_text])
    # 본문 + 링크 + 문구 합계가 500자를 넘지 않게 본문을 줄인다
    budget = 500 - len(threads_extra_tail) - 4
    if len(threads_body) > budget:
        threads_body = threads_body[: max(20, budget - 1)].rstrip() + "…"
    threads_parts = [threads_body, "\n".join(link_lines), disc_text]
    if links_url:
        threads_parts.insert(2, f"더 많은 추천템: {links_url}")
    threads_text = "\n\n".join(p for p in threads_parts if p)[:500]
    if not threads_hook:
        threads_hook = hook

    # ── 네이버 클립(직접 업로드용 문안) ──
    clip_raw = raw.get("naver_clip") or {}
    clip_title = _clean_text(clip_raw.get("title")) or yt_title.replace("#Shorts", "").strip()
    clip_title = re.sub(r"\s*#\s*Shorts\s*", " ", clip_title).strip()[:40] or (product.get("name") or "추천템")
    clip_caption_body = _clean_text(clip_raw.get("caption")) or _clean_text(yt_raw.get("description"))
    clip_caption = "\n\n".join(p for p in [clip_caption_body, disc_text, "\n".join(link_lines)] if p).strip()
    clip_tags = _clean_tags(clip_raw.get("tags") or [], limit=10)
    for extra_tag in ["네이버클립", "추천템", "쇼핑커넥트"]:
        if extra_tag not in clip_tags and len(clip_tags) < 12:
            clip_tags.append(extra_tag)
    naver_clip = {
        "title": clip_title,
        "caption": clip_caption,
        "tags": clip_tags,
    }

    # ── 카드뉴스 ──
    cards_raw = raw.get("cards") or []
    cards: list[dict[str, str]] = []
    for c in cards_raw:
        if isinstance(c, dict):
            title = _clean_text(c.get("title"))
            body = _clean_text(c.get("body"))
            if title or body:
                cards.append({"title": title, "body": body})
    if len(cards) < 4:
        # 최소 4장은 되게 기본 카드 보충
        cards = cards or [{"title": hook or product.get("name", ""), "body": product.get("memo", "")}]
        while len(cards) < 4:
            cards.append({
                "title": "확인 포인트",
                "body": product.get("memo") or "자세한 내용은 상품 페이지에서 확인하세요.",
            })
    cards = cards[:6]

    # ── 성우·속도·높낮이 (허용 목록·안전 범위 밖이면 클램핑·기본값 폴백) ──
    chosen_voice = voice_select.resolve(
        raw.get("voice"), raw.get("voice_rate"), raw.get("voice_pitch"), raw.get("voice_reason")
    )

    return {
        "voice": chosen_voice["voice"],
        "voice_rate": chosen_voice["voice_rate"],
        "voice_pitch": chosen_voice["voice_pitch"],
        "voice_reason": chosen_voice["voice_reason"],
        "disclosure": disc_text,
        "disclosures": disclosures,
        "has_coupang": bool(link),
        "has_naver": bool(naver_link),
        "hook": hook,
        "narration": narration,
        "subtitles": subtitles,
        "cards": cards,
        "youtube": {
            "title": yt_title,
            "description": yt_description,
            "tags": yt_tags,
        },
        "instagram": {
            "caption": ig_caption,
            "hashtags": ig_hashtags,
        },
        "threads_text": threads_text,
        "naver_clip": naver_clip,
    }


def generate_content(product: dict[str, Any]) -> dict[str, Any]:
    """상품 정보 → 콘텐츠 dict. 금지 표현이 나오면 한 번 더 다듬어 요청한다."""
    # 잘 나가는 쇼츠 참고 자료(메타데이터)는 한 번만 모아 두고 재시도 때도 같은 블록을 쓴다.
    # 참고한 쇼츠의 링크 목록(benchmark_refs)도 결과물에 함께 남겨 사용자가 직접 눌러 볼 수 있게 한다.
    benchmark_block, benchmark_refs = benchmark.get_benchmark(product)
    raw = _call_claude(product, benchmark_block=benchmark_block)
    check_text = " ".join(
        [
            str(raw.get("hook") or ""),
            str(raw.get("narration") or ""),
            " ".join(str(s) for s in (raw.get("subtitles") or [])),
            str((raw.get("youtube") or {}).get("description") or ""),
            str((raw.get("instagram") or {}).get("caption") or ""),
            str(raw.get("threads_text") or ""),
            str((raw.get("naver_clip") or {}).get("caption") or ""),
            " ".join(str(c.get("body") or "") for c in (raw.get("cards") or []) if isinstance(c, dict)),
        ]
    )
    notes: list[str] = []
    banned = _find_banned_phrases(check_text)
    if banned:
        print(f"⚠️ 금지 표현 발견({', '.join(banned)}) → 표현을 순화해 다시 생성합니다.")
        notes.append(
            "이전 초안에 '" + "', '".join(banned) + "' 같은 표현이 들어 있었습니다. "
            "거짓 경험담·과장·단정 표현을 모두 빼고 다시 작성하세요."
        )
    long_subs = [
        str(s).strip() for s in (raw.get("subtitles") or [])
        if len(str(s or "").strip()) > MAX_SUBTITLE_CHARS
    ]
    if long_subs:
        print(f"⚠️ 한 줄 자막({MAX_SUBTITLE_CHARS}자)을 넘는 자막 발견: {long_subs} → 짧게 다시 생성합니다.")
        notes.append(
            "이전 초안의 자막 " + ", ".join(f"'{s}'" for s in long_subs)
            + " 은 너무 길어 영상에서 두 줄로 잘립니다. subtitles 는 각각 띄어쓰기 포함 10자 이내로, "
            "단어나 숫자 중간에서 끊기지 않게 다시 나눠 주세요."
        )
    if notes:
        raw = _call_claude(product, extra_note=" ".join(notes), benchmark_block=benchmark_block)

    content = finalize_content(raw, product)
    content["benchmark_refs"] = benchmark_refs

    # 최종 안전 점검: 대가성 문구가 반드시 들어갔는지
    for sentence in content["disclosures"]:
        assert sentence in content["youtube"]["description"], "유튜브 설명에 대가성 문구 누락"
        assert sentence in content["instagram"]["caption"], "인스타 캡션에 대가성 문구 누락"
        assert sentence in content["threads_text"], "스레드 본문에 대가성 문구 누락"
        assert sentence in content["naver_clip"]["caption"], "네이버 클립 설명에 대가성 문구 누락"
    return content


if __name__ == "__main__":
    # 오프라인 확인용: 더미 상품으로 후처리 로직만 점검 (쿠팡+네이버 링크 둘 다 넣어 분기 확인)
    demo_product = {
        "name": "접이식 미니 선풍기",
        "memo": "책상 위에 두기 좋은 크기, 3단계 바람, USB 충전",
        "link": "https://link.coupang.com/a/example",
        "naver_link": "https://naver.me/example",
    }
    demo_raw = {
        "voice": "ko-KR-InJoonNeural",
        "voice_rate": "+11%",
        "voice_pitch": "+1Hz",
        "voice_reason": "IT·전자기기 제품이라 힘 있고 신뢰감 있는 남성 성우 선택",
        "hook": "책상 위 작은 선풍기, 이렇게 생겼습니다.",
        "narration": "여름 책상 위에 두기 좋은 미니 선풍기입니다. 크기는 작지만 바람은 세 단계로 조절되고요. USB로 충전해서 들고 다니기 편합니다. 자세한 건 상품 페이지에서 확인하세요.",
        "subtitles": ["여름 책상 위 미니 선풍기", "3단계 바람 조절", "USB 충전으로 휴대 편리", "자세한 건 상품 페이지에서"],
        "cards": [
            {"title": "책상 위 미니 선풍기", "body": "작은 크기, 3단계 바람"},
            {"title": "3단계 바람", "body": "약·중·강으로 조절"},
            {"title": "USB 충전", "body": "들고 다니기 편한 크기"},
            {"title": "자세히 보기", "body": "프로필 링크에서 확인하세요"},
        ],
        "youtube": {"title": "책상 위 미니 선풍기", "description": "여름 책상 위에 두기 좋은 미니 선풍기입니다.", "tags": ["선풍기", "미니선풍기"]},
        "instagram": {"caption": "책상 위에 두기 좋은 미니 선풍기\n3단계 바람, USB 충전", "hashtags": ["#선풍기", "#여름템"]},
        "threads_text": "여름 책상 위, 작은 선풍기 하나면 충분할까요?\n3단계 바람에 USB 충전까지 되는 미니 선풍기입니다.",
        "naver_clip": {"title": "책상 위 미니 선풍기 3단계 바람", "caption": "여름 책상 위에 두기 좋은 미니 선풍기입니다.\n3단계 바람 조절, USB 충전.", "tags": ["선풍기", "미니선풍기", "여름템"]},
    }
    os.environ.setdefault("PUBLIC_LINKS_URL", "")
    result = finalize_content(demo_raw, demo_product)
    print(json.dumps(result, ensure_ascii=False, indent=2))
