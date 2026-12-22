"""fetch_product.py — 구글 시트에서 '다음 상품 1개'를 읽고, 드라이브 사진을 내려받는다.

흐름
1) 구글 시트(탭 이름 기본 '상품')의 1행 헤더로 컬럼 위치를 찾는다.
2) 2행부터 훑어 '업로드상태'가 비어 있는 첫 번째 행을 상품으로 가진다.
3) '사진폴더ID'가 있으면 그 드라이브 폴더에서, 없으면
   DRIVE_ROOT_FOLDER_ID 아래의 '<상품명>' 폴더에서 사진을 최대 4장 내려받는다.

단독 확인용 실행:
    python fetch_product.py
"""
from __future__ import annotations

import io
import json
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload

import config

# 구글 API 권한 범위 (시트 읽기/쓰기 + 드라이브 사진 읽기)
SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive.readonly",
]

# 시트 헤더 이름 (README 의 표와 동일)
COL_NO = "번호"
COL_NAME = "상품명"
COL_MEMO = "특징메모(1줄)"
COL_LINK = "파트너스링크"
COL_NAVER = "네이버커넥트링크"
COL_FOLDER = "사진폴더ID"
COL_FORMAT = "형식(릴스/카드)"
COL_STATUS = "업로드상태"
COL_TIME = "업로드일시"

# 사용자가 띄어쓰기나 괄호를 조금 다르게 적어도 알아볼 수 있게 하는 별칭
HEADER_ALIASES: dict[str, list[str]] = {
    COL_NO: ["번호", "no", "id"],
    COL_NAME: ["상품명", "상품이름", "상품"],
    COL_MEMO: ["특징메모(1줄)", "특징메모", "특징메모1줄", "특징", "메모", "한줄소개"],
    COL_LINK: ["파트너스링크", "쿠팡파트너스링크", "쿠팡링크", "상품링크", "링크"],
    COL_NAVER: ["네이버커넥트링크", "네이버커넥트", "네이버쇼핑커넥트링크", "쇼핑커넥트링크", "커넥트링크", "네이버링크"],
    COL_FOLDER: ["사진폴더ID", "사진폴더", "드라이브폴더ID", "폴더ID", "폴더"],
    COL_FORMAT: ["형식(릴스/카드)", "형식", "업로드형식", "타입"],
    COL_STATUS: ["업로드상태", "상태", "업로드여부"],
    COL_TIME: ["업로드일시", "일시", "업로드시간", "시간"],
}

MIME_EXT = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/bmp": ".bmp",
}
# 영상 제작에 쓸 수 있는 이미지 형식 (HEIC 등은 Pillow가 못 열어 제외)
ALLOWED_IMAGE_MIMES = set(MIME_EXT.keys())


class ProductError(RuntimeError):
    """상품 정보를 읽다가 생긴, 사용자가 고칠 수 있는 오류."""


# ──────────────────────────────────────────────────────────────────────
# 구글 인증 / 서비스 객체
# ──────────────────────────────────────────────────────────────────────
def get_credentials():
    """서비스 계정(JSON)으로 구글 API 인증 객체를 만든다."""
    raw = config.env("GOOGLE_SERVICE_ACCOUNT_JSON")
    file_path = config.env("GOOGLE_SERVICE_ACCOUNT_FILE")
    if raw:
        try:
            info = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ProductError(
                "GOOGLE_SERVICE_ACCOUNT_JSON 값이 올바른 JSON 이 아닙니다. "
                "서비스 계정 키 파일(.json) 내용을 통째로 복사해 붙여넣었는지 확인하세요."
            ) from exc
        return service_account.Credentials.from_service_account_info(info, scopes=SCOPES)
    if file_path:
        return service_account.Credentials.from_service_account_file(file_path, scopes=SCOPES)
    raise ProductError(
        "GOOGLE_SERVICE_ACCOUNT_JSON 이(가) 비어 있습니다. "
        "README 의 '4. 구글 서비스 계정 키 만들기'를 따라 Secrets 에 등록하세요."
    )


def get_sheets_service():
    return build("sheets", "v4", credentials=get_credentials(), cache_discovery=False)


def get_drive_service():
    return build("drive", "v3", credentials=get_credentials(), cache_discovery=False)


