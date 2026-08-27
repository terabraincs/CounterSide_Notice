#!/usr/bin/env python3
"""현재 아카이브의 자리표시자 이미지를 이전 검증본에서 복구한다."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
from typing import Any

from naver_notice_archiver import (
    deduplicate_archive_images,
    json_dump,
    sha256_file,
    validate_archive,
)


SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
DEFAULT_ARCHIVE_DIR = PROJECT_ROOT / "Notice"
DEFAULT_BACKUP_ROOT = PROJECT_ROOT.parent / "CounterSide_Notice_Assets" / "old"
DEFAULT_FALLBACK_ARCHIVE_DIR = DEFAULT_BACKUP_ROOT / "CounterSide_Notice" / "Notice"
DEFAULT_FALLBACK_ASSETS_DIR = DEFAULT_BACKUP_ROOT / "CounterSide_Notice_Assets"


def _metadata_by_feed(root: Path) -> dict[int, tuple[Path, dict[str, Any]]]:
    result: dict[int, tuple[Path, dict[str, Any]]] = {}
    for path in root.glob("boards/*/posts/*/metadata.json"):
        payload = json.loads(path.read_text(encoding="utf-8"))
        feed_id = int(payload.get("feed_id") or 0)
        if not feed_id:
            raise ValueError(f"게시글 번호가 없는 메타데이터입니다: {path}")
        if feed_id in result:
            raise ValueError(f"게시글 번호가 중복되었습니다: {feed_id}")
        result[feed_id] = (path, payload)
    return result


def _fallback_source(
    fallback_post_dir: Path,
    fallback_assets_dir: Path,
    image: dict[str, Any],
) -> Path:
    asset_path = str(image.get("asset_path") or "")
    if asset_path:
        source = (fallback_assets_dir / Path(asset_path)).resolve()
        source.relative_to(fallback_assets_dir.resolve())
        if source.is_file():
            return source
    local_path = str(image.get("local_path") or "")
    if local_path and not local_path.startswith(("http://", "https://")):
        source = (fallback_post_dir / Path(local_path)).resolve()
        source.relative_to(fallback_post_dir.parents[3].resolve())
        if source.is_file():
            return source
    raise FileNotFoundError(f"이전 원본 이미지를 찾을 수 없습니다: {image.get('source_url')}")


def restore_missing_images(
    archive_dir: Path,
    fallback_archive_dir: Path,
    fallback_assets_dir: Path,
) -> dict[str, Any]:
    archive_dir = archive_dir.resolve()
    fallback_archive_dir = fallback_archive_dir.resolve()
    fallback_assets_dir = fallback_assets_dir.resolve()
    current = _metadata_by_feed(archive_dir)
    fallback = _metadata_by_feed(fallback_archive_dir)
    shared_dir = archive_dir / "assets" / "images"
    shared_dir.mkdir(parents=True, exist_ok=True)
    placeholder_paths: set[Path] = set()
    restored: list[dict[str, Any]] = []

    for feed_id, (metadata_path, metadata) in current.items():
        missing = [
            image
            for image in metadata.get("images") or []
            if image.get("archival_status") == "placeholder"
        ]
        if not missing:
            continue
        fallback_entry = fallback.get(feed_id)
        if fallback_entry is None:
            raise FileNotFoundError(f"이전 아카이브에 게시글이 없습니다: {feed_id}")
        fallback_path, fallback_metadata = fallback_entry
        fallback_images = {
            int(image.get("number") or 0): image
            for image in fallback_metadata.get("images") or []
        }
        post_dir = metadata_path.parent
        for image in missing:
            number = int(image.get("number") or 0)
            previous = fallback_images.get(number)
            if previous is None or previous.get("archival_status") == "placeholder":
                raise ValueError(f"{feed_id}: 이미지 {number}의 이전 원본이 없습니다.")
            if str(previous.get("source_url") or "") != str(image.get("source_url") or ""):
                raise ValueError(f"{feed_id}: 이미지 {number}의 원본 URL이 다릅니다.")
            old_placeholder = (post_dir / Path(str(image["local_path"]))).resolve()
            old_placeholder.relative_to(archive_dir)
            placeholder_paths.add(old_placeholder)
            source = _fallback_source(
                fallback_path.parent,
                fallback_assets_dir,
                previous,
            )
            digest = str(previous.get("sha256") or "").lower()
            if sha256_file(source) != digest:
                raise ValueError(f"{feed_id}: 이전 이미지 {number}의 해시가 다릅니다.")
            suffix = source.suffix.lower()
            if suffix == ".jpeg":
                suffix = ".jpg"
            target = shared_dir / f"{digest}{suffix}"
            if target.is_file():
                if sha256_file(target) != digest:
                    raise ValueError(f"기존 공용 이미지의 해시가 다릅니다: {target}")
            else:
                shutil.copy2(source, target)
            local_path = Path(os.path.relpath(target, post_dir)).as_posix()
            replacement = {
                key: value
                for key, value in previous.items()
                if key not in {"asset_path", "asset_url", "asset_storage", "local_path"}
            }
            replacement["number"] = number
            replacement["source_url"] = str(image["source_url"])
            replacement["local_path"] = local_path
            image.clear()
            image.update(replacement)
            restored.append(
                {
                    "feed_id": feed_id,
                    "image_number": number,
                    "sha256": digest,
                    "source": str(source),
                }
            )
        json_dump(metadata_path, metadata)

    deduplicate_archive_images(archive_dir)
    referenced: set[Path] = set()
    for metadata_path, metadata in _metadata_by_feed(archive_dir).values():
        for image in metadata.get("images") or []:
            referenced.add((metadata_path.parent / Path(str(image["local_path"]))).resolve())
    removed_placeholders = 0
    for path in placeholder_paths:
        if path.is_file() and path not in referenced:
            path.unlink()
            removed_placeholders += 1
    validation = validate_archive(archive_dir)
    json_dump(archive_dir / "validation.json", validation)
    return {
        "restored_count": len(restored),
        "removed_placeholders": removed_placeholders,
        "restored": restored,
        "validation": validation,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="자리표시자 이미지를 이전 검증본의 원본 파일로 복구합니다."
    )
    parser.add_argument("--archive-dir", type=Path, default=DEFAULT_ARCHIVE_DIR)
    parser.add_argument(
        "--fallback-archive-dir",
        type=Path,
        default=DEFAULT_FALLBACK_ARCHIVE_DIR,
    )
    parser.add_argument(
        "--fallback-assets-dir",
        type=Path,
        default=DEFAULT_FALLBACK_ASSETS_DIR,
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result = restore_missing_images(
        args.archive_dir,
        args.fallback_archive_dir,
        args.fallback_assets_dir,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["validation"]["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
