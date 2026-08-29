#!/usr/bin/env python3
"""외부 에셋 저장소의 공식 미디어 게시판 정적 페이지를 생성한다."""

from __future__ import annotations

import argparse
from datetime import datetime
import html
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import shutil
from typing import Any
from urllib.parse import parse_qs, quote, urlparse

from naver_notice_archiver import (
    ARCHIVE_CSS,
    MEDIA_BOARD_GROUPS,
    ResourceParser,
    configure_console,
    json_dump,
    localize_html,
    normalize_display_text,
    render_archive_home,
    render_board_page,
    render_grouped_post_page,
    sanitize_folder_name,
    sha256_bytes,
    sha256_file,
    source_image_url,
    text_write,
)


SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
DEFAULT_ARCHIVE_DIR = PROJECT_ROOT / "Notice"
DEFAULT_ASSETS_DIR = PROJECT_ROOT.parent / "CounterSide_Notice_Assets"
DEFAULT_ASSETS_BASE_URL = (
    "https://raw.githubusercontent.com/terabraincs/"
    "CounterSide_Notice_Assets/main"
)
MEDIA_PAGE_BOARDS = (
    {
        "board_id": 23,
        "board_name": "가이드 웹툰",
        "asset_folder": "23-guide-webtoon",
    },
    {
        "board_id": 24,
        "board_name": "공식 웹툰",
        "asset_folder": "24-official-webtoon",
    },
    {
        "board_id": 26,
        "board_name": "공식 미디어 믹스",
        "asset_folder": "26-official-media-mix",
    },
    {
        "board_id": 30,
        "board_name": "일러스트/프로필",
        "asset_folder": "30-illustration-profile",
    },
)
LEGACY_BOARD_FOLDERS = {26: ("공식 미디어믹스",)}
IMAGE_SUFFIXES = {".avif", ".bmp", ".gif", ".jpeg", ".jpg", ".png", ".svg", ".webp"}
OEMBED_MODULE_PATTERN = re.compile(
    r'<div[^>]*class="[^"]*\bse-module-oembed\b[^"]*"[^>]*>\s*</div>',
    re.IGNORECASE,
)


