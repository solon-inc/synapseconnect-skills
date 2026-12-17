"""book-upload スキルの文の約束。"""

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / 'plugins' / 'sc-ops' / 'skills' / 'book-upload' / 'SKILL.md'
SCRIPT = ROOT / 'plugins' / 'sc-ops' / 'scripts' / 'sc_book_upload.py'


class BookUploadDocumentContract(unittest.TestCase):
    def setUp(self) -> None:
        self.text = SKILL.read_text(encoding='utf-8')

    def test_flow_terms(self) -> None:
        for term in (
            '../../scripts/sc_book_upload.py',
            '--go',
            '--limit 3',
            '同時に進行中にしてよい冊数',
            'PDF に書かれた題',
            '目録を分けて同時に流さない',
            '目録から行を外す',
            '他社への配る案は、運営 MCP で適用しない',
            'quota',
            'チャットからは呼ばない',
            'sc_book_upload.py tags',
            '--company-tags',
            'その本のタグを全部書く',
            'start_book_upload` にはタグを渡さない',
            '30 件ずつ',
            'console_only',
        ):
            self.assertIn(term, self.text, term)

    def test_script_exists_and_skill_names_it(self) -> None:
        self.assertTrue(SCRIPT.is_file())

    def test_no_internal_values(self) -> None:
        for path in (SKILL, SCRIPT):
            body = path.read_text(encoding='utf-8')
            self.assertIsNone(re.search(r'g_[0-9a-f]{32}|onrender\.com|SYN-\d+', body), path)
            self.assertNotRegex(body, r'https://[a-z0-9-]+\.storage\.supabase\.co(?!/storage)')

    def test_plugin_version(self) -> None:
        data = json.loads((ROOT / 'plugins' / 'sc-ops' / '.claude-plugin' / 'plugin.json').read_text(encoding='utf-8'))
        self.assertEqual(data['version'], '0.11.0')


if __name__ == '__main__':
    unittest.main()
