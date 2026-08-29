#!/usr/bin/env python3
"""공지 아카이브의 이미지를 별도 Git 저장소로 분리한다."""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
from typing import Any
from urllib.parse import urlparse

from naver_notice_archiver import (
    ARCHIVE_CSS,
    BOARD_GROUPS,
    ResourceParser,
    StructureParser,
    build_folder_names,
    count_empty_oembed_modules,
    count_safe_youtube_iframes,
    count_v2_oembed_modules,
    json_dump,
    localize_html,
    normalize_display_text,
    render_archive_home,
    render_board_page,
    render_grouped_post_page,
    render_post_page,
    restore_safe_youtube_embeds,
    sha256_bytes,
    sha256_file,
    text_write,
)
from build_media_pages import validate_media_pages
from common_banner_config import load_common_banner_pairs


SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
DEFAULT_ARCHIVE_DIR = PROJECT_ROOT / "Notice"
DEFAULT_ASSETS_DIR = PROJECT_ROOT.parent / "CounterSide_Notice_Assets"
DEFAULT_ASSETS_BASE_URL = (
    "https://raw.githubusercontent.com/terabraincs/"
    "CounterSide_Notice_Assets/main"
)
DEFAULT_COMMON_BANNERS_PATH = SCRIPT_DIR / "common_banners.json"
SHARED_FOLDER = "00-shared"
BOARD_ASSET_FOLDERS = {
    11: "11-notice",
    12: "12-update-maintenance",
    13: "13-gm-note",
    14: "14-company-policy",
    15: "15-customer-center",
    16: "16-event-guide",
    17: "17-event-result",
}
PENDING_MEDIA_FOLDERS = {
    "23-guide-webtoon",
    "24-official-webtoon",
    "26-official-media-mix",
    "30-illustration-profile",
}
MEDIA_BOARD_IDS = {23, 24, 26, 30}
SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")
MANAGED_IMAGE_SUFFIXES = {
    ".avif",
    ".bmp",
    ".gif",
    ".jpg",
    ".jpeg",
    ".png",
    ".svg",
    ".webp",
}


def _board_names() -> dict[int, str]:
    return {
        int(board["board_id"]): str(board["board_name"])
        for group in BOARD_GROUPS
        for board in group["boards"]
    }


def _normalize_suffix(value: str) -> str:
    suffix = Path(urlparse(value).path).suffix.lower()
    if suffix == ".jpeg":
        return ".jpg"
    return suffix if suffix in MANAGED_IMAGE_SUFFIXES else ".bin"


def _safe_asset_path(assets_dir: Path, relative: str) -> Path:
    target = (assets_dir / Path(relative)).resolve()
    try:
        target.relative_to(assets_dir.resolve())
    except ValueError as exc:
        raise ValueError(f"에셋 경로가 저장소 밖입니다: {relative}") from exc
    return target


def _copy_verified(source: Path, target: Path, digest: str) -> None:
    if target.is_file():
        if sha256_file(target) != digest:
            raise ValueError(f"기존 에셋의 해시가 다릅니다: {target}")
        return
    if not source.is_file():
        raise FileNotFoundError(source)
    if sha256_file(source) != digest:
        raise ValueError(f"원본 이미지의 해시가 다릅니다: {source}")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    if sha256_file(target) != digest:
        target.unlink(missing_ok=True)
        raise ValueError(f"에셋 복사 검증에 실패했습니다: {target}")


def _existing_asset_sources(assets_dir: Path) -> dict[str, Path]:
    root = assets_dir / "assets"
    if not root.is_dir():
        return {}
    sources: dict[str, Path] = {}
    for path in root.glob("*/*/*"):
        digest = path.stem.lower()
        if (
            not path.is_file()
            or path.suffix.lower() not in MANAGED_IMAGE_SUFFIXES
            or not SHA256_PATTERN.fullmatch(digest)
            or digest in sources
        ):
            continue
        if sha256_file(path) == digest:
            sources[digest] = path
    return sources


def _asset_location(
    digest: str,
    suffix: str,
    *,
    board_id: int,
    feed_id: int,
    image_number: int,
    common_board_header: bool,
) -> str:
    if common_board_header:
        folder = SHARED_FOLDER
        shard = digest[:2]
    else:
        try:
            folder = BOARD_ASSET_FOLDERS[board_id]
        except KeyError as exc:
            raise ValueError(f"알 수 없는 게시판 ID입니다: {board_id}") from exc
        shard = f"{feed_id}-{image_number}"
    return (PurePosixPath("assets") / folder / shard / f"{digest}{suffix}").as_posix()