def merge_media_group(
    groups: list[dict[str, Any]],
    updated_boards: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """공식 미디어 그룹을 설정 순서대로 통합한다."""

    group_name = str(MEDIA_BOARD_GROUPS[0]["name"])
    existing_group = next(
        (group for group in groups if group.get("group_name") == group_name),
        {"group_name": group_name, "boards": []},
    )
    by_id = {
        int(board["board_id"]): board
        for board in existing_group.get("boards") or []
    }
    by_id.update({int(board["board_id"]): board for board in updated_boards})
    configured_ids = [
        int(board["board_id"])
        for board in MEDIA_BOARD_GROUPS[0]["boards"]
    ]
    ordered = [by_id[board_id] for board_id in configured_ids if board_id in by_id]
    ordered.extend(
        board for board_id, board in by_id.items() if board_id not in configured_ids
    )
    result = [group for group in groups if group.get("group_name") != group_name]
    result.append({"group_name": group_name, "boards": ordered})
    return result


def _load_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(path)
    return json.loads(path.read_text(encoding="utf-8"))


def _asset_url(base_url: str, relative: str) -> str:
    return f"{base_url.rstrip('/')}/{quote(relative, safe='/')}"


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


class _OembedDataParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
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
        data = payload.get("data") or {}
        video_id = _youtube_id(str(data.get("inputUrl") or ""))
        if not video_id:
            match = re.search(
                r"https?://(?:www\.)?youtube(?:-nocookie)?\.com/embed/([A-Za-z0-9_-]{6,20})",
                str(data.get("html") or ""),
            )
            video_id = match.group(1) if match else ""
        if video_id:
            self.embeds.append((video_id, str(data.get("title") or "YouTube 동영상")))


class LinkCardParser(HTMLParser):
    """SmartEditor oglink 카드의 보이는 구조를 검사한다."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.cards: list[dict[str, Any]] = []
        self._current: dict[str, Any] | None = None
        self._div_depth = 0
        self._text_field: tuple[str, str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        values = {name.lower(): value for name, value in attrs if value is not None}
        classes = set(str(values.get("class") or "").split())
        if self._current is None:
            if lower == "div" and "se-module-oglink" in classes:
                self._current = {
                    "hrefs": [],
                    "thumbnail_sources": [],
                    "title": "",
                    "summary": "",
                    "url": "",
                }
                self._div_depth = 1
            return
        if lower == "div":
            self._div_depth += 1
        if lower == "a" and values.get("href"):
            self._current["hrefs"].append(str(values["href"]))
        if (
            lower == "img"
            and "se-oglink-thumbnail-resource" in classes
            and values.get("src")
        ):
            self._current["thumbnail_sources"].append(str(values["src"]))
        text_class_fields = {
            "se-oglink-title": "title",
            "se-oglink-summary": "summary",
            "se-oglink-url": "url",
        }
        for class_name, field in text_class_fields.items():
            if class_name in classes:
                self._text_field = (lower, field)
                break

    def handle_data(self, data: str) -> None:
        if self._current is not None and self._text_field is not None:
            self._current[self._text_field[1]] += data

    def handle_endtag(self, tag: str) -> None:
        if self._current is None:
            return
        lower = tag.lower()
        if self._text_field is not None and lower == self._text_field[0]:
            self._text_field = None
        if lower != "div":
            return
        self._div_depth -= 1
        if self._div_depth:
            return
        for field in ("title", "summary", "url"):
            self._current[field] = " ".join(self._current[field].split())
        self.cards.append(self._current)
        self._current = None


def parse_link_cards(fragment: str) -> list[dict[str, Any]]:
    parser = LinkCardParser()
    parser.feed(fragment or "")
    parser.close()
    return parser.cards


def _canonical_image_source(value: Any) -> str:
    return source_image_url(html.unescape(str(value or "")))


def _link_thumbnail_is_live(image: dict[str, Any]) -> bool:
    """공식 라운지에서 원본 주소로 표시할 수 있는 링크 썸네일인지 판정한다."""

    if str(image.get("archival_status") or "live").lower() != "live":
        return False
    source = _canonical_image_source(image.get("source_url"))
    resolved_value = image.get("resolved_source_url")
    resolved = _canonical_image_source(resolved_value) if resolved_value else source
    return bool(source) and resolved == source


class _UnavailableLinkThumbnailFilter(HTMLParser):
    """원본을 표시할 수 없는 SmartEditor 링크 썸네일 앵커만 제거한다."""

    def __init__(self, hidden_sources: set[str]) -> None:
        super().__init__(convert_charrefs=False)
        self.hidden_sources = {_canonical_image_source(value) for value in hidden_sources}
        self.parts: list[str] = []
        self._buffer: list[str] | None = None
        self._anchor_depth = 0
        self._drop_buffer = False
        self.removed_count = 0

    def _append(self, value: str) -> None:
        if self._buffer is not None:
            self._buffer.append(value)
        else:
            self.parts.append(value)

    def _inspect_image(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._buffer is None or tag.lower() != "img":
            return
        values = {name.lower(): value for name, value in attrs if value}
        classes = set(str(values.get("class") or "").split())
        source = _canonical_image_source(values.get("src"))
        if "se-oglink-thumbnail-resource" in classes and source in self.hidden_sources:
            self._drop_buffer = True

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        raw = self.get_starttag_text() or f"<{tag}>"
        values = {name.lower(): value for name, value in attrs if value is not None}
        classes = set(str(values.get("class") or "").split())
        if self._buffer is None and tag.lower() == "a" and "se-oglink-thumbnail" in classes:
            self._buffer = [raw]
            self._anchor_depth = 1
            self._drop_buffer = False
            return
        self._append(raw)
        if self._buffer is not None and tag.lower() == "a":
            self._anchor_depth += 1
        self._inspect_image(tag, attrs)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._append(self.get_starttag_text() or f"<{tag} />")
        self._inspect_image(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        self._append(f"</{tag}>")
        if self._buffer is None or tag.lower() != "a":
            return
        self._anchor_depth -= 1
        if self._anchor_depth:
            return
        if self._drop_buffer:
            self.removed_count += 1
        else:
            self.parts.extend(self._buffer)
        self._buffer = None
        self._drop_buffer = False

    def handle_data(self, data: str) -> None:
        self._append(data)

    def handle_entityref(self, name: str) -> None:
        self._append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self._append(f"&#{name};")

    def handle_comment(self, data: str) -> None:
        self._append(f"<!--{data}-->")

    def handle_decl(self, decl: str) -> None:
        self._append(f"<!{decl}>")

    def handle_pi(self, data: str) -> None:
        self._append(f"<?{data}>")

    def result(self) -> str:
        if self._buffer is not None:
            self.parts.extend(self._buffer)
            self._buffer = None
        return "".join(self.parts)


def _remove_unavailable_link_thumbnails(
    fragment: str,
    hidden_sources: set[str],
) -> tuple[str, int]:
    if not hidden_sources:
        return fragment, 0
    parser = _UnavailableLinkThumbnailFilter(hidden_sources)
    parser.feed(fragment or "")
    parser.close()
    return parser.result(), parser.removed_count


def restore_safe_youtube_embeds(fragment: str) -> tuple[str, int]:
    """SmartEditor 데이터에서 YouTube ID만 읽어 안전한 iframe으로 복원한다."""
    parser = _OembedDataParser()
    parser.feed(fragment or "")
    parser.close()
    embeds = iter(parser.embeds)
    restored = 0

    def replace(_match: re.Match[str]) -> str:
        nonlocal restored
        try:
            video_id, title = next(embeds)
        except StopIteration:
            return _match.group(0)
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


def _build_post(
    source: dict[str, Any],
    *,
    board: dict[str, Any],
    base_url: str,
) -> tuple[dict[str, Any], str, str]:
    feed_id = int(source["feed_id"])
    title = normalize_display_text(source.get("title") or feed_id)
    folder = sanitize_folder_name(
        normalize_display_text(source.get("folder") or title),
        str(feed_id),
    )
    board_name = str(board["board_name"])
    board_folder = sanitize_folder_name(board_name, str(board["board_id"]))
    source_body = str(source.get("source_body") or "")
    source_cards = parse_link_cards(source_body)
    link_thumbnail_sources = {
        _canonical_image_source(url)
        for card in source_cards
        for url in card["thumbnail_sources"]
    }
    hidden_link_thumbnail_sources: set[str] = set()
    images: list[dict[str, Any]] = []
    replacements: dict[str, str] = {}
    for number, source_image in enumerate(source.get("images") or [], start=1):
        image = dict(source_image)
        relative = str(image.get("asset_path") or "")
        asset_url = _asset_url(base_url, relative)
        canonical_source = _canonical_image_source(source_image.get("source_url"))
        is_link_thumbnail = canonical_source in link_thumbnail_sources
        link_thumbnail_visible = not is_link_thumbnail or _link_thumbnail_is_live(source_image)
        if is_link_thumbnail and not link_thumbnail_visible:
            hidden_link_thumbnail_sources.add(canonical_source)
        image.update({"number": number, "asset_url": asset_url, "local_path": asset_url})
        images.append(image)
        for key in ("source_url", "resolved_source_url", "archive_source_url"):
            value = str(source_image.get(key) or "")
            if value:
                replacements[value] = asset_url
    body_with_embeds, embed_count = restore_safe_youtube_embeds(source_body)
    body_without_unavailable_thumbnails, hidden_link_thumbnail_count = (
        _remove_unavailable_link_thumbnails(
            body_with_embeds,
            hidden_link_thumbnail_sources,
        )
    )
    body = localize_html(body_without_unavailable_thumbnails, replacements, {})
    body = re.sub(r"[ \t]+(?=\r?$)", "", body, flags=re.MULTILINE)
    link_card_count = len(parse_link_cards(body))
    local_url = f"boards/{board_folder}/posts/{folder}/index.html"
    metadata = {
        "schema_version": 1,
        "source_type": "external-media-repository",
        "group_name": str(MEDIA_BOARD_GROUPS[0]["name"]),
        "board_id": int(board["board_id"]),
        "board_name": board_name,
        "board_folder": board_folder,
        "feed_id": feed_id,
        "folder": folder,
        "local_url": local_url,
        "title": title,
        "author": str(source.get("author") or "공식 라운지"),
        "created_at": source.get("created_at"),
        "updated_at": source.get("updated_at"),
        "source_url": str(source.get("source_url") or ""),
        "content_text": str(source.get("content_text") or ""),
        "images": images,
        "image_count": len(images),
        "external_embed_count": embed_count,
        "link_card_count": link_card_count,
        "source_body_sha256": str(source.get("source_body_sha256") or ""),
        "localized_body_sha256": sha256_bytes(body.encode("utf-8")),
    }
    if hidden_link_thumbnail_count:
        metadata["hidden_link_thumbnail_count"] = hidden_link_thumbnail_count
    return metadata, source_body, body


def _refresh_payload_pages(archive_dir: Path, payload: dict[str, Any]) -> None:
    payload_collected_at = str(
        payload.get("collected_at")
        or payload.get("generated_at")
        or datetime.now().astimezone().isoformat(timespec="seconds")
    )
    for post in payload.get("posts") or []:
        post_dir = archive_dir / Path(str(post["local_url"])).parent
        metadata_path = post_dir / "metadata.json"
        content_path = post_dir / "content.html"
        if metadata_path.is_file() and content_path.is_file():
            metadata = _load_json(metadata_path)
            body = content_path.read_text(encoding="utf-8")
            text_write(
                post_dir / "index.html",
                render_grouped_post_page(metadata, body, payload_collected_at),
            )
    for group in payload.get("groups") or []:
        for board in group.get("boards") or []:
            board_dir = archive_dir / "boards" / str(board["folder"])
            posts_path = board_dir / "posts.json"
            if not posts_path.is_file():
                continue
            board_payload = _load_json(posts_path)
            board_collected_at = str(
                board_payload.get("collected_at")
                or payload_collected_at
            )
            text_write(
                board_dir / "index.html",
                render_board_page(
                    board,
                    list(board_payload.get("posts") or []),
                    board_collected_at,
                    int(board.get("api_total_count") or board.get("archived_count") or 0),
                ),
            )


def _remove_legacy_nested_board(archive_dir: Path, board_name: str, board_folder: str) -> None:
    """슬래시가 게시판 경로로 해석되어 만들어진 이전 출력만 제거한다."""
    legacy_dir = archive_dir / "boards" / Path(board_name)
    current_dir = archive_dir / "boards" / board_folder
    if legacy_dir.resolve() == current_dir.resolve() or not legacy_dir.is_dir():
        return
    shutil.rmtree(legacy_dir)
    parent = legacy_dir.parent
    boards_root = (archive_dir / "boards").resolve()
    while parent.resolve() != boards_root:
        try:
            parent.rmdir()
        except OSError:
            break
        parent = parent.parent


def _remove_verified_generated_dir(path: Path, board_id: int, feed_id: int | None = None) -> None:
    if not path.is_dir():
        return
    metadata_path = path / ("metadata.json" if feed_id is not None else "posts.json")
    if not metadata_path.is_file():
        raise ValueError(f"기존 생성 폴더를 확인할 메타데이터가 없습니다: {path}")
    metadata = _load_json(metadata_path)
    if int(metadata.get("board_id") or 0) != board_id:
        raise ValueError(f"기존 생성 폴더의 게시판 ID가 다릅니다: {path}")
    if feed_id is not None and int(metadata.get("feed_id") or 0) != feed_id:
        raise ValueError(f"기존 생성 폴더의 게시글 ID가 다릅니다: {path}")
    shutil.rmtree(path)


def build_media_pages(
    archive_dir: Path,
    assets_dir: Path,
    base_url: str = DEFAULT_ASSETS_BASE_URL,
) -> dict[str, Any]:
    archive_dir = archive_dir.resolve()
    assets_dir = assets_dir.resolve()
    if not base_url.startswith("https://"):
        raise ValueError("미디어 에셋 기본 URL은 https://로 시작해야 합니다.")
    text_write(archive_dir / "assets" / "archive.css", ARCHIVE_CSS)
    notice_payload = _load_json(archive_dir / "data" / "posts.json")
    _refresh_payload_pages(archive_dir, notice_payload)
    generated_at = datetime.now().astimezone().isoformat(timespec="seconds")
    board_summaries: list[dict[str, Any]] = []
    all_posts: list[dict[str, Any]] = []
    for board in MEDIA_PAGE_BOARDS:
        source_path = assets_dir / "metadata" / str(board["asset_folder"]) / "posts.json"
        source_payload = _load_json(source_path)
        if int(source_payload.get("board_id") or 0) != int(board["board_id"]):
            raise ValueError(f"게시판 ID가 다릅니다: {source_path}")
        source_posts = list(source_payload.get("posts") or [])
        collected_at = str(source_payload.get("updated_at") or generated_at)
        board_name = str(board["board_name"])
        board_folder = sanitize_folder_name(board_name, str(board["board_id"]))
        board_dir = archive_dir / "boards" / board_folder
        _remove_verified_generated_dir(board_dir, int(board["board_id"]))
        board_posts: list[dict[str, Any]] = []
        for source in source_posts:
            metadata, source_body, body = _build_post(source, board=board, base_url=base_url)
            post_dir = archive_dir / Path(metadata["local_url"]).parent
            text_write(post_dir / "source_body.html", source_body)
            text_write(post_dir / "content.html", body)
            text_write(
                post_dir / "index.html",
                render_grouped_post_page(metadata, body, collected_at),
            )
            json_dump(post_dir / "metadata.json", metadata)
            json_dump(post_dir / "source.json", {"metadata_post": source})
            old_folder = str(source.get("folder") or source.get("feed_id"))
            old_post_dir = post_dir.parent / old_folder
            if old_post_dir.resolve() != post_dir.resolve():
                _remove_verified_generated_dir(
                    old_post_dir,
                    int(board["board_id"]),
                    int(source["feed_id"]),
                )
            board_posts.append(metadata)
            all_posts.append(metadata)
        board_summary = {
            "group_name": str(MEDIA_BOARD_GROUPS[0]["name"]),
            "board_id": int(board["board_id"]),
            "board_name": board_name,
            "folder": board_folder,
            "local_url": f"boards/{board_folder}/index.html",
            "api_total_count": int(source_payload.get("api_total_count") or len(board_posts)),
            "requested_count": len(source_posts),
            "archived_count": len(board_posts),
            "source_type": "external-media-repository",
        }
        text_write(
            board_dir / "index.html",
            render_board_page(board_summary, board_posts, collected_at, board_summary["api_total_count"]),
        )
        json_dump(
            board_dir / "posts.json",
            {
                "schema_version": 1,
                **board_summary,
                "collected_at": collected_at,
                "asset_base_url": base_url.rstrip("/"),
                "posts": board_posts,
            },
        )
        _remove_legacy_nested_board(archive_dir, board_name, board_folder)
        for legacy_folder in LEGACY_BOARD_FOLDERS.get(int(board["board_id"]), ()):
            legacy_dir = archive_dir / "boards" / legacy_folder
            if legacy_dir.resolve() != board_dir.resolve():
                _remove_verified_generated_dir(
                    legacy_dir,
                    int(board["board_id"]),
                )
        board_summaries.append(board_summary)

    boards_payload = _load_json(archive_dir / "data" / "boards.json")
    groups = merge_media_group(list(boards_payload.get("groups") or []), board_summaries)
    media_group = next(
        group for group in groups if group.get("group_name") == MEDIA_BOARD_GROUPS[0]["name"]
    )
    json_dump(archive_dir / "data" / "boards.json", {"schema_version": 3, "groups": groups})
    media_payload = {
        "schema_version": 1,
        "generated_at": generated_at,
        "source_repository": "terabraincs/CounterSide_Notice_Assets",
        "asset_base_url": base_url.rstrip("/"),
        "groups": [{"group_name": media_group["group_name"], "boards": board_summaries}],
        "posts": all_posts,
    }
    json_dump(archive_dir / "data" / "media.json", media_payload)
    comics_path = archive_dir / "data" / "comics.json"
    comics_path.unlink(missing_ok=True)
    text_write(
        archive_dir / "index.html",
        render_archive_home(
            groups,
            str(notice_payload.get("collected_at") or generated_at),
            len(notice_payload.get("posts") or []) + len(all_posts),
            int(notice_payload.get("api_total_count") or 0) + len(all_posts),
        ),
    )
    manifest_path = archive_dir / "manifest.json"
    if manifest_path.is_file():
        manifest = _load_json(manifest_path)
        manifest.pop("external_media", None)
        manifest["external_media_assets"] = {
            "group_name": media_group["group_name"],
            "board_count": len(board_summaries),
            "archived_count": len(all_posts),
            "asset_base_url": base_url.rstrip("/"),
        }
        json_dump(manifest_path, manifest)
    validation = validate_media_pages(archive_dir, assets_dir, base_url)
    json_dump(archive_dir / "media-validation.json", validation)
    return {"media_group": media_group, "validation": validation}


def validate_media_pages(
    archive_dir: Path,
    assets_dir: Path,
    base_url: str = DEFAULT_ASSETS_BASE_URL,
) -> dict[str, Any]:
    archive_dir = archive_dir.resolve()
    assets_dir = assets_dir.resolve()
    errors: list[str] = []
    payload_path = archive_dir / "data" / "media.json"
    if not payload_path.is_file():
        return {"ok": False, "checked_posts": 0, "checked_images": 0, "errors": ["data/media.json이 없습니다."]}
    payload = _load_json(payload_path)
    if str(payload.get("asset_base_url") or "").rstrip("/") != base_url.rstrip("/"):
        errors.append("미디어 에셋 기본 URL이 다릅니다.")
    posts = list(payload.get("posts") or [])
    checked_images = 0
    checked_embeds = 0
    checked_link_cards = 0
    verified: dict[Path, str] = {}
    local_image_copies = 0
    for post in posts:
        feed_id = int(post["feed_id"])
        post_dir = archive_dir / Path(str(post["local_url"])).parent
        for name in ("index.html", "content.html", "source_body.html", "metadata.json", "source.json"):
            if not (post_dir / name).is_file():
                errors.append(f"{feed_id}: {name}이 없습니다.")
        if not (post_dir / "metadata.json").is_file() or not (post_dir / "content.html").is_file():
            continue
        metadata = _load_json(post_dir / "metadata.json")
        if any(key.startswith("representative_image") for key in metadata):
            errors.append(f"{feed_id}: 대표 이미지 메타데이터가 남아 있습니다.")
        images = list(metadata.get("images") or [])
        numbers = [int(image.get("number") or 0) for image in images]
        if numbers != list(range(1, len(images) + 1)):
            errors.append(f"{feed_id}: 이미지 번호가 연속적이지 않습니다.")
        source_body_path = post_dir / "source_body.html"
        source_content = (
            source_body_path.read_text(encoding="utf-8")
            if source_body_path.is_file()
            else ""
        )
        source_link_cards = parse_link_cards(source_content)
        source_thumbnail_sources = {
            _canonical_image_source(url)
            for card in source_link_cards
            for url in card["thumbnail_sources"]
        }
        expected_urls: list[str] = []
        expected_thumbnails: dict[str, tuple[str, bool]] = {}
        hidden_thumbnail_urls: set[str] = set()
        validation_replacements: dict[str, str] = {}
        for image in images:
            checked_images += 1
            relative = str(image.get("asset_path") or "")
            expected_url = _asset_url(base_url, relative)
            expected_urls.append(expected_url)
            canonical_source = _canonical_image_source(image.get("source_url"))
            is_link_thumbnail = canonical_source in source_thumbnail_sources
            link_thumbnail_visible = not is_link_thumbnail or _link_thumbnail_is_live(image)
            if is_link_thumbnail:
                expected_thumbnails[canonical_source] = (expected_url, link_thumbnail_visible)
                if not link_thumbnail_visible:
                    hidden_thumbnail_urls.add(expected_url)
            for key in ("source_url", "resolved_source_url", "archive_source_url"):
                value = str(image.get(key) or "")
                if value:
                    validation_replacements[value] = expected_url
            if image.get("asset_url") != expected_url or image.get("local_path") != expected_url:
                errors.append(f"{feed_id}: 에셋 URL이 다릅니다: {relative}")
            target = (assets_dir / Path(relative)).resolve()
            try:
                target.relative_to(assets_dir)
            except ValueError:
                errors.append(f"{feed_id}: 에셋 경로가 저장소 밖입니다: {relative}")
                continue
            if not target.is_file():
                errors.append(f"{feed_id}: 에셋 파일이 없습니다: {relative}")
                continue
            actual = verified.get(target)
            if actual is None:
                actual = sha256_file(target)
                verified[target] = actual
            if actual != str(image.get("sha256") or ""):
                errors.append(f"{feed_id}: 에셋 해시가 다릅니다: {relative}")
            if target.stat().st_size != int(image.get("bytes") or -1):
                errors.append(f"{feed_id}: 에셋 크기가 다릅니다: {relative}")
        content = (post_dir / "content.html").read_text(encoding="utf-8")
        parser = ResourceParser()
        parser.feed(content)
        parser.close()
        if parser.scripts:
            errors.append(f"{feed_id}: 배포 본문에 script 태그가 남아 있습니다.")
        expected_source_content, _ = _remove_unavailable_link_thumbnails(
            source_content,
            {
                source
                for source, (_expected_url, visible) in expected_thumbnails.items()
                if not visible
            },
        )
        expected_content = localize_html(expected_source_content, validation_replacements, {})
        expected_parser = ResourceParser()
        expected_parser.feed(expected_content)
        expected_parser.close()
        if parser.images != expected_parser.images:
            errors.append(f"{feed_id}: 본문 이미지의 위치 또는 순서가 원문과 다릅니다.")
        actual_image_urls = set(parser.images)
        allowed_image_urls = set(expected_urls)
        required_image_urls = allowed_image_urls - hidden_thumbnail_urls
        if not required_image_urls.issubset(actual_image_urls) or not actual_image_urls.issubset(
            allowed_image_urls
        ):
            errors.append(f"{feed_id}: 본문 이미지 URL과 메타데이터가 다릅니다.")
        checked_embeds += len(parser.external_embeds)
        if len(parser.external_embeds) != int(metadata.get("external_embed_count") or 0):
            errors.append(f"{feed_id}: 외부 동영상 개수가 다릅니다.")
        if any(not url.startswith("https://www.youtube-nocookie.com/embed/") for url in parser.external_embeds):
            errors.append(f"{feed_id}: 허용되지 않은 외부 임베드가 있습니다.")
        output_link_cards = parse_link_cards(content)
        checked_link_cards += len(output_link_cards)
        if len(output_link_cards) != len(source_link_cards):
            errors.append(f"{feed_id}: 원문과 배포 본문의 링크 카드 개수가 다릅니다.")
        if len(output_link_cards) != int(metadata.get("link_card_count") or 0):
            errors.append(f"{feed_id}: 링크 카드 메타데이터 개수가 다릅니다.")
        hidden_link_thumbnail_count = 0
        for card_number, (source_card, output_card) in enumerate(
            zip(source_link_cards, output_link_cards),
            start=1,
        ):
            hrefs = list(output_card["hrefs"])
            if not hrefs or len(set(hrefs)) != 1:
                errors.append(f"{feed_id}: 링크 카드 {card_number}의 링크가 올바르지 않습니다.")
            if set(hrefs) != set(source_card["hrefs"]):
                errors.append(f"{feed_id}: 링크 카드 {card_number}의 원문 링크가 보존되지 않았습니다.")
            expected_card_thumbnails: list[str] = []
            for source_thumbnail in source_card["thumbnail_sources"]:
                thumbnail = expected_thumbnails.get(_canonical_image_source(source_thumbnail))
                if thumbnail is None:
                    errors.append(
                        f"{feed_id}: 링크 카드 {card_number}의 썸네일 메타데이터가 없습니다."
                    )
                    continue
                expected_url, visible = thumbnail
                if visible:
                    expected_card_thumbnails.append(expected_url)
                else:
                    hidden_link_thumbnail_count += 1
            if output_card["thumbnail_sources"] != expected_card_thumbnails:
                errors.append(f"{feed_id}: 링크 카드 {card_number}의 썸네일 표시가 다릅니다.")
            for field in ("title", "summary", "url"):
                if output_card[field] != source_card[field]:
                    errors.append(
                        f"{feed_id}: 링크 카드 {card_number}의 {field} 텍스트가 보존되지 않았습니다."
                    )
            if not output_card["title"] or not output_card["url"]:
                errors.append(f"{feed_id}: 링크 카드 {card_number}의 제목 또는 주소가 비어 있습니다.")
        if hidden_link_thumbnail_count != int(metadata.get("hidden_link_thumbnail_count") or 0):
            errors.append(f"{feed_id}: 숨긴 링크 썸네일 개수가 다릅니다.")
        if sha256_bytes(content.encode("utf-8")) != metadata.get("localized_body_sha256"):
            errors.append(f"{feed_id}: 배포 본문 해시가 다릅니다.")
        if (post_dir / "index.html").is_file() and content not in (post_dir / "index.html").read_text(encoding="utf-8"):
            errors.append(f"{feed_id}: index.html에 본문이 없습니다.")
        local_image_copies += sum(
            1 for path in post_dir.iterdir() if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES
        )
    root = (archive_dir / "index.html").read_text(encoding="utf-8")
    for board in MEDIA_PAGE_BOARDS:
        board_folder = sanitize_folder_name(str(board["board_name"]), str(board["board_id"]))
        expected_link = f"boards/{board_folder}/index.html"
        if expected_link not in root:
            errors.append(f"메인 페이지에 미디어 게시판 링크가 없습니다: {board['board_name']}")
        board_page = archive_dir / expected_link
        if not board_page.is_file():
            errors.append(f"미디어 게시판 페이지가 없습니다: {expected_link}")
    if local_image_copies:
        errors.append(f"페이지 저장소에 미디어 이미지 복사본이 {local_image_copies}개 있습니다.")
    return {
        "ok": not errors,
        "checked_posts": len(posts),
        "checked_images": checked_images,
        "unique_assets": len(verified),
        "checked_external_embeds": checked_embeds,
        "checked_link_cards": checked_link_cards,
        "local_image_copies": local_image_copies,
        "errors": errors,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="외부 에셋 저장소의 웹툰 포함 공식 미디어 게시판 페이지를 생성합니다."
    )
    parser.add_argument("--archive-dir", type=Path, default=DEFAULT_ARCHIVE_DIR)
    parser.add_argument("--assets-dir", type=Path, default=DEFAULT_ASSETS_DIR)
    parser.add_argument("--assets-base-url", default=DEFAULT_ASSETS_BASE_URL)
    parser.add_argument("--validate-only", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    configure_console()
    args = build_parser().parse_args(argv)
    if args.validate_only:
        result = validate_media_pages(args.archive_dir, args.assets_dir, args.assets_base_url)
    else:
        result = build_media_pages(args.archive_dir, args.assets_dir, args.assets_base_url)["validation"]
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
