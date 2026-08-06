#!/usr/bin/env python3
"""공식 미디어 게시판 메타데이터와 이미지를 에셋 저장소에 보존한다."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import os
from pathlib import Path, PurePosixPath
import threading
from typing import Any
from urllib.parse import parse_qs, urlparse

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
MEDIA_BOARDS = (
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


class AssetStore:
    """SHA-256이 같은 기존 파일을 재사용하고 새 이미지만 원자적으로 저장한다."""

    def __init__(self, root: Path, base_url: str) -> None:
        self.root = root.resolve()
        self.base_url = base_url.rstrip("/")
        self._lock = threading.Lock()
        self._paths: dict[str, Path] = {}
        assets_root = self.root / "assets"
        if assets_root.is_dir():
            for path in assets_root.glob("*/*/*"):
                if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES:
                    digest = path.stem.lower()
                    if len(digest) == 64 and digest not in self._paths:
                        self._paths[digest] = path.resolve()

    def save(self, body: bytes, suffix: str, asset_folder: str) -> dict[str, Any]:
        digest = sha256_bytes(body)
        with self._lock:
            existing = self._paths.get(digest)
            if existing is not None:
                if not existing.is_file() or sha256_file(existing) != digest:
                    raise ValueError(f"기존 에셋 해시가 다릅니다: {existing}")
                target = existing
                created = False
            else:
                target = (
                    self.root
                    / "assets"
                    / asset_folder
                    / digest[:2]
                    / f"{digest}{suffix}"
                ).resolve()
                target.relative_to(self.root)
                target.parent.mkdir(parents=True, exist_ok=True)
                temporary = target.with_name(f"{target.name}.part")
                temporary.write_bytes(body)
                if sha256_file(temporary) != digest:
                    temporary.unlink(missing_ok=True)
                    raise ValueError(f"에셋 저장 검증에 실패했습니다: {target}")
                os.replace(temporary, target)
                self._paths[digest] = target
                created = True
        relative = target.relative_to(self.root).as_posix()
        return {
            "sha256": digest,
            "asset_path": relative,
            "asset_url": f"{self.base_url}/{relative}",
            "bytes": target.stat().st_size,
            "created": created,
        }


def _remove_unreferenced_media_assets(
    assets_dir: Path,
    referenced_paths: set[Path],
) -> int:
    """이번 두 게시판 폴더 안에서 본문이 참조하지 않는 파일만 제거한다."""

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


def _stored_images_valid(post: dict[str, Any], assets_dir: Path) -> bool:
    images = list(post.get("images") or [])
    if [int(image.get("number") or 0) for image in images] != list(range(1, len(images) + 1)):
        return False
    for image in images:
        path = (assets_dir / Path(str(image.get("asset_path") or ""))).resolve()
        try:
            path.relative_to(assets_dir)
        except ValueError:
            return False
        if not path.is_file() or sha256_file(path) != image.get("sha256"):
            return False
    return True


def _completed_post(
    post: dict[str, Any],
    assets_dir: Path,
    expected_board_id: int,
) -> bool:
    if int(post.get("board_id") or 0) != expected_board_id or post.get("failures"):
        return False
    return _stored_images_valid(post, assets_dir)


def _download_asset(
    client: NaverNoticeClient,
    store: AssetStore,
    url: str,
    source_url: str,
    asset_folder: str,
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
    saved = store.save(result.body, suffix, asset_folder)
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
        },
        int(saved["created"]),
    )


def _download_images(
    client: NaverNoticeClient,
    store: AssetStore,
    source_body: str,
    source_url: str,
    asset_folder: str,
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
                asset_folder,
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
    max_posts_per_board: int | None = None,
) -> dict[str, Any]:
    assets_dir = assets_dir.resolve()
    if not base_url.startswith("https://"):
        raise ValueError("에셋 기본 URL은 https://로 시작해야 합니다.")
    assets_dir.mkdir(parents=True, exist_ok=True)
    client = NaverNoticeClient(delay=delay, timeout=timeout, retries=retries)
    store = AssetStore(assets_dir, base_url)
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
        previous_posts = {
            int(post["feed_id"]): post
            for post in previous_payload.get("posts") or []
            if _completed_post(post, assets_dir, board_id)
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
            if previous_post and _stored_images_valid(previous_post, assets_dir):
                images = list(previous_post.get("images") or [])
                failures = []
                created = 0
            else:
                images, failures, created = _download_images(
                    client,
                    store,
                    source_body,
                    source_url,
                    str(board["asset_folder"]),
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
            record = asset_records.setdefault(
                digest,
                {
                    "sha256": digest,
                    "asset_path": image["asset_path"],
                    "asset_url": image["asset_url"],
                    "bytes": int(image["bytes"]),
                    "reference_count": 0,
                    "board_ids": set(),
                },
            )
            record["reference_count"] += 1
            record["board_ids"].add(board_id)
    assets = []
    for digest in sorted(asset_records):
        record = asset_records[digest]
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
    removed_orphan_assets = _remove_unreferenced_media_assets(
        assets_dir,
        referenced_paths,
    )
    manifest = {
        "schema_version": 1,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "mode": "pending-official-media-assets",
        "source": f"{WEB_BASE}/lounge/{LOUNGE_ID}/board",
        "base_url": base_url.rstrip("/"),
        "reference_count": sum(item["reference_count"] for item in assets),
        "unique_asset_count": len(assets),
        "unique_bytes": sum(item["bytes"] for item in assets),
        "new_asset_count": total_created,
        "removed_orphan_assets": removed_orphan_assets,
        "boards": summaries,
        "complete": not failures and all(board["complete"] for board in summaries),
        "failures": failures,
        "assets": assets,
    }
    json_dump(assets_dir / "media-manifest.json", manifest)
    return manifest


def validate_media_assets(assets_dir: Path, base_url: str) -> dict[str, Any]:
    assets_dir = assets_dir.resolve()
    manifest = _load_json(assets_dir / "media-manifest.json")
    errors: list[str] = []
    if not manifest:
        return {"ok": False, "errors": ["media-manifest.json이 없습니다."]}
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
    manifest_paths = {
        (assets_dir / Path(str(asset["asset_path"]))).resolve()
        for asset in manifest.get("assets") or []
    }
    if manifest_paths != referenced_paths:
        errors.append("미디어 메니페스트와 게시글 에셋 참조가 다릅니다.")
    if int(manifest.get("reference_count") or 0) != checked_references:
        errors.append("미디어 메니페스트의 참조 개수가 다릅니다.")
    if int(manifest.get("unique_asset_count") or 0) != len(referenced_paths):
        errors.append("미디어 메니페스트의 고유 에셋 개수가 다릅니다.")
    partial_files = list((assets_dir / "assets").rglob("*.part"))
    if partial_files:
        errors.append(f"완료되지 않은 .part 파일이 {len(partial_files)}개 있습니다.")
    return {
        "ok": not errors,
        "checked_posts": checked_posts,
        "checked_references": checked_references,
        "unique_assets": len(referenced_paths),
        "unique_bytes": sum(path.stat().st_size for path in referenced_paths if path.is_file()),
        "partial_files": len(partial_files),
        "errors": errors,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="공식 미디어 믹스와 일러스트/프로필 게시판의 메타데이터와 이미지를 에셋 저장소에 저장합니다."
    )
    parser.add_argument("--assets-dir", type=Path, default=DEFAULT_ASSETS_DIR)
    parser.add_argument("--assets-base-url", default=DEFAULT_ASSETS_BASE_URL)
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
        result = validate_media_assets(args.assets_dir, args.assets_base_url)
    else:
        manifest = crawl_media_assets(
            args.assets_dir,
            args.assets_base_url,
            delay=args.delay,
            timeout=args.timeout,
            retries=args.retries,
            workers=args.workers,
            resume=args.resume,
            max_posts_per_board=args.max_posts_per_board,
        )
        result = validate_media_assets(args.assets_dir, args.assets_base_url)
        result["new_asset_count"] = manifest["new_asset_count"]
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