def _load_common_banner_pairs(path: Path) -> set[tuple[int, str]]:
    return load_common_banner_pairs(
        path,
        set(BOARD_ASSET_FOLDERS) | MEDIA_BOARD_IDS,
    )


def _post_dir(archive_dir: Path, post: dict[str, Any]) -> Path:
    return (archive_dir / Path(str(post["local_url"])).parent).resolve()


def _raw_source_title(source: dict[str, Any], feed_id: int) -> str:
    detail = source.get("detail_response") or {}
    detail_feed = (detail.get("content") or {}).get("feed") or {}
    list_feed = (source.get("list_item") or {}).get("feed") or {}
    return str(detail_feed.get("title") or list_feed.get("title") or feed_id)


def _normalize_archive_post_paths(
    archive_dir: Path,
    posts: list[dict[str, Any]],
) -> dict[str, int]:
    """원본 JSON은 보존하며 제목과 게시글 디렉터리를 재실행 가능하게 정규화한다."""
    archive_dir = archive_dir.resolve()
    prepared: list[dict[str, Any]] = []
    old_dirs: set[Path] = set()
    by_board: dict[int, list[dict[str, Any]]] = defaultdict(list)

    for post in posts:
        feed_id = int(post["feed_id"])
        old_dir = _post_dir(archive_dir, post)
        if old_dir in old_dirs:
            raise ValueError(f"중복 게시글 디렉터리입니다: {old_dir}")
        old_dirs.add(old_dir)
        if not old_dir.is_dir():
            raise FileNotFoundError(old_dir)
        metadata_path = old_dir / "metadata.json"
        source_json_path = old_dir / "source.json"
        source_body_path = old_dir / "source_body.html"
        for required in (metadata_path, source_json_path, source_body_path):
            if not required.is_file():
                raise FileNotFoundError(required)
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        source_bytes = source_json_path.read_bytes()
        source = json.loads(source_bytes.decode("utf-8"))
        source_feed = (
            ((source.get("detail_response") or {}).get("content") or {}).get("feed")
            or ((source.get("list_item") or {}).get("feed") or {})
        )
        source_feed_id = int(source_feed.get("feedId") or feed_id)
        if int(metadata.get("feed_id") or 0) != feed_id or source_feed_id != feed_id:
            raise ValueError(f"{feed_id}: 원본 또는 메타데이터의 글 번호가 다릅니다.")
        raw_title = _raw_source_title(source, feed_id)
        item = {
            "post": post,
            "feed_id": feed_id,
            "board_id": int(post["board_id"]),
            "old_dir": old_dir,
            "metadata": metadata,
            "title": normalize_display_text(raw_title),
            "raw_title": raw_title,
            "source_json_sha256": sha256_bytes(source_bytes),
            "source_body_sha256": sha256_bytes(source_body_path.read_bytes()),
        }
        prepared.append(item)
        by_board[item["board_id"]].append(item)

    for board_items in by_board.values():
        folder_map = build_folder_names(
            {
                "feed": {"feedId": item["feed_id"], "title": item["raw_title"]}
            }
            for item in board_items
        )
        for item in board_items:
            item["folder"] = folder_map[item["feed_id"]]
            old_local_url = str(item["post"]["local_url"])
            parent = PurePosixPath(old_local_url).parent.parent
            item["local_url"] = (parent / item["folder"] / "index.html").as_posix()
            item["final_dir"] = (archive_dir / Path(item["local_url"]).parent).resolve()
            item["temp_dir"] = item["old_dir"].parent / f".normalize-{item['feed_id']}.tmp"

    final_dirs = [item["final_dir"] for item in prepared]
    if len(set(final_dirs)) != len(final_dirs):
        raise ValueError("정규화된 게시글 디렉터리가 서로 충돌합니다.")
    for item in prepared:
        final_dir = item["final_dir"]
        temp_dir = item["temp_dir"]
        if final_dir != item["old_dir"] and final_dir.exists() and final_dir not in old_dirs:
            raise FileExistsError(f"정규화 대상 디렉터리가 이미 있습니다: {final_dir}")
        if temp_dir.exists():
            raise FileExistsError(f"임시 정규화 디렉터리가 이미 있습니다: {temp_dir}")

    changed = [item for item in prepared if item["old_dir"] != item["final_dir"]]
    moved_to_temp: list[dict[str, Any]] = []
    moved_to_final: list[dict[str, Any]] = []
    try:
        for item in changed:
            item["old_dir"].rename(item["temp_dir"])
            moved_to_temp.append(item)
        for item in changed:
            item["temp_dir"].rename(item["final_dir"])
            moved_to_final.append(item)
    except Exception:
        for item in reversed(moved_to_final):
            if item["final_dir"].exists() and not item["temp_dir"].exists():
                item["final_dir"].rename(item["temp_dir"])
        for item in reversed(moved_to_temp):
            if item["temp_dir"].exists() and not item["old_dir"].exists():
                item["temp_dir"].rename(item["old_dir"])
        raise

    for item in prepared:
        post_dir = item["final_dir"]
        source_json_path = post_dir / "source.json"
        source_body_path = post_dir / "source_body.html"
        if sha256_bytes(source_json_path.read_bytes()) != item["source_json_sha256"]:
            raise ValueError(f"{item['feed_id']}: source.json이 변경되었습니다.")
        if sha256_bytes(source_body_path.read_bytes()) != item["source_body_sha256"]:
            raise ValueError(f"{item['feed_id']}: source_body.html이 변경되었습니다.")
        metadata = item["metadata"]
        metadata.update(
            {
                "title": item["title"],
                "folder": item["folder"],
                "local_url": item["local_url"],
            }
        )
        json_dump(post_dir / "metadata.json", metadata)
        item["post"].clear()
        item["post"].update(metadata)

    return {
        "checked_posts": len(prepared),
        "moved_directories": len(changed),
        "normalized_titles": sum(
            item["title"] != item["raw_title"] for item in prepared
        ),
    }