# ──────────────────────────────────────────────────────────────────────
# 시트 컬럼/행 도우미
# ──────────────────────────────────────────────────────────────────────
def _norm(text: Any) -> str:
    """헤더 비교용 정규화: 공백·괄호·기호 제거 + 소문자."""
    return re.sub(r"[\s()\[\]_\-/·]", "", str(text or "")).lower()


def column_letter(index_zero_based: int) -> str:
    """0부터 시작하는 열 번호를 A, B, ... AA 같은 시트 열 문자로 바꾼다."""
    n = index_zero_based + 1
    letters = ""
    while n > 0:
        n, rem = divmod(n - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def find_header_columns(header_row: list[Any]) -> dict[str, int]:
    """헤더 행에서 논리 컬럼명 → 열 인덱스(0부터) 사전을 만든다.

    1차: 별칭과 완전히 같은 헤더를 먼저 찾는다.
    2차: 그래도 못 찾은 컬럼만 별칭(3글자 이상)이 헤더에 포함된 열을 찾되,
         이미 다른 컬럼에 배정된 열은 건너뛴다.
    (예: '네이버커넥트링크' 가 '링크' 별칭 때문에 쿠팡 링크로 잘못 잡히지 않게)
    """
    normalized = [_norm(cell) for cell in header_row]
    found: dict[str, int] = {}
    claimed: set[int] = set()

    for logical, aliases in HEADER_ALIASES.items():
        alias_norms = [_norm(a) for a in aliases]
        for i, cell in enumerate(normalized):
            if i in claimed or not cell:
                continue
            if cell in alias_norms:
                found[logical] = i
                claimed.add(i)
                break

    for logical, aliases in HEADER_ALIASES.items():
        if logical in found:
            continue
        for alias in [_norm(a) for a in aliases]:
            if len(alias) < 3:
                continue
            for i, cell in enumerate(normalized):
                if i in claimed or not cell:
                    continue
                if alias in cell:
                    found[logical] = i
                    claimed.add(i)
                    break
            if logical in found:
                break

    return found


def _pad(row: list[Any], length: int) -> list[str]:
    cells = [("" if c is None else str(c)) for c in row]
    if len(cells) < length:
        cells.extend([""] * (length - len(cells)))
    return cells


def read_sheet_values() -> list[list[str]]:
    """시트 전체(최대 Z열)를 읽어 2차원 문자열 배열로 돌려준다."""
    spreadsheet_id = config.env("SPREADSHEET_ID", required=True)
    sheet = config.sheet_name()
    service = get_sheets_service()
    try:
        result = (
            service.spreadsheets()
            .values()
            .get(spreadsheetId=spreadsheet_id, range=f"'{sheet}'!A1:Z2000")
            .execute()
        )
    except Exception as exc:  # googleapiclient.errors.HttpError 포함
        raise ProductError(
            f"구글 시트를 읽지 못했습니다. SPREADSHEET_ID 와 탭 이름('{sheet}'), "
            f"그리고 시트가 서비스 계정 이메일에 '보기 권한'으로 공유됐는지 확인하세요. 원인: {exc}"
        ) from exc
    return result.get("values", []) or []


def parse_pending_product(values: list[list[str]]) -> dict[str, Any] | None:
    """시트 값 전체에서 '업로드상태'가 비어 있는 첫 상품을 뽑는다. 없으면 None."""
    if not values:
        raise ProductError("구글 시트가 완전히 비어 있습니다. 1행에 헤더를 넣어 주세요.")

    header = values[0]
    cols = find_header_columns(header)

    essential = [COL_NAME, COL_STATUS, COL_TIME]
    missing = [name for name in essential if name not in cols]
    if missing:
        actual = ", ".join(str(c) for c in header if str(c).strip()) or "(비어 있음)"
        raise ProductError(
            "시트 1행 헤더에 필요한 컬럼이 없습니다: "
            + ", ".join(missing)
            + f"\n  → 지금 1행에 있는 값: {actual}"
            + "\n  → README 의 '2. 구글 시트 만들기' 표에 있는 컬럼명을 그대로 적어 주세요."
        )
    if COL_LINK not in cols and COL_NAVER not in cols:
        raise ProductError(
            "시트 1행에 '파트너스링크'(쿠팡) 또는 '네이버커넥트링크' 컬럼이 하나도 없습니다. "
            "둘 중 하나 이상은 꼭 만들어 주세요."
        )

    width = len(header)
    for row_index in range(1, len(values)):
        row = _pad(values[row_index], width)
        name = row[cols[COL_NAME]].strip()
        if not name:
            continue  # 빈 줄은 건너뜀
        status = row[cols[COL_STATUS]].strip()
        # 빈칸 또는 '대기' 만 아직 미리보기를 만들지 않은 상품으로 본다.
        # ('승인대기' · '승인됨' · '보류' · '완료 ...' · '오류: ...' 는 건너뜀)
        if status and status != config.STATUS_WAIT:
            continue  # 이미 처리했거나 다른 단계의 상품

        def cell(logical: str) -> str:
            idx = cols.get(logical)
            return row[idx].strip() if idx is not None else ""

        link = cell(COL_LINK)
        naver_link = cell(COL_NAVER)
        if not link and not naver_link:
            raise ProductError(
                f"{row_index + 1}행 '{name}' 에 제휴 링크가 비어 있습니다. "
                "'파트너스링크'(쿠팡) 또는 '네이버커넥트링크' 칸에 링크를 하나 이상 넣어 주세요."
            )
        return {
            "row": row_index + 1,  # 시트에서 보이는 실제 행 번호 (1행=헤더)
            "no": cell(COL_NO),
            "name": name,
            "memo": cell(COL_MEMO),
            "link": link,
            "naver_link": naver_link,
            "folder_id": cell(COL_FOLDER),
            "format": cell(COL_FORMAT),
            "status_col": column_letter(cols[COL_STATUS]),
            "time_col": column_letter(cols[COL_TIME]),
        }
    return None


def fetch_next_product() -> dict[str, Any] | None:
    """다음에 처리할 상품 1개를 돌려준다. 없으면 None."""
    return parse_pending_product(read_sheet_values())


def parse_approved_product(values: list[list[str]]) -> dict[str, Any] | None:
    """시트 값 전체에서 '업로드상태'가 '승인됨'으로 시작하는 첫 상품을 뽑는다. 없으면 None."""
    if not values:
        return None
    header = values[0]
    cols = find_header_columns(header)
    if COL_STATUS not in cols or COL_NAME not in cols:
        return None
    width = len(header)
    for row_index in range(1, len(values)):
        row = _pad(values[row_index], width)
        name = row[cols[COL_NAME]].strip()
        if not name:
            continue
        status = row[cols[COL_STATUS]].strip()
        if not status.startswith(config.STATUS_APPROVED):
            continue

        def cell(logical: str) -> str:
            idx = cols.get(logical)
            return row[idx].strip() if idx is not None else ""

        return {
            "row": row_index + 1,
            "no": cell(COL_NO),
            "name": name,
            "memo": cell(COL_MEMO),
            "link": cell(COL_LINK),
            "naver_link": cell(COL_NAVER),
            "folder_id": cell(COL_FOLDER),
            "format": cell(COL_FORMAT),
            "status_col": column_letter(cols[COL_STATUS]),
            "time_col": column_letter(cols[COL_TIME]) if COL_TIME in cols else "",
            "status": status,
        }
    return None


def fetch_approved_product() -> dict[str, Any] | None:
    """승인 화면에서 '승인됨'으로 바뀌어 게시를 기다리는 상품 1개. 없으면 None."""
    return parse_approved_product(read_sheet_values())


def parse_formats(value: str) -> dict[str, bool]:
    """'형식' 칸 값을 해석한다.
    비어 있거나 '둘다' → 릴스+카드뉴스 모두 제작
    '릴스' → 영상만 / '카드' → 카드뉴스만
    """
    text = (value or "").strip().lower()
    if not text or any(k in text for k in ("둘다", "둘 다", "전체", "both", "릴스+카드", "릴스/카드")):
        return {"reels": True, "cards": True}
    reels = ("릴스" in text) or ("reel" in text) or ("숏츠" in text) or ("쇼츠" in text)
    cards = ("카드" in text) or ("card" in text)
    if not reels and not cards:
        return {"reels": True, "cards": True}
    return {"reels": reels, "cards": cards}


# ──────────────────────────────────────────────────────────────────────
# 드라이브 사진 다운로드
# ──────────────────────────────────────────────────────────────────────
def _natural_key(text: str):
    """1.jpg, 2.jpg, 10.jpg 순서가 되도록 자연 정렬 키."""
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", text)]


def _safe_name(text: str) -> str:
    return re.sub(r'[\\/:*?"<>|\s]+', "_", text).strip("_")[:60] or "image"


def resolve_image_folder(drive, folder_id: str, product_name: str) -> str:
    """행의 사진폴더ID → 없으면 DRIVE_ROOT_FOLDER_ID 아래 '<상품명>' 폴더."""
    if folder_id:
        return folder_id

    root_id = config.env("DRIVE_ROOT_FOLDER_ID")
    if not root_id:
        raise ProductError(
            f"'{product_name}' 행의 '사진폴더ID'가 비어 있고 DRIVE_ROOT_FOLDER_ID 도 설정되지 않았습니다. "
            "둘 중 한 가지 방법으로 사진 폴더를 지정해 주세요."
        )
    escaped = product_name.replace("\\", "\\\\").replace("'", "\\'")
    query = (
        f"name = '{escaped}' and '{root_id}' in parents "
        "and mimeType = 'application/vnd.google-apps.folder' and trashed = false"
    )
    result = (
        drive.files()
        .list(
            q=query,
            fields="files(id,name)",
            pageSize=10,
            supportsAllDrives=True,
            includeItemsFromAllDrives=True,
        )
        .execute()
    )
    folders = result.get("files", [])
    if not folders:
        raise ProductError(
            f"드라이브 최상위 폴더(DRIVE_ROOT_FOLDER_ID) 안에서 '{product_name}' 이름의 폴더를 찾지 못했습니다. "
            "폴더 이름을 상품명과 똑같이 맞추거나, 시트 '사진폴더ID' 칸에 폴더 ID를 직접 적어 주세요."
        )
    return folders[0]["id"]


# ──────────────────────────────────────────────────────────────────────
# 사진 출처가 URL 인 경우 (드라이브 저장용량이 꽉 찼을 때의 대체 경로)
#   시트 '사진폴더ID' 칸에 http(s) 주소를 적으면 드라이브 대신 그 주소에서 사진을 받는다.
#   - .json 으로 끝나면 {"images": ["https://...", ...]} (또는 주소 배열) 매니페스트
#   - 그 밖에는 쉼표·줄바꿈·공백으로 구분한 이미지 URL 목록
# ──────────────────────────────────────────────────────────────────────
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}


