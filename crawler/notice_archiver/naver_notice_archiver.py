#!/usr/bin/env python3
"""네이버 게임 라운지 공지사항을 정적 HTML 아카이브로 저장한다."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import html
import json
import os
import posixpath
import re
import shutil
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Iterable
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, parse_qsl, urlencode, urljoin, urlparse, urlunparse
from urllib.request import Request, urlopen


API_BASE = "https://comm-api.game.naver.com/nng_main/v1"
WEB_BASE = "https://game.naver.com"
LOUNGE_ID = "COUNTERSIDE"
NOTICE_BOARD_ID = 11
CRAWLER_VERSION = "2.2.0"
ARCHIVE_DISPLAY_TITLE = "카운터사이드 라운지 아카이브"
ARCHIVE_REPOSITORY_URL = "https://github.com/terabraincs/CounterSide_Notice"
SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "Notice"
UI_ASSET_DIR = SCRIPT_DIR / "ui_assets"
UI_ASSET_NAMES = (
    "lounge-cover.png",
    "lounge-icon.png",
    "lounge-manager.png",
    "lounge-supporter.png",
)
BOARD_GROUPS = (
    {
        "name": "공지사항",
        "boards": (
            {"board_id": 11, "board_name": "공지사항"},
            {"board_id": 12, "board_name": "업데이트&점검"},
            {"board_id": 13, "board_name": "GM노트"},
            {"board_id": 14, "board_name": "사내 정책"},
            {"board_id": 15, "board_name": "고객센터"},
        ),
    },
    {
        "name": "이벤트",
        "boards": (
            {"board_id": 16, "board_name": "이벤트 안내"},
            {"board_id": 17, "board_name": "이벤트 결과"},
        ),
    },
)
TARGET_BOARDS = tuple(board for group in BOARD_GROUPS for board in group["boards"])
MEDIA_BOARD_GROUPS = (
    {
        "name": "공식 미디어",
        "boards": (
            {"board_id": 23, "board_name": "가이드 웹툰"},
            {"board_id": 24, "board_name": "공식 웹툰"},
            {"board_id": 26, "board_name": "공식 미디어 믹스"},
            {"board_id": 30, "board_name": "일러스트/프로필"},
        ),
    },
)
NAV_BOARD_GROUPS = (*BOARD_GROUPS, *MEDIA_BOARD_GROUPS)
NAV_TARGET_BOARDS = tuple(
    board for group in NAV_BOARD_GROUPS for board in group["boards"]
)

WINDOWS_FORBIDDEN = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
WINDOWS_RESERVED = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{number}" for number in range(1, 10)),
    *(f"LPT{number}" for number in range(1, 10)),
}
IMAGE_CONTENT_TYPES = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
    "image/svg+xml": ".svg",
    "image/avif": ".avif",
}


def configure_console() -> None:
    """Windows 콘솔에서도 한글 진행 상황을 UTF-8로 출력한다."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            reconfigure(encoding="utf-8", errors="replace")