def _load_posts(archive_dir: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    path = archive_dir / "data" / "posts.json"
    if not path.is_file():
        raise FileNotFoundError(f"data/posts.json이 없습니다: {archive_dir}")
    payload = json.loads(path.read_text(encoding="utf-8"))
    posts = payload.get("posts") or []
    return payload, posts


def _collect_images(
    archive_dir: Path,
    assets_dir: Path,
    posts: list[dict[str, Any]],
    common_banner_pairs: set[tuple[int, str]],
) -> dict[str, dict[str, Any]]:
    occurrences: list[dict[str, Any]] = []
    for post in posts:
        feed_id = int(post["feed_id"])
        board_id = int(post["board_id"])
        post_dir = _post_dir(archive_dir, post)
        metadata_path = post_dir / "metadata.json"
        if not metadata_path.is_file():
            raise FileNotFoundError(metadata_path)
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        for index, image in enumerate(metadata.get("images") or [], start=1):
            digest = str(image.get("sha256") or "").lower()
            if not SHA256_PATTERN.fullmatch(digest):
                raise ValueError(f"{post['feed_id']}: 올바르지 않은 SHA-256: {digest}")
            image_number = int(image.get("number") or index)
            local_path = str(image.get("local_path") or "")
            source: Path | None = None
            suffix = _normalize_suffix(local_path)
            size = int(image.get("bytes") or 0)
            if not local_path.startswith(("http://", "https://")):
                candidate = (post_dir / Path(local_path)).resolve()
                if candidate.is_file():
                    source = candidate
                    suffix = _normalize_suffix(candidate.name)
                    size = candidate.stat().st_size
            occurrences.append(
                {
                    "sha256": digest,
                    "feed_id": feed_id,
                    "board_id": board_id,
                    "image_number": image_number,
                    "source": source,
                    "suffix": suffix,
                    "bytes": size,
                }
            )

    records: dict[str, dict[str, Any]] = {}
    for occurrence in occurrences:
        digest = str(occurrence["sha256"])
        board_id = int(occurrence["board_id"])
        feed_id = int(occurrence["feed_id"])
        image_number = int(occurrence["image_number"])
        common_board_header = (
            image_number == 1 and (board_id, digest) in common_banner_pairs
        )
        record_key = (
            f"common:{digest}"
            if common_board_header
            else f"post:{feed_id}:{image_number}"
        )
        if record_key in records and not common_board_header:
            raise ValueError(
                f"{feed_id}: 이미지 번호가 중복되었습니다: {image_number}"
            )
        item = records.setdefault(
            record_key,
            {
                "sha256": digest,
                "board_ids": set(),
                "reference_count": 0,
                "source": None,
                "suffix": str(occurrence["suffix"]),
                "bytes": int(occurrence["bytes"]),
                "common_board_header": common_board_header,
                "occurrences": [],
            },
        )
        item["board_ids"].add(board_id)
        item["reference_count"] += 1
        item["occurrences"].append(
            {
                "feed_id": feed_id,
                "board_id": board_id,
                "image_number": image_number,
            }
        )
        if occurrence["source"] is not None:
            item["source"] = occurrence["source"]
            item["suffix"] = occurrence["suffix"]
            item["bytes"] = occurrence["bytes"]

    existing_sources = _existing_asset_sources(assets_dir)
    for item in records.values():
        digest = str(item["sha256"])
        if item["source"] is None:
            existing = existing_sources.get(digest)
            if existing is None:
                raise FileNotFoundError(f"이미지 원본을 찾을 수 없습니다: {digest}")
            item["source"] = existing
            item["suffix"] = _normalize_suffix(existing.name)
            item["bytes"] = existing.stat().st_size
        first_occurrence = item["occurrences"][0]
        item["asset_path"] = _asset_location(
            digest,
            str(item["suffix"]),
            board_id=int(first_occurrence["board_id"]),
            feed_id=int(first_occurrence["feed_id"]),
            image_number=int(first_occurrence["image_number"]),
            common_board_header=bool(item["common_board_header"]),
        )
    return records


def _write_asset_manifest(
    assets_dir: Path,
    base_url: str,
    records: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    names = _board_names()
    board_stats: dict[str, dict[str, Any]] = {
        SHARED_FOLDER: {
            "folder": SHARED_FOLDER,
            "name": "선별 공용 게시판 배너",
            "image_count": 0,
            "bytes": 0,
        }
    }
    for board_id, folder in BOARD_ASSET_FOLDERS.items():
        board_stats[folder] = {
            "folder": folder,
            "board_id": board_id,
            "name": names[board_id],
            "image_count": 0,
            "bytes": 0,
        }
        (assets_dir / "assets" / folder).mkdir(parents=True, exist_ok=True)
    items: list[dict[str, Any]] = []
    for record in sorted(records.values(), key=lambda value: str(value["asset_path"])):
        digest = str(record["sha256"])
        relative = str(record["asset_path"])
        target = _safe_asset_path(assets_dir, relative)
        folder = PurePosixPath(relative).parts[1]
        board_stats[folder]["image_count"] += 1
        board_stats[folder]["bytes"] += target.stat().st_size
        board_ids = sorted(int(value) for value in record["board_ids"])
        items.append(
            {
                "sha256": digest,
                "asset_path": relative,
                "asset_url": f"{base_url}/{relative}",
                "bytes": target.stat().st_size,
                "reference_count": int(record["reference_count"]),
                "board_ids": board_ids,
                "board_names": [names[value] for value in board_ids],
                "storage_class": (
                    "common-board-header"
                    if record["common_board_header"]
                    else "post-copy"
                ),
                "occurrences": list(record["occurrences"]),
            }
        )
    manifest = {
        "schema_version": 2,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "mode": "external-board-header-common",
        "base_url": base_url,
        "directory": "assets",
        "reference_count": sum(item["reference_count"] for item in items),
        "unique_image_count": len(items),
        "unique_bytes": sum(item["bytes"] for item in items),
        "common_asset_count": sum(
            item["storage_class"] == "common-board-header" for item in items
        ),
        "post_asset_count": sum(item["storage_class"] == "post-copy" for item in items),
        "boards": [board_stats[key] for key in [SHARED_FOLDER, *BOARD_ASSET_FOLDERS.values()]],
        "images": items,
    }
    json_dump(assets_dir / "manifest.json", manifest)
    return manifest


def _remove_orphan_managed_assets(
    assets_dir: Path,
    expected: set[Path],
    preserved_shared_digests: set[str] | None = None,
) -> int:
    preserved_shared_digests = preserved_shared_digests or set()
    removed = 0
    root = assets_dir / "assets"
    if not root.is_dir():
        return removed
    for path in root.glob("*/*/*"):
        resolved = path.resolve()
        if not path.is_file() or resolved in expected:
            continue
        relative_parts = path.relative_to(root).parts
        if relative_parts and relative_parts[0] in PENDING_MEDIA_FOLDERS:
            continue
        if (
            relative_parts
            and relative_parts[0] == SHARED_FOLDER
            and path.stem.lower() in preserved_shared_digests
        ):
            continue
        if path.suffix.lower() not in MANAGED_IMAGE_SUFFIXES:
            continue
        if not SHA256_PATTERN.fullmatch(path.stem.lower()):
            continue
        path.unlink()
        removed += 1
    for path in sorted(root.rglob("*"), key=lambda value: len(value.parts), reverse=True):
        if path.is_dir():
            try:
                path.rmdir()
            except OSError:
                pass
    for folder in BOARD_ASSET_FOLDERS.values():
        (root / folder).mkdir(parents=True, exist_ok=True)
    return removed


def _rewrite_archive(
    archive_dir: Path,
    base_url: str,
    payload: dict[str, Any],
    posts: list[dict[str, Any]],
    records: dict[str, dict[str, Any]],
    asset_manifest: dict[str, Any],
) -> None:
    global_urls = {int(post["feed_id"]): str(post["local_url"]) for post in posts}
    occurrence_records: dict[tuple[int, int], dict[str, Any]] = {}
    for record in records.values():
        for occurrence in record["occurrences"]:
            key = (int(occurrence["feed_id"]), int(occurrence["image_number"]))
            if key in occurrence_records:
                raise ValueError(
                    f"{key[0]}: 이미지 번호가 중복되었습니다: {key[1]}"
                )
            occurrence_records[key] = record
    payload_collected_at = str(payload.get("collected_at") or "")
    rewritten_posts: list[dict[str, Any]] = []
    for post in posts:
        feed_id = int(post["feed_id"])
        post_dir = _post_dir(archive_dir, post)
        metadata_path = post_dir / "metadata.json"
        source_body_path = post_dir / "source_body.html"
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        replacements: dict[str, str] = {}
        for index, image in enumerate(metadata.get("images") or [], start=1):
            digest = str(image["sha256"]).lower()
            image_number = int(image.get("number") or index)
            record = occurrence_records[(feed_id, image_number)]
            if str(record["sha256"]) != digest:
                raise ValueError(
                    f"{feed_id}: 이미지 {image_number}의 해시 연결이 다릅니다."
                )
            relative = str(record["asset_path"])
            asset_url = f"{base_url}/{relative}"
            replacements[str(image["source_url"])] = asset_url
            image["asset_path"] = relative
            image["asset_url"] = asset_url
            image["local_path"] = asset_url
            image["asset_storage"] = (
                "common-board-header"
                if record["common_board_header"]
                else "post-copy"
            )
        source_body = source_body_path.read_text(encoding="utf-8")
        current_dir = str(PurePosixPath(str(post["local_url"])).parent)
        post_links = {
            target_id: os.path.relpath(target_url, current_dir).replace("\\", "/")
            for target_id, target_url in global_urls.items()
        }
        localized_body = localize_html(source_body, replacements, post_links)
        metadata["localized_body_sha256"] = sha256_bytes(localized_body.encode("utf-8"))
        text_write(post_dir / "content.html", localized_body)
        renderer = render_grouped_post_page if metadata.get("group_name") else render_post_page
        text_write(
            post_dir / "index.html",
            renderer(metadata, localized_body, payload_collected_at),
        )
        json_dump(metadata_path, metadata)
        rewritten_posts.append(metadata)

    image_storage = {
        key: asset_manifest[key]
        for key in (
            "mode",
            "base_url",
            "directory",
            "reference_count",
            "unique_image_count",
            "unique_bytes",
            "common_asset_count",
            "post_asset_count",
        )
    }
    payload["posts"] = rewritten_posts
    payload["image_storage"] = image_storage
    json_dump(archive_dir / "data" / "posts.json", payload)
    json_dump(
        archive_dir / "data" / "images.json",
        {
            "schema_version": 3,
            "generated_at": asset_manifest["generated_at"],
            **image_storage,
            "images": asset_manifest["images"],
        },
    )
    for group in payload.get("groups") or []:
        for board in group.get("boards") or []:
            board_id = int(board["board_id"])
            board_path = archive_dir / "boards" / str(board["folder"]) / "posts.json"
            if not board_path.is_file():
                continue
            board_payload = json.loads(board_path.read_text(encoding="utf-8"))
            board_payload["posts"] = [
                post for post in rewritten_posts if int(post["board_id"]) == board_id
            ]
            board_payload["image_storage"] = image_storage
            json_dump(board_path, board_payload)
            text_write(
                board_path.parent / "index.html",
                render_board_page(
                    board_payload,
                    board_payload["posts"],
                    str(payload.get("collected_at") or ""),
                    int(board_payload.get("api_total_count") or len(board_payload["posts"])),
                ),
            )

    boards_path = archive_dir / "data" / "boards.json"
    if boards_path.is_file():
        boards_payload = json.loads(boards_path.read_text(encoding="utf-8"))
        all_groups = boards_payload.get("groups") or []
    else:
        boards_payload = {"schema_version": 2, "groups": payload.get("groups") or []}
        all_groups = boards_payload["groups"]
    notice_boards = {
        int(board["board_id"]): board
        for group in payload.get("groups") or []
        for board in group.get("boards") or []
    }
    for group in all_groups:
        for index, board in enumerate(group.get("boards") or []):
            board_id = int(board["board_id"])
            if board_id in notice_boards:
                group["boards"][index] = notice_boards[board_id]
            elif board_id == 26:
                board["board_name"] = "공식 미디어 믹스"
    boards_payload["groups"] = all_groups
    json_dump(boards_path, boards_payload)
    archived_count = sum(
        int(board.get("archived_count") or 0)
        for group in all_groups
        for board in group.get("boards") or []
    )
    expected_count = sum(
        int(board.get("api_total_count") or board.get("archived_count") or 0)
        for group in all_groups
        for board in group.get("boards") or []
    )
    text_write(
        archive_dir / "index.html",
        render_archive_home(
            all_groups,
            str(payload.get("collected_at") or ""),
            archived_count,
            expected_count,
        ),
    )
    manifest_path = archive_dir / "manifest.json"
    if manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["image_storage"] = image_storage
        json_dump(manifest_path, manifest)


def validate_split_archive(
    archive_dir: Path,
    assets_dir: Path,
    base_url: str,
    common_banners_path: Path = DEFAULT_COMMON_BANNERS_PATH,
) -> dict[str, Any]:
    archive_dir = archive_dir.resolve()
    assets_dir = assets_dir.resolve()
    base_url = base_url.rstrip("/")
    common_banner_pairs = _load_common_banner_pairs(common_banners_path.resolve())
    errors: list[str] = []
    payload, posts = _load_posts(archive_dir)
    storage = payload.get("image_storage") or {}
    if storage.get("mode") != "external-board-header-common":
        errors.append("이미지 저장 방식이 external-board-header-common이 아닙니다.")
    if str(storage.get("base_url") or "").rstrip("/") != base_url:
        errors.append("아카이브의 에셋 기본 URL이 다릅니다.")
    checked_images = 0
    placeholder_images = 0
    source_oembeds = 0
    safe_youtube_iframes = 0
    verified: dict[Path, str] = {}
    referenced: set[Path] = set()
    structure_matches = 0
    for post in posts:
        feed_id = int(post["feed_id"])
        post_dir = _post_dir(archive_dir, post)
        metadata_path = post_dir / "metadata.json"
        content_path = post_dir / "content.html"
        index_path = post_dir / "index.html"
        source_body_path = post_dir / "source_body.html"
        for required in (metadata_path, content_path, index_path, source_body_path, post_dir / "source.json"):
            if not required.is_file():
                errors.append(f"{feed_id}: {required.name}이 없습니다.")
        if not metadata_path.is_file() or not content_path.is_file():
            continue
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        expected_urls: set[str] = set()
        for index, image in enumerate(metadata.get("images") or [], start=1):
            checked_images += 1
            if image.get("archival_status") == "placeholder":
                placeholder_images += 1
                errors.append(
                    f"{feed_id}: 원본 이미지 대신 자리표시자가 남아 있습니다: "
                    f"{image.get('number')}"
                )
            digest = str(image.get("sha256") or "").lower()
            relative = str(image.get("asset_path") or "")
            image_number = int(image.get("number") or index)
            storage_class = str(image.get("asset_storage") or "")
            expected_storage = (
                "common-board-header"
                if image_number == 1
                and (int(post["board_id"]), digest) in common_banner_pairs
                else "post-copy"
            )
            if storage_class != expected_storage:
                errors.append(
                    f"{feed_id}: 선별 공용 배너 저장 기준이 다릅니다: {image_number}"
                )
            relative_parts = PurePosixPath(relative).parts
            if storage_class == "common-board-header":
                if image_number != 1:
                    errors.append(
                        f"{feed_id}: 첫 이미지가 아닌 파일이 공용 에셋입니다: {image_number}"
                    )
                if len(relative_parts) < 2 or relative_parts[1] != SHARED_FOLDER:
                    errors.append(f"{feed_id}: 공용 에셋 경로가 다릅니다: {relative}")
            elif storage_class == "post-copy":
                expected_folder = BOARD_ASSET_FOLDERS.get(int(post["board_id"]))
                expected_occurrence = f"{feed_id}-{image_number}"
                if (
                    len(relative_parts) < 3
                    or relative_parts[1] != expected_folder
                    or relative_parts[2] != expected_occurrence
                ):
                    errors.append(f"{feed_id}: 게시글별 에셋 경로가 다릅니다: {relative}")
            else:
                errors.append(f"{feed_id}: 에셋 저장 분류가 없습니다: {image_number}")
            expected_url = f"{base_url}/{relative}"
            expected_urls.add(expected_url)
            if image.get("asset_url") != expected_url or image.get("local_path") != expected_url:
                errors.append(f"{feed_id}: 에셋 URL이 다릅니다: {relative}")
            try:
                target = _safe_asset_path(assets_dir, relative)
            except ValueError as exc:
                errors.append(f"{feed_id}: {exc}")
                continue
            referenced.add(target)
            if not target.is_file():
                errors.append(f"{feed_id}: 에셋 파일이 없습니다: {relative}")
                continue
            actual = verified.get(target)
            if actual is None:
                actual = sha256_file(target)
                verified[target] = actual
            if actual != digest:
                errors.append(f"{feed_id}: 에셋 해시가 다릅니다: {relative}")
        content = content_path.read_text(encoding="utf-8")
        parser = ResourceParser()
        parser.feed(content)
        parser.close()
        if parser.scripts:
            errors.append(f"{feed_id}: 로컬 본문에 script 태그가 남아 있습니다.")
        if set(parser.images) != expected_urls:
            errors.append(f"{feed_id}: 본문 이미지 URL과 메타데이터가 다릅니다.")
        if sha256_bytes(content.encode("utf-8")) != metadata.get("localized_body_sha256"):
            errors.append(f"{feed_id}: 로컬 본문 해시가 다릅니다.")
        if index_path.is_file() and content not in index_path.read_text(encoding="utf-8"):
            errors.append(f"{feed_id}: index.html에 본문이 없습니다.")
        if source_body_path.is_file():
            source = source_body_path.read_text(encoding="utf-8")
            source_oembed_count = count_v2_oembed_modules(source)
            source_with_embeds, restored_oembed_count = restore_safe_youtube_embeds(source)
            output_embed_count = count_safe_youtube_iframes(content)
            empty_oembed_count = count_empty_oembed_modules(content)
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
            localized_structure.feed(content)
            source_structure.close()
            localized_structure.close()
            if source_structure.signatures != localized_structure.signatures:
                errors.append(f"{feed_id}: 원문과 배포 본문의 구조가 다릅니다.")
            else:
                structure_matches += 1
    manifest_path = assets_dir / "manifest.json"
    if not manifest_path.is_file():
        errors.append("에셋 저장소의 manifest.json이 없습니다.")
        manifest = {}
    else:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest_items = manifest.get("images") or []
        manifest_paths = {
            _safe_asset_path(assets_dir, str(item["asset_path"]))
            for item in manifest_items
        }
        if len(manifest_paths) != len(manifest_items):
            errors.append("에셋 메니페스트에 중복 경로가 있습니다.")
        if manifest_paths != referenced:
            errors.append("에셋 메니페스트와 게시글 참조 목록이 다릅니다.")
        if int(manifest.get("unique_image_count") or 0) != len(manifest_items):
            errors.append("에셋 메니페스트의 저장 파일 개수가 다릅니다.")
        common_manifest_items = [
            item
            for item in manifest_items
            if item.get("storage_class") == "common-board-header"
        ]
        post_manifest_items = [
            item for item in manifest_items if item.get("storage_class") == "post-copy"
        ]
        if len(common_manifest_items) + len(post_manifest_items) != len(manifest_items):
            errors.append("에셋 메니페스트에 알 수 없는 저장 분류가 있습니다.")
        if int(manifest.get("common_asset_count") or 0) != len(common_manifest_items):
            errors.append("에셋 메니페스트의 공용 이미지 개수가 다릅니다.")
        if int(manifest.get("post_asset_count") or 0) != len(post_manifest_items):
            errors.append("에셋 메니페스트의 게시글별 이미지 개수가 다릅니다.")
    local_images = [
        path
        for path in (archive_dir / "assets" / "images").glob("*")
        if path.is_file()
    ]
    if local_images:
        errors.append(f"페이지 저장소에 로컬 이미지가 {len(local_images)}개 남아 있습니다.")
    media_validation: dict[str, Any] | None = None
    media_payload_path = archive_dir / "data" / "media.json"
    if media_payload_path.is_file():
        media_payload = json.loads(media_payload_path.read_text(encoding="utf-8"))
        media_validation = validate_media_pages(
            archive_dir,
            assets_dir,
            str(media_payload.get("asset_base_url") or ""),
        )
        errors.extend(f"공식 미디어: {error}" for error in media_validation["errors"])
    return {
        "ok": not errors,
        "checked_posts": len(posts),
        "checked_images": checked_images,
        "unique_assets": len(verified),
        "structure_matches": structure_matches,
        "source_oembeds": source_oembeds,
        "safe_youtube_iframes": safe_youtube_iframes,
        "placeholder_images": placeholder_images,
        "local_images": len(local_images),
        "manifest_images": int(manifest.get("unique_image_count") or 0),
        "common_assets": int(manifest.get("common_asset_count") or 0),
        "post_assets": int(manifest.get("post_asset_count") or 0),
        "checked_media_posts": int((media_validation or {}).get("checked_posts") or 0),
        "checked_media_images": int((media_validation or {}).get("checked_images") or 0),
        "checked_media_embeds": int((media_validation or {}).get("checked_external_embeds") or 0),
        "local_media_image_copies": int((media_validation or {}).get("local_image_copies") or 0),
        "errors": errors,
    }


def externalize_archive_images(
    archive_dir: Path,
    assets_dir: Path,
    base_url: str,
    common_banners_path: Path = DEFAULT_COMMON_BANNERS_PATH,
) -> dict[str, Any]:
    archive_dir = archive_dir.resolve()
    assets_dir = assets_dir.resolve()
    base_url = base_url.rstrip("/")
    if not base_url.startswith("https://"):
        raise ValueError("에셋 기본 URL은 https://로 시작해야 합니다.")
    text_write(archive_dir / "assets" / "archive.css", ARCHIVE_CSS)
    common_banner_pairs = _load_common_banner_pairs(common_banners_path.resolve())
    assets_dir.mkdir(parents=True, exist_ok=True)
    payload, posts = _load_posts(archive_dir)
    normalization = _normalize_archive_post_paths(archive_dir, posts)
    records = _collect_images(
        archive_dir,
        assets_dir,
        posts,
        common_banner_pairs,
    )
    expected: set[Path] = set()
    for record in records.values():
        digest = str(record["sha256"])
        target = _safe_asset_path(assets_dir, str(record["asset_path"]))
        _copy_verified(Path(record["source"]), target, digest)
        expected.add(target)
    media_common_digests = {
        digest for board_id, digest in common_banner_pairs if board_id in MEDIA_BOARD_IDS
    }
    removed_orphans = _remove_orphan_managed_assets(
        assets_dir,
        expected,
        media_common_digests,
    )
    asset_manifest = _write_asset_manifest(assets_dir, base_url, records)
    _rewrite_archive(archive_dir, base_url, payload, posts, records, asset_manifest)
    local_images_dir = archive_dir / "assets" / "images"
    removed_local = 0
    if local_images_dir.is_dir():
        for path in local_images_dir.iterdir():
            if path.is_file():
                path.unlink()
                removed_local += 1
        try:
            local_images_dir.rmdir()
        except OSError:
            pass
    validation = validate_split_archive(
        archive_dir,
        assets_dir,
        base_url,
        common_banners_path=common_banners_path,
    )
    json_dump(archive_dir / "deployment-validation.json", validation)
    return {
        "archive_dir": str(archive_dir),
        "assets_dir": str(assets_dir),
        "removed_local_images": removed_local,
        "removed_orphan_assets": removed_orphans,
        "normalization": normalization,
        "asset_manifest": asset_manifest,
        "validation": validation,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="공지 아카이브의 이미지를 게시판별 Git 에셋 저장소로 분리합니다."
    )
    parser.add_argument("--archive-dir", type=Path, default=DEFAULT_ARCHIVE_DIR)
    parser.add_argument("--assets-dir", type=Path, default=DEFAULT_ASSETS_DIR)
    parser.add_argument("--assets-base-url", default=DEFAULT_ASSETS_BASE_URL)
    parser.add_argument(
        "--common-banners",
        type=Path,
        default=DEFAULT_COMMON_BANNERS_PATH,
        help="공용 저장할 공식 게시판 배너 SHA-256 목록",
    )
    parser.add_argument("--validate-only", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.validate_only:
        result = validate_split_archive(
            args.archive_dir,
            args.assets_dir,
            args.assets_base_url,
            args.common_banners,
        )
    else:
        result = externalize_archive_images(
            args.archive_dir,
            args.assets_dir,
            args.assets_base_url,
            args.common_banners,
        )
    if args.validate_only:
        output = result
    else:
        manifest = result["asset_manifest"]
        output = {
            "archive_dir": result["archive_dir"],
            "assets_dir": result["assets_dir"],
            "removed_local_images": result["removed_local_images"],
            "removed_orphan_assets": result["removed_orphan_assets"],
            "normalization": result["normalization"],
            "reference_count": manifest["reference_count"],
            "unique_image_count": manifest["unique_image_count"],
            "unique_bytes": manifest["unique_bytes"],
            "common_asset_count": manifest["common_asset_count"],
            "post_asset_count": manifest["post_asset_count"],
            "boards": manifest["boards"],
            "validation": result["validation"],
        }
    print(json.dumps(output, ensure_ascii=False, indent=2))
    validation = result if args.validate_only else result["validation"]
    return 0 if validation["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
