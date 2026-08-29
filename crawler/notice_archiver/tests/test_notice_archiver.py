import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from naver_notice_archiver import (
    ARCHIVE_CSS,
    ARCHIVE_REPOSITORY_URL,
    BOARD_GROUPS,
    HttpResult,
    NoticeArchiver,
    OfficialBoardsArchiver,
    build_folder_names,
    count_empty_oembed_modules,
    count_safe_youtube_iframes,
    count_v2_oembed_modules,
    download_post_images,
    extract_image_urls,
    format_display_date,
    format_display_datetime,
    image_extension,
    localize_html,
    normalize_display_text,
    render_board_shortcut_links,
    render_archive_footer,
    source_image_url,
    validate_archive,
)
from prepare_github_pages import (
    DEFAULT_COMMON_BANNERS_PATH,
    _asset_location,
    _load_common_banner_pairs,
    _remove_orphan_managed_assets,
    externalize_archive_images,
    validate_split_archive,
)
from build_comics_pages import _asset_url, _numbered_images
from build_media_pages import (
    MEDIA_PAGE_BOARDS,
    _build_post as _build_media_post,
    merge_media_group,
    parse_link_cards,
    restore_safe_youtube_embeds,
)
from crawl_media_assets import (
    MEDIA_BOARDS,
    AssetStore,
    _cleanup_media_assets_after_run,
    _completed_post,
    _remove_unreferenced_media_assets,
    _separate_existing_post_assets,
    _unwrap_dthumb_source,
)