def _http_get(url: str) -> tuple[bytes, str]:
    req = urllib.request.Request(url, headers={"User-Agent": "shopping-shorts-automation"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        ctype = (resp.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        return resp.read(), ctype


def _collect_image_urls(source: str) -> list[str]:
    text = source.strip()
    if text.lower().endswith(".json"):
        try:
            raw, _ = _http_get(text)
        except Exception as exc:  # noqa: BLE001
            raise ProductError(f"사진 목록({text})을 내려받지 못했습니다: {exc}") from exc
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProductError(f"사진 목록 JSON({text})을 해석하지 못했습니다: {exc}") from exc
        if isinstance(data, dict):
            data = data.get("images") or data.get("urls") or []
        if not isinstance(data, list):
            raise ProductError(f"사진 목록 JSON({text})에 이미지 주소 배열이 없습니다.")
        return [str(u).strip() for u in data if str(u).strip().startswith(("http://", "https://"))]
    return [u for u in re.split(r"[\s,]+", text) if u.startswith(("http://", "https://"))]


def download_images_from_urls(source: str, dest_dir: str | Path, max_images: int | None = None) -> list[Path]:
    """URL 매니페스트(또는 URL 목록)에서 상품 이미지를 최대 max_images 장 내려받는다."""
    limit = max_images or config.max_images()
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    urls = _collect_image_urls(source)
    if not urls:
        raise ProductError(f"사진 주소({source})에서 이미지 URL 을 찾지 못했습니다.")

    saved: list[Path] = []
    for url in urls:
        if len(saved) >= limit:
            break
        try:
            data, ctype = _http_get(url)
        except Exception as exc:  # noqa: BLE001
            raise ProductError(f"사진을 내려받지 못했습니다({url}): {exc}") from exc
        if not data:
            continue
        if ctype and not ctype.startswith("image/") and ctype != "application/octet-stream":
            raise ProductError(f"이미지가 아닌 응답({ctype})을 받았습니다: {url}")
        name = urllib.parse.unquote(url.split("?", 1)[0].rsplit("/", 1)[-1]) or f"image_{len(saved) + 1}"
        suffix = Path(name).suffix.lower()
        if suffix not in IMAGE_SUFFIXES:
            suffix = MIME_EXT.get(ctype, ".jpg")
        if suffix == ".jpeg":
            suffix = ".jpg"
        out_path = dest / f"{len(saved) + 1:02d}_{_safe_name(Path(name).stem)}{suffix}"
        out_path.write_bytes(data)
        saved.append(out_path)

    if not saved:
        raise ProductError("사진 주소에서 이미지를 내려받지 못했습니다.")
    return saved


def download_product_images(
    folder_id: str,
    product_name: str,
    dest_dir: str | Path,
    max_images: int | None = None,
) -> list[Path]:
    """드라이브 폴더에서 상품 이미지를 최대 max_images 장 내려받는다.

    '사진폴더ID' 칸이 http(s) 주소이면 드라이브 대신 그 주소(URL 매니페스트/목록)에서 받는다.
    """
    limit = max_images or config.max_images()
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)

    source = (folder_id or "").strip()
    if source.startswith(("http://", "https://")):
        return download_images_from_urls(source, dest, limit)

    drive = get_drive_service()
    folder = resolve_image_folder(drive, folder_id, product_name)

    query = f"'{folder}' in parents and mimeType contains 'image/' and trashed = false"
    result = (
        drive.files()
        .list(
            q=query,
            fields="files(id,name,mimeType)",
            orderBy="name",
            pageSize=100,
            supportsAllDrives=True,
            includeItemsFromAllDrives=True,
        )
        .execute()
    )
    files = result.get("files", [])
    # JPG/PNG/WEBP 등 열 수 있는 형식만 사용 (아이폰 HEIC 등은 제외)
    files = [f for f in files if f.get("mimeType") in ALLOWED_IMAGE_MIMES]
    if not files:
        raise ProductError(
            f"사진 폴더({folder}) 안에 사용할 수 있는 이미지(JPG/PNG)가 없습니다. "
            "상품 사진을 JPG 또는 PNG 로 넣고, 폴더가 서비스 계정 이메일에 공유되어 있는지 확인하세요."
        )

    files.sort(key=lambda f: _natural_key(f.get("name", "")))
    files = files[:limit]

    saved: list[Path] = []
    for i, meta in enumerate(files, start=1):
        name = meta.get("name", f"image_{i}")
        suffix = Path(name).suffix.lower()
        if suffix not in {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}:
            suffix = MIME_EXT.get(meta.get("mimeType", ""), ".jpg")
        if suffix == ".jpeg":
            suffix = ".jpg"
        out_path = dest / f"{i:02d}_{_safe_name(Path(name).stem)}{suffix}"

        request = drive.files().get_media(fileId=meta["id"], supportsAllDrives=True)
        buffer = io.BytesIO()
        downloader = MediaIoBaseDownload(buffer, request)
        done = False
        while not done:
            _, done = downloader.next_chunk()
        out_path.write_bytes(buffer.getvalue())
        saved.append(out_path)

    if not saved:
        raise ProductError("드라이브에서 사진을 내려받지 못했습니다.")
    return saved


# ──────────────────────────────────────────────────────────────────────
# 단독 실행 시: 시트에서 다음 상품 1개 읽어 보기
# ──────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    try:
        product = fetch_next_product()
    except Exception as exc:  # noqa: BLE001 - 콘솔 확인용
        print("❌", exc, file=sys.stderr)
        sys.exit(1)
    if product is None:
        print("📭 업로드상태가 비어 있는 상품이 없습니다.")
    else:
        print("✅ 다음 상품:")
        for key, value in product.items():
            print(f"   {key}: {value}")
        print("   형식 해석:", parse_formats(product["format"]))
        print("   대가성 문구:", config.disclosures_for(product))