def json_dump(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def text_write(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value, encoding="utf-8", newline="\n")


def copy_ui_assets(output_dir: Path) -> None:
    """라운지 상단 UI 원본 이미지를 정적 출력 폴더에 복사한다."""
    target_dir = output_dir / "assets"
    target_dir.mkdir(parents=True, exist_ok=True)
    for name in UI_ASSET_NAMES:
        source = UI_ASSET_DIR / name
        if not source.is_file():
            raise FileNotFoundError(f"라운지 UI 자산이 없습니다: {source}")
        shutil.copyfile(source, target_dir / name)


def normalize_display_text(value: Any) -> str:
    """원본은 보존하고 표시·경로에 쓸 문자열만 한 번 정규화한다."""
    return html.unescape(str(value or "")).replace("\ufeff", "")


def sanitize_folder_name(value: str, fallback: str, max_length: int = 100) -> str:
    value = WINDOWS_FORBIDDEN.sub("_", value or "")
    value = re.sub(r"\s+", " ", value).strip(" .")
    if not value:
        value = fallback
    if value.upper() in WINDOWS_RESERVED:
        value = f"_{value}"
    if len(value) > max_length:
        value = value[:max_length].rstrip(" .")
    return value or fallback


def build_folder_names(items: Iterable[dict[str, Any]]) -> dict[int, str]:
    """제목을 폴더명으로 쓰고 중복일 때만 글 번호를 덧붙인다."""
    result: dict[int, str] = {}
    used: set[str] = set()
    for item in items:
        feed = item.get("feed") or {}
        feed_id = int(feed.get("feedId") or item.get("feedId"))
        base = sanitize_folder_name(
            normalize_display_text(feed.get("title") or ""),
            str(feed_id),
        )
        candidate = base
        if candidate.casefold() in used:
            suffix = f" ({feed_id})"
            candidate = sanitize_folder_name(
                base[: max(1, 100 - len(suffix))] + suffix,
                str(feed_id),
            )
        serial = 2
        while candidate.casefold() in used:
            suffix = f" ({feed_id}-{serial})"
            candidate = sanitize_folder_name(
                base[: max(1, 100 - len(suffix))] + suffix,
                str(feed_id),
            )
            serial += 1
        used.add(candidate.casefold())
        result[feed_id] = candidate
    return result


def source_image_url(value: str) -> str:
    """Naver 리사이즈 매개변수만 제거해 업로드 원본 주소를 선택한다."""
    value = html.unescape(value).strip()
    parsed = urlparse(value)
    if (
        parsed.hostname
        and parsed.hostname.lower().endswith("pstatic.net")
        and Path(parsed.path).suffix
    ):
        query = [(key, val) for key, val in parse_qsl(parsed.query) if key != "type"]
        parsed = parsed._replace(query=urlencode(query))
        return urlunparse(parsed)
    return value


def image_extension(url: str, content_type: str = "") -> str:
    media_type = content_type.split(";", 1)[0].strip().lower()
    if media_type in IMAGE_CONTENT_TYPES:
        return IMAGE_CONTENT_TYPES[media_type]
    suffix = Path(urlparse(url).path).suffix.lower()
    if suffix == ".jpeg":
        return ".jpg"
    if suffix in set(IMAGE_CONTENT_TYPES.values()):
        return suffix
    return ".bin"


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def format_naver_datetime(value: Any) -> str:
    text = str(value or "")
    for pattern in ("%Y%m%d%H%M%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text[:19], pattern).isoformat()
        except ValueError:
            continue
    return text


def format_display_date(value: Any) -> str:
    """저장된 날짜를 정적 사이트에서 YYYY.MM.DD 형식으로 표시한다."""
    text = str(value or "")
    match = re.match(r"^(\d{4})[-.]?(\d{2})[-.]?(\d{2})", text)
    if not match:
        return text
    return ".".join(match.groups())


def format_display_datetime(value: Any) -> str:
    """저장 시각을 YYYY.MM.DD HH:MM:SS KST 형식으로 표시한다."""
    text = str(value or "")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone(timedelta(hours=9), name="KST"))
    return parsed.strftime("%Y.%m.%d %H:%M:%S KST")


def render_archive_footer(collected_at: Any) -> str:
    """수집 시각, 저장소 링크, 제작·권리 고지를 공통 푸터로 만든다."""
    timestamp = html.escape(format_display_datetime(collected_at) or "알 수 없음")
    repository_url = html.escape(ARCHIVE_REPOSITORY_URL, quote=True)
    return f"""<footer class="archive-footer">
    <div class="archive-footer__inner">
      <div class="archive-footer__meta">
        <span>수집 시각: {timestamp}</span>
        <a class="archive-footer__repo" href="{repository_url}" target="_blank" rel="noopener noreferrer">GitHub 리포지토리</a>
      </div>
      <p class="archive-footer__notice">게시글 크롤링 및 웹페이지 제작에는 ChatGPT가 사용되었습니다.</p>
      <p class="archive-footer__notice">해당 웹페이지, 리포지토리는 자료를 소유, 권리를 주장하지 않습니다. 모든 권리는 Studiobside Co., Ltd에게 있습니다.</p>
    </div>
  </footer>"""


def feed_id_from_url(value: str) -> int | None:
    match = re.search(r"/board/detail/(\d+)", value)
    return int(match.group(1)) if match else None


class ImageSourceParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.urls: list[str] = []
        self._seen: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "img":
            return
        values = {name.lower(): value for name, value in attrs if value}
        value = values.get("src") or values.get("data-src") or values.get("data-lazy-src")
        if not value or value.startswith("data:"):
            return
        absolute = urljoin(WEB_BASE, value)
        canonical = source_image_url(absolute)
        if canonical not in self._seen:
            self._seen.add(canonical)
            self.urls.append(canonical)


def extract_image_urls(fragment: str) -> list[str]:
    parser = ImageSourceParser()
    parser.feed(fragment or "")
    parser.close()
    return parser.urls


OEMBED_MODULE_PATTERN = re.compile(
    r'<div[^>]*class="[^"]*\bse-module-oembed\b[^"]*"[^>]*>\s*</div>',
    re.IGNORECASE,
)


def _youtube_id(value: str) -> str:
    parsed = urlparse(html.unescape(value or ""))
    host = (parsed.hostname or "").lower()
    video_id = ""
    if host in {"youtu.be", "www.youtu.be"}:
        video_id = parsed.path.strip("/").split("/", 1)[0]
    elif host.endswith("youtube.com"):
        if parsed.path.startswith("/embed/"):
            video_id = parsed.path.split("/embed/", 1)[1].split("/", 1)[0]
        else:
            video_id = (parse_qs(parsed.query).get("v") or [""])[0]
    return video_id if re.fullmatch(r"[A-Za-z0-9_-]{6,20}", video_id) else ""


class OembedDataParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.v2_count = 0
        self.embeds: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "script":
            return
        values = {name.lower(): value for name, value in attrs if value}
        encoded = values.get("data-module-v2") or values.get("data-module")
        if not encoded:
            return
        try:
            payload = json.loads(encoded)
        except (json.JSONDecodeError, TypeError):
            return
        if payload.get("type") != "v2_oembed":
            return
        self.v2_count += 1
        data = payload.get("data") or {}
        video_id = _youtube_id(str(data.get("inputUrl") or ""))
        if not video_id:
            match = re.search(
                r"https?://(?:www\.)?youtube(?:-nocookie)?\.com/embed/([A-Za-z0-9_-]{6,20})",
                str(data.get("html") or ""),
            )
            video_id = match.group(1) if match else ""
        if video_id:
            self.embeds.append(
                (video_id, str(data.get("title") or "YouTube 동영상"))
            )


def restore_safe_youtube_embeds(fragment: str) -> tuple[str, int]:
    """SmartEditor 데이터에서 YouTube ID만 읽어 안전한 iframe으로 복원한다."""
    parser = OembedDataParser()
    parser.feed(fragment or "")
    parser.close()
    embeds = iter(parser.embeds)
    restored = 0

    def replace(match: re.Match[str]) -> str:
        nonlocal restored
        try:
            video_id, title = next(embeds)
        except StopIteration:
            return match.group(0)
        restored += 1
        src = f"https://www.youtube-nocookie.com/embed/{video_id}"
        return (
            '<div class="se-module se-module-oembed media-embed">'
            f'<iframe src="{html.escape(src, quote=True)}" '
            f'title="{html.escape(title, quote=True)}" loading="lazy" '
            'referrerpolicy="strict-origin-when-cross-origin" '
            'allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share" '
            'allowfullscreen></iframe></div>'
        )

    return OEMBED_MODULE_PATTERN.sub(replace, fragment or ""), restored


class SafeYoutubeIframeParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.count = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "iframe":
            return
        src = next((value for name, value in attrs if name.lower() == "src"), "") or ""
        if re.fullmatch(
            r"https://www\.youtube-nocookie\.com/embed/[A-Za-z0-9_-]{6,20}",
            src,
        ):
            self.count += 1


def count_v2_oembed_modules(fragment: str) -> int:
    parser = OembedDataParser()
    parser.feed(fragment or "")
    parser.close()
    return parser.v2_count


def count_safe_youtube_iframes(fragment: str) -> int:
    parser = SafeYoutubeIframeParser()
    parser.feed(fragment or "")
    parser.close()
    return parser.count


def count_empty_oembed_modules(fragment: str) -> int:
    return len(OEMBED_MODULE_PATTERN.findall(fragment or ""))


def _replace_json_strings(value: Any, replacements: dict[str, str]) -> Any:
    if isinstance(value, dict):
        return {key: _replace_json_strings(item, replacements) for key, item in value.items()}
    if isinstance(value, list):
        return [_replace_json_strings(item, replacements) for item in value]
    if isinstance(value, str):
        absolute = urljoin(WEB_BASE, value)
        return replacements.get(value) or replacements.get(absolute) or replacements.get(source_image_url(absolute)) or value
    return value


class LocalHtmlRewriter(HTMLParser):
    """SmartEditor DOM 구조는 유지하고 위험한 스크립트와 원격 이미지 경로만 바꾼다."""

    VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}

    def __init__(self, image_paths: dict[str, str], post_paths: dict[int, str]) -> None:
        super().__init__(convert_charrefs=False)
        self.image_paths = image_paths
        self.post_paths = post_paths
        self.parts: list[str] = []
        self.script_depth = 0

    def _replace_url(self, value: str, tag: str, attribute: str) -> str:
        if not value or value.startswith(("#", "data:", "mailto:", "tel:", "javascript:")):
            return "#" if value.startswith("javascript:") else value
        absolute = urljoin(WEB_BASE, html.unescape(value))
        if tag == "img" and attribute in {"src", "data-src", "data-lazy-src"}:
            return (
                self.image_paths.get(value)
                or self.image_paths.get(absolute)
                or self.image_paths.get(source_image_url(absolute))
                or absolute
            )
        if tag == "a" and attribute == "href":
            target_id = feed_id_from_url(absolute)
            if target_id is not None and target_id in self.post_paths:
                target = self.post_paths[target_id]
                if target.endswith(".html"):
                    return target
                return f"../{target}/index.html"
            return absolute
        return absolute if value.startswith("/") else value

    def _render_tag(self, tag: str, attrs: list[tuple[str, str | None]], closed: bool) -> None:
        lower_tag = tag.lower()
        if lower_tag == "script":
            self.script_depth += 1
            return
        if self.script_depth:
            return
        rendered: list[str] = []
        for name, value in attrs:
            lower_name = name.lower()
            if lower_name.startswith("on"):
                continue
            if value is None:
                rendered.append(name)
                continue
            if lower_name in {"src", "data-src", "data-lazy-src", "href", "poster"}:
                value = self._replace_url(value, lower_tag, lower_name)
            elif lower_name == "data-linkdata":
                try:
                    decoded = json.loads(html.unescape(value))
                    value = json.dumps(
                        _replace_json_strings(decoded, self.image_paths),
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
                except (json.JSONDecodeError, TypeError):
                    pass
            rendered.append(f'{name}="{html.escape(value, quote=True)}"')
        attributes = f" {' '.join(rendered)}" if rendered else ""
        ending = " />" if closed and lower_tag not in self.VOID_TAGS else ">"
        self.parts.append(f"<{tag}{attributes}{ending}")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._render_tag(tag, attrs, closed=False)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._render_tag(tag, attrs, closed=True)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "script":
            self.script_depth = max(0, self.script_depth - 1)
            return
        if not self.script_depth and tag.lower() not in self.VOID_TAGS:
            self.parts.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        if not self.script_depth:
            self.parts.append(data)

    def handle_entityref(self, name: str) -> None:
        if not self.script_depth:
            self.parts.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        if not self.script_depth:
            self.parts.append(f"&#{name};")

    def handle_comment(self, data: str) -> None:
        if not self.script_depth:
            self.parts.append(f"<!--{data}-->")


def localize_html(fragment: str, image_paths: dict[str, str], post_paths: dict[int, str]) -> str:
    fragment, _ = restore_safe_youtube_embeds(fragment)
    parser = LocalHtmlRewriter(image_paths, post_paths)
    parser.feed(fragment or "")
    parser.close()
    return "".join(parser.parts)


@dataclass
class HttpResult:
    body: bytes
    content_type: str
    final_url: str
    archive_source: str = "live"


class NaverNoticeClient:
    def __init__(self, delay: float = 0.25, timeout: float = 30, retries: int = 3) -> None:
        self.delay = max(0.0, delay)
        self.timeout = timeout
        self.retries = max(1, retries)
        self.user_agent = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) CounterSideNoticeArchiver/1.0"

    def _request(self, url: str, referer: str = "") -> HttpResult:
        headers = {
            "User-Agent": self.user_agent,
            "Accept": "*/*",
            "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.7",
        }
        if referer:
            headers["Referer"] = referer
        last_error: Exception | None = None
        for attempt in range(1, self.retries + 1):
            try:
                with urlopen(Request(url, headers=headers), timeout=self.timeout) as response:
                    body = response.read()
                    result = HttpResult(
                        body=body,
                        content_type=response.headers.get("Content-Type", ""),
                        final_url=response.geturl(),
                    )
                if self.delay:
                    time.sleep(self.delay)
                return result
            except HTTPError as exc:
                last_error = exc
                if 400 <= exc.code < 500 and exc.code not in {408, 429}:
                    break
                if attempt < self.retries:
                    time.sleep(min(2**attempt, 5))
            except (URLError, TimeoutError, OSError) as exc:
                last_error = exc
                if attempt < self.retries:
                    time.sleep(min(2**attempt, 5))
        raise RuntimeError(f"요청 실패: {url} ({last_error})") from last_error

    def get_json(self, url: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if params:
            url = f"{url}?{urlencode(params)}"
        result = self._request(url, referer=f"{WEB_BASE}/lounge/{LOUNGE_ID}")
        return json.loads(result.body.decode("utf-8"))

    def fetch_board_posts(
        self,
        board_id: int,
        max_posts: int | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        items: list[dict[str, Any]] = []
        seen: set[int] = set()
        page = 0
        total_count = 0
        while True:
            payload = self.get_json(
                f"{API_BASE}/community/lounge/{LOUNGE_ID}/feed",
                {
                    "offset": page,
                    "limit": 30,
                    "order": "NEW",
                    "boardId": board_id,
                    "buffFilteringYN": "N",
                },
            )
            content = payload.get("content") or {}
            feeds = content.get("feeds") or []
            total_count = int(content.get("totalCount") or total_count or 0)
            if not feeds:
                break
            for item in feeds:
                feed = item.get("feed") or {}
                feed_id = int(feed.get("feedId") or 0)
                item_board_id = int((item.get("board") or {}).get("boardId") or board_id)
                if not feed_id or feed_id in seen or item_board_id != board_id:
                    continue
                seen.add(feed_id)
                items.append(item)
                if max_posts is not None and len(items) >= max_posts:
                    return items, total_count
            if total_count and len(items) >= total_count:
                break
            page += 1
        return items, total_count

    def fetch_all_notices(self, max_posts: int | None = None) -> tuple[list[dict[str, Any]], int]:
        """기존 단일 공지사항 호출과의 호환성을 유지한다."""
        return self.fetch_board_posts(NOTICE_BOARD_ID, max_posts=max_posts)

    def fetch_detail(self, feed_id: int) -> dict[str, Any]:
        return self.get_json(f"{API_BASE}/community/lounge/{LOUNGE_ID}/feed/{feed_id}")

    def download(self, url: str, referer: str) -> HttpResult:
        try:
            return self._request(url, referer=referer)
        except RuntimeError as live_error:
            try:
                query = urlencode(
                    [
                        ("url", url),
                        ("output", "json"),
                        ("fl", "timestamp,original,mimetype,statuscode"),
                        ("filter", "statuscode:200"),
                        ("collapse", "digest"),
                    ]
                )
                cdx = self._request(
                    f"https://web.archive.org/cdx/search/cdx?{query}",
                    referer=referer,
                )
                rows = json.loads(cdx.body.decode("utf-8"))
                if len(rows) < 2:
                    raise RuntimeError("Internet Archive 보관본 없음")
                timestamp, original, _media_type, _status = rows[-1]
                archived_url = f"https://web.archive.org/web/{timestamp}id_/{original}"
                archived = self._request(archived_url, referer=referer)
                archived.archive_source = "wayback"
                return archived
            except Exception as archive_error:
                raise RuntimeError(
                    f"실시간 원본 및 Internet Archive 요청 실패: {url} "
                    f"(원본: {live_error}; 보관본: {archive_error})"
                ) from archive_error


def _first_existing_numbered_image(image_dir: Path, number: int) -> Path | None:
    matches = sorted(image_dir.glob(f"{number}.*"))
    return matches[0] if matches else None


def _nested_count(payload: dict[str, Any], *paths: tuple[str, ...]) -> int:
    for path in paths:
        value: Any = payload
        for key in path:
            value = value.get(key) if isinstance(value, dict) else None
        if value is not None:
            try:
                return int(value)
            except (TypeError, ValueError):
                pass
    return 0


def missing_image_placeholder(url: str, error: str) -> bytes:
    safe_url = html.escape(url, quote=False)
    safe_error = html.escape(error, quote=False)
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="300" viewBox="0 0 1200 300">
<rect width="1200" height="300" fill="#f3f4f7"/>
<rect x="24" y="24" width="1152" height="252" rx="12" fill="#fff" stroke="#d8dbe3" stroke-width="2"/>
<text x="60" y="92" font-family="Arial, sans-serif" font-size="28" font-weight="700" fill="#2d3340">원본 외부 이미지를 복구할 수 없습니다.</text>
<text x="60" y="145" font-family="Arial, sans-serif" font-size="17" fill="#6f7685">원본 URL</text>
<text x="60" y="178" font-family="Arial, sans-serif" font-size="14" fill="#4e57bf">{safe_url}</text>
<text x="60" y="225" font-family="Arial, sans-serif" font-size="14" fill="#8a5260">{safe_error}</text>
</svg>
"""
    return svg.encode("utf-8")


def build_metadata(
    list_item: dict[str, Any],
    detail_payload: dict[str, Any],
    folder: str,
    images: list[dict[str, Any]],
    source_body: str,
    localized_body: str,
) -> dict[str, Any]:
    detail = detail_payload.get("content") or {}
    list_feed = list_item.get("feed") or {}
    feed = detail.get("feed") or list_feed
    user = detail.get("user") or list_item.get("user") or {}
    board = detail.get("board") or list_item.get("board") or {}
    comment = detail.get("comment") or list_item.get("comment") or {}
    feed_id = int(feed.get("feedId") or list_feed.get("feedId"))
    return {
        "feed_id": feed_id,
        "title": normalize_display_text(
            feed.get("title") or list_feed.get("title") or feed_id
        ),
        "folder": folder,
        "board_id": int(board.get("boardId") or NOTICE_BOARD_ID),
        "board_name": str(board.get("boardName") or "공지사항"),
        "author": str(user.get("nickname") or ""),
        "created_at": format_naver_datetime(feed.get("createdDate")),
        "updated_at": format_naver_datetime(feed.get("updatedDate")),
        "read_count": _nested_count(detail, ("readCount",), ("feed", "readCount")),
        "comment_count": _nested_count(comment, ("totalCount",), ("commentCount",)),
        "buff_count": _nested_count(detail, ("buff", "buffCount"), ("feed", "buff")),
        "nerf_count": _nested_count(detail, ("buff", "nerfCount"), ("feed", "nerf")),
        "is_pinned": bool(feed.get("pinned") or list_feed.get("pinned")),
        "source_url": f"{WEB_BASE}/lounge/{LOUNGE_ID}/board/detail/{feed_id}",
        "local_url": f"posts/{folder}/index.html",
        "images": images,
        "image_count": len(images),
        "source_body_sha256": sha256_bytes(source_body.encode("utf-8")),
        "localized_body_sha256": sha256_bytes(localized_body.encode("utf-8")),
    }


def download_post_images(
    client: NaverNoticeClient,
    fragment: str,
    post_dir: Path,
    source_url: str,
    overwrite: bool,
    workers: int = 1,
) -> tuple[list[dict[str, Any]], dict[str, str], list[dict[str, str]]]:
    image_dir = post_dir / "images"
    image_dir.mkdir(parents=True, exist_ok=True)
    records: list[dict[str, Any]] = []
    replacements: dict[str, str] = {}
    failures: list[dict[str, str]] = []
    sources = list(enumerate(extract_image_urls(fragment), start=1))

    def process(source: tuple[int, str]) -> tuple[dict[str, Any], str, str | None]:
        number, url = source
        existing = _first_existing_numbered_image(image_dir, number)
        try:
            if existing is not None and not overwrite:
                path = existing
                body_size = path.stat().st_size
                digest = sha256_file(path)
                content_type = ""
                archive_status = "existing"
                archive_source_url = ""
            else:
                result = client.download(url, source_url)
                extension = image_extension(result.final_url, result.content_type)
                path = image_dir / f"{number}{extension}"
                if existing is not None and existing != path:
                    existing.unlink()
                path.write_bytes(result.body)
                body_size = len(result.body)
                digest = sha256_bytes(result.body)
                content_type = result.content_type.split(";", 1)[0]
                archive_status = result.archive_source
                archive_source_url = result.final_url if result.archive_source == "wayback" else ""
            relative = f"images/{path.name}"
            return (
                {
                    "number": number,
                    "source_url": url,
                    "local_path": relative,
                    "bytes": body_size,
                    "sha256": digest,
                    "content_type": content_type,
                    "archival_status": archive_status,
                    "archive_source_url": archive_source_url,
                },
                url,
                None,
            )
        except Exception as exc:  # 한 이미지 실패가 전체 원문 저장을 막지 않도록 기록한다.
            error = str(exc)
            body = missing_image_placeholder(url, error)
            path = image_dir / f"{number}.svg"
            if existing is not None and existing != path:
                existing.unlink()
            path.write_bytes(body)
            relative = f"images/{path.name}"
            return (
                {
                    "number": number,
                    "source_url": url,
                    "local_path": relative,
                    "bytes": len(body),
                    "sha256": sha256_bytes(body),
                    "content_type": "image/svg+xml",
                    "archival_status": "placeholder",
                    "archive_source_url": "",
                    "error": error,
                },
                url,
                error,
            )

    if workers > 1 and len(sources) > 1:
        with ThreadPoolExecutor(max_workers=workers) as executor:
            results = list(executor.map(process, sources))
    else:
        results = [process(source) for source in sources]
    for record, url, error in results:
        records.append(record)
        replacements[url] = record["local_path"]
        if error:
            failures.append({"source_url": url, "error": error})
    return records, replacements, failures


def render_post_page(metadata: dict[str, Any], body: str, collected_at: Any = "") -> str:
    title = html.escape(metadata["title"])
    author = html.escape(metadata["author"] or "공식 라운지")
    date = html.escape(format_display_date(metadata["created_at"]))
    board = html.escape(metadata["board_name"])
    original = html.escape(metadata["source_url"], quote=True)
    archive_footer = render_archive_footer(collected_at)
    return f"""<!doctype html>
<html lang="ko">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{title} - 카운터사이드 공지사항</title>
  <link rel="icon" type="image/png" href="../../assets/lounge-icon.png">
  <link rel="stylesheet" href="../../assets/archive.css">
</head>
<body>
  <header class="site-header"><div class="site-header__inner"><a href="../../index.html">COUNTERSIDE</a><span>공지사항 아카이브</span></div></header>
  <main class="page-shell">
    <nav class="breadcrumb"><a href="../../index.html">공지사항 목록</a><span>›</span><span>{board}</span></nav>
    <article class="post-card">
      <header class="post-header">
        <a class="post-category" href="../../index.html">{board}<span class="post-category__arrow" aria-hidden="true">&gt;</span></a>
        <h1>{title}</h1>
        <div class="post-meta"><span>{author}</span><span>{date}</span></div>
      </header>
      <section class="notice-content">{body}</section>
      <footer class="post-footer"><a href="{original}" target="_blank" rel="noopener noreferrer">네이버 라운지 원문 열기</a></footer>
    </article>
  </main>
  {archive_footer}
</body>
</html>
"""


def render_grouped_post_page(
    metadata: dict[str, Any],
    body: str,
    collected_at: Any = "",
) -> str:
    title = html.escape(metadata["title"])
    author = html.escape(metadata["author"] or "공식 라운지")
    date = html.escape(format_display_date(metadata["created_at"]))
    board = html.escape(metadata["board_name"])
    original = html.escape(metadata["source_url"], quote=True)
    shortcut_links = render_board_shortcut_links("../../../", str(metadata["board_name"]))
    lounge_header = render_lounge_header(shortcut_links, "../../../../")
    archive_footer = render_archive_footer(collected_at)
    return f"""<!doctype html>
<html lang="ko">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{title} - {board}</title>
  <link rel="icon" type="image/png" href="../../../../assets/lounge-icon.png">
  <link rel="stylesheet" href="../../../../assets/archive.css">
</head>
<body>
  {lounge_header}
  <main class="page-shell">
    <article class="post-card">
      <header class="post-header">
        <a class="post-category" href="../../index.html">{board}<span class="post-category__arrow" aria-hidden="true">&gt;</span></a>
        <h1>{title}</h1>
        <div class="post-meta"><span>{author}</span><span>{date}</span></div>
      </header>
      <section class="notice-content">{body}</section>
      <footer class="post-footer"><a href="{original}" target="_blank" rel="noopener noreferrer">네이버 라운지 원문 열기</a></footer>
    </article>
  </main>
  {archive_footer}
</body>
</html>
"""


def render_board_controls(search_label: str) -> str:
    """라운지형 정렬 탭과 게시글 검색창을 만든다."""
    label = html.escape(search_label)
    check_icon = (
        '<svg class="sort-tab__check" xmlns="http://www.w3.org/2000/svg" '
        'width="11" height="11" viewBox="0 0 11 11" aria-hidden="true">'
        '<path fill="none" stroke="currentColor" stroke-linecap="round" '
        'stroke-width="2" d="M1.48 6.5l2.141 2.14 5.872-5.87"></path></svg>'
    )
    return f"""<div class="board-controls">
        <div class="sort-tabs" role="tablist" aria-label="게시글 정렬">
          <button class="sort-tab" type="button" role="tab" data-sort="oldest" aria-selected="false">{check_icon}날짜순</button>
          <button class="sort-tab is-active" type="button" role="tab" data-sort="latest" aria-selected="true">{check_icon}최신순</button>
        </div>
        <form id="notice-search-form" class="board-search" role="search">
          <label class="sr-only" for="notice-search">{label}</label>
          <div class="board-search__field">
            <input id="notice-search" type="search" placeholder="게시글 검색" autocomplete="off">
            <button class="board-search__button" type="submit" aria-label="검색하기">
              <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="10.5" cy="10.5" r="6.5"></circle><path d="m15.5 15.5 5 5"></path></svg>
            </button>
          </div>
        </form>
      </div>"""


def render_index(posts: list[dict[str, Any]], collected_at: str, expected_count: int) -> str:
    rows: list[str] = []
    for post in posts:
        title = html.escape(post["title"])
        author = html.escape(post["author"] or "공식 라운지")
        url = html.escape(post["local_url"], quote=True)
        created = html.escape(format_display_date(post["created_at"]))
        created_at = html.escape(str(post["created_at"]), quote=True)
        search_text = html.escape(f"{post['title']} {post['author']} {post['feed_id']}", quote=True)
        rows.append(
            f'<li class="notice-row" data-search="{search_text}" data-created-at="{created_at}" data-feed-id="{post["feed_id"]}">'
            f'<a class="notice-row__title" href="{url}"><span>{title}</span></a>'
            f'<span class="notice-row__author">{author}</span>'
            f'<time>{created}</time></li>'
        )
    rows_html = "\n        ".join(rows)
    controls = render_board_controls("공지 검색")
    archive_footer = render_archive_footer(collected_at)
    return f"""<!doctype html>
<html lang="ko">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>카운터사이드 공지사항 아카이브</title>
  <link rel="icon" type="image/png" href="assets/lounge-icon.png">
  <link rel="stylesheet" href="assets/archive.css">
  <script src="assets/archive.js" defer></script>
</head>
<body>
  <header class="hero"><div class="hero__inner"><p class="eyebrow">COUNTERSIDE OFFICIAL LOUNGE</p><h1>공지사항</h1><p>네이버 게임 라운지 공지사항의 정적 HTML 아카이브</p></div></header>
  <main class="board-shell">
    <section class="board-card">
      {controls}
      <div class="notice-head"><span>제목</span><span>작성자</span><span>작성일</span></div>
      <ul id="notice-list" class="notice-list">{rows_html}</ul>
      <p id="empty-message" class="empty-message" hidden>검색 결과가 없습니다.</p>
    </section>
  </main>
  {archive_footer}
</body>
</html>
"""


def render_board_shortcut_links(href_prefix: str, active_board_name: str = "") -> str:
    """게시판·게시글 상단에 사용할 게시판 바로가기 목록을 만든다."""
    group_start_ids = {
        int(group["boards"][0]["board_id"])
        for group in NAV_BOARD_GROUPS[1:]
        if group["boards"]
    }
    shortcut_items: list[str] = []
    for target in NAV_TARGET_BOARDS:
        target_name = str(target["board_name"])
        target_folder = sanitize_folder_name(target_name, str(target["board_id"]))
        href = html.escape(f"{href_prefix}{target_folder}/index.html", quote=True)
        classes: list[str] = []
        if int(target["board_id"]) in group_start_ids:
            classes.append("is-group-start")
        if target_name == active_board_name:
            classes.append("is-active")
        class_attr = ' class="' + " ".join(classes) + '"' if classes else ""
        current = ' aria-current="page"' if target_name == active_board_name else ""
        shortcut_items.append(
            f'<a href="{href}"{class_attr}{current}>{html.escape(target_name)}</a>'
        )
    return "".join(shortcut_items)


def render_lounge_header(shortcut_links: str, asset_prefix: str = "") -> str:
    """메인 및 게시판 목록에서 공통으로 사용하는 라운지 상단 영역을 만든다."""
    icon_src = html.escape(f"{asset_prefix}assets/lounge-icon.png", quote=True)
    home_href = html.escape(f"{asset_prefix}index.html", quote=True)
    return f"""<header id="lnb" class="lounge-lnb">
    <div class="lounge-lnb__cover">
      <div class="lounge-lnb__inner">
        <a class="lounge-identity" href="{home_href}" aria-label="{ARCHIVE_DISPLAY_TITLE} 메인">
          <img class="lounge-identity__icon" src="{icon_src}" alt="">
          <div class="lounge-identity__data">
            <h1>{ARCHIVE_DISPLAY_TITLE}</h1>
          </div>
        </a>
        <a class="lounge-supporter-card" href="https://game.naver.com/lounge/COUNTERSIDE/board" target="_blank" rel="noopener noreferrer" aria-label="카운터사이드 공식 라운지 바로가기">
          <div class="lounge-supporter-card__image-area">
            <img class="lounge-supporter-card__image" src="{icon_src}" alt="카운터사이드 공식 라운지">
          </div>
          <div class="lounge-supporter-card__info">
            <p class="lounge-supporter-card__message">공식 라운지 바로가기</p>
          </div>
        </a>
      </div>
    </div>
  </header>
  <nav class="lounge-tabs" aria-label="라운지 메뉴">
    <div class="lounge-tabs__inner">
      {shortcut_links}
    </div>
  </nav>"""


def render_board_page(
    board: dict[str, Any],
    posts: list[dict[str, Any]],
    collected_at: str,
    expected_count: int,
) -> str:
    rows: list[str] = []
    for post in posts:
        title = html.escape(post["title"])
        author = html.escape(post["author"] or "공식 라운지")
        href = html.escape(f"posts/{post['folder']}/index.html", quote=True)
        created = html.escape(format_display_date(post["created_at"]))
        created_at = html.escape(str(post["created_at"]), quote=True)
        search_text = html.escape(f"{post['title']} {post['author']} {post['feed_id']}", quote=True)
        rows.append(
            f'<li class="notice-row" data-search="{search_text}" data-created-at="{created_at}" data-feed-id="{post["feed_id"]}">'
            f'<a class="notice-row__title" href="{href}"><span>{title}</span></a>'
            f'<span class="notice-row__author">{author}</span>'
            f'<time>{created}</time></li>'
        )
    rows_html = "\n        ".join(rows)
    board_name = html.escape(board["board_name"])
    controls = render_board_controls("게시글 검색")
    archive_footer = render_archive_footer(collected_at)
    shortcut_links = render_board_shortcut_links("../", str(board["board_name"]))
    lounge_header = render_lounge_header(shortcut_links, "../../")
    return f"""<!doctype html>
<html lang="ko">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{board_name} - {ARCHIVE_DISPLAY_TITLE}</title>
  <link rel="icon" type="image/png" href="../../assets/lounge-icon.png">
  <link rel="stylesheet" href="../../assets/archive.css">
  <script src="../../assets/archive.js" defer></script>
</head>
<body>
  {lounge_header}
  <main class="board-shell">
    <section class="board-card">
      {controls}
      <div class="notice-head"><span>제목</span><span>작성자</span><span>작성일</span></div>
      <ul id="notice-list" class="notice-list">{rows_html}</ul>
      <p id="empty-message" class="empty-message" hidden>검색 결과가 없습니다.</p>
    </section>
  </main>
  {archive_footer}
</body>
</html>
"""


def render_archive_home(
    groups: list[dict[str, Any]],
    collected_at: str,
    archived_count: int,
    expected_count: int,
) -> str:
    sections: list[str] = []
    for group in groups:
        cards: list[str] = []
        for board in group["boards"]:
            name = html.escape(board["board_name"])
            href = html.escape(board["local_url"], quote=True)
            cards.append(
                f'<a class="board-tile" href="{href}" data-board-id="{board["board_id"]}">'
                f'<span class="board-tile__name">{name}</span>'
                f'<span class="board-tile__count">{board["archived_count"]:,}개 게시글</span>'
                '<span class="board-tile__arrow">›</span></a>'
            )
        sections.append(
            f'<section class="board-group"><h2>{html.escape(group["group_name"])}</h2>'
            f'<div class="board-grid">{"".join(cards)}</div></section>'
        )
    shortcut_items: list[str] = []
    for group_index, group in enumerate(groups):
        for board_index, board in enumerate(group["boards"]):
            href = html.escape(board["local_url"], quote=True)
            class_attr = ' class="is-group-start"' if group_index > 0 and board_index == 0 else ""
            shortcut_items.append(
                f'<a href="{href}"{class_attr}>{html.escape(board["board_name"])}</a>'
            )
    shortcut_links = "".join(shortcut_items)
    lounge_header = render_lounge_header(shortcut_links)
    archive_footer = render_archive_footer(collected_at)
    return f"""<!doctype html>
<html lang="ko">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{ARCHIVE_DISPLAY_TITLE}</title>
  <link rel="icon" type="image/png" href="assets/lounge-icon.png">
  <link rel="stylesheet" href="assets/archive.css">
</head>
<body>
  {lounge_header}
  <main class="archive-home">
    {''.join(sections)}
  </main>
  {archive_footer}
</body>
</html>
"""


ARCHIVE_CSS = r""":root {
  color-scheme: light;
  --ink: #1d2433;
  --muted: #7b8290;
  --line: #e7e9ee;
  --surface: #ffffff;
  --canvas: #f3f5f8;
  --brand: #6759e8;
  --lounge-red: #c3272b;
}
* { box-sizing: border-box; }
html { font-family: Pretendard, "Noto Sans KR", "Malgun Gothic", Arial, sans-serif; color: var(--ink); background: var(--canvas); }
body { display: flex; min-height: 100vh; margin: 0; flex-direction: column; }
body > main { flex: 1 0 auto; }
a { color: inherit; text-decoration: none; }
.site-header { height: 64px; color: white; background: #171a24; }
.site-header__inner { width: min(1100px, calc(100% - 32px)); height: 100%; margin: auto; display: flex; align-items: center; gap: 20px; }
.site-header__inner a { font-weight: 800; letter-spacing: .08em; }
.site-header__inner span { color: #b8becb; }
.hero { color: white; background: linear-gradient(120deg, #252142, #6557dc 62%, #8679ee); }
.hero__inner { width: min(1100px, calc(100% - 32px)); margin: auto; padding: 54px 0 48px; }
.hero h1 { margin: 5px 0 8px; font-size: clamp(32px, 5vw, 48px); }
.hero p { margin: 0; color: #e5e2ff; }
.hero .eyebrow { color: #bdb6ff; font-size: 12px; font-weight: 800; letter-spacing: .12em; }
.lounge-lnb { color: #fff; background: #646977; }
.lounge-lnb__cover { position: relative; height: 250px; overflow: hidden; background: #646977 url("lounge-cover.png") center center / 1280px 320px no-repeat; }
.lounge-lnb__cover::before { position: absolute; inset: 0; content: ""; background: linear-gradient(to bottom, transparent 52%, rgba(0, 0, 0, .32)), linear-gradient(to right, #646977 0, transparent 20%, transparent 80%, #646977 100%); pointer-events: none; }
.lounge-lnb__inner { position: relative; width: min(1280px, 100%); height: 100%; margin: auto; padding: 0 18px; }
.lounge-identity { position: absolute; right: 410px; bottom: 25px; left: 18px; display: flex; align-items: center; gap: 24px; }
.lounge-identity__icon { width: 86px; height: 86px; flex: 0 0 auto; border-radius: 16px; box-shadow: 0 6px 20px rgba(0, 0, 0, .1); object-fit: cover; }
.lounge-identity__data h1 { margin: 0; color: #fff; font-size: 30px; line-height: 1.2; }
.lounge-supporter-card { position: absolute; right: 18px; bottom: 25px; display: flex; width: 357px; height: 86px; padding: 16px 23px 16px 20px; align-items: center; border-radius: 12px; color: #fff; background: rgba(0, 0, 0, .8); box-shadow: 0 4px 10px rgba(0, 0, 0, .3); text-decoration: none; transition: background-color .15s ease; }
.lounge-supporter-card:hover { background: rgba(0, 0, 0, .9); }
.lounge-supporter-card__image-area { position: relative; width: 54px; height: 54px; margin-right: 18px; flex: 0 0 auto; }
.lounge-supporter-card__image { display: block; width: 54px; height: 54px; border-radius: 12px; object-fit: cover; }
.lounge-supporter-card__info { min-width: 0; flex: 1 1 auto; }
.lounge-supporter-card__message { margin: 0; overflow: hidden; color: rgba(255, 255, 255, .92); font-size: 18px; font-weight: 700; line-height: 26px; text-overflow: ellipsis; white-space: nowrap; }
.lounge-tabs { position: sticky; z-index: 100; top: 0; height: 50px; background: var(--lounge-red); box-shadow: 0 2px 20px rgba(0, 0, 0, .08); }
.lounge-tabs__inner { display: flex; width: min(1280px, 100%); height: 100%; margin: auto; padding: 0 18px; gap: 30px; align-items: stretch; overflow-x: auto; scrollbar-width: none; }
.lounge-tabs__inner::-webkit-scrollbar { display: none; }
.lounge-tabs a { position: relative; display: flex; flex: 0 0 auto; align-items: center; color: #fff; font-size: 15px; font-weight: 700; white-space: nowrap; }
.lounge-tabs a.is-group-start { margin-left: 18px; }
.lounge-tabs a::after { position: absolute; right: 0; bottom: 0; left: 0; height: 3px; content: ""; background: transparent; }
.lounge-tabs a:hover::after, .lounge-tabs a.is-active::after { background: #fff; }
.board-shell, .page-shell { width: min(1100px, calc(100% - 32px)); margin: 28px auto 64px; }
.archive-home { width: min(1100px, calc(100% - 32px)); margin: 28px auto 64px; }
.board-group { margin-bottom: 34px; }
.board-group h2 { margin: 0 0 14px; font-size: 22px; }
.board-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 12px; }
.board-tile { position: relative; display: flex; flex-direction: column; gap: 8px; min-height: 106px; padding: 22px 48px 22px 22px; border: 1px solid var(--line); border-radius: 12px; background: var(--surface); box-shadow: 0 5px 16px rgba(38, 42, 55, .04); transition: border-color .15s, transform .15s; }
.board-tile:hover { border-color: #aaa2f2; transform: translateY(-2px); }
.board-tile__name { font-size: 17px; font-weight: 750; }
.board-tile__count { color: var(--muted); font-size: 13px; }
.board-tile__arrow { position: absolute; top: 50%; right: 22px; color: var(--brand); font-size: 28px; transform: translateY(-50%); }
.board-card, .post-card { overflow: hidden; border: 1px solid var(--line); border-radius: 14px; background: var(--surface); box-shadow: 0 7px 22px rgba(38, 42, 55, .05); }
.board-controls { display: flex; min-height: 69px; align-items: center; justify-content: space-between; gap: 24px; padding: 14px 24px 15px; box-shadow: inset 0 -1px var(--line); }
.sort-tabs { display: flex; align-items: center; white-space: nowrap; }
.sort-tab { appearance: none; padding: 0 0 1px; border: 0; color: rgba(0, 0, 0, .5); background: transparent; font: inherit; font-size: 15px; line-height: 19px; cursor: pointer; }
.sort-tab + .sort-tab::before { display: inline-block; width: 2px; height: 2px; margin: 0 6px 4px; border-radius: 1px; background: #d8d8d8; content: ""; }
.sort-tab.is-active { color: var(--lounge-red); font-weight: 800; }
.sort-tab__check { display: none; margin-right: 4px; vertical-align: -1px; }
.sort-tab.is-active .sort-tab__check { display: inline-block; }
.board-search { width: 200px; flex: 0 0 auto; }
.board-search__field { position: relative; width: 100%; height: 40px; padding: 11px 44px 0 12px; border: 1px solid rgba(0, 0, 0, .02); border-radius: 6px; background: #e9ebf1; }
.board-search input { width: 100%; height: 17px; padding: 0; border: 0; outline: 0; color: #222; background: transparent; font: inherit; font-size: 14px; line-height: 17px; }
.board-search input::-webkit-search-cancel-button { appearance: none; }
.board-search__button { position: absolute; top: 8px; right: 9px; display: grid; width: 24px; height: 24px; padding: 0; place-items: center; border: 0; color: #62666e; background: transparent; cursor: pointer; }
.board-search__button svg { width: 20px; height: 20px; fill: none; stroke: currentColor; stroke-linecap: round; stroke-width: 2; }
.notice-head, .notice-row { display: grid; grid-template-columns: minmax(0, 1fr) 140px 110px; align-items: center; gap: 16px; }
.notice-head { padding: 12px 24px; color: var(--muted); background: #fafbfc; font-size: 13px; text-align: center; }
.notice-head span:first-child { text-align: left; }
.notice-list { margin: 0; padding: 0; list-style: none; }
.notice-row { min-height: 59px; padding: 10px 24px; border-top: 1px solid var(--line); color: var(--muted); font-size: 14px; text-align: center; }
.notice-row__title { min-width: 0; display: flex; align-items: center; gap: 10px; color: var(--ink); text-align: left; }
.notice-row__title span:last-child { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.notice-row__title:hover { color: var(--brand); }
.empty-message { padding: 18px 24px; color: var(--muted); font-size: 13px; text-align: center; }
.breadcrumb { display: flex; gap: 8px; margin: 0 2px 14px; color: var(--muted); font-size: 14px; }
.breadcrumb a:hover { color: var(--brand); }
.post-header { padding: 34px 40px 28px; border-bottom: 1px solid var(--line); }
.post-category { display: flex; width: fit-content; align-items: center; gap: 6px; margin-bottom: 10px; color: var(--lounge-red); font-size: 14px; font-weight: 700; }
.post-category:hover { text-decoration: underline; text-underline-offset: 3px; }
.post-category__arrow { font-size: 15px; }
.post-header h1 { margin: 0 0 18px; font-size: clamp(24px, 4vw, 34px); line-height: 1.35; word-break: keep-all; }
.post-meta { display: flex; flex-wrap: wrap; gap: 8px 18px; color: var(--muted); font-size: 13px; }
.notice-content { max-width: 900px; min-height: 320px; margin: auto; padding: 42px 40px 64px; line-height: 1.75; overflow-wrap: anywhere; }
.notice-content .se-main-container, .notice-content .se-component, .notice-content .se-section, .notice-content .se-module { max-width: 100%; }
.notice-content .se-component { margin: 0 0 24px; }
.notice-content .se-text p, .notice-content .se-text-paragraph { margin: 0 0 8px; min-height: 1.4em; }
.notice-content img { display: block; max-width: 100%; height: auto; margin: 0 auto; }
.notice-content figure { max-width: 100%; margin: 20px auto; }
.notice-content a { color: #4e57bf; text-decoration: underline; text-underline-offset: 2px; }
.notice-content .se-section-oglink.se-l-large_image, .notice-content .se-module-oglink { width: min(100%, 494px); }
.notice-content .se-section-oglink.se-l-large_image { margin: 0; }
.notice-content .se-module-oglink { overflow: hidden; border-radius: 6px; background: #fff; }
.notice-content .se-oglink-thumbnail { display: block; position: relative; width: 100%; aspect-ratio: 5 / 3; overflow: hidden; background: #f5f6f9; color: inherit; text-decoration: none; }
.notice-content .se-oglink-thumbnail::after { content: ""; position: absolute; inset: 0; border: 1px solid rgba(0, 0, 0, .05); border-radius: 6px 6px 0 0; box-shadow: 0 1px 4px rgba(0, 0, 0, .12); pointer-events: none; }
.notice-content .se-oglink-thumbnail-resource { width: 100%; height: 100%; margin: 0; object-fit: cover; }
.notice-content .se-oglink-info { display: block; width: 100%; min-height: 101px; box-sizing: border-box; padding: 21px 26px 18px; overflow: hidden; border-radius: 0 0 6px 6px; background: #f5f6f9; color: #333; text-decoration: none; }
.notice-content .se-module-oglink > .se-oglink-info:first-child { border-radius: 6px; }
.notice-content .se-oglink-info-container { min-width: 0; }
.notice-content .se-oglink-title, .notice-content .se-oglink-summary, .notice-content .se-oglink-url { display: block; width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.notice-content .se-oglink-title { color: #333; font-size: 16px; font-weight: 600; line-height: 19px; }
.notice-content .se-oglink-summary { margin: 4px 0 0; color: #222; font-size: 14px; line-height: 17px; }
.notice-content .se-oglink-url { margin: 6px 0 0; color: #858894; font-size: 14px; line-height: 16px; }
.notice-content table { max-width: 100%; border-collapse: collapse; }
.notice-content th, .notice-content td { padding: 8px; border: 1px solid #dfe2e8; }
.notice-content iframe, .notice-content video { max-width: 100%; }
.notice-content .media-embed { position: relative; width: min(100%, 900px); aspect-ratio: 16 / 9; margin: 20px auto; overflow: hidden; background: #000; }
.notice-content .media-embed iframe { width: 100%; height: 100%; border: 0; }
.post-footer { padding: 20px 40px; border-top: 1px solid var(--line); text-align: right; }
.post-footer a { color: var(--brand); font-weight: 700; }
.archive-footer { flex: 0 0 auto; border-top: 1px solid var(--line); color: var(--muted); background: var(--surface); font-size: 13px; line-height: 1.7; }
.archive-footer__inner { width: min(1100px, calc(100% - 32px)); margin: auto; padding: 24px 0 30px; }
.archive-footer__meta { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 18px; margin: 0 0 12px; }
.archive-footer__repo { color: var(--lounge-red); font-weight: 700; }
.archive-footer__repo:hover { text-decoration: underline; text-underline-offset: 3px; }
.archive-footer__notice { margin: 2px 0; }
.sr-only { position: absolute; width: 1px; height: 1px; padding: 0; overflow: hidden; clip: rect(0,0,0,0); white-space: nowrap; border: 0; }
[hidden] { display: none !important; }
@media (max-width: 720px) {
  .lounge-lnb__cover { background-size: auto 250px; }
  .lounge-identity__data h1 { font-size: 28px; }
  .lounge-tabs__inner { gap: 26px; }
  .board-controls { align-items: stretch; flex-direction: column; gap: 14px; }
  .board-search { width: 100%; }
  .notice-head { display: none; }
  .notice-row { grid-template-columns: minmax(0, 1fr) auto; gap: 6px 12px; padding: 14px 18px; text-align: left; }
  .notice-row__title { grid-column: 1 / -1; }
  .post-header { padding: 26px 22px 22px; }
  .notice-content { padding: 30px 18px 48px; }
  .post-footer { padding: 18px 22px; }
  .archive-footer__inner { padding: 20px 0 24px; }
}
@media (max-width: 900px) {
  .lounge-identity { right: 18px; }
  .lounge-supporter-card { display: none; }
}
@media (max-width: 480px) {
  .lounge-identity { gap: 16px; }
  .lounge-identity__icon { width: 72px; height: 72px; border-radius: 14px; }
  .lounge-identity__data h1 { font-size: 22px; }
}
"""


ARCHIVE_JS = r"""(() => {
  const input = document.querySelector('#notice-search');
  const form = document.querySelector('#notice-search-form');
  const list = document.querySelector('#notice-list');
  const rows = [...document.querySelectorAll('.notice-row')];
  const sortTabs = [...document.querySelectorAll('.sort-tab')];
  const empty = document.querySelector('#empty-message');
  if (!input || !list) return;

  const originalOrder = new Map(rows.map((row, index) => [row, index]));
  const createdAt = (row) => Date.parse(row.dataset.createdAt || '') || 0;

  const filterRows = () => {
    const query = input.value.trim().toLocaleLowerCase('ko');
    let visible = 0;
    rows.forEach((row) => {
      const match = !query || row.dataset.search.toLocaleLowerCase('ko').includes(query);
      row.hidden = !match;
      if (match) visible += 1;
    });
    empty.hidden = visible !== 0;
  };

  const sortRows = (mode) => {
    const direction = mode === 'oldest' ? 1 : -1;
    rows.sort((left, right) => {
      const dateDifference = createdAt(left) - createdAt(right);
      return (dateDifference * direction) || (originalOrder.get(left) - originalOrder.get(right));
    });
    rows.forEach((row) => list.appendChild(row));
    sortTabs.forEach((tab) => {
      const active = tab.dataset.sort === mode;
      tab.classList.toggle('is-active', active);
      tab.setAttribute('aria-selected', String(active));
    });
  };

  input.addEventListener('input', filterRows);
  form?.addEventListener('submit', (event) => {
    event.preventDefault();
    filterRows();
  });
  sortTabs.forEach((tab) => {
    tab.addEventListener('click', () => sortRows(tab.dataset.sort));
  });
})();
"""


class ResourceParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.images: list[str] = []
        self.external_embeds: list[str] = []
        self.scripts = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name.lower(): value for name, value in attrs if value}
        lower = tag.lower()
        if lower == "img" and values.get("src"):
            self.images.append(values["src"])
        elif lower in {"iframe", "video", "audio", "source"} and values.get("src", "").startswith(("http://", "https://")):
            self.external_embeds.append(values["src"])
        elif lower == "script":
            self.scripts += 1


class StructureParser(HTMLParser):
    """스크립트를 제외한 태그와 CSS 클래스 순서를 비교하기 위한 파서."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.signatures: list[tuple[str, tuple[str, ...]]] = []
        self.script_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower == "script":
            self.script_depth += 1
            return
        if self.script_depth:
            return
        class_value = next((value for name, value in attrs if name.lower() == "class"), "") or ""
        self.signatures.append((lower, tuple(class_value.split())))

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "script":
            self.script_depth = max(0, self.script_depth - 1)


class LinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.hrefs: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "a":
            return
        for name, value in attrs:
            if name.lower() == "href" and value:
                self.hrefs.add(value)


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _ensure_shared_image(source: Path, shared_dir: Path, digest: str) -> Path:
    """해시별 공용 이미지를 하나만 두고 기존 파일은 검증 전까지 보존한다."""
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError(f"올바르지 않은 SHA-256: {digest}")
    if not source.is_file():
        raise FileNotFoundError(source)
    if sha256_file(source) != digest:
        raise ValueError(f"메타데이터와 파일 해시가 다릅니다: {source}")

    shared_dir.mkdir(parents=True, exist_ok=True)
    existing = sorted(path for path in shared_dir.glob(f"{digest}.*") if path.is_file())
    if len(existing) > 1:
        raise ValueError(f"같은 해시의 공용 파일이 여러 개입니다: {digest}")
    if existing:
        target = existing[0]
        if sha256_file(target) != digest:
            raise ValueError(f"공용 파일 해시가 파일명과 다릅니다: {target}")
        return target

    suffix = source.suffix.lower() or ".bin"
    if suffix == ".jpeg":
        suffix = ".jpg"
    target = shared_dir / f"{digest}{suffix}"
    try:
        os.link(source, target)
    except OSError:
        shutil.copy2(source, target)
    if sha256_file(target) != digest:
        target.unlink(missing_ok=True)
        raise ValueError(f"공용 파일 복사 검증에 실패했습니다: {target}")
    return target


def deduplicate_archive_images(
    output_dir: Path,
    collected_at: Any = "",
) -> dict[str, Any]:
    """게시글별 이미지를 assets/images의 SHA-256 공용 파일로 통합한다."""
    output_dir = output_dir.resolve()
    if not collected_at:
        posts_payload_path = output_dir / "data" / "posts.json"
        if posts_payload_path.is_file():
            posts_payload = json.loads(posts_payload_path.read_text(encoding="utf-8"))
            collected_at = posts_payload.get("collected_at") or ""
    posts_path = output_dir / "data" / "posts.json"
    if not posts_path.is_file():
        raise FileNotFoundError(f"data/posts.json이 없습니다: {output_dir}")

    payload = json.loads(posts_path.read_text(encoding="utf-8"))
    posts = payload.get("posts") or []
    shared_dir = output_dir / "assets" / "images"
    shared_dir.mkdir(parents=True, exist_ok=True)
    global_urls = {int(post["feed_id"]): str(post["local_url"]) for post in posts}
    prepared: list[dict[str, Any]] = []
    shared_records: dict[str, dict[str, Any]] = {}
    reference_bytes = 0

    for post in posts:
        feed_id = int(post["feed_id"])
        post_dir = (output_dir / Path(post["local_url"]).parent).resolve()
        if not _is_within(post_dir, output_dir):
            raise ValueError(f"{feed_id}: 게시글 경로가 아카이브 밖입니다: {post_dir}")
        metadata_path = post_dir / "metadata.json"
        source_body_path = post_dir / "source_body.html"
        if not metadata_path.is_file() or not source_body_path.is_file():
            raise FileNotFoundError(f"{feed_id}: 공용 이미지 변환에 필요한 파일이 없습니다.")
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        if int(metadata.get("feed_id") or 0) != feed_id:
            raise ValueError(f"{feed_id}: metadata.json의 글 번호가 다릅니다.")

        image_paths: dict[str, str] = {}
        for record in metadata.get("images") or []:
            digest = str(record.get("sha256") or "").lower()
            source = (post_dir / Path(record["local_path"])).resolve()
            if not _is_within(source, output_dir):
                raise ValueError(f"{feed_id}: 이미지 경로가 아카이브 밖입니다: {record['local_path']}")
            target = _ensure_shared_image(source, shared_dir, digest)
            relative = Path(os.path.relpath(target, post_dir)).as_posix()
            record["local_path"] = relative
            image_paths[str(record["source_url"])] = relative
            size = int(record.get("bytes") or source.stat().st_size)
            reference_bytes += size
            shared = shared_records.setdefault(
                digest,
                {
                    "sha256": digest,
                    "local_path": target.relative_to(output_dir).as_posix(),
                    "bytes": target.stat().st_size,
                    "reference_count": 0,
                },
            )
            shared["reference_count"] += 1

        source_body = source_body_path.read_text(encoding="utf-8")
        current_dir = posixpath.dirname(str(post["local_url"]))
        post_links = {
            target_id: posixpath.relpath(target_url, current_dir)
            for target_id, target_url in global_urls.items()
        }
        localized_body = localize_html(source_body, image_paths, post_links)
        metadata["localized_body_sha256"] = sha256_bytes(localized_body.encode("utf-8"))
        prepared.append(
            {
                "post": post,
                "post_dir": post_dir,
                "metadata": metadata,
                "localized_body": localized_body,
            }
        )

    for item in prepared:
        post = item["post"]
        post_dir = item["post_dir"]
        metadata = item["metadata"]
        localized_body = item["localized_body"]
        text_write(post_dir / "content.html", localized_body)
        renderer = render_grouped_post_page if metadata.get("group_name") else render_post_page
        text_write(
            post_dir / "index.html",
            renderer(metadata, localized_body, collected_at),
        )
        json_dump(post_dir / "metadata.json", metadata)
        post.clear()
        post.update(metadata)

    unique_bytes = sum(int(record["bytes"]) for record in shared_records.values())
    image_storage = {
        "mode": "sha256-shared",
        "directory": "assets/images",
        "reference_count": sum(int(record["reference_count"]) for record in shared_records.values()),
        "unique_image_count": len(shared_records),
        "duplicate_reference_count": sum(int(record["reference_count"]) for record in shared_records.values())
        - len(shared_records),
        "reference_bytes": reference_bytes,
        "unique_bytes": unique_bytes,
        "saved_bytes": reference_bytes - unique_bytes,
    }
    payload["image_storage"] = image_storage
    json_dump(posts_path, payload)

    for group in payload.get("groups") or []:
        for board in group.get("boards") or []:
            board_path = output_dir / "boards" / str(board["folder"]) / "posts.json"
            if not board_path.is_file():
                continue
            board_payload = json.loads(board_path.read_text(encoding="utf-8"))
            board_id = int(board["board_id"])
            board_payload["posts"] = [
                post for post in posts if int(post.get("board_id") or 0) == board_id
            ]
            board_payload["image_storage"] = image_storage
            json_dump(board_path, board_payload)

    image_manifest = {
        "schema_version": 1,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        **image_storage,
        "images": sorted(shared_records.values(), key=lambda record: record["sha256"]),
    }
    json_dump(output_dir / "data" / "images.json", image_manifest)

    manifest_path = output_dir / "manifest.json"
    if manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["image_storage"] = image_storage
        json_dump(manifest_path, manifest)

    shared_root = shared_dir.resolve()
    legacy_files: list[Path] = []
    for candidate in output_dir.rglob("*"):
        if not candidate.is_file() or candidate.parent.name != "images":
            continue
        if _is_within(candidate, shared_root):
            continue
        legacy_files.append(candidate)
    for candidate in legacy_files:
        digest = sha256_file(candidate)
        matches = [path for path in shared_dir.glob(f"{digest}.*") if path.is_file()]
        if len(matches) != 1 or sha256_file(matches[0]) != digest:
            raise ValueError(f"게시글 이미지를 지울 수 없습니다: {candidate}")
        candidate.unlink()
    for directory in sorted(
        {path.parent for path in legacy_files},
        key=lambda path: len(path.parts),
        reverse=True,
    ):
        if directory.is_dir() and not any(directory.iterdir()):
            directory.rmdir()

    return image_storage


def validate_archive(output_dir: Path) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    posts_path = output_dir / "data" / "posts.json"
    if not (output_dir / "index.html").is_file():
        errors.append("루트 index.html이 없습니다.")
    for asset in ("assets/archive.css", "assets/archive.js"):
        if not (output_dir / asset).is_file():
            errors.append(f"공통 파일이 없습니다: {asset}")
    if not posts_path.is_file():
        errors.append("data/posts.json이 없습니다.")
        return {"ok": False, "errors": errors, "warnings": warnings, "checked_posts": 0}
    payload = json.loads(posts_path.read_text(encoding="utf-8"))
    posts = payload.get("posts") or []
    groups = payload.get("groups") or []
    root_links = LinkParser()
    root_index = output_dir / "index.html"
    if root_index.is_file():
        root_links.feed(root_index.read_text(encoding="utf-8"))
        root_links.close()
    board_links: dict[int, LinkParser] = {}
    board_summaries = [board for group in groups for board in group.get("boards") or []]
    for board in board_summaries:
        board_id = int(board["board_id"])
        board_url = str(board["local_url"])
        if board_url not in root_links.hrefs:
            errors.append(f"게시판 {board_id}: 전체 게시판 페이지에서 링크를 찾을 수 없습니다.")
        board_index = output_dir / Path(board_url)
        if not board_index.is_file():
            errors.append(f"게시판 {board_id}: index.html이 없습니다.")
            continue
        parser = LinkParser()
        parser.feed(board_index.read_text(encoding="utf-8"))
        parser.close()
        board_links[board_id] = parser
    feed_ids: set[int] = set()
    external_embeds = 0
    checked_images = 0
    placeholder_images = 0
    wayback_images = 0
    structure_matches = 0
    source_oembeds = 0
    safe_youtube_iframes = 0
    shared_dir = (output_dir / "assets" / "images").resolve()
    referenced_shared_paths: set[Path] = set()
    non_shared_image_references = 0
    non_shared_html_image_references = 0
    verified_image_hashes: dict[Path, str] = {}
    for post in posts:
        feed_id = int(post["feed_id"])
        if feed_id in feed_ids:
            errors.append(f"중복 글 번호: {feed_id}")
        feed_ids.add(feed_id)
        post_dir = output_dir / Path(post["local_url"]).parent
        required = ["index.html", "content.html", "source_body.html", "metadata.json", "source.json"]
        for name in required:
            if not (post_dir / name).is_file():
                errors.append(f"{feed_id}: {name}이 없습니다.")
        content_path = post_dir / "content.html"
        source_body_path = post_dir / "source_body.html"
        index_path = post_dir / "index.html"
        if board_summaries:
            board_id = int(post["board_id"])
            board = next((item for item in board_summaries if int(item["board_id"]) == board_id), None)
            if board is None:
                errors.append(f"{feed_id}: 게시판 {board_id}가 전체 게시판 데이터에 없습니다.")
            elif board_id in board_links:
                relative_post_url = posixpath.relpath(
                    post["local_url"],
                    posixpath.dirname(board["local_url"]),
                )
                if relative_post_url not in board_links[board_id].hrefs:
                    errors.append(f"{feed_id}: 게시판 페이지에서 글 링크를 찾을 수 없습니다.")
        elif post["local_url"] not in root_links.hrefs:
            errors.append(f"{feed_id}: 루트 목록에서 글 링크를 찾을 수 없습니다.")
        if content_path.is_file():
            localized_body = content_path.read_text(encoding="utf-8")
            parser = ResourceParser()
            parser.feed(localized_body)
            parser.close()
            if parser.scripts:
                errors.append(f"{feed_id}: 로컬 본문에 script 태그가 남아 있습니다.")
            for src in parser.images:
                if src.startswith(("http://", "https://")):
                    errors.append(f"{feed_id}: 원격 이미지가 남아 있습니다: {src}")
                else:
                    html_image_path = (post_dir / Path(src)).resolve()
                    if not html_image_path.is_file():
                        errors.append(f"{feed_id}: 이미지 파일이 없습니다: {src}")
                    if not _is_within(html_image_path, shared_dir):
                        non_shared_html_image_references += 1
                        errors.append(f"{feed_id}: 본문이 공용 이미지를 사용하지 않습니다: {src}")
            external_embeds += len(parser.external_embeds)
            if sha256_bytes(localized_body.encode("utf-8")) != post.get("localized_body_sha256"):
                errors.append(f"{feed_id}: 로컬 본문 해시가 다릅니다.")
            if index_path.is_file() and localized_body not in index_path.read_text(encoding="utf-8"):
                errors.append(f"{feed_id}: 완성형 index.html에 본문이 포함되지 않았습니다.")
            if source_body_path.is_file():
                source_body = source_body_path.read_text(encoding="utf-8")
                if sha256_bytes(source_body.encode("utf-8")) != post.get("source_body_sha256"):
                    errors.append(f"{feed_id}: 원문 본문 해시가 다릅니다.")
                source_oembed_count = count_v2_oembed_modules(source_body)
                source_with_embeds, restored_oembed_count = restore_safe_youtube_embeds(source_body)
                output_embed_count = count_safe_youtube_iframes(localized_body)
                empty_oembed_count = count_empty_oembed_modules(localized_body)
                source_oembeds += source_oembed_count
                safe_youtube_iframes += output_embed_count
                if restored_oembed_count != source_oembed_count:
                    errors.append(
                        f"{feed_id}: 원문 v2_oembed {source_oembed_count}개 중 "
                        f"{restored_oembed_count}개만 안전하게 복원할 수 있습니다."
                    )
                if output_embed_count != source_oembed_count:
                    errors.append(
                        f"{feed_id}: 원문 v2_oembed {source_oembed_count}개와 "
                        f"출력 YouTube iframe {output_embed_count}개가 다릅니다."
                    )
                if empty_oembed_count:
                    errors.append(
                        f"{feed_id}: 빈 se-module-oembed가 {empty_oembed_count}개 남아 있습니다."
                    )
                source_structure = StructureParser()
                localized_structure = StructureParser()
                source_structure.feed(source_with_embeds)
                localized_structure.feed(localized_body)
                source_structure.close()
                localized_structure.close()
                if source_structure.signatures != localized_structure.signatures:
                    errors.append(f"{feed_id}: 원문과 로컬 본문의 태그 또는 CSS 클래스 구조가 다릅니다.")
                else:
                    structure_matches += 1
        source_json_path = post_dir / "source.json"
        if source_json_path.is_file():
            try:
                json.loads(source_json_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                errors.append(f"{feed_id}: source.json이 올바른 JSON이 아닙니다.")
        numbers = [int(record["number"]) for record in post.get("images") or []]
        if numbers != list(range(1, len(numbers) + 1)):
            errors.append(f"{feed_id}: 이미지 번호가 1부터 연속적이지 않습니다.")
        for record in post.get("images") or []:
            checked_images += 1
            if record.get("archival_status") == "placeholder":
                placeholder_images += 1
            elif record.get("archival_status") == "wayback":
                wayback_images += 1
            image_path = (post_dir / Path(record["local_path"])).resolve()
            if not image_path.is_file():
                errors.append(f"{feed_id}: 메타데이터의 이미지가 없습니다: {record['local_path']}")
            else:
                actual_digest = verified_image_hashes.get(image_path)
                if actual_digest is None:
                    actual_digest = sha256_file(image_path)
                    verified_image_hashes[image_path] = actual_digest
                if actual_digest != record["sha256"]:
                    errors.append(f"{feed_id}: 이미지 해시가 다릅니다: {record['local_path']}")
            if _is_within(image_path, shared_dir):
                referenced_shared_paths.add(image_path)
            else:
                non_shared_image_references += 1
                errors.append(f"{feed_id}: 공용 이미지 폴더를 사용하지 않습니다: {record['local_path']}")

    shared_files = sorted(path.resolve() for path in shared_dir.glob("*") if path.is_file())
    shared_hashes: dict[str, Path] = {}
    for image_path in shared_files:
        digest = image_path.stem.lower()
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            errors.append(f"공용 이미지 파일명이 SHA-256이 아닙니다: {image_path.name}")
            continue
        if digest in shared_hashes:
            errors.append(f"같은 해시의 공용 이미지가 여러 개입니다: {digest}")
        shared_hashes[digest] = image_path
        actual_digest = verified_image_hashes.get(image_path)
        if actual_digest is None:
            actual_digest = sha256_file(image_path)
            verified_image_hashes[image_path] = actual_digest
        if actual_digest != digest:
            errors.append(f"공용 이미지 해시가 파일명과 다릅니다: {image_path.name}")
    orphan_shared_images = [path for path in shared_files if path not in referenced_shared_paths]
    for image_path in orphan_shared_images:
        errors.append(f"사용하지 않는 공용 이미지가 있습니다: {image_path.name}")

    legacy_post_images = [
        path
        for path in output_dir.rglob("*")
        if path.is_file() and path.parent.name == "images" and not _is_within(path, shared_dir)
    ]
    for image_path in legacy_post_images:
        errors.append(f"게시글 폴더에 기존 이미지가 남아 있습니다: {image_path.relative_to(output_dir)}")

    images_manifest_path = output_dir / "data" / "images.json"
    if not images_manifest_path.is_file():
        errors.append("공용 이미지 메니페스트 data/images.json이 없습니다.")
    else:
        images_manifest = json.loads(images_manifest_path.read_text(encoding="utf-8"))
        if int(images_manifest.get("reference_count") or 0) != checked_images:
            errors.append("공용 이미지 메니페스트의 참조 개수가 다릅니다.")
        if int(images_manifest.get("unique_image_count") or 0) != len(shared_files):
            errors.append("공용 이미지 메니페스트의 고유 파일 개수가 다릅니다.")
    expected = int(payload.get("api_total_count") or len(posts))
    limited = bool(payload.get("max_posts") or payload.get("max_posts_per_board"))
    if not limited and len(posts) != expected:
        errors.append(f"API 전체 글 수({expected})와 저장 글 수({len(posts)})가 다릅니다.")
    if board_summaries:
        for board in board_summaries:
            board_id = int(board["board_id"])
            actual = sum(1 for post in posts if int(post["board_id"]) == board_id)
            archived = int(board["archived_count"])
            if actual != archived:
                errors.append(
                    f"게시판 {board_id}: 게시판 저장 수({archived})와 전체 데이터 수({actual})가 다릅니다."
                )
            if not limited and actual != int(board["api_total_count"]):
                errors.append(
                    f"게시판 {board_id}: API 전체 수({board['api_total_count']})와 저장 수({actual})가 다릅니다."
                )
    if external_embeds:
        warnings.append(f"외부 동영상/오디오 임베드 {external_embeds}개는 인터넷 연결이 필요합니다.")
    if placeholder_images:
        errors.append(
            f"원본 이미지 대신 자리표시자로 저장된 이미지가 {placeholder_images}개 있습니다."
        )
    return {
        "ok": not errors,
        "checked_posts": len(posts),
        "checked_images": checked_images,
        "shared_images": len(shared_files),
        "shared_image_references": checked_images - non_shared_image_references,
        "non_shared_image_references": non_shared_image_references,
        "non_shared_html_image_references": non_shared_html_image_references,
        "orphan_shared_images": len(orphan_shared_images),
        "legacy_post_images": len(legacy_post_images),
        "wayback_images": wayback_images,
        "placeholder_images": placeholder_images,
        "structure_matches": structure_matches,
        "source_oembeds": source_oembeds,
        "safe_youtube_iframes": safe_youtube_iframes,
        "checked_boards": len(board_summaries) if board_summaries else 1,
        "expected_posts": expected,
        "errors": errors,
        "warnings": warnings,
    }


class NoticeArchiver:
    def __init__(self, client: NaverNoticeClient, output_dir: Path, overwrite: bool = False) -> None:
        self.client = client
        self.output_dir = output_dir.resolve()
        self.overwrite = overwrite

    def run(self, max_posts: int | None = None) -> dict[str, Any]:
        started_at = datetime.now().astimezone().isoformat(timespec="seconds")
        print("공지사항 목록을 읽는 중...", flush=True)
        list_items, api_total_count = self.client.fetch_all_notices(max_posts=max_posts)
        folders = build_folder_names(list_items)
        print(f"목록 확인: {len(list_items)}개 (API 전체 {api_total_count}개)", flush=True)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        text_write(self.output_dir / ".nojekyll", "")
        post_folder_map = {feed_id: folder for feed_id, folder in folders.items()}
        posts: list[dict[str, Any]] = []
        failures: list[dict[str, Any]] = []
        warnings: list[dict[str, Any]] = []
        for index, list_item in enumerate(list_items, start=1):
            list_feed = list_item.get("feed") or {}
            feed_id = int(list_feed.get("feedId") or 0)
            folder = folders[feed_id]
            post_dir = self.output_dir / "posts" / folder
            post_dir.mkdir(parents=True, exist_ok=True)
            print(f"[{index}/{len(list_items)}] {list_feed.get('title') or feed_id}", flush=True)
            try:
                detail_payload = self.client.fetch_detail(feed_id)
                detail_feed = (detail_payload.get("content") or {}).get("feed") or {}
                source_body = str(detail_feed.get("contents") or list_feed.get("contents") or "")
                source_url = f"{WEB_BASE}/lounge/{LOUNGE_ID}/board/detail/{feed_id}"
                images, replacements, image_warnings = download_post_images(
                    self.client,
                    source_body,
                    post_dir,
                    source_url,
                    self.overwrite,
                )
                localized_body = localize_html(source_body, replacements, post_folder_map)
                metadata = build_metadata(
                    list_item,
                    detail_payload,
                    folder,
                    images,
                    source_body,
                    localized_body,
                )
                metadata["failed_images"] = []
                metadata["image_warnings"] = image_warnings
                text_write(post_dir / "source_body.html", source_body)
                text_write(post_dir / "content.html", localized_body)
                text_write(post_dir / "index.html", render_post_page(metadata, localized_body))
                json_dump(post_dir / "metadata.json", metadata)
                json_dump(
                    post_dir / "source.json",
                    {"list_item": list_item, "detail_response": detail_payload},
                )
                posts.append(metadata)
                if image_warnings:
                    warnings.append({"feed_id": feed_id, "type": "image", "items": image_warnings})
            except Exception as exc:
                failures.append({"feed_id": feed_id, "type": "post", "error": str(exc)})
                print(f"  실패: {exc}", file=sys.stderr, flush=True)

        collected_at = datetime.now().astimezone().isoformat(timespec="seconds")
        text_write(self.output_dir / "assets" / "archive.css", ARCHIVE_CSS)
        text_write(self.output_dir / "assets" / "archive.js", ARCHIVE_JS)
        copy_ui_assets(self.output_dir)
        posts_payload = {
            "schema_version": 1,
            "crawler_version": CRAWLER_VERSION,
            "lounge_id": LOUNGE_ID,
            "board_id": NOTICE_BOARD_ID,
            "board_name": "공지사항",
            "api_total_count": api_total_count,
            "max_posts": max_posts,
            "collected_at": collected_at,
            "posts": posts,
        }
        json_dump(self.output_dir / "data" / "posts.json", posts_payload)
        text_write(self.output_dir / "index.html", render_index(posts, collected_at, api_total_count))
        manifest = {
            "schema_version": 1,
            "crawler_version": CRAWLER_VERSION,
            "started_at": started_at,
            "completed_at": collected_at,
            "lounge_id": LOUNGE_ID,
            "board_id": NOTICE_BOARD_ID,
            "api_total_count": api_total_count,
            "requested_count": len(list_items),
            "archived_count": len(posts),
            "complete": not failures and len(posts) == len(list_items),
            "media_complete": not warnings,
            "failures": failures,
            "warnings": warnings,
        }
        json_dump(self.output_dir / "manifest.json", manifest)
        image_storage = deduplicate_archive_images(self.output_dir)
        manifest["image_storage"] = image_storage
        json_dump(self.output_dir / "manifest.json", manifest)
        validation = validate_archive(self.output_dir)
        json_dump(self.output_dir / "validation.json", validation)
        return {"manifest": manifest, "validation": validation, "output_dir": str(self.output_dir)}


class OfficialBoardsArchiver:
    """공지사항 및 이벤트 그룹의 공식 게시판 7개를 계층형으로 저장한다."""

    def __init__(
        self,
        client: NaverNoticeClient,
        output_dir: Path,
        overwrite: bool = False,
        resume: bool = False,
        workers: int = 1,
    ) -> None:
        self.client = client
        self.output_dir = output_dir.resolve()
        self.overwrite = overwrite
        self.resume = resume
        self.workers = max(1, workers)

    @staticmethod
    def _load_completed_post(post_dir: Path, feed_id: int) -> dict[str, Any] | None:
        required = ("index.html", "content.html", "source_body.html", "metadata.json", "source.json")
        if any(not (post_dir / name).is_file() for name in required):
            return None
        try:
            metadata = json.loads((post_dir / "metadata.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if int(metadata.get("feed_id") or 0) != feed_id or metadata.get("failed_images"):
            return None
        for image in metadata.get("images") or []:
            if not (post_dir / Path(image["local_path"])).is_file():
                return None
        return metadata

    def run(self, max_posts_per_board: int | None = None) -> dict[str, Any]:
        started_at = datetime.now().astimezone().isoformat(timespec="seconds")
        self.output_dir.mkdir(parents=True, exist_ok=True)
        text_write(self.output_dir / ".nojekyll", "")
        board_jobs: list[dict[str, Any]] = []
        expected_total = 0
        requested_total = 0

        print("대상 게시판 목록을 읽는 중...", flush=True)
        for group in BOARD_GROUPS:
            for board in group["boards"]:
                board_id = int(board["board_id"])
                board_name = str(board["board_name"])
                items, api_total = self.client.fetch_board_posts(
                    board_id,
                    max_posts=max_posts_per_board,
                )
                board_folder = sanitize_folder_name(board_name, str(board_id))
                folders = build_folder_names(items)
                expected_total += api_total
                requested_total += len(items)
                board_jobs.append(
                    {
                        "group_name": group["name"],
                        "board_id": board_id,
                        "board_name": board_name,
                        "board_folder": board_folder,
                        "api_total_count": api_total,
                        "items": items,
                        "folders": folders,
                    }
                )
                print(f"  {group['name']} > {board_name}: {len(items)}개 (API 전체 {api_total}개)", flush=True)

        global_urls: dict[int, str] = {}
        for job in board_jobs:
            for item in job["items"]:
                feed_id = int((item.get("feed") or {}).get("feedId") or 0)
                post_folder = job["folders"][feed_id]
                global_urls[feed_id] = (
                    f"boards/{job['board_folder']}/posts/{post_folder}/index.html"
                )

        all_posts: list[dict[str, Any]] = []
        board_summaries: list[dict[str, Any]] = []
        failures: list[dict[str, Any]] = []
        warnings: list[dict[str, Any]] = []
        global_index = 0
        for job in board_jobs:
            board_posts: list[dict[str, Any]] = []
            item_count = len(job["items"])
            print(f"\n[{job['group_name']} > {job['board_name']}] 수집 시작", flush=True)
            for board_index, list_item in enumerate(job["items"], start=1):
                global_index += 1
                list_feed = list_item.get("feed") or {}
                feed_id = int(list_feed.get("feedId") or 0)
                folder = job["folders"][feed_id]
                local_url = global_urls[feed_id]
                post_dir = self.output_dir / Path(local_url).parent
                post_dir.mkdir(parents=True, exist_ok=True)
                print(
                    f"[{global_index}/{requested_total}] "
                    f"[{board_index}/{item_count}] {list_feed.get('title') or feed_id}",
                    flush=True,
                )
                if self.resume:
                    completed = self._load_completed_post(post_dir, feed_id)
                    if completed is not None:
                        board_posts.append(completed)
                        all_posts.append(completed)
                        print("  기존 완료 파일 재사용", flush=True)
                        continue
                try:
                    detail_payload = self.client.fetch_detail(feed_id)
                    detail_feed = (detail_payload.get("content") or {}).get("feed") or {}
                    source_body = str(detail_feed.get("contents") or list_feed.get("contents") or "")
                    source_url = f"{WEB_BASE}/lounge/{LOUNGE_ID}/board/detail/{feed_id}"
                    images, replacements, image_warnings = download_post_images(
                        self.client,
                        source_body,
                        post_dir,
                        source_url,
                        self.overwrite,
                        self.workers,
                    )
                    current_dir = posixpath.dirname(local_url)
                    post_links = {
                        target_id: posixpath.relpath(target_url, current_dir)
                        for target_id, target_url in global_urls.items()
                    }
                    localized_body = localize_html(source_body, replacements, post_links)
                    metadata = build_metadata(
                        list_item,
                        detail_payload,
                        folder,
                        images,
                        source_body,
                        localized_body,
                    )
                    metadata.update(
                        {
                            "group_name": job["group_name"],
                            "board_id": job["board_id"],
                            "board_name": job["board_name"],
                            "board_folder": job["board_folder"],
                            "local_url": local_url,
                            "failed_images": [],
                            "image_warnings": image_warnings,
                        }
                    )
                    text_write(post_dir / "source_body.html", source_body)
                    text_write(post_dir / "content.html", localized_body)
                    text_write(
                        post_dir / "index.html",
                        render_grouped_post_page(metadata, localized_body),
                    )
                    json_dump(post_dir / "metadata.json", metadata)
                    json_dump(
                        post_dir / "source.json",
                        {"list_item": list_item, "detail_response": detail_payload},
                    )
                    board_posts.append(metadata)
                    all_posts.append(metadata)
                    if image_warnings:
                        warnings.append(
                            {
                                "board_id": job["board_id"],
                                "feed_id": feed_id,
                                "type": "image",
                                "items": image_warnings,
                            }
                        )
                except Exception as exc:
                    failures.append(
                        {
                            "board_id": job["board_id"],
                            "feed_id": feed_id,
                            "type": "post",
                            "error": str(exc),
                        }
                    )
                    print(f"  실패: {exc}", file=sys.stderr, flush=True)

            board_summary = {
                "group_name": job["group_name"],
                "board_id": job["board_id"],
                "board_name": job["board_name"],
                "folder": job["board_folder"],
                "local_url": f"boards/{job['board_folder']}/index.html",
                "api_total_count": job["api_total_count"],
                "requested_count": len(job["items"]),
                "archived_count": len(board_posts),
            }
            board_dir = self.output_dir / "boards" / job["board_folder"]
            text_write(
                board_dir / "index.html",
                render_board_page(
                    board_summary,
                    board_posts,
                    datetime.now().astimezone().isoformat(timespec="seconds"),
                    job["api_total_count"],
                ),
            )
            json_dump(
                board_dir / "posts.json",
                {
                    "schema_version": 2,
                    **board_summary,
                    "posts": board_posts,
                },
            )
            board_summaries.append(board_summary)

        collected_at = datetime.now().astimezone().isoformat(timespec="seconds")
        grouped_summaries: list[dict[str, Any]] = []
        for group in BOARD_GROUPS:
            grouped_summaries.append(
                {
                    "group_name": group["name"],
                    "boards": [
                        board
                        for board in board_summaries
                        if board["group_name"] == group["name"]
                    ],
                }
            )
        text_write(self.output_dir / "assets" / "archive.css", ARCHIVE_CSS)
        text_write(self.output_dir / "assets" / "archive.js", ARCHIVE_JS)
        copy_ui_assets(self.output_dir)
        text_write(
            self.output_dir / "index.html",
            render_archive_home(
                grouped_summaries,
                collected_at,
                len(all_posts),
                expected_total,
            ),
        )
        posts_payload = {
            "schema_version": 2,
            "crawler_version": CRAWLER_VERSION,
            "lounge_id": LOUNGE_ID,
            "collected_at": collected_at,
            "api_total_count": expected_total,
            "max_posts_per_board": max_posts_per_board,
            "groups": grouped_summaries,
            "posts": all_posts,
        }
        json_dump(self.output_dir / "data" / "posts.json", posts_payload)
        json_dump(
            self.output_dir / "data" / "boards.json",
            {"schema_version": 2, "groups": grouped_summaries},
        )
        manifest = {
            "schema_version": 2,
            "crawler_version": CRAWLER_VERSION,
            "started_at": started_at,
            "completed_at": collected_at,
            "lounge_id": LOUNGE_ID,
            "board_count": len(board_summaries),
            "api_total_count": expected_total,
            "requested_count": requested_total,
            "archived_count": len(all_posts),
            "complete": not failures and len(all_posts) == requested_total,
            "media_complete": not warnings,
            "boards": board_summaries,
            "failures": failures,
            "warnings": warnings,
        }
        json_dump(self.output_dir / "manifest.json", manifest)
        image_storage = deduplicate_archive_images(self.output_dir)
        manifest["image_storage"] = image_storage
        json_dump(self.output_dir / "manifest.json", manifest)
        validation = validate_archive(self.output_dir)
        json_dump(self.output_dir / "validation.json", validation)
        return {"manifest": manifest, "validation": validation, "output_dir": str(self.output_dir)}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="카운터사이드 네이버 게임 라운지의 공식 공지·이벤트 게시판을 정적 HTML로 보존합니다."
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help=f"저장 폴더 (기본값: {DEFAULT_OUTPUT_DIR})",
    )
    parser.add_argument(
        "--max-posts-per-board",
        "--max-posts",
        dest="max_posts_per_board",
        type=int,
        help="각 게시판에서 앞부터 지정한 개수만 저장",
    )
    parser.add_argument("--delay", type=float, default=0.25, help="요청 사이 대기 시간(초)")
    parser.add_argument("--timeout", type=float, default=30, help="요청 제한 시간(초)")
    parser.add_argument("--retries", type=int, default=3, help="요청 실패 시 최대 시도 횟수")
    parser.add_argument("--overwrite", action="store_true", help="이미 받은 이미지도 다시 저장")
    parser.add_argument(
        "--resume",
        action="store_true",
        help="완성된 게시글 폴더를 검증 대상으로 유지하고 네트워크 요청 없이 재사용",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=1,
        help="한 게시글 안에서 동시에 받을 이미지 수 (기본값: 1)",
    )
    parser.add_argument(
        "--validate-only",
        type=Path,
        metavar="ARCHIVE_DIR",
        help="크롤링하지 않고 기존 아카이브의 파일 구조와 이미지를 검사",
    )
    parser.add_argument(
        "--deduplicate-images",
        type=Path,
        metavar="ARCHIVE_DIR",
        help="기존 아카이브의 이미지를 assets/images 공용 폴더로 통합",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    configure_console()
    args = build_parser().parse_args(argv)
    if args.deduplicate_images and args.validate_only:
        raise SystemExit("--deduplicate-images와 --validate-only는 함께 사용할 수 없습니다.")
    if args.deduplicate_images:
        archive_dir = args.deduplicate_images.resolve()
        image_storage = deduplicate_archive_images(archive_dir)
        validation = validate_archive(archive_dir)
        json_dump(archive_dir / "validation.json", validation)
        print(json.dumps({"image_storage": image_storage, "validation": validation}, ensure_ascii=False, indent=2))
        return 0 if validation["ok"] else 1
    if args.validate_only:
        archive_dir = args.validate_only.resolve()
        result = validate_archive(archive_dir)
        json_dump(archive_dir / "validation.json", result)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["ok"] else 1
    if args.max_posts_per_board is not None and args.max_posts_per_board < 1:
        raise SystemExit("--max-posts-per-board는 1 이상이어야 합니다.")
    if args.workers < 1 or args.workers > 8:
        raise SystemExit("--workers는 1~8 사이여야 합니다.")
    client = NaverNoticeClient(delay=args.delay, timeout=args.timeout, retries=args.retries)
    result = OfficialBoardsArchiver(
        client,
        args.output_dir,
        overwrite=args.overwrite,
        resume=args.resume and not args.overwrite,
        workers=args.workers,
    ).run(
        args.max_posts_per_board
    )
    print(f"저장 위치: {result['output_dir']}")
    print(f"저장 완료: {result['manifest']['archived_count']}개")
    validation = result["validation"]
    if validation["warnings"]:
        for warning in validation["warnings"]:
            print(f"주의: {warning}")
    if not validation["ok"]:
        for error in validation["errors"]:
            print(f"검증 실패: {error}", file=sys.stderr)
        return 1
    print("오프라인 아카이브 검증: 통과")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
