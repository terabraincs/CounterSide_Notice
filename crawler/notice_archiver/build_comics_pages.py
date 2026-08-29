#!/usr/bin/env python3
"""기존 CounterSide_Comics 에셋으로 웹툰 정적 게시판을 생성한다."""

from __future__ import annotations

import argparse
from datetime import datetime
import html
from html.parser import HTMLParser
import json
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote

from naver_notice_archiver import (
    ARCHIVE_CSS,
    MEDIA_BOARD_GROUPS,
    ResourceParser,
    build_folder_names,
    configure_console,
    json_dump,
    render_archive_home,
    render_board_page,
    render_grouped_post_page,
    sha256_bytes,
    text_write,
)


SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
DEFAULT_ARCHIVE_DIR = PROJECT_ROOT / "Notice"
DEFAULT_COMICS_DIR = PROJECT_ROOT.parent / "CounterSide_Comics"
DEFAULT_COMICS_BASE_URL = (
    "https://raw.githubusercontent.com/terabraincs/CounterSide_Comics/main"
)
IMAGE_SUFFIXES = {".avif", ".bmp", ".gif", ".jpeg", ".jpg", ".png", ".svg", ".webp"}
COMIC_BOARDS = (
    {
        "board_id": 23,
        "board_name": "가이드 웹툰",
        "metadata_path": Path("KOR/metadata/가이드 웹툰/COUNTERSIDE_posts.json"),
        "asset_dir": Path("KOR/가이드 웹툰"),
    },
    {
        "board_id": 24,
        "board_name": "공식 웹툰",
        "metadata_path": Path("KOR/metadata/공식 웹툰/COUNTERSIDE_posts.json"),
        "asset_dir": Path("KOR/공식 웹툰"),
    },
)


class _TextContentParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.ignored_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower in {"script", "style"}:
            self.ignored_depth += 1
        elif lower == "br" and not self.ignored_depth:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in {"script", "style"} and self.ignored_depth:
            self.ignored_depth -= 1

    def handle_data(self, data: str) -> None:
        if not self.ignored_depth:
            self.parts.append(data)


def _normalized_html_text(value: str) -> str:
    parser = _TextContentParser()
    parser.feed(value)
    parser.close()
    return " ".join("".join(parser.parts).split())


def _load_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(path)
    return json.loads(path.read_text(encoding="utf-8"))


