#!/usr/bin/env python3
"""공식 미디어 게시판 메타데이터와 이미지를 에셋 저장소에 보존한다."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import threading
from typing import Any
from urllib.parse import parse_qs, urlparse

from common_banner_config import load_common_banner_pairs
from naver_notice_archiver import (
    LOUNGE_ID,
    WEB_BASE,
    NaverNoticeClient,
    build_folder_names,
    build_metadata,
    configure_console,
    extract_image_urls,
    image_extension,
    json_dump,
    sha256_bytes,
    sha256_file,
)


SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
DEFAULT_ASSETS_DIR = PROJECT_ROOT.parent / "CounterSide_Notice_Assets"
DEFAULT_ASSETS_BASE_URL = (
    "https://raw.githubusercontent.com/terabraincs/"
    "CounterSide_Notice_Assets/main"
)
DEFAULT_COMMON_BANNERS_PATH = SCRIPT_DIR / "common_banners.json"
SHARED_FOLDER = "00-shared"
MEDIA_BOARDS = (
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
COMMON_BANNER_BOARD_IDS = {11, 12, 13, 14, 15, 16, 17} | {
    int(board["board_id"]) for board in MEDIA_BOARDS
}
IMAGE_SUFFIXES = {".avif", ".bmp", ".gif", ".jpeg", ".jpg", ".png", ".svg", ".webp"}


def _load_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _unwrap_dthumb_source(url: str) -> str | None:
    parsed = urlparse(url)
    if parsed.netloc.lower() != "dthumb-phinf.pstatic.net":
        return None
    values = parse_qs(parsed.query).get("src") or []
    if not values:
        return None
    candidate = values[0].strip().strip('"')
    return candidate if candidate.startswith(("http://", "https://")) else None


def _media_asset_target(
    root: Path,
    asset_folder: str,
    feed_id: int,
    image_number: int,
    digest: str,
    suffix: str,
    common_board_header: bool = False,
) -> Path:
    if common_board_header:
        target = root.resolve() / "assets" / SHARED_FOLDER / digest[:2] / f"{digest}{suffix}"
    else:
        target = (
            root.resolve()
            / "assets"
            / asset_folder
            / f"{feed_id}-{image_number}"
            / f"{digest}{suffix}"
        )
    target = target.resolve()
    target.relative_to(root.resolve())
    return target


class AssetStore:
    """선별 배너는 공용으로, 나머지는 게시글별 경로에 원자적으로 저장한다."""

    def __init__(
        self,
        root: Path,
        base_url: str,
        common_banner_pairs: set[tuple[int, str]] | None = None,
    ) -> None:
        self.root = root.resolve()
        self.base_url = base_url.rstrip("/")
        self.common_banner_pairs = common_banner_pairs or set()
        self._lock = threading.Lock()

    def save(
        self,
        body: bytes,
        suffix: str,
        asset_folder: str,
        feed_id: int,
        image_number: int,
        board_id: int | None = None,
    ) -> dict[str, Any]:
        digest = sha256_bytes(body)
        common_board_header = (
            image_number == 1
            and board_id is not None
            and (board_id, digest) in self.common_banner_pairs
        )
        target = _media_asset_target(
            self.root,
            asset_folder,
            feed_id,
            image_number,
            digest,
            suffix,
            common_board_header,
        )
        with self._lock:
            if target.is_file():
                if sha256_file(target) != digest:
                    raise ValueError(f"기존 에셋 해시가 다릅니다: {target}")
                created = False
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                temporary = target.with_name(f"{target.name}.part")
                temporary.write_bytes(body)
                if sha256_file(temporary) != digest:
                    temporary.unlink(missing_ok=True)
                    raise ValueError(f"에셋 저장 검증에 실패했습니다: {target}")
                os.replace(temporary, target)
                created = True
        relative = target.relative_to(self.root).as_posix()
        return {
            "sha256": digest,
            "asset_path": relative,
            "asset_url": f"{self.base_url}/{relative}",
            "bytes": target.stat().st_size,
            "created": created,
            "storage_class": (
                "common-board-header" if common_board_header else "post-copy"
            ),
        }


def _remove_unreferenced_media_assets(
    assets_dir: Path,
    referenced_paths: set[Path],
) -> int:
    """관리 대상 공식 미디어 게시판 폴더에서 참조되지 않는 파일만 제거한다."""

    assets_dir = assets_dir.resolve()
    removed = 0
    for board in MEDIA_BOARDS:
        root = (assets_dir / "assets" / str(board["asset_folder"])).resolve()
        root.relative_to(assets_dir)
        if not root.is_dir():
            continue
        for path in root.rglob("*"):
            resolved = path.resolve()
            if path.is_file() and resolved not in referenced_paths:
                path.unlink()
                removed += 1
        for path in sorted(root.rglob("*"), key=lambda value: len(value.parts), reverse=True):
            if path.is_dir():
                try:
                    path.rmdir()
                except OSError:
                    pass
    return removed


def _cleanup_media_assets_after_run(
    assets_dir: Path,
    referenced_paths: set[Path],
    *,
    max_posts_per_board: int | None,
    crawl_complete: bool,
) -> tuple[int, bool]:
    """성공한 전체 수집에서만 참조되지 않는 기존 미디어 에셋을 제거한다."""

    cleanup_performed = max_posts_per_board is None and crawl_complete
    if not cleanup_performed:
        return 0, False
    return _remove_unreferenced_media_assets(assets_dir, referenced_paths), True


def _stored_images_valid(
    post: dict[str, Any],
    assets_dir: Path,
    common_banner_pairs: set[tuple[int, str]] | None = None,
) -> bool:
    common_banner_pairs = common_banner_pairs or set()
    images = list(post.get("images") or [])
    if [int(image.get("number") or 0) for image in images] != list(range(1, len(images) + 1)):
        return False
    feed_id = int(post.get("feed_id") or 0)
    asset_folder = str(post.get("asset_folder") or "")
    board_id = int(post.get("board_id") or 0)
    if not feed_id or not asset_folder or not board_id:
        return False
    for image in images:
        number = int(image["number"])
        relative = Path(str(image.get("asset_path") or ""))
        path = (assets_dir / relative).resolve()
        try:
            path.relative_to(assets_dir)
        except ValueError:
            return False
        parts = PurePosixPath(relative.as_posix()).parts
        digest = str(image.get("sha256") or "").lower()
        common_board_header = number == 1 and (board_id, digest) in common_banner_pairs
        expected_parts = (
            ("assets", SHARED_FOLDER, digest[:2])
            if common_board_header
            else ("assets", asset_folder, f"{feed_id}-{number}")
        )
        if len(parts) < 3 or tuple(parts[:3]) != expected_parts:
            return False
        expected_storage = "common-board-header" if common_board_header else "post-copy"
        if image.get("asset_storage") not in (None, expected_storage):
            return False
        if not path.is_file() or sha256_file(path) != image.get("sha256"):
            return False
    return True


def _separate_existing_post_assets(
    post: dict[str, Any],
    assets_dir: Path,
    base_url: str,
    common_banner_pairs: set[tuple[int, str]] | None = None,
) -> bool:
    """기존 에셋을 현재의 명시적 공용 배너 규칙에 맞게 마이그레이션한다."""

    common_banner_pairs = common_banner_pairs or set()
    images = list(post.get("images") or [])
    numbers = [int(image.get("number") or 0) for image in images]
    if numbers != list(range(1, len(images) + 1)):
        return False
    feed_id = int(post.get("feed_id") or 0)
    asset_folder = str(post.get("asset_folder") or "")
    board_id = int(post.get("board_id") or 0)
    if not feed_id or not asset_folder or not board_id:
        return False
    updates: list[tuple[dict[str, Any], Path, str, str]] = []
    for image in images:
        digest = str(image.get("sha256") or "").lower()
        source = (assets_dir / Path(str(image.get("asset_path") or ""))).resolve()
        try:
            source.relative_to(assets_dir.resolve())
        except ValueError:
            return False
        if not source.is_file() or sha256_file(source) != digest:
            return False
        suffix = source.suffix.lower()
        if suffix not in IMAGE_SUFFIXES:
            return False
        common_board_header = (
            int(image["number"]) == 1
            and (board_id, digest) in common_banner_pairs
        )
        target = _media_asset_target(
            assets_dir,
            asset_folder,
            feed_id,
            int(image["number"]),
            digest,
            suffix,
            common_board_header,
        )
        if not target.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
        if sha256_file(target) != digest:
            return False
        relative = target.relative_to(assets_dir.resolve()).as_posix()
        storage_class = "common-board-header" if common_board_header else "post-copy"
        updates.append((image, target, relative, storage_class))
    for image, _target, relative, storage_class in updates:
        url = f"{base_url.rstrip('/')}/{relative}"
        image["asset_path"] = relative
        image["asset_url"] = url
        image["local_path"] = url
        image["asset_storage"] = storage_class
    return True


def _completed_post(
    post: dict[str, Any],
    assets_dir: Path,
    expected_board_id: int,
    common_banner_pairs: set[tuple[int, str]] | None = None,
) -> bool:
    if int(post.get("board_id") or 0) != expected_board_id or post.get("failures"):
        return False
    return _stored_images_valid(post, assets_dir, common_banner_pairs)


def _download_asset(
    client: NaverNoticeClient,
    store: AssetStore,
    url: str,
    source_url: str,
    board_id: int,
    asset_folder: str,
    feed_id: int,
    image_number: int,
) -> tuple[dict[str, Any], int]:
    resolved_source_url = url
    try:
        result = client.download(url, source_url)
    except Exception as primary_error:
        fallback_url = _unwrap_dthumb_source(url)
        if fallback_url is None:
            raise
        try:
            result = client.download(fallback_url, source_url)
            resolved_source_url = fallback_url
        except Exception as fallback_error:
            raise RuntimeError(
                f"썸네일과 포함된 원본 이미지 요청 실패: "
                f"썸네일={primary_error}; 원본={fallback_error}"
            ) from fallback_error
    suffix = image_extension(result.final_url, result.content_type)
    saved = store.save(
        result.body,
        suffix,
        asset_folder,
        feed_id,
        image_number,
        board_id,
    )
    return (
        {
            "source_url": url,
            "resolved_source_url": resolved_source_url,
            "asset_path": saved["asset_path"],
            "asset_url": saved["asset_url"],
            "local_path": saved["asset_url"],
            "bytes": saved["bytes"],
            "sha256": saved["sha256"],
            "content_type": result.content_type.split(";", 1)[0],
            "archival_status": result.archive_source,
            "archive_source_url": (
                result.final_url if result.archive_source == "wayback" else ""
            ),
            "asset_storage": saved["storage_class"],
        },
        int(saved["created"]),
    )


def _download_images(
    client: NaverNoticeClient,
    store: AssetStore,
    source_body: str,
    source_url: str,
    board_id: int,
    asset_folder: str,
    feed_id: int,
    workers: int,
) -> tuple[list[dict[str, Any]], list[dict[str, str]], int]:
    sources = list(enumerate(extract_image_urls(source_body), start=1))

    def process(source: tuple[int, str]) -> tuple[dict[str, Any] | None, dict[str, str] | None, int]:
        number, url = source
        try:
            record, created = _download_asset(
                client,
                store,
                url,
                source_url,
                board_id,
                asset_folder,
                feed_id,
                number,
            )
            record["number"] = number
            return record, None, created
        except Exception as exc:
            return None, {"source_url": url, "error": str(exc)}, 0

    if workers > 1 and len(sources) > 1:
        with ThreadPoolExecutor(max_workers=workers) as executor:
            results = list(executor.map(process, sources))
    else:
        results = [process(source) for source in sources]
    records = [record for record, _failure, _created in results if record is not None]
    failures = [failure for _record, failure, _created in results if failure is not None]
    created = sum(created for _record, _failure, created in results)
    records.sort(key=lambda image: int(image["number"]))
    return records, failures, created


def _checkpoint_board(
    assets_dir: Path,
    board: dict[str, Any],
    posts: list[dict[str, Any]],
    api_total_count: int,
    started_at: str,
) -> None:
    board_dir = assets_dir / "metadata" / str(board["asset_folder"])
    failures = [
        {"feed_id": post["feed_id"], "items": post.get("failures") or []}
        for post in posts
        if post.get("failures")
    ]
    json_dump(
        board_dir / "posts.json",
        {
            "schema_version": 1,
            "source": f"{WEB_BASE}/lounge/{LOUNGE_ID}/board/{board['board_id']}",
            "started_at": started_at,
            "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "board_id": int(board["board_id"]),
            "board_name": str(board["board_name"]),
            "asset_folder": str(board["asset_folder"]),
            "api_total_count": api_total_count,
            "archived_count": len(posts),
            "complete": len(posts) == api_total_count and not failures,
            "failures": failures,
            "posts": posts,
        },
    )


def crawl_media_assets(
    assets_dir: Path,
    base_url: str,
    *,
    delay: float,
    timeout: float,
    retries: int,
    workers: int,
    resume: bool,
    common_banners_path: Path = DEFAULT_COMMON_BANNERS_PATH,
    max_posts_per_board: int | None = None,
) -> dict[str, Any]:
    assets_dir = assets_dir.resolve()
    if not base_url.startswith("https://"):
        raise ValueError("에셋 기본 URL은 https://로 시작해야 합니다.")
    common_banner_pairs = load_common_banner_pairs(
        common_banners_path.resolve(),
        COMMON_BANNER_BOARD_IDS,
    )
    assets_dir.mkdir(parents=True, exist_ok=True)
    client = NaverNoticeClient(delay=delay, timeout=timeout, retries=retries)
    store = AssetStore(assets_dir, base_url, common_banner_pairs)
    started_at = datetime.now().astimezone().isoformat(timespec="seconds")
    summaries: list[dict[str, Any]] = []
    all_posts: list[dict[str, Any]] = []
    total_created = 0

    for board in MEDIA_BOARDS:
        board_id = int(board["board_id"])
        items, api_total_count = client.fetch_board_posts(
            board_id,
            max_posts=max_posts_per_board,
        )
        folders = build_folder_names(items)
        previous_path = assets_dir / "metadata" / str(board["asset_folder"]) / "posts.json"
        previous_payload = _load_json(previous_path) if resume else {}
        all_previous_posts = {
            int(post["feed_id"]): post
            for post in previous_payload.get("posts") or []
        }
        for previous_post in all_previous_posts.values():
            _separate_existing_post_assets(
                previous_post,
                assets_dir,
                base_url,
                common_banner_pairs,
            )
        previous_posts = {
            int(post["feed_id"]): post
            for post in previous_payload.get("posts") or []
            if _completed_post(post, assets_dir, board_id, common_banner_pairs)
        }
        board_posts: list[dict[str, Any]] = []
        board_created = 0
        print(
            f"[{board['board_name']}] 목록 {len(items)}개 (API 전체 {api_total_count}개)",
            flush=True,
        )
        for index, item in enumerate(items, start=1):
            list_feed = item.get("feed") or {}
            feed_id = int(list_feed.get("feedId") or 0)
            if feed_id in previous_posts:
                metadata = dict(previous_posts[feed_id])
                for unused_key in (
                    "representative_image_url",
                    "representative_image",
                    "warnings",
                ):
                    metadata.pop(unused_key, None)
                board_posts.append(metadata)
                print(f"[{index}/{len(items)}] {feed_id} 기존 완료 메타데이터 재사용", flush=True)
                continue
            title = str(list_feed.get("title") or feed_id)
            print(f"[{index}/{len(items)}] {feed_id} {title}", flush=True)
            detail_payload = client.fetch_detail(feed_id)
            detail_feed = (detail_payload.get("content") or {}).get("feed") or {}
            source_body = str(detail_feed.get("contents") or list_feed.get("contents") or "")
            source_url = f"{WEB_BASE}/lounge/{LOUNGE_ID}/board/detail/{feed_id}"
            previous_post = all_previous_posts.get(feed_id)
            if previous_post and _stored_images_valid(
                previous_post,
                assets_dir,
                common_banner_pairs,
            ):
                images = list(previous_post.get("images") or [])
                failures = []
                created = 0
            else:
                images, failures, created = _download_images(
                    client,
                    store,
                    source_body,
                    source_url,
                    board_id,
                    str(board["asset_folder"]),
                    feed_id,
                    workers,
                )
            metadata = build_metadata(
                item,
                detail_payload,
                folders[feed_id],
                images,
                source_body,
                source_body,
            )
            metadata.update(
                {
                    "group_name": "공식 미디어",
                    "board_id": board_id,
                    "board_name": str(board["board_name"]),
                    "asset_folder": str(board["asset_folder"]),
                    "source_body": source_body,
                    "source_image_count": len(extract_image_urls(source_body)),
                    "failures": failures,
                }
            )
            board_posts.append(metadata)
            board_created += created
            _checkpoint_board(
                assets_dir,
                board,
                board_posts,
                api_total_count,
                started_at,
            )
        _checkpoint_board(
            assets_dir,
            board,
            board_posts,
            api_total_count,
            started_at,
        )
        board_failures = sum(len(post.get("failures") or []) for post in board_posts)
        summary = {
            "board_id": board_id,
            "board_name": str(board["board_name"]),
            "asset_folder": str(board["asset_folder"]),
            "api_total_count": api_total_count,
            "archived_count": len(board_posts),
            "image_reference_count": sum(len(post.get("images") or []) for post in board_posts),
            "new_asset_count": board_created,
            "failure_count": board_failures,
            "complete": len(board_posts) == api_total_count and board_failures == 0,
        }
        summaries.append(summary)
        all_posts.extend(board_posts)
        total_created += board_created

    asset_records: dict[str, dict[str, Any]] = {}
    for post in all_posts:
        board_id = int(post["board_id"])
        for image in post.get("images") or []:
            digest = str(image["sha256"])
            asset_path = str(image["asset_path"])
            storage_class = str(image.get("asset_storage") or "post-copy")
            record = asset_records.setdefault(
                asset_path,
                {
                    "sha256": digest,
                    "asset_path": asset_path,
                    "asset_url": image["asset_url"],
                    "bytes": int(image["bytes"]),
                    "reference_count": 0,
                    "board_ids": set(),
                    "storage_class": storage_class,
                },
            )
            if record["storage_class"] != storage_class:
                raise ValueError(f"에셋 저장 분류가 일치하지 않습니다: {asset_path}")
            record["reference_count"] += 1
            record["board_ids"].add(board_id)
    assets = []
    for asset_path in sorted(asset_records):
        record = asset_records[asset_path]
        assets.append(
            {
                **record,
                "board_ids": sorted(record["board_ids"]),
            }
        )
    failures = [
        {
            "board_id": post["board_id"],
            "feed_id": post["feed_id"],
            "items": post.get("failures") or [],
        }
        for post in all_posts
        if post.get("failures")
    ]
    referenced_paths = {
        (assets_dir / Path(str(asset["asset_path"]))).resolve()
        for asset in assets
    }
    crawl_complete = not failures and all(board["complete"] for board in summaries)
    removed_orphan_assets, orphan_cleanup_performed = _cleanup_media_assets_after_run(
        assets_dir,
        referenced_paths,
        max_posts_per_board=max_posts_per_board,
        crawl_complete=crawl_complete,
    )
    if not orphan_cleanup_performed:
        cleanup_reason = (
            "--max-posts-per-board 부분 수집"
            if max_posts_per_board is not None
            else "완료되지 않은 전체 수집"
        )
        print(
            f"[에셋 정리 생략] {cleanup_reason}에서는 기존 파일을 보존합니다.",
            flush=True,
        )
    manifest = {
        "schema_version": 3,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "mode": "explicit-common-banner-official-media-assets",
        "source": f"{WEB_BASE}/lounge/{LOUNGE_ID}/board",
        "base_url": base_url.rstrip("/"),
        "reference_count": sum(item["reference_count"] for item in assets),
        "unique_asset_count": len(assets),
        "unique_bytes": sum(item["bytes"] for item in assets),
        "common_asset_count": sum(
            item["storage_class"] == "common-board-header" for item in assets
        ),
        "post_asset_count": sum(item["storage_class"] == "post-copy" for item in assets),
        "new_asset_count": total_created,
        "removed_orphan_assets": removed_orphan_assets,
        "orphan_cleanup_performed": orphan_cleanup_performed,
        "boards": summaries,
        "complete": crawl_complete,
        "failures": failures,
        "assets": assets,
    }
    json_dump(assets_dir / "media-manifest.json", manifest)
    return manifest


def validate_media_assets(
    assets_dir: Path,
    base_url: str,
    common_banners_path: Path = DEFAULT_COMMON_BANNERS_PATH,
) -> dict[str, Any]:
    assets_dir = assets_dir.resolve()
    common_banner_pairs = load_common_banner_pairs(
        common_banners_path.resolve(),
        COMMON_BANNER_BOARD_IDS,
    )
    manifest = _load_json(assets_dir / "media-manifest.json")
    errors: list[str] = []
    if not manifest:
        return {"ok": False, "errors": ["media-manifest.json이 없습니다."]}
    if manifest.get("mode") != "explicit-common-banner-official-media-assets":
        errors.append(
            "미디어 에셋 저장 방식이 explicit-common-banner-official-media-assets가 아닙니다."
        )
    if str(manifest.get("base_url") or "").rstrip("/") != base_url.rstrip("/"):
        errors.append("미디어 에셋 기본 URL이 다릅니다.")
    verified: dict[Path, str] = {}
    referenced_paths: set[Path] = set()
    checked_references = 0
    checked_posts = 0
    for board in MEDIA_BOARDS:
        board_path = assets_dir / "metadata" / str(board["asset_folder"]) / "posts.json"
        payload = _load_json(board_path)
        if not payload:
            errors.append(f"게시판 메타데이터가 없습니다: {board['board_name']}")
            continue
        posts = list(payload.get("posts") or [])
        checked_posts += len(posts)
        if int(payload.get("board_id") or 0) != int(board["board_id"]):
            errors.append(f"게시판 ID가 다릅니다: {board['board_name']}")
        if len(posts) != int(payload.get("api_total_count") or 0):
            errors.append(f"게시판 글 수가 API 전체 수와 다릅니다: {board['board_name']}")
        for post in posts:
            images = list(post.get("images") or [])
            if len(images) != int(post.get("source_image_count") or 0):
                errors.append(f"{post['feed_id']}: 이미지 참조 수가 다릅니다.")
            if post.get("failures"):
                errors.append(f"{post['feed_id']}: 이미지 저장 실패가 남아 있습니다.")
            numbers = [int(image.get("number") or 0) for image in images]
            if numbers != list(range(1, len(images) + 1)):
                errors.append(f"{post['feed_id']}: 이미지 번호가 연속적이지 않습니다.")
            for image in images:
                checked_references += 1
                relative = str(image.get("asset_path") or "")
                number = int(image.get("number") or 0)
                digest = str(image.get("sha256") or "").lower()
                relative_parts = PurePosixPath(relative).parts
                common_board_header = (
                    number == 1
                    and (int(board["board_id"]), digest) in common_banner_pairs
                )
                expected_parts = (
                    ("assets", SHARED_FOLDER, digest[:2])
                    if common_board_header
                    else (
                        "assets",
                        str(board["asset_folder"]),
                        f"{post['feed_id']}-{number}",
                    )
                )
                expected_storage = (
                    "common-board-header" if common_board_header else "post-copy"
                )
                if (
                    len(relative_parts) != 4
                    or tuple(relative_parts[:3]) != expected_parts
                    or Path(relative_parts[3]).stem.lower() != digest
                ):
                    errors.append(f"{post['feed_id']}: 에셋 경로가 다릅니다: {relative}")
                if image.get("asset_storage") != expected_storage:
                    errors.append(f"{post['feed_id']}: 에셋 저장 분류가 다릅니다: {relative}")
                path = (assets_dir / Path(relative)).resolve()
                try:
                    path.relative_to(assets_dir)
                except ValueError:
                    errors.append(f"{post['feed_id']}: 에셋 경로가 저장소 밖입니다: {relative}")
                    continue
                referenced_paths.add(path)
                expected_url = f"{base_url.rstrip('/')}/{PurePosixPath(relative).as_posix()}"
                if image.get("asset_url") != expected_url or image.get("local_path") != expected_url:
                    errors.append(f"{post['feed_id']}: 에셋 URL이 다릅니다: {relative}")
                if not path.is_file():
                    errors.append(f"{post['feed_id']}: 에셋 파일이 없습니다: {relative}")
                    continue
                actual = verified.get(path)
                if actual is None:
                    actual = sha256_file(path)
                    verified[path] = actual
                if actual != image.get("sha256"):
                    errors.append(f"{post['feed_id']}: 에셋 해시가 다릅니다: {relative}")
                if path.stat().st_size != int(image.get("bytes") or -1):
                    errors.append(f"{post['feed_id']}: 에셋 크기가 다릅니다: {relative}")
    manifest_assets = manifest.get("assets") or []
    manifest_paths = {
        (assets_dir / Path(str(asset["asset_path"]))).resolve()
        for asset in manifest_assets
    }
    if len(manifest_paths) != len(manifest_assets):
        errors.append("미디어 메니페스트에 중복 경로가 있습니다.")
    if manifest_paths != referenced_paths:
        errors.append("미디어 메니페스트와 게시글 에셋 참조가 다릅니다.")
    if int(manifest.get("reference_count") or 0) != checked_references:
        errors.append("미디어 메니페스트의 참조 개수가 다릅니다.")
    if int(manifest.get("unique_asset_count") or 0) != len(referenced_paths):
        errors.append("미디어 메니페스트의 고유 에셋 개수가 다릅니다.")
    common_manifest_assets = [
        asset for asset in manifest_assets if asset.get("storage_class") == "common-board-header"
    ]
    post_manifest_assets = [
        asset for asset in manifest_assets if asset.get("storage_class") == "post-copy"
    ]
    if len(common_manifest_assets) + len(post_manifest_assets) != len(manifest_assets):
        errors.append("미디어 메니페스트에 알 수 없는 저장 분류가 있습니다.")
    if int(manifest.get("common_asset_count") or 0) != len(common_manifest_assets):
        errors.append("미디어 메니페스트의 공용 배너 개수가 다릅니다.")
    if int(manifest.get("post_asset_count") or 0) != len(post_manifest_assets):
        errors.append("미디어 메니페스트의 게시글별 에셋 개수가 다릅니다.")
    partial_files = list((assets_dir / "assets").rglob("*.part"))
    if partial_files:
        errors.append(f"완료되지 않은 .part 파일이 {len(partial_files)}개 있습니다.")
    return {
        "ok": not errors,
        "checked_posts": checked_posts,
        "checked_references": checked_references,
        "unique_assets": len(referenced_paths),
        "unique_bytes": sum(path.stat().st_size for path in referenced_paths if path.is_file()),
        "common_assets": len(common_manifest_assets),
        "post_assets": len(post_manifest_assets),
        "partial_files": len(partial_files),
        "errors": errors,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="웹툰을 포함한 공식 미디어 게시판의 메타데이터와 이미지를 에셋 저장소에 저장합니다."
    )
    parser.add_argument("--assets-dir", type=Path, default=DEFAULT_ASSETS_DIR)
    parser.add_argument("--assets-base-url", default=DEFAULT_ASSETS_BASE_URL)
    parser.add_argument(
        "--common-banners",
        type=Path,
        default=DEFAULT_COMMON_BANNERS_PATH,
        help="공용 저장할 게시판 배너 SHA-256 목록",
    )
    parser.add_argument("--delay", type=float, default=0.25)
    parser.add_argument("--timeout", type=float, default=30)
    parser.add_argument("--retries", type=int, default=3)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--max-posts-per-board", type=int)
    parser.add_argument("--validate-only", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    configure_console()
    args = build_parser().parse_args(argv)
    if args.workers < 1 or args.workers > 8:
        raise SystemExit("--workers는 1~8 사이여야 합니다.")
    if args.max_posts_per_board is not None and args.max_posts_per_board < 1:
        raise SystemExit("--max-posts-per-board는 1 이상이어야 합니다.")
    if args.validate_only:
        result = validate_media_assets(
            args.assets_dir,
            args.assets_base_url,
            args.common_banners,
        )
    else:
        manifest = crawl_media_assets(
            args.assets_dir,
            args.assets_base_url,
            delay=args.delay,
            timeout=args.timeout,
            retries=args.retries,
            workers=args.workers,
            resume=args.resume,
            common_banners_path=args.common_banners,
            max_posts_per_board=args.max_posts_per_board,
        )
        result = validate_media_assets(
            args.assets_dir,
            args.assets_base_url,
            args.common_banners,
        )
        result["new_asset_count"] = manifest["new_asset_count"]
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