class HelperTests(unittest.TestCase):
    def test_archive_footer_contains_collection_time_repository_and_notices(self) -> None:
        footer = render_archive_footer("2026-08-26T21:58:48+09:00")
        self.assertIn('class="archive-footer"', footer)
        self.assertIn("수집 시각: 2026.08.26 21:58:48 KST", footer)
        self.assertIn(f'href="{ARCHIVE_REPOSITORY_URL}"', footer)
        self.assertIn('target="_blank" rel="noopener noreferrer"', footer)
        self.assertIn(
            "게시글 크롤링 및 웹페이지 제작에는 ChatGPT가 사용되었습니다.",
            footer,
        )
        self.assertIn(
            "해당 웹페이지, 리포지토리는 자료를 소유, 권리를 주장하지 않습니다. "
            "모든 권리는 Studiobside Co., Ltd에게 있습니다.",
            footer,
        )

    def test_all_four_official_webtoon_banner_variants_are_selected(self) -> None:
        pairs = _load_common_banner_pairs(DEFAULT_COMMON_BANNERS_PATH)
        expected = {
            (24, "6d8083f0d0c0140bd1b033438e4fa7757263f31fde98cd2c89f38523f7bec098"),
            (24, "a1c026f5245e5ad2d778e626d4a53f8534648044963daeeae7ad94ca75900e13"),
            (24, "da036f93d5a4fbe861f04c2aaead1a94bfe8a391b4081902a7267f539f2fc6ed"),
            (24, "ba56c2774b4ecb7fa281950036ad2aeca3d2ab98bd28cddd624de64cc6ea7357"),
        }
        self.assertTrue(expected.issubset(pairs))

    def test_unified_media_crawler_and_builder_cover_all_four_boards(self) -> None:
        expected = [23, 24, 26, 30]
        self.assertEqual([board["board_id"] for board in MEDIA_BOARDS], expected)
        self.assertEqual([board["board_id"] for board in MEDIA_PAGE_BOARDS], expected)

    def test_only_explicitly_selected_images_are_common_board_headers(self) -> None:
        digest = "a" * 64
        other = "b" * 64
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "common_banners.json"
            path.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "banners": [
                            {"board_id": 11, "label": "테스트", "sha256": digest}
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            self.assertEqual(_load_common_banner_pairs(path), {(11, digest)})
        self.assertIn(
            "assets/00-shared/aa/",
            _asset_location(
                digest,
                ".png",
                board_id=11,
                feed_id=101,
                image_number=1,
                common_board_header=True,
            ),
        )
        self.assertIn(
            "assets/11-notice/101-2/",
            _asset_location(
                other,
                ".png",
                board_id=11,
                feed_id=101,
                image_number=2,
                common_board_header=False,
            ),
        )

    def test_media_board_name_with_slash_uses_single_safe_folder(self) -> None:
        metadata, _source_body, _body = _build_media_post(
            {
                "feed_id": 30,
                "folder": "테스트 게시글",
                "title": "테스트 게시글",
                "author": "GM",
                "source_body": "<p>본문</p>",
                "images": [],
            },
            board={"board_id": 30, "board_name": "일러스트/프로필"},
            base_url="https://raw.example/repository/main",
        )
        self.assertEqual(metadata["board_folder"], "일러스트_프로필")
        self.assertEqual(
            metadata["local_url"],
            "boards/일러스트_프로필/posts/테스트 게시글/index.html",
        )

    def test_media_navigation_contains_all_four_boards(self) -> None:
        links = render_board_shortcut_links("../", "공식 미디어 믹스")
        self.assertIn(">가이드 웹툰</a>", links)
        self.assertIn(">공식 웹툰</a>", links)
        self.assertIn('class="is-active" aria-current="page">공식 미디어 믹스</a>', links)
        self.assertIn(">일러스트/프로필</a>", links)

    def test_media_group_merge_preserves_other_media_boards(self) -> None:
        groups = [
            {"group_name": "공지사항", "boards": [{"board_id": 11}]},
            {
                "group_name": "공식 미디어",
                "boards": [
                    {"board_id": 23, "board_name": "가이드 웹툰"},
                    {"board_id": 24, "board_name": "공식 웹툰"},
                ],
            },
        ]
        merged = merge_media_group(
            groups,
            [
                {"board_id": 26, "board_name": "공식 미디어 믹스"},
                {"board_id": 30, "board_name": "일러스트/프로필"},
            ],
        )
        media = next(group for group in merged if group["group_name"] == "공식 미디어")
        self.assertEqual([board["board_id"] for board in media["boards"]], [23, 24, 26, 30])

    def test_media_youtube_oembed_is_restored_without_source_script(self) -> None:
        source = (
            '<div class="se-module se-module-oembed se-is-progress" '
            'style="padding-top:56.25%;"></div>'
            '<script type="text/data" data-module-v2="'
            '{&quot;type&quot;:&quot;v2_oembed&quot;,&quot;data&quot;:'
            '{&quot;inputUrl&quot;:&quot;https://youtu.be/abcDEF_1234&quot;,'
            '&quot;title&quot;:&quot;테스트 동영상&quot;}}"></script>'
        )
        restored, count = restore_safe_youtube_embeds(source)
        localized = localize_html(restored, {}, {})
        self.assertEqual(count, 1)
        self.assertIn("https://www.youtube-nocookie.com/embed/abcDEF_1234", localized)
        self.assertIn('class="se-module se-module-oembed media-embed"', localized)
        self.assertNotIn("<script", localized)

    def test_media_oglink_card_preserves_structure_and_localizes_thumbnail(self) -> None:
        source_url = "https://thumbnail.example/card.jpg"
        target_url = "https://example.com/download?id=123"
        source_body = (
            '<div class="se-component se-oglink se-l-large_image">'
            '<div class="se-module se-module-oglink">'
            f'<a href="{target_url}" class="se-oglink-thumbnail" target="_blank">'
            f'<img src="{source_url}" class="se-oglink-thumbnail-resource" alt=""></a>'
            f'<a href="{target_url}" class="se-oglink-info" target="_blank">'
            '<div class="se-oglink-info-container">'
            '<strong class="se-oglink-title">다운로드</strong>'
            '<p class="se-oglink-summary">링크 카드 설명</p>'
            '<p class="se-oglink-url">example.com</p>'
            '</div></a></div>'
            '<script type="text/data" data-module="'
            '{&quot;type&quot;:&quot;v2_oglink&quot;}"></script></div>'
        )
        metadata, _source, body = _build_media_post(
            {
                "feed_id": 1543780,
                "folder": "링크 카드",
                "title": "링크 카드",
                "author": "GM",
                "source_body": source_body,
                "images": [
                    {
                        "source_url": source_url,
                        "resolved_source_url": source_url,
                        "archival_status": "live",
                        "asset_path": "assets/26-official-media-mix/aa/card.jpg",
                    }
                ],
            },
            board={"board_id": 26, "board_name": "공식 미디어 믹스"},
            base_url="https://raw.example/repository/main",
        )
        cards = parse_link_cards(body)
        self.assertEqual(metadata["link_card_count"], 1)
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["hrefs"], [target_url, target_url])
        self.assertEqual(cards[0]["title"], "다운로드")
        self.assertEqual(cards[0]["summary"], "링크 카드 설명")
        self.assertEqual(cards[0]["url"], "example.com")
        self.assertEqual(
            cards[0]["thumbnail_sources"],
            ["https://raw.example/repository/main/assets/26-official-media-mix/aa/card.jpg"],
        )
        self.assertNotIn("hidden_link_thumbnail_count", metadata)
        self.assertNotIn("<script", body)

    def test_media_oglink_hides_wayback_thumbnail_but_preserves_card_and_asset(self) -> None:
        source_url = "https://thumbnail.example/missing-card.jpg"
        target_url = "https://example.com/download?id=456"
        source_body = (
            '<div class="se-module se-module-image">'
            f'<img src="{source_url}" class="se-image-resource" alt=""></div>'
            '<div class="se-component se-oglink se-l-large_image">'
            '<div class="se-module se-module-oglink">'
            f'<a href="{target_url}" class="se-oglink-thumbnail" target="_blank">'
            f'<img src="{source_url}" class="se-oglink-thumbnail-resource" alt=""></a>'
            f'<a href="{target_url}" class="se-oglink-info" target="_blank">'
            '<div class="se-oglink-info-container">'
            '<strong class="se-oglink-title">다운로드</strong>'
            '<p class="se-oglink-summary">링크 카드 설명</p>'
            '<p class="se-oglink-url">example.com</p>'
            '</div></a></div></div>'
        )
        metadata, preserved_source, body = _build_media_post(
            {
                "feed_id": 1543780,
                "folder": "링크 카드",
                "title": "링크 카드",
                "author": "GM",
                "source_body": source_body,
                "images": [
                    {
                        "source_url": source_url,
                        "resolved_source_url": "https://origin.example/missing-card.jpg",
                        "archival_status": "wayback",
                        "asset_path": "assets/26-official-media-mix/aa/card.jpg",
                    }
                ],
            },
            board={"board_id": 26, "board_name": "공식 미디어 믹스"},
            base_url="https://raw.example/repository/main",
        )
        cards = parse_link_cards(body)
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["hrefs"], [target_url])
        self.assertEqual(cards[0]["thumbnail_sources"], [])
        self.assertEqual(cards[0]["title"], "다운로드")
        self.assertEqual(cards[0]["summary"], "링크 카드 설명")
        self.assertEqual(cards[0]["url"], "example.com")
        self.assertIn("se-oglink-thumbnail-resource", preserved_source)
        self.assertNotIn("se-oglink-thumbnail-resource", body)
        self.assertEqual(
            body.count("https://raw.example/repository/main/assets/26-official-media-mix/aa/card.jpg"),
            1,
        )
        self.assertEqual(metadata["image_count"], 1)
        self.assertEqual(metadata["hidden_link_thumbnail_count"], 1)
        self.assertEqual(
            metadata["images"][0]["asset_url"],
            "https://raw.example/repository/main/assets/26-official-media-mix/aa/card.jpg",
        )

    def test_archive_css_styles_smarteditor_oglink_as_lounge_card(self) -> None:
        for selector in (
            ".notice-content .se-module-oglink",
            ".notice-content .se-oglink-thumbnail",
            ".notice-content .se-oglink-thumbnail-resource",
            ".notice-content .se-oglink-info",
            ".notice-content .se-oglink-title",
            ".notice-content .se-oglink-summary",
            ".notice-content .se-oglink-url",
        ):
            self.assertIn(selector, ARCHIVE_CSS)
        self.assertIn("width: min(100%, 494px)", ARCHIVE_CSS)
        self.assertIn("aspect-ratio: 5 / 3", ARCHIVE_CSS)
        self.assertIn("background: #f5f6f9", ARCHIVE_CSS)
        self.assertIn(".se-oglink-thumbnail::after", ARCHIVE_CSS)
        self.assertIn(".se-module-oglink > .se-oglink-info:first-child", ARCHIVE_CSS)
        self.assertIn("box-shadow: 0 1px 4px rgba(0, 0, 0, .12)", ARCHIVE_CSS)
        self.assertIn("text-overflow: ellipsis", ARCHIVE_CSS)

    def test_notice_localizer_restores_safe_youtube_oembed(self) -> None:
        source = (
            '<div class="se-module se-module-oembed se-is-progress"></div>'
            '<script type="text/data" data-module="'
            '{&quot;type&quot;:&quot;v2_oembed&quot;,&quot;data&quot;:'
            '{&quot;inputUrl&quot;:&quot;https://youtu.be/abcDEF_1234&quot;,'
            '&quot;title&quot;:&quot;테스트 동영상&quot;}}"></script>'
        )
        localized = localize_html(source, {}, {})
        self.assertEqual(count_v2_oembed_modules(source), 1)
        self.assertEqual(count_safe_youtube_iframes(localized), 1)
        self.assertEqual(count_empty_oembed_modules(localized), 0)
        self.assertNotIn("<script", localized)

    def test_media_cleanup_removes_only_unreferenced_pending_assets(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            kept = root / "assets" / "26-official-media-mix" / "aa" / "kept.png"
            removed = root / "assets" / "26-official-media-mix" / "bb" / "removed.png"
            unrelated = root / "assets" / "11-notice" / "cc" / "unrelated.png"
            for path in (kept, removed, unrelated):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(path.name.encode("utf-8"))

            removed_count = _remove_unreferenced_media_assets(root, {kept.resolve()})

            self.assertEqual(removed_count, 1)
            self.assertTrue(kept.is_file())
            self.assertFalse(removed.exists())
            self.assertTrue(unrelated.is_file())

    def test_partial_media_crawl_skips_orphan_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            kept = root / "assets" / "26-official-media-mix" / "1-1" / "kept.png"
            outside_partial_result = (
                root / "assets" / "26-official-media-mix" / "2-1" / "existing.png"
            )
            for path in (kept, outside_partial_result):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(path.name.encode("utf-8"))

            removed_count, cleanup_performed = _cleanup_media_assets_after_run(
                root,
                {kept.resolve()},
                max_posts_per_board=1,
                crawl_complete=True,
            )

            self.assertEqual(removed_count, 0)
            self.assertFalse(cleanup_performed)
            self.assertTrue(kept.is_file())
            self.assertTrue(outside_partial_result.is_file())

    def test_incomplete_media_crawl_skips_orphan_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            existing = (
                root / "assets" / "30-illustration-profile" / "1-1" / "existing.png"
            )
            existing.parent.mkdir(parents=True, exist_ok=True)
            existing.write_bytes(b"existing")

            removed_count, cleanup_performed = _cleanup_media_assets_after_run(
                root,
                set(),
                max_posts_per_board=None,
                crawl_complete=False,
            )

            self.assertEqual(removed_count, 0)
            self.assertFalse(cleanup_performed)
            self.assertTrue(existing.is_file())

    def test_complete_media_crawl_performs_orphan_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            existing = (
                root / "assets" / "30-illustration-profile" / "1-1" / "existing.png"
            )
            existing.parent.mkdir(parents=True, exist_ok=True)
            existing.write_bytes(b"existing")

            removed_count, cleanup_performed = _cleanup_media_assets_after_run(
                root,
                set(),
                max_posts_per_board=None,
                crawl_complete=True,
            )

            self.assertEqual(removed_count, 1)
            self.assertTrue(cleanup_performed)
            self.assertFalse(existing.exists())

    def test_notice_asset_cleanup_preserves_pending_media_folders(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            assets_dir = Path(temp_dir)
            digest = "a" * 64
            pending = (
                assets_dir
                / "assets"
                / "26-official-media-mix"
                / digest[:2]
                / f"{digest}.png"
            )
            pending.parent.mkdir(parents=True)
            pending.write_bytes(b"pending-media")

            removed = _remove_orphan_managed_assets(assets_dir, set())

            self.assertEqual(removed, 0)
            self.assertTrue(pending.is_file())

    def test_notice_asset_cleanup_preserves_selected_media_common_banner(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            assets_dir = Path(temp_dir)
            digest = "a" * 64
            banner = assets_dir / "assets" / "00-shared" / digest[:2] / f"{digest}.jpg"
            banner.parent.mkdir(parents=True)
            banner.write_bytes(b"media-common-banner")

            removed = _remove_orphan_managed_assets(
                assets_dir,
                set(),
                {digest},
            )

            self.assertEqual(removed, 0)
            self.assertTrue(banner.is_file())

    def test_dthumb_fallback_extracts_quoted_original_url(self) -> None:
        wrapped = (
            "https://dthumb-phinf.pstatic.net/?src=%22https%3A%2F%2Fexample.com%2F"
            "%25EA%25B5%25AD%25EB%25AC%25B8.jpg%22&type=ff500_300"
        )
        self.assertEqual(
            _unwrap_dthumb_source(wrapped),
            "https://example.com/%EA%B5%AD%EB%AC%B8.jpg",
        )

    def test_media_asset_store_keeps_duplicate_references_separate(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            store = AssetStore(root, "https://raw.example/assets")
            first = store.save(
                b"same-image", ".png", "30-illustration-profile", 1674864, 1
            )
            second = store.save(
                b"same-image", ".png", "30-illustration-profile", 1674864, 2
            )

            self.assertTrue(first["created"])
            self.assertTrue(second["created"])
            self.assertNotEqual(first["asset_path"], second["asset_path"])
            self.assertIn("/1674864-1/", first["asset_path"])
            self.assertIn("/1674864-2/", second["asset_path"])
            self.assertTrue(
                _completed_post(
                    {
                        "feed_id": 1674864,
                        "board_id": 30,
                        "asset_folder": "30-illustration-profile",
                        "images": [
                            {
                                "number": 1,
                                "asset_path": first["asset_path"],
                                "sha256": first["sha256"],
                            },
                            {
                                "number": 2,
                                "asset_path": second["asset_path"],
                                "sha256": second["sha256"],
                            },
                        ],
                        "representative_image_url": "",
                        "representative_image": None,
                        "failures": [],
                    },
                    root,
                    30,
                )
            )

    def test_media_asset_store_shares_only_selected_first_image_banner(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            body = b"selected-webtoon-banner"
            digest = hashlib.sha256(body).hexdigest()
            store = AssetStore(
                root,
                "https://raw.example/assets",
                {(24, digest)},
            )
            first = store.save(
                body, ".jpg", "24-official-webtoon", 100, 1, 24
            )
            second = store.save(
                body, ".jpg", "24-official-webtoon", 200, 1, 24
            )
            non_header = store.save(
                body, ".jpg", "24-official-webtoon", 200, 2, 24
            )

            self.assertEqual(first["asset_path"], second["asset_path"])
            self.assertEqual(first["storage_class"], "common-board-header")
            self.assertFalse(second["created"])
            self.assertEqual(non_header["storage_class"], "post-copy")
            self.assertNotEqual(first["asset_path"], non_header["asset_path"])

    def test_existing_media_hash_asset_is_copied_per_image_reference(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            digest = "a" * 64
            legacy = root / "assets" / "30-illustration-profile" / "aa" / f"{digest}.png"
            legacy.parent.mkdir(parents=True)
            legacy.write_bytes(b"legacy")
            actual_digest = hashlib.sha256(b"legacy").hexdigest()
            renamed = legacy.with_name(f"{actual_digest}.png")
            legacy.rename(renamed)
            post = {
                "feed_id": 123,
                "board_id": 30,
                "asset_folder": "30-illustration-profile",
                "images": [
                    {"number": 1, "asset_path": renamed.relative_to(root).as_posix(), "sha256": actual_digest},
                    {"number": 2, "asset_path": renamed.relative_to(root).as_posix(), "sha256": actual_digest},
                ],
            }

            self.assertTrue(
                _separate_existing_post_assets(post, root, "https://raw.example/assets")
            )
            self.assertNotEqual(post["images"][0]["asset_path"], post["images"][1]["asset_path"])
            self.assertIn("/123-1/", post["images"][0]["asset_path"])
            self.assertIn("/123-2/", post["images"][1]["asset_path"])
            self.assertTrue(_completed_post(post, root, 30))

    def test_comic_asset_url_encodes_korean_spaces_and_percent(self) -> None:
        url = _asset_url(
            "https://raw.githubusercontent.com/example/repo/main",
            "KOR/공식 웹툰/[웹툰] 쿨 100%_/1.jpg",
        )
        self.assertEqual(
            url,
            "https://raw.githubusercontent.com/example/repo/main/"
            "KOR/%EA%B3%B5%EC%8B%9D%20%EC%9B%B9%ED%88%B0/"
            "%5B%EC%9B%B9%ED%88%B0%5D%20%EC%BF%A8%20100%25_/1.jpg",
        )

    def test_comic_images_require_continuous_numeric_names(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            folder = Path(temp_dir)
            (folder / "1.jpg").write_bytes(b"one")
            (folder / "2.png").write_bytes(b"two")
            self.assertEqual(
                [path.name for path in _numbered_images(folder)],
                ["1.jpg", "2.png"],
            )
            (folder / "2.png").rename(folder / "3.png")
            with self.assertRaises(ValueError):
                _numbered_images(folder)

    def test_display_date_uses_dot_separated_day(self) -> None:
        self.assertEqual(format_display_date("2023-02-07T12:34:56"), "2023.02.07")
        self.assertEqual(format_display_date("20230207123456"), "2023.02.07")
        self.assertEqual(
            format_display_datetime("2026-08-01T02:15:19+00:00"),
            "2026.08.01 11:15:19 KST",
        )

    def test_folder_names_use_title_and_resolve_duplicates(self) -> None:
        items = [
            {"feed": {"feedId": 1, "title": "공지: 테스트"}},
            {"feed": {"feedId": 2, "title": "공지: 테스트"}},
        ]
        names = build_folder_names(items)
        self.assertEqual(names[1], "공지_ 테스트")
        self.assertEqual(names[2], "공지_ 테스트 (2)")

    def test_title_entity_and_feff_are_normalized_once_for_folder(self) -> None:
        raw = "\ufeff화이트 데이&#x1f36d; 테스트\ufeff"
        self.assertEqual(normalize_display_text(raw), "화이트 데이🍭 테스트")
        self.assertEqual(normalize_display_text("&amp;#x1f36d;"), "&#x1f36d;")
        names = build_folder_names([{"feed": {"feedId": 1, "title": raw}}])
        self.assertEqual(names[1], "화이트 데이🍭 테스트")

    def test_media_title_and_folder_remove_feff(self) -> None:
        metadata, _source_body, _body = _build_media_post(
            {
                "feed_id": 30,
                "folder": "[일러스트] \ufeff호라이즌 파이낸스",
                "title": "[일러스트] \ufeff호라이즌 파이낸스",
                "source_body": "<p>본문</p>",
                "images": [],
            },
            board={"board_id": 30, "board_name": "일러스트/프로필"},
            base_url="https://raw.example/repository/main",
        )
        self.assertEqual(metadata["title"], "[일러스트] 호라이즌 파이낸스")
        self.assertEqual(metadata["folder"], "[일러스트] 호라이즌 파이낸스")

    def test_original_naver_image_url_removes_only_resize_query(self) -> None:
        url = "https://nng-phinf.pstatic.net/a/image.PNG?type=w1678&token=abc"
        self.assertEqual(
            source_image_url(url),
            "https://nng-phinf.pstatic.net/a/image.PNG?token=abc",
        )
        self.assertEqual(image_extension(url, "image/png; charset=binary"), ".png")
        thumbnail = "https://dthumb-phinf.pstatic.net/?src=video.jpg&type=ff500_300"
        self.assertEqual(source_image_url(thumbnail), thumbnail)

    def test_localizer_keeps_structure_and_removes_script(self) -> None:
        source = (
            '<div class="se-main-container"><img class="se-image-resource" '
            'src="https://nng-phinf.pstatic.net/a.png?type=w1678">'
            '<a href="/lounge/COUNTERSIDE/board/detail/20">다음 공지</a>'
            '<script>alert(1)</script><p onclick="bad()">본문</p></div>'
        )
        images = extract_image_urls(source)
        self.assertEqual(images, ["https://nng-phinf.pstatic.net/a.png"])
        result = localize_html(
            source,
            {images[0]: "images/1.png"},
            {20: "다음 공지"},
        )
        self.assertIn('class="se-main-container"', result)
        self.assertIn('src="images/1.png"', result)
        self.assertIn('href="../다음 공지/index.html"', result)
        self.assertNotIn("script", result)
        self.assertNotIn("onclick", result)


class FakeClient:
    def __init__(self) -> None:
        self.image_requests = []

    def fetch_all_notices(self, max_posts=None):
        item = {
            "feed": {
                "feedId": 100,
                "title": "테스트 공지",
                "contents": "",
                "createdDate": "20260801120000",
                "updatedDate": "20260801121000",
                "pinned": True,
            },
            "user": {"nickname": "GM"},
            "board": {"boardId": 11, "boardName": "공지사항"},
        }
        return [item], 1

    def fetch_detail(self, feed_id):
        return {
            "content": {
                "feed": {
                    "feedId": feed_id,
                    "title": "테스트 공지",
                    "createdDate": "20260801120000",
                    "updatedDate": "20260801121000",
                    "contents": (
                        '<div class="se-viewer"><p>본문</p>'
                        '<img src="https://nng-phinf.pstatic.net/a/test.png?type=w1678">'
                        "</div>"
                    ),
                },
                "user": {"nickname": "GM"},
                "board": {"boardId": 11, "boardName": "공지사항"},
                "comment": {"totalCount": 2},
                "readCount": 30,
                "buff": {"buffCount": 4, "nerfCount": 0},
            }
        }

    def download(self, url, referer):
        self.image_requests.append((url, referer))
        return HttpResult(b"fake-png", "image/png", url)


class MissingImageClient:
    def download(self, url, referer):
        raise RuntimeError("원본과 보관본 없음")


class MultiBoardFakeClient(FakeClient):
    def __init__(self) -> None:
        super().__init__()
        self.detail_calls = 0
        self.boards = {
            int(board["board_id"]): str(board["board_name"])
            for group in BOARD_GROUPS
            for board in group["boards"]
        }

    def fetch_board_posts(self, board_id, max_posts=None):
        name = self.boards[board_id]
        feed_id = 1000 + board_id
        return [
            {
                "feed": {
                    "feedId": feed_id,
                    "title": f"{name} 테스트",
                    "contents": "",
                    "createdDate": "20260801120000",
                    "updatedDate": "20260801121000",
                    "pinned": board_id == 11,
                },
                "user": {"nickname": "GM"},
                "board": {"boardId": board_id, "boardName": name},
            }
        ], 1

    def fetch_detail(self, feed_id):
        self.detail_calls += 1
        board_id = feed_id - 1000
        name = self.boards[board_id]
        return {
            "content": {
                "feed": {
                    "feedId": feed_id,
                    "title": f"{name} 테스트",
                    "createdDate": "20260801120000",
                    "updatedDate": "20260801121000",
                    "contents": (
                        f'<div class="se-viewer"><p>{name} 본문</p>'
                        f'<img src="https://nng-phinf.pstatic.net/a/{feed_id}.png?type=w1678">'
                        "</div>"
                    ),
                },
                "user": {"nickname": "GM"},
                "board": {"boardId": board_id, "boardName": name},
                "comment": {"totalCount": 0},
                "readCount": 1,
            }
        }


class RepeatedHeaderMultiBoardFakeClient(MultiBoardFakeClient):
    def fetch_board_posts(self, board_id, max_posts=None):
        posts, _total = super().fetch_board_posts(board_id, max_posts)
        if board_id != 11:
            return posts, 1
        repeated = json.loads(json.dumps(posts[0]))
        repeated["feed"]["feedId"] = 2011
        repeated["feed"]["title"] = "공지사항 반복 머리 이미지 테스트"
        return [posts[0], repeated], 2

    def fetch_detail(self, feed_id):
        self.detail_calls += 1
        board_id = feed_id % 1000
        name = self.boards[board_id]
        title = name + (" 반복 머리 이미지 테스트" if feed_id >= 2000 else " 테스트")
        return {
            "content": {
                "feed": {
                    "feedId": feed_id,
                    "title": title,
                    "createdDate": "20260801120000",
                    "updatedDate": "20260801121000",
                    "contents": (
                        f'<div class="se-viewer"><p>{name} 본문</p>'
                        f'<img src="https://nng-phinf.pstatic.net/a/{feed_id}.png?type=w1678">'
                        "</div>"
                    ),
                },
                "user": {"nickname": "GM"},
                "board": {"boardId": board_id, "boardName": name},
                "comment": {"totalCount": 0},
                "readCount": 1,
            }
        }


class ArchiveTests(unittest.TestCase):
    def test_unavailable_image_becomes_numbered_local_placeholder(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            post_dir = Path(temp_dir) / "post"
            records, replacements, warnings = download_post_images(
                MissingImageClient(),
                '<img src="https://example.com/deleted.png">',
                post_dir,
                "https://game.naver.com/example",
                overwrite=False,
            )
            self.assertEqual(records[0]["number"], 1)
            self.assertEqual(records[0]["archival_status"], "placeholder")
            self.assertEqual(replacements["https://example.com/deleted.png"], "images/1.svg")
            self.assertEqual(len(warnings), 1)
            self.assertTrue((post_dir / "images" / "1.svg").is_file())

    def test_actual_archive_shape_is_self_contained(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "archive"
            result = NoticeArchiver(FakeClient(), root).run()
            post_dir = root / "posts" / "테스트 공지"

            self.assertTrue(result["validation"]["ok"])
            self.assertTrue((root / "index.html").is_file())
            self.assertFalse((post_dir / "images").exists())
            metadata = json.loads((post_dir / "metadata.json").read_text(encoding="utf-8"))
            shared_path = (post_dir / metadata["images"][0]["local_path"]).resolve()
            self.assertEqual(shared_path.parent, (root / "assets" / "images").resolve())
            self.assertEqual(shared_path.stem, metadata["images"][0]["sha256"])
            self.assertTrue(shared_path.is_file())
            self.assertIn(
                f'src="{metadata["images"][0]["local_path"]}"',
                (post_dir / "content.html").read_text(encoding="utf-8"),
            )
            self.assertIn(
                "?type=w1678",
                (post_dir / "source_body.html").read_text(encoding="utf-8"),
            )
            archive_index = (root / "index.html").read_text(encoding="utf-8")
            self.assertNotIn('class="pin"', archive_index)
            self.assertRegex(
                archive_index,
                r"수집 시각: \d{4}\.\d{2}\.\d{2} \d{2}:\d{2}:\d{2} KST",
            )
            post_html = (post_dir / "index.html").read_text(encoding="utf-8")
            for page_html in (archive_index, post_html):
                self.assertEqual(page_html.count('class="archive-footer"'), 1)
                self.assertIn(ARCHIVE_REPOSITORY_URL, page_html)
                self.assertNotIn("수집 시각: 알 수 없음", page_html)
            self.assertNotIn('class="archive-meta"', archive_index)
            self.assertRegex(
                post_html,
                r"수집 시각: \d{4}\.\d{2}\.\d{2} \d{2}:\d{2}:\d{2} KST",
            )
            self.assertEqual(metadata["images"][0]["number"], 1)
            validation = validate_archive(root)
            self.assertEqual(validation["checked_posts"], 1)
            self.assertEqual(validation["shared_images"], 1)
            self.assertEqual(validation["non_shared_image_references"], 0)
            self.assertEqual(validation["non_shared_html_image_references"], 0)

    def test_grouped_archive_has_home_board_and_post_levels(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "archive"
            first_client = MultiBoardFakeClient()
            result = OfficialBoardsArchiver(first_client, root, workers=3).run(
                max_posts_per_board=1
            )

            self.assertTrue(result["validation"]["ok"])
            self.assertEqual(result["validation"]["checked_boards"], 7)
            self.assertEqual(result["validation"]["checked_posts"], 7)
            self.assertEqual(result["validation"]["structure_matches"], 7)
            self.assertEqual(result["validation"]["checked_images"], 7)
            self.assertEqual(result["validation"]["shared_images"], 1)
            self.assertEqual(result["validation"]["shared_image_references"], 7)
            self.assertEqual(result["validation"]["non_shared_image_references"], 0)
            self.assertEqual(result["validation"]["non_shared_html_image_references"], 0)
            self.assertEqual(result["validation"]["legacy_post_images"], 0)
            home = (root / "index.html").read_text(encoding="utf-8")
            self.assertIn("공지사항", home)
            self.assertIn("이벤트", home)
            self.assertIn('id="lnb"', home)
            self.assertIn('src="assets/lounge-icon.png"', home)
            self.assertIn("<title>카운터사이드 라운지 아카이브</title>", home)
            self.assertIn(
                '<link rel="icon" type="image/png" href="assets/lounge-icon.png">',
                home,
            )
            self.assertIn("<h1>카운터사이드 라운지 아카이브</h1>", home)
            self.assertIn(
                '<a class="lounge-identity" href="index.html" aria-label="카운터사이드 라운지 아카이브 메인">',
                home,
            )
            self.assertNotIn("archive-summary", home)
            self.assertNotIn("/ API", home)
            self.assertIn(
                'href="boards/이벤트 안내/index.html" class="is-group-start"',
                home,
            )
            self.assertLess(home.index("</header>"), home.index('<nav class="lounge-tabs"'))
            archive_css = (root / "assets" / "archive.css").read_text(encoding="utf-8")
            self.assertIn("--lounge-red: #c3272b", archive_css)
            self.assertIn(
                ".lounge-tabs { position: sticky; z-index: 100; top: 0;",
                archive_css,
            )
            self.assertIn(
                ".lounge-tabs a { position: relative; display: flex; flex: 0 0 auto;",
                archive_css,
            )
            self.assertIn("white-space: nowrap;", archive_css)
            self.assertIn(".post-category { display: flex; width: fit-content;", archive_css)
            self.assertIn("color: var(--lounge-red);", archive_css)
            self.assertNotIn(".lounge-lnb { position: sticky", archive_css)
            self.assertIn("width: 54px; height: 54px;", archive_css)
            self.assertIn("font-size: 18px;", archive_css)
            self.assertNotIn("어반 그래픽 노블 RPG 카운터사이드", home)
            self.assertNotIn("모든 것에는 이면이 있다!", home)
            self.assertIn("공식 라운지 바로가기", home)
            self.assertNotIn("lounge-official", home)
            self.assertIn('class="lounge-supporter-card"', home)
            self.assertIn(
                'class="lounge-supporter-card" href="https://game.naver.com/lounge/COUNTERSIDE/board"',
                home,
            )
            self.assertIn('src="assets/lounge-icon.png" alt="카운터사이드 공식 라운지"', home)
            self.assertNotIn("<span>RPG</span>", home)
            for board_name in (
                "공지사항",
                "업데이트&amp;점검",
                "GM노트",
                "사내 정책",
                "고객센터",
                "이벤트 안내",
                "이벤트 결과",
            ):
                self.assertIn(f">{board_name}</a>", home)
            for name in (
                "lounge-cover.png",
                "lounge-icon.png",
                "lounge-manager.png",
                "lounge-supporter.png",
            ):
                self.assertTrue((root / "assets" / name).is_file())
            board_index = root / "boards" / "업데이트&점검" / "index.html"
            post_index = (
                root
                / "boards"
                / "업데이트&점검"
                / "posts"
                / "업데이트&점검 테스트"
                / "index.html"
            )
            self.assertTrue(board_index.is_file())
            self.assertTrue(post_index.is_file())
            board_html = board_index.read_text(encoding="utf-8")
            self.assertIn(
                "<title>업데이트&amp;점검 - 카운터사이드 라운지 아카이브</title>",
                board_html,
            )
            self.assertIn(
                '<link rel="icon" type="image/png" href="../../assets/lounge-icon.png">',
                board_html,
            )
            self.assertIn("posts/업데이트&amp;점검 테스트/index.html", board_html)
            self.assertIn('class="board-controls"', board_html)
            self.assertIn('role="tab" data-sort="oldest" aria-selected="false"', board_html)
            self.assertIn('role="tab" data-sort="latest" aria-selected="true"', board_html)
            self.assertIn('placeholder="게시글 검색"', board_html)
            self.assertIn('data-created-at="2026-08-01T12:00:00"', board_html)
            self.assertNotIn("제목+내용", board_html)
            self.assertIn('id="lnb"', board_html)
            self.assertIn('src="../../assets/lounge-icon.png"', board_html)
            self.assertIn('href="https://game.naver.com/lounge/COUNTERSIDE/board"', board_html)
            self.assertIn('src="../../assets/lounge-icon.png" alt="카운터사이드 공식 라운지"', board_html)
            self.assertIn("<h1>카운터사이드 라운지 아카이브</h1>", board_html)
            self.assertIn(
                '<a class="lounge-identity" href="../../index.html" aria-label="카운터사이드 라운지 아카이브 메인">',
                board_html,
            )
            self.assertNotIn("/ API", board_html)
            self.assertNotIn('class="breadcrumb"', board_html)
            self.assertNotIn("인터넷 연결 없이 열람 가능", board_html)
            self.assertIn(
                'href="../이벤트 안내/index.html" class="is-group-start"',
                board_html,
            )
            self.assertNotIn('class="hero"', board_html)
            for board_name in (
                "공지사항",
                "업데이트&amp;점검",
                "GM노트",
                "사내 정책",
                "고객센터",
                "이벤트 안내",
                "이벤트 결과",
            ):
                self.assertIn(f">{board_name}</a>", board_html)
            self.assertIn(
                'href="../업데이트&amp;점검/index.html" class="is-active" aria-current="page"',
                board_html,
            )
            notice_board_html = (
                root / "boards" / "공지사항" / "index.html"
            ).read_text(encoding="utf-8")
            self.assertNotIn('class="pin"', notice_board_html)
            self.assertRegex(
                board_html,
                r"수집 시각: \d{4}\.\d{2}\.\d{2} \d{2}:\d{2}:\d{2} KST",
            )
            archive_js = (root / "assets" / "archive.js").read_text(encoding="utf-8")
            self.assertIn("mode === 'oldest' ? 1 : -1", archive_js)
            self.assertIn("list.appendChild(row)", archive_js)
            post_html = post_index.read_text(encoding="utf-8")
            self.assertIn(
                '<link rel="icon" type="image/png" href="../../../../assets/lounge-icon.png">',
                post_html,
            )
            self.assertIn('id="lnb"', post_html)
            self.assertIn('src="../../../../assets/lounge-icon.png"', post_html)
            self.assertIn('href="https://game.naver.com/lounge/COUNTERSIDE/board"', post_html)
            self.assertIn('src="../../../../assets/lounge-icon.png" alt="카운터사이드 공식 라운지"', post_html)
            self.assertIn(
                '<a class="lounge-identity" href="../../../../index.html" aria-label="카운터사이드 라운지 아카이브 메인">',
                post_html,
            )
            self.assertIn(
                'href="../../../업데이트&amp;점검/index.html" class="is-active" aria-current="page"',
                post_html,
            )
            self.assertIn(
                'href="../../../이벤트 안내/index.html" class="is-group-start"',
                post_html,
            )
            self.assertIn(
                '<a class="post-category" href="../../index.html">업데이트&amp;점검'
                '<span class="post-category__arrow" aria-hidden="true">&gt;</span></a>',
                post_html,
            )
            self.assertNotIn('class="breadcrumb"', post_html)
            self.assertNotIn('class="site-header"', post_html)
            for page_html in (home, board_html, post_html):
                self.assertEqual(page_html.count('class="archive-footer"'), 1)
                self.assertIn(ARCHIVE_REPOSITORY_URL, page_html)
                self.assertIn(
                    "게시글 크롤링 및 웹페이지 제작에는 ChatGPT가 사용되었습니다.",
                    page_html,
                )
                self.assertIn(
                    "모든 권리는 Studiobside Co., Ltd에게 있습니다.",
                    page_html,
                )
                self.assertNotIn("수집 시각: 알 수 없음", page_html)
                self.assertNotIn('class="archive-meta"', page_html)
                self.assertRegex(
                    page_html,
                    r"수집 시각: \d{4}\.\d{2}\.\d{2} \d{2}:\d{2}:\d{2} KST",
                )

            resume_client = MultiBoardFakeClient()
            resumed = OfficialBoardsArchiver(resume_client, root, resume=True, workers=3).run(
                max_posts_per_board=1
            )
            self.assertTrue(resumed["validation"]["ok"])
            self.assertEqual(resume_client.detail_calls, 0)

    def test_github_pages_split_keeps_cross_board_duplicates_separate(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            archive = root / "CounterSide_Notice" / "Notice"
            assets = root / "CounterSide_Notice_Assets"
            OfficialBoardsArchiver(MultiBoardFakeClient(), archive, workers=3).run(
                max_posts_per_board=1
            )

            base_url = "https://raw.githubusercontent.com/example/assets/main"
            result = externalize_archive_images(archive, assets, base_url)

            self.assertTrue(result["validation"]["ok"])
            self.assertFalse((archive / "assets" / "images").exists())
            manifest = json.loads((assets / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["unique_image_count"], 7)
            self.assertEqual(manifest["common_asset_count"], 0)
            self.assertEqual(manifest["post_asset_count"], 7)
            asset = manifest["images"][0]
            self.assertEqual(asset["storage_class"], "post-copy")
            self.assertNotIn("assets/00-shared/", asset["asset_path"])
            self.assertTrue((assets / asset["asset_path"]).is_file())
            metadata_path = next(archive.glob("boards/*/posts/*/metadata.json"))
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            image = metadata["images"][0]
            self.assertEqual(image["local_path"], image["asset_url"])
            self.assertTrue(image["asset_url"].startswith(base_url + "/assets/"))
            self.assertIn(
                f'src="{image["asset_url"]}"',
                (metadata_path.parent / "content.html").read_text(encoding="utf-8"),
            )
            validation = validate_split_archive(archive, assets, base_url)
            self.assertTrue(validation["ok"])
            self.assertEqual(validation["checked_posts"], 7)
            self.assertEqual(validation["checked_images"], 7)
            self.assertEqual(validation["unique_assets"], 7)

    def test_github_pages_split_shares_only_selected_first_image(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            archive = root / "CounterSide_Notice" / "Notice"
            assets = root / "CounterSide_Notice_Assets"
            OfficialBoardsArchiver(
                RepeatedHeaderMultiBoardFakeClient(), archive, workers=3
            ).run(max_posts_per_board=2)

            metadata_path = next(archive.glob("boards/공지사항/posts/*/metadata.json"))
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            banner_hash = metadata["images"][0]["sha256"]
            common_banners = root / "common_banners.json"
            common_banners.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "banners": [
                            {
                                "board_id": 11,
                                "label": "테스트 공용 배너",
                                "sha256": banner_hash,
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            base_url = "https://raw.githubusercontent.com/example/assets/main"
            result = externalize_archive_images(
                archive,
                assets,
                base_url,
                common_banners,
            )

            self.assertTrue(result["validation"]["ok"])
            manifest = json.loads((assets / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["reference_count"], 8)
            self.assertEqual(manifest["unique_image_count"], 7)
            self.assertEqual(manifest["common_asset_count"], 1)
            self.assertEqual(manifest["post_asset_count"], 6)
            common = [
                item
                for item in manifest["images"]
                if item["storage_class"] == "common-board-header"
            ]
            self.assertEqual(len(common), 1)
            self.assertEqual(common[0]["reference_count"], 2)
            self.assertEqual(common[0]["board_ids"], [11])
            self.assertIn("assets/00-shared/", common[0]["asset_path"])

    def test_github_pages_split_keeps_unselected_reused_image_per_post(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            archive = root / "CounterSide_Notice" / "Notice"
            assets = root / "CounterSide_Notice_Assets"
            OfficialBoardsArchiver(
                RepeatedHeaderMultiBoardFakeClient(), archive, workers=3
            ).run(max_posts_per_board=2)

            result = externalize_archive_images(
                archive,
                assets,
                "https://raw.githubusercontent.com/example/assets/main",
            )

            self.assertTrue(result["validation"]["ok"])
            manifest = result["asset_manifest"]
            self.assertEqual(manifest["reference_count"], 8)
            self.assertEqual(manifest["unique_image_count"], 8)
            self.assertEqual(manifest["common_asset_count"], 0)
            self.assertEqual(manifest["post_asset_count"], 8)


if __name__ == "__main__":
    unittest.main()
