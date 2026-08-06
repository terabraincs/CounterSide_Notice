import json
import unittest

from build_comics_pages import _normalized_html_text, _render_comic_body


class ComicBodyTests(unittest.TestCase):
    def test_renders_text_after_source_image_in_component_order(self) -> None:
        notice = "* 다음주부터 공식 웹툰 공개 시간이 수요일 15시로 변경됩니다."
        source = json.dumps(
            {
                "document": {
                    "components": [
                        {"@ctype": "image", "src": "https://example.com/source.png"},
                        {
                            "@ctype": "text",
                            "value": [
                                {
                                    "nodes": [
                                        {"@ctype": "textNode", "value": notice}
                                    ]
                                }
                            ],
                        },
                    ]
                }
            },
            ensure_ascii=False,
        )
        body = _render_comic_body(
            "테스트 <웹툰>",
            [
                {
                    "number": 1,
                    "asset_url": "https://raw.example/1.png?x=1&y=2",
                }
            ],
            source,
            notice,
        )

        self.assertLess(body.index("se-image-resource"), body.index(notice))
        self.assertEqual(_normalized_html_text(body), notice)
        self.assertIn("테스트 &lt;웹툰&gt; 1", body)
        self.assertIn("x=1&amp;y=2", body)

    def test_escapes_text_and_preserves_line_breaks(self) -> None:
        source = json.dumps(
            {
                "document": {
                    "components": [
                        {
                            "@ctype": "text",
                            "value": [
                                {
                                    "nodes": [
                                        {
                                            "@ctype": "textNode",
                                            "value": "첫 줄 <script>alert(1)</script>\n둘째 줄",
                                        }
                                    ]
                                }
                            ],
                        }
                    ]
                }
            },
            ensure_ascii=False,
        )

        body = _render_comic_body("테스트", [], source)

        self.assertNotIn("<script>", body)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;<br>둘째 줄", body)
        self.assertEqual(
            _normalized_html_text(body),
            "첫 줄 <script>alert(1)</script> 둘째 줄",
        )


if __name__ == "__main__":
    unittest.main()