def merge_media_group(
    groups: list[dict[str, Any]],
    updated_boards: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """공식 미디어의 다른 게시판은 보존하고 갱신 대상만 교체한다."""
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


def _numbered_images(folder: Path) -> list[Path]:
    if not folder.is_dir():
        raise FileNotFoundError(folder)
    images = [
        path
        for path in folder.iterdir()
        if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES
    ]
    if any(not path.stem.isdigit() for path in images):
        raise ValueError(f"숫자가 아닌 웹툰 이미지 파일명이 있습니다: {folder}")
    images.sort(key=lambda path: int(path.stem))
    numbers = [int(path.stem) for path in images]
    if numbers != list(range(1, len(images) + 1)):
        raise ValueError(f"웹툰 이미지 번호가 연속적이지 않습니다: {folder}")
    return images


def _asset_url(base_url: str, relative: str) -> str:
    return f"{base_url.rstrip('/')}/{quote(relative, safe='/')}"


def _render_comic_image(title: str, image: dict[str, Any]) -> str:
    src = html.escape(str(image["asset_url"]), quote=True)
    alt = html.escape(f"{title} {image['number']}", quote=True)
    return (
        f'<img class="se-image-resource" src="{src}" alt="{alt}" '
        'loading="lazy" decoding="async">'
    )


def _render_comic_text(value: str) -> str:
    escaped = html.escape(value).replace("\r\n", "\n").replace("\r", "\n")
    return escaped.replace("\n", "<br>")


def _render_comic_body(
    title: str,
    images: list[dict[str, Any]],
    content_raw: str = "",
    content_text: str = "",
) -> str:
    """원문 JSON 컴포넌트 순서대로 웹툰 이미지와 텍스트를 렌더링한다."""
    components: list[dict[str, Any]] = []
    if content_raw:
        try:
            document = json.loads(content_raw).get("document") or {}
            components = list(document.get("components") or [])
        except (json.JSONDecodeError, AttributeError, TypeError):
            components = []

    items: list[str] = []
    image_index = 0

    def append_image() -> None:
        nonlocal image_index
        if image_index >= len(images):
            return
        items.append(_render_comic_image(title, images[image_index]))
        image_index += 1

    for component in components:
        component_type = str(component.get("@ctype") or "")
        if component_type == "image":
            append_image()
            continue
        if component_type != "text":
            continue

        for paragraph in component.get("value") or []:
            text_parts: list[str] = []

            def flush_text() -> None:
                value = "".join(text_parts)
                text_parts.clear()
                if not value.strip():
                    return
                items.append(
                    '<div class="se-component se-text se-l-default">'
                    '<p class="se-text-paragraph">'
                    f"{_render_comic_text(value)}"
                    "</p></div>"
                )

            for node in paragraph.get("nodes") or []:
                node_type = str(node.get("@ctype") or "")
                if node_type == "imageNode":
                    flush_text()
                    append_image()
                elif node_type == "textNode":
                    text_parts.append(str(node.get("value") or ""))
            flush_text()

    while image_index < len(images):
        append_image()

    if not components and content_text.strip():
        items.append(
            '<div class="se-component se-text se-l-default">'
            '<p class="se-text-paragraph">'
            f"{_render_comic_text(content_text)}"
            "</p></div>"
        )
    return '<div class="se-main-container webtoon-images">' + "".join(items) + "</div>"


def _build_post(
    source: dict[str, Any],
    *,
    board: dict[str, Any],
    page_folder: str,
    comics_dir: Path,
    base_url: str,
) -> tuple[dict[str, Any], str]:
    feed_id = int(source["feed_id"])
    title = str(source.get("title") or feed_id)
    asset_folder = str(source.get("title_folder") or title)
    asset_root = comics_dir / Path(board["asset_dir"]) / asset_folder
    files = _numbered_images(asset_root)
    source_images = list(source.get("images") or [])
    if len(files) != len(source_images):
        raise ValueError(
            f"{feed_id}: 메타데이터 이미지 {len(source_images)}개와 기존 파일 {len(files)}개가 다릅니다."
        )
    images: list[dict[str, Any]] = []
    for number, (path, source_image) in enumerate(zip(files, source_images), start=1):
        relative = path.relative_to(comics_dir).as_posix()
        url = _asset_url(base_url, relative)
        images.append(
            {
                "number": number,
                "source_url": str(source_image.get("url") or ""),
                "asset_path": relative,
                "asset_url": url,
                "local_path": url,
                "bytes": path.stat().st_size,
            }
        )
    body = _render_comic_body(
        title,
        images,
        str(source.get("content_raw") or ""),
        str(source.get("content_text") or ""),
    )
    board_name = str(board["board_name"])
    board_folder = board_name
    local_url = f"boards/{board_folder}/posts/{page_folder}/index.html"
    metadata = {
        "schema_version": 1,
        "source_type": "external-comics-repository",
        "group_name": MEDIA_BOARD_GROUPS[0]["name"],
        "board_id": int(board["board_id"]),
        "board_name": board_name,
        "board_folder": board_folder,
        "feed_id": feed_id,
        "folder": page_folder,
        "asset_folder": asset_folder,
        "local_url": local_url,
        "title": title,
        "author": str(source.get("author") or "공식 라운지"),
        "created_at": source.get("created_at"),
        "updated_at": source.get("updated_at"),
        "source_url": str(source.get("url") or ""),
        "content_text": str(source.get("content_text") or ""),
        "images": images,
        "image_count": len(images),
        "localized_body_sha256": sha256_bytes(body.encode("utf-8")),
    }
    return metadata, body


def _refresh_notice_navigation(archive_dir: Path, payload: dict[str, Any]) -> None:
    payload_collected_at = str(
        payload.get("collected_at")
        or datetime.now().astimezone().isoformat(timespec="seconds")
    )
    for post in payload.get("posts") or []:
        post_dir = archive_dir / Path(str(post["local_url"])).parent
        metadata = _load_json(post_dir / "metadata.json")
        body = (post_dir / "content.html").read_text(encoding="utf-8")
        text_write(
            post_dir / "index.html",
            render_grouped_post_page(metadata, body, payload_collected_at),
        )
    for group in payload.get("groups") or []:
        for board in group.get("boards") or []:
            board_dir = archive_dir / "boards" / str(board["folder"])
            board_payload = _load_json(board_dir / "posts.json")
            collected_at = str(
                board_payload.get("collected_at")
                or payload_collected_at
            )
            text_write(
                board_dir / "index.html",
                render_board_page(
                    board,
                    list(board_payload.get("posts") or []),
                    collected_at,
                    int(board.get("api_total_count") or board.get("archived_count") or 0),
                ),
            )


def build_comics_pages(
    archive_dir: Path,
    comics_dir: Path,
    base_url: str = DEFAULT_COMICS_BASE_URL,
) -> dict[str, Any]:
    archive_dir = archive_dir.resolve()
    comics_dir = comics_dir.resolve()
    if not base_url.startswith("https://"):
        raise ValueError("웹툰 에셋 기본 URL은 https://로 시작해야 합니다.")
    text_write(archive_dir / "assets" / "archive.css", ARCHIVE_CSS)
    notice_payload = _load_json(archive_dir / "data" / "posts.json")
    _refresh_notice_navigation(archive_dir, notice_payload)

    generated_at = datetime.now().astimezone().isoformat(timespec="seconds")
    board_summaries: list[dict[str, Any]] = []
    all_posts: list[dict[str, Any]] = []
    for board in COMIC_BOARDS:
        source_payload = _load_json(comics_dir / Path(board["metadata_path"]))
        source_posts = list(source_payload.get("posts") or [])
        collected_at = str(
            source_payload.get("metadata", {}).get("collected_at") or generated_at
        )
        source_board_id = source_payload.get("metadata", {}).get("board_id")
        if int(source_board_id or 0) != int(board["board_id"]):
            raise ValueError(f"웹툰 메타데이터 게시판 ID가 다릅니다: {board['metadata_path']}")
        folders = build_folder_names(
            [
                {"feed": {"feedId": post["feed_id"], "title": post.get("title") or ""}}
                for post in source_posts
            ]
        )
        board_posts: list[dict[str, Any]] = []
        for source in source_posts:
            feed_id = int(source["feed_id"])
            metadata, body = _build_post(
                source,
                board=board,
                page_folder=folders[feed_id],
                comics_dir=comics_dir,
                base_url=base_url,
            )
            post_dir = archive_dir / Path(metadata["local_url"]).parent
            text_write(post_dir / "source_body.html", body)
            text_write(post_dir / "content.html", body)
            text_write(
                post_dir / "index.html",
                render_grouped_post_page(metadata, body, collected_at),
            )
            json_dump(post_dir / "metadata.json", metadata)
            json_dump(post_dir / "source.json", {"metadata_post": source})
            board_posts.append(metadata)
            all_posts.append(metadata)

        board_name = str(board["board_name"])
        board_summary = {
            "group_name": MEDIA_BOARD_GROUPS[0]["name"],
            "board_id": int(board["board_id"]),
            "board_name": board_name,
            "folder": board_name,
            "local_url": f"boards/{board_name}/index.html",
            "api_total_count": int(source_payload.get("metadata", {}).get("available_regular_posts") or len(board_posts)),
            "requested_count": len(source_posts),
            "archived_count": len(board_posts),
            "source_type": "external-comics-repository",
        }
        board_dir = archive_dir / "boards" / board_name
        text_write(
            board_dir / "index.html",
            render_board_page(
                board_summary,
                board_posts,
                collected_at,
                board_summary["api_total_count"],
            ),
        )
        json_dump(
            board_dir / "posts.json",
            {
                "schema_version": 1,
                **board_summary,
                "collected_at": collected_at,
                "asset_base_url": base_url,
                "posts": board_posts,
            },
        )
        board_summaries.append(board_summary)

    existing_boards = _load_json(archive_dir / "data" / "boards.json")
    groups = merge_media_group(
        list(existing_boards.get("groups") or []),
        board_summaries,
    )
    media_group = next(
        group
        for group in groups
        if group.get("group_name") == MEDIA_BOARD_GROUPS[0]["name"]
    )
    json_dump(archive_dir / "data" / "boards.json", {"schema_version": 3, "groups": groups})
    comic_payload = {
        "schema_version": 1,
        "generated_at": generated_at,
        "source_repository": "terabraincs/CounterSide_Comics",
        "asset_base_url": base_url.rstrip("/"),
        # comics.json is the comic-only payload.  data/boards.json keeps the
        # complete 공식 미디어 group, including boards generated by
        # build_media_pages.py.
        "groups": [
            {
                "group_name": media_group["group_name"],
                "boards": board_summaries,
            }
        ],
        "posts": all_posts,
    }
    json_dump(archive_dir / "data" / "comics.json", comic_payload)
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
        manifest["external_media"] = {
            "group_name": media_group["group_name"],
            "board_count": len(board_summaries),
            "archived_count": len(all_posts),
            "asset_base_url": base_url.rstrip("/"),
        }
        json_dump(manifest_path, manifest)
    validation = validate_comics_pages(archive_dir, comics_dir, base_url)
    json_dump(archive_dir / "comics-validation.json", validation)
    return {"media_group": media_group, "validation": validation}


def validate_comics_pages(
    archive_dir: Path,
    comics_dir: Path,
    base_url: str = DEFAULT_COMICS_BASE_URL,
) -> dict[str, Any]:
    archive_dir = archive_dir.resolve()
    comics_dir = comics_dir.resolve()
    errors: list[str] = []
    payload_path = archive_dir / "data" / "comics.json"
    if not payload_path.is_file():
        return {
            "ok": False,
            "checked_posts": 0,
            "checked_images": 0,
            "local_image_copies": 0,
            "errors": ["data/comics.json이 없습니다."],
        }
    payload = _load_json(payload_path)
    if str(payload.get("asset_base_url") or "").rstrip("/") != base_url.rstrip("/"):
        errors.append("웹툰 에셋 기본 URL이 다릅니다.")
    posts = list(payload.get("posts") or [])
    checked_images = 0
    local_image_copies = 0
    for post in posts:
        feed_id = int(post["feed_id"])
        post_dir = archive_dir / Path(str(post["local_url"])).parent
        required = ("index.html", "content.html", "source_body.html", "metadata.json", "source.json")
        for name in required:
            if not (post_dir / name).is_file():
                errors.append(f"{feed_id}: {name}이 없습니다.")
        if not (post_dir / "metadata.json").is_file() or not (post_dir / "content.html").is_file():
            continue
        metadata = _load_json(post_dir / "metadata.json")
        images = list(metadata.get("images") or [])
        numbers = [int(image.get("number") or 0) for image in images]
        if numbers != list(range(1, len(images) + 1)):
            errors.append(f"{feed_id}: 웹툰 이미지 번호가 연속적이지 않습니다.")
        expected_urls: list[str] = []
        for image in images:
            checked_images += 1
            relative = str(image.get("asset_path") or "")
            expected_url = _asset_url(base_url, relative)
            expected_urls.append(expected_url)
            if image.get("asset_url") != expected_url or image.get("local_path") != expected_url:
                errors.append(f"{feed_id}: 웹툰 에셋 URL이 다릅니다: {relative}")
            target = (comics_dir / Path(relative)).resolve()
            try:
                target.relative_to(comics_dir)
            except ValueError:
                errors.append(f"{feed_id}: 웹툰 에셋 경로가 저장소 밖입니다: {relative}")
                continue
            if not target.is_file():
                errors.append(f"{feed_id}: 웹툰 에셋 파일이 없습니다: {relative}")
            elif target.stat().st_size != int(image.get("bytes") or -1):
                errors.append(f"{feed_id}: 웹툰 에셋 크기가 다릅니다: {relative}")
        content = (post_dir / "content.html").read_text(encoding="utf-8")
        parser = ResourceParser()
        parser.feed(content)
        parser.close()
        if parser.images != expected_urls:
            errors.append(f"{feed_id}: 웹툰 본문 이미지 순서가 메타데이터와 다릅니다.")
        if sha256_bytes(content.encode("utf-8")) != metadata.get("localized_body_sha256"):
            errors.append(f"{feed_id}: 웹툰 본문 해시가 다릅니다.")
        expected_text = " ".join(str(metadata.get("content_text") or "").split())
        if expected_text and expected_text not in _normalized_html_text(content):
            errors.append(f"{feed_id}: content.html에 웹툰 본문 텍스트가 없습니다.")
        if (post_dir / "index.html").is_file():
            index_content = (post_dir / "index.html").read_text(encoding="utf-8")
            if content not in index_content:
                errors.append(f"{feed_id}: index.html에 웹툰 본문이 없습니다.")
            if expected_text and expected_text not in _normalized_html_text(index_content):
                errors.append(f"{feed_id}: index.html에 웹툰 본문 텍스트가 없습니다.")
        local_image_copies += sum(
            1
            for path in post_dir.iterdir()
            if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES
        )
    for group in payload.get("groups") or []:
        for board in group.get("boards") or []:
            board_page = archive_dir / Path(str(board["local_url"]))
            if not board_page.is_file():
                errors.append(f"웹툰 게시판 페이지가 없습니다: {board['local_url']}")
            actual = sum(1 for post in posts if int(post["board_id"]) == int(board["board_id"]))
            if actual != int(board.get("archived_count") or 0):
                errors.append(f"웹툰 게시판 저장 개수가 다릅니다: {board['board_name']}")
    root = (archive_dir / "index.html").read_text(encoding="utf-8")
    for board in COMIC_BOARDS:
        expected_link = f"boards/{board['board_name']}/index.html"
        if expected_link not in root:
            errors.append(f"메인 페이지에 웹툰 게시판 링크가 없습니다: {board['board_name']}")
    if local_image_copies:
        errors.append(f"공지 페이지 저장소에 웹툰 이미지 복사본이 {local_image_copies}개 있습니다.")
    return {
        "ok": not errors,
        "checked_posts": len(posts),
        "checked_images": checked_images,
        "local_image_copies": local_image_copies,
        "errors": errors,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="CounterSide_Comics의 기존 이미지와 메타데이터로 웹툰 게시판을 생성합니다."
    )
    parser.add_argument("--archive-dir", type=Path, default=DEFAULT_ARCHIVE_DIR)
    parser.add_argument("--comics-dir", type=Path, default=DEFAULT_COMICS_DIR)
    parser.add_argument("--comics-base-url", default=DEFAULT_COMICS_BASE_URL)
    parser.add_argument("--validate-only", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    configure_console()
    args = build_parser().parse_args(argv)
    if args.validate_only:
        result = validate_comics_pages(
            args.archive_dir,
            args.comics_dir,
            args.comics_base_url,
        )
    else:
        result = build_comics_pages(
            args.archive_dir,
            args.comics_dir,
            args.comics_base_url,
        )["validation"]
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
