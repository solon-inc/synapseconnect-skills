from __future__ import annotations

import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "plugins/sc-skills/skills/catalog-synapse/SKILL.md"


class ShelfCatalogDocumentContractTest(unittest.TestCase):
    """SYN-963: 棚の目録。3 つの道具を順に読み、1 枚の表にする。読むだけ。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.text = SKILL.read_text(encoding="utf-8")

    def section(self, head: str) -> str:
        return self.text.split(head, 1)[1].split("\n## ", 1)[0]

    def test_the_three_tools_are_read_in_order(self) -> None:
        heads = ["## 0. 棚を決める", "## 1. 本を読む（list_library_documents）",
                 "## 2. 件数と話題を読む（survey_space）", "## 3. 最近の記録を読む（list_episodes）",
                 "## 4. 1 枚の表にする"]
        positions = [self.text.index(h) for h in heads]
        self.assertEqual(positions, sorted(positions))

    def test_it_uses_only_read_tools_that_exist(self) -> None:
        tools = set(re.findall(r"`([a-z_]+)\(", self.text))
        known = {"list_groups", "list_tags", "list_library_documents", "survey_space",
                 "list_episodes"}
        self.assertTrue(tools, "the skill names its tools")
        self.assertLessEqual(tools, known)
        self.assertIn("棚には何も書かない", self.text)

    def test_the_book_table_has_name_pages_and_date(self) -> None:
        step = self.section("## 1. 本を読む")
        for field in ("`doc_title`", "`page_count`", "`first_ingested_at`", "`ingest_status`"):
            with self.subTest(field=field):
                self.assertIn(field, step)
        self.assertIn("| 本の名前 | 頁数 | 入った日 |", self.text)

    def test_the_tier_column_appears_only_when_the_server_gives_it(self) -> None:
        """Tier は SYN-993 が入ったサーバでだけ。欄が無ければ列を作らず、意味を推測しない。"""
        step = self.section("## 1. 本を読む")
        self.assertIn("行に `tier` の欄があるときだけ", step)
        self.assertIn("列を作らない", step)
        self.assertIn("意味を推測して書かない", step)

    def test_paging_follows_the_cursor_and_says_where_it_stopped(self) -> None:
        step = self.section("## 1. 本を読む")
        self.assertIn("next_cursor", step)
        # #14 r1 レビュー P2: 既定の 50 件で呼ばない(呼ぶ回数が 4 倍)。上限の数を固定する。
        self.assertIn("list_library_documents(group_id=<棚>, limit=200)", step)
        self.assertIn("1,000 冊", step)
        self.assertIn("1 棚 5 回まで", step)
        self.assertIn("合わせて 1,000 行まで", step)

    def test_too_many_shelves_are_narrowed_first(self) -> None:
        self.assertIn("30 棚を超えたら", self.section("## 0. 棚を決める"))

    def test_survey_asks_for_every_shelf(self) -> None:
        """#14 r1 レビュー P2: spaces の既定は 25 棚。棚の数を渡さないと 26 棚目から落ちる。"""
        step = self.section("## 2. 件数と話題を読む")
        self.assertIn("survey_space(group_ids=[<棚…>], spaces=<棚の数>)", step)
        self.assertIn("既定は 25 棚", step)
        self.assertIn("グラフに未登録", step)

    def test_a_missing_ingest_date_is_not_guessed(self) -> None:
        step = self.section("## 1. 本を読む")
        self.assertIn("`first_ingested_at` が空（`null`）なら「—」", step)

    def test_unreadable_is_never_reported_as_empty(self) -> None:
        for head, phrase in (("## 0. 棚を決める", "「空の棚」とは言わない"),
                             ("## 1. 本を読む", "「本が無い」とは言わない"),
                             ("## 2. 件数と話題を読む", "0 と書かない"),
                             ("## 3. 最近の記録を読む", "「無い」と言わない")):
            with self.subTest(head=head):
                self.assertIn(phrase, self.section(head))

    def test_recent_records_skip_book_pages(self) -> None:
        step = self.section("## 3. 最近の記録を読む")
        self.assertIn("`doc_sha` がある行", step)
        self.assertIn("preview=False", step)
        self.assertIn("`title`", step)
        self.assertIn("20 件まで", step)

    def test_survey_counts_name_their_source(self) -> None:
        step = self.section("## 2. 件数と話題を読む")
        for field in ("`episodes`", "`facts`", "`top_entities`", "`growing_entities`"):
            with self.subTest(field=field):
                self.assertIn(field, step)
        self.assertIn("グラフから", step)

    def test_it_is_generic(self) -> None:
        for word in ("FocusClide", "FCD", "lib-[0-9a-f]", r"\bg_[0-9a-f]{8}", "弁護士", "裁判官"):
            with self.subTest(word=word):
                self.assertIsNone(re.search(word, self.text))


if __name__ == "__main__":
    unittest.main()
