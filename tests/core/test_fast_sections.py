"""分段边界和图片分配回归，按内容及调用次数验收，避免依赖机器速度。"""

import unittest
from unittest.mock import patch

from backend.core.generator import TestCaseGenerator as Generator


class FastSectionTests(unittest.TestCase):
    def test_section_length_counts_internal_but_not_trailing_whitespace(self):
        # 末尾空行暂不占预算，追加下一行时它们才成为内部空白，必须分组。
        text = "# Root\nstart\n" + "\n" * 24_000 + "end"
        sections = Generator._sections_for_document(text, "doc")
        self.assertEqual([(x["title"], x["content"]) for x in sections],
                         [("Root", "start"), ("Root（续）", "end")])
        exact = "a" * (12_000 - len("Root\n"))
        self.assertEqual(Generator._sections_for_document("# Root\n" + exact, "")[0]["content"], exact)
        with self.assertRaises(ValueError):
            Generator._sections_for_document("# Root\n" + exact + "b", "")

    def test_plain_document_retains_internal_spaces_and_has_no_24_line_cap(self):
        text = "start  \n" + "  item  \n" * 25 + "end"
        self.assertEqual(Generator._sections_for_document(text, "doc"),
                         [{"title": "doc", "level": 0, "content": text}])
        self.assertEqual(len(Generator._sections_for_document("# title\n" + text, "doc")), 2)

    def test_reuse_inline_images_for_allocation_and_requests(self):
        text = '# A ![h](head)\n![m](text) <img src="html">\n## B\n![m](other)'
        extras = ("head", "other", "a", "b", "a", "c", "d", "e", "f", "g")
        with patch.object(Generator, "_section_image_urls", wraps=Generator._section_image_urls) as scan:
            groups = Generator._prepare_sections(text, "doc", extras)
        self.assertEqual(scan.call_count, 2)
        self.assertEqual([group["title"] for group, _ in groups], ["A", "A > B", "补充图片"])
        self.assertEqual([urls for _, urls in groups], [
            ("head", "text", "html", "a", "b"), ("other", "c", "d", "e", "f"), ("g",),
        ])
