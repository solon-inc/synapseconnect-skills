"""adopt-synapse スキルの文の約束。"""

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = ROOT / 'plugins' / 'sc-ops' / 'skills' / 'adopt-synapse'
REFS = ('shelf-design.md', 'console-and-admin-mcp.md', 'initial-load.md', 'continuous-ingest.md', 'use-cases.md')


class AdoptDocumentContract(unittest.TestCase):
    def setUp(self) -> None:
        self.skill = (SKILL_DIR / 'SKILL.md').read_text(encoding='utf-8')

    def test_frontmatter_name(self) -> None:
        self.assertTrue(self.skill.startswith('---\nname: adopt-synapse\n'))

    def test_six_stages_and_three_scopes(self) -> None:
        for term in (
            '個人での情報管理', '組織部門での情報管理', '会社全体での情報管理',
            '## 1. 推奨の構成案を最初に出す', '## 2. 案を直して固める', '## 3. 設定する', '## 4. 初期データを入れる',
            '## 5. 継続的に入れるスケジュールタスクを作る', '## 6. 使い道を提案して作る',
        ):
            self.assertIn(term, self.skill, term)

    def test_references_exist_and_are_named(self) -> None:
        for name in REFS:
            self.assertTrue((SKILL_DIR / 'references' / name).is_file(), name)
            self.assertIn(f'references/{name}', self.skill, name)

    def test_admin_changes_need_consent(self) -> None:
        self.assertIn('propose_changes', self.skill)
        self.assertIn('OK をもらってから** `apply_changes`', self.skill)
        self.assertIn('適用し直さない', self.skill)

    def test_org_scope_reads_and_writes_org_shelves(self) -> None:
        for term in ('組織の棚の中身', 'survey_space', 'list_episodes', '## 決まったことを組織の棚に書く',
                     '部署の棚', '全社共有', '読める人を広げる形'):
            self.assertIn(term, self.skill, term)

    def test_propose_first(self) -> None:
        self.assertIn('最初に質問を並べない', self.skill)
        self.assertIn('## 0. 知っていることを集める', self.skill)
        self.assertIn('聞くことは 1 つだけ', self.skill)
        self.assertIn('メモリ', self.skill)

    def test_shelf_split_rule(self) -> None:
        self.assertIn('話題の違いはタグで分ける', self.skill)
        design = (SKILL_DIR / 'references' / 'shelf-design.md').read_text(encoding='utf-8')
        for term in ('型 1: 個人', '型 2: 組織部門', '型 3: 会社全体', '読める人が違う'):
            self.assertIn(term, design, term)

    def test_no_internal_values(self) -> None:
        for path in [SKILL_DIR / 'SKILL.md', *(SKILL_DIR / 'references' / n for n in REFS)]:
            body = path.read_text(encoding='utf-8')
            self.assertIsNone(re.search(r'g_[0-9a-f]{32}|lib-[0-9a-f]{32}|onrender\.com|SYN-\d+|synapseconnect-admin', body), path)

    def test_plugin_lists_skill(self) -> None:
        data = json.loads((ROOT / 'plugins' / 'sc-ops' / '.claude-plugin' / 'plugin.json').read_text(encoding='utf-8'))
        self.assertEqual(data['version'], '0.10.1')
        self.assertIn('adopt-synapse', data['description'])


if __name__ == '__main__':
    unittest.main()
