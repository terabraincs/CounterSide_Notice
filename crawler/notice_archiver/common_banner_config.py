from __future__ import annotations

import json
import re
from pathlib import Path


SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")


def load_common_banner_pairs(
    path: Path,
    known_board_ids: set[int],
) -> set[tuple[int, str]]:
    """명시적으로 선별한 게시판 공용 배너의 (게시판 ID, 해시)를 읽는다."""

    if not path.is_file():
        raise FileNotFoundError(f"공용 배너 목록이 없습니다: {path}")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if int(payload.get("schema_version") or 0) != 1:
        raise ValueError(f"지원하지 않는 공용 배너 목록 형식입니다: {path}")
    pairs: set[tuple[int, str]] = set()
    for index, item in enumerate(payload.get("banners") or [], start=1):
        board_id = int(item.get("board_id") or 0)
        digest = str(item.get("sha256") or "").lower()
        if board_id not in known_board_ids:
            raise ValueError(f"공용 배너 {index}: 알 수 없는 게시판 ID입니다: {board_id}")
        if not SHA256_PATTERN.fullmatch(digest):
            raise ValueError(f"공용 배너 {index}: 올바르지 않은 SHA-256입니다: {digest}")
        pair = (board_id, digest)
        if pair in pairs:
            raise ValueError(f"공용 배너 {index}: 중복 항목입니다: {board_id}, {digest}")
        pairs.add(pair)
    return pairs
