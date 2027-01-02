"""SYN-1533: where records go once a Brain is in use, and the build-brain skill."""

import importlib.util
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / "plugins/sc-skills"
OPS = ROOT / "plugins/sc-ops/skills/setting-synapse"


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


OWN = {"group_id": "p_first", "classification": "personal", "status": "published",
       "description": None, "is_owner": True}
WORK = {**OWN, "group_id": "p_work", "description": "会社の仕事のこと", "share_to": "auto"}


class DestinationTests(unittest.TestCase):
    def test_the_old_rule_is_still_there_word_for_word(self) -> None:
        save = read(SKILLS / "skills/save-synapse/SKILL.md")
        self.assertIn("   c. 専門スキルによる指定がなければ、**必ずユーザーのプライベートグループ\n"
                      "      （個人グループ）に書く**\n", save)
        self.assertIn("グループ（group_id）を明示して投入する", save)
        self.assertIn("- 専門スキルによる指定がなければ、必ず自分のプライベートグループに書く\n",
                      read(OPS / "references/base-rules.md"))

    def test_the_new_rule_needs_a_destination_in_list_groups(self) -> None:
        for path in (SKILLS / "skills/save-synapse/SKILL.md", OPS / "references/base-rules.md",
                     OPS / "SKILL.md"):
            text = re.sub(r"\s+", "", read(path))
            self.assertIn("行き先`share_to`が出ているときだけ", text, path)
        save = read(SKILLS / "skills/save-synapse/SKILL.md")
        self.assertIn("出ていなければ、c のまま", save)
        self.assertIn("../../references/brain-destination.md", save)

    def test_the_reference_says_what_to_name(self) -> None:
        text = read(SKILLS / "references/brain-destination.md")
        for term in ("棚を名指ししない", "`share_to` が出ていない行", "人は氏名、会社・案件は正式な名前",
                     "`org_brain_shelf`", "送り直さない", "shared-shelf-write.md", "write-result.md"):
            self.assertIn(term, text)


class BuildBrainTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = read(SKILLS / "skills/build-brain/SKILL.md")

    def test_the_steps_are_in_the_agreed_order(self) -> None:
        marks = ["### 1. 今の状態", "### 2. 材料", "### 3. 確かめの文", "### 4. まとめて見せて",
                 "### 5. 記録を入れる", "### 6. Brain だけから", "### 7. 終わりに"]
        at = [self.text.index(mark) for mark in marks]
        self.assertEqual(at, sorted(at))
        self.assertLess(self.text.index("`batch_id` に `build_id`"), self.text.index("最後に、共有を決める所"))

    def test_the_entrance_matches_the_shipped_tool(self) -> None:
        self.assertIn('change_settings(target="personal", item="build", action="start_build")', self.text)
        self.assertIn('item="build", action="undo_build"', self.text)
        self.assertIn("ほかの引数を変えずに", self.text)

    def test_the_promises(self) -> None:
        for term in ("OK の前に、何も書かない", "`group_id` は付けない", "私的なこと", "認証情報",
                     "除いた件数", "100件まで", "重なりを先に見る", "共有を決めなくても、これで完成",
                     "記録も入れない", "何も作らず、何も入れずに終える"):
            self.assertIn(term, self.text)

    def test_who_can_see_is_not_overstated(self) -> None:
        self.assertNotIn("見えるのはあなただけです", self.text)
        self.assertIn("見える人は、今のあなたの個人の棚と同じです", self.text)
        self.assertLess(self.text.index("`shelf_note` に「本人のほかにも」"), self.text.index("4. 残りを続けて"))

    def test_a_cut_list_is_read_again(self) -> None:
        for path in (SKILLS / "skills/build-brain/SKILL.md", SKILLS / "references/brain-destination.md",
                     SKILLS / "skills/save-synapse/SKILL.md"):
            self.assertRegex(read(path), r"打ち切りを申告した[^。]*`limit=1000` で取り直してから見る")
        self.assertIn("書かずに知らせる", read(SKILLS / "references/brain-destination.md"))

    def test_the_reply_is_reported_not_announced(self) -> None:
        text = read(SKILLS / "references/brain-destination.md")
        self.assertIn("> 記録を受け付けました: <name>", text)
        self.assertIn("予告だけで終わらない", text)

    def test_nothing_says_a_record_is_moved_or_copied_by_itself(self) -> None:
        paths = [SKILLS / "references/brain-destination.md", SKILLS / "skills/build-brain/SKILL.md",
                 SKILLS / "skills/build-brain/references/for-company-admin.md",
                 SKILLS / "skills/help-synapse/SKILL.md"]
        for path in paths:
            text = read(path)
            self.assertIn("「入れる」と答えた", text, path)
            for stale in ("shelf.choosing", "earlier_note", "選んでいる途中", "棚を選んでいます",
                          "入れ先を", "了承した範囲で写る", "チームに写ることが"):
                self.assertNotIn(stale, text, path)

    def test_a_record_kept_private_goes_to_no_other_group(self) -> None:
        for path in (SKILLS / "skills/save-synapse/SKILL.md", SKILLS / "references/brain-destination.md",
                     OPS / "references/base-rules.md"):
            text = read(path)
            self.assertIn("「共有しないで」「自分だけに」", text, path)
            self.assertIn("この記録は、ほかのグループには書かない", text, path)
            self.assertIn("利用者が言ったとき、または本文に書かれているとき", text, path)
            self.assertIn("利用者が書く先も言ったときは、その先にだけ書く。", text, path)
        save = read(SKILLS / "skills/save-synapse/SKILL.md")
        self.assertLess(save.index("   c3. "), save.index("   d. 「組織で共有して」"))

    def test_the_first_shelf_is_called_by_the_name_people_see(self) -> None:
        help_text = read(SKILLS / "skills/help-synapse/SKILL.md")
        self.assertIn("自分の「プライベート」の棚に入る", help_text)
        self.assertNotIn("「自分だけ」", help_text)
        self.assertIn("一覧では「プライベート」", read(SKILLS / "references/brain-destination.md"))

    def test_undo_goes_on_until_nothing_is_left(self) -> None:
        for term in ("`records.left` が 0 になるまで", "`refused`", "`running`", "「全部戻した」と言わない"):
            self.assertIn(term, self.text)

    def test_links_resolve(self) -> None:
        for path in (SKILLS / "skills/build-brain/SKILL.md", SKILLS / "references/brain-destination.md",
                     SKILLS / "skills/save-synapse/SKILL.md", SKILLS / "references/write-result.md"):
            for link in re.findall(r"\]\(([^)#]+\.md)\)", read(path)):
                self.assertTrue((path.parent / link).resolve().is_file(), f"{path}: {link}")


class SecondShelfTests(unittest.TestCase):
    def setUp(self) -> None:
        self.resolver = load("resolve_shelves_brain", SKILLS / "scripts/resolve_shelves.py")
        self.scope = load("plan_read_scope_brain",
                          SKILLS / "skills/synapse-team-week/scripts/plan_read_scope.py")

    def own(self, *rows):
        return self.resolver.resolve_personal_self(self.resolver.normalize_rows(list(rows)))

    def test_the_first_shelf_stays_the_own_shelf(self) -> None:
        for share_to in ("auto", "self", None):
            rows = (OWN, {**WORK, "share_to": share_to})
            self.assertEqual(self.own(*rows)["group_id"], "p_first")
            self.assertEqual(self.scope.auto_members(list(rows))[1], "p_first")

    def test_the_work_shelf_alone_is_never_the_own_shelf(self) -> None:
        # A list cut between the two shelves shows only the one that can reach a team.
        for share_to in ("auto", "self", None):
            rows = ({**WORK, "share_to": share_to},)
            self.assertEqual(self.own(*rows)["status"], "stop")
            self.assertEqual(self.own(*rows)["reason"], "personal_self_missing")
            self.assertIsNone(self.scope.auto_members(list(rows))[1])

    def test_two_shelves_without_a_destination_still_stop(self) -> None:
        rows = (OWN, {**OWN, "group_id": "p_other"})
        self.assertEqual(self.own(*rows)["reason"], "personal_self_ambiguous")
        self.assertIsNone(self.scope.auto_members(list(rows))[1])


if __name__ == "__main__":
    unittest.main()
