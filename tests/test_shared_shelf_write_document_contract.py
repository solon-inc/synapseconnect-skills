"""共有棚（list_groups の行に shared_with がある棚）は add_shared_memory で書き、書く前に人に確かめる。"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins/sc-skills"
SKILLS = PLUGIN / "skills"
REFERENCE = PLUGIN / "references/shared-shelf-write.md"
CONTRACT = SKILLS / "synapse-share/references/share-contract.md"
SETTING = ROOT / "plugins/sc-ops/skills/setting-synapse"
WRITERS = ("save-synapse", "synapse-request", "synapse-progress",
           "synapse-share", "meeting-synapse", "news-synapse")


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


class SharedShelfWriteDocumentContractTest(unittest.TestCase):
    def check(self, content: str, terms: tuple[str, ...]) -> None:
        for term in terms:
            with self.subTest(term=term):
                self.assertIn(term, content)

    def test_every_writer_chooses_the_tool_by_shared_with(self) -> None:
        for name in WRITERS:
            with self.subTest(skill=name):
                content = read(SKILLS / name / "SKILL.md")
                self.check(content, ("`shared_with` があれば", "`add_shared_memory`", "`add_memory`"))
                target = "契約の「共有棚に配信記録を書くとき」" if name == "synapse-share" \
                    else "(../../references/shared-shelf-write.md)"
                self.assertIn(target, content)

    def test_unknown_audience_is_not_internal(self) -> None:
        self.check(read(REFERENCE), ("`ledger_unavailable`", "社内の棚とみなさない", "`limit=1000`",
                                     "`add_memory` で代えずに"))
        self.assertIn("社内の棚とみなさず", read(CONTRACT))

    def test_person_confirms_and_arguments_do_not_change(self) -> None:
        self.check(read(REFERENCE), ("`needs_confirmation`", "本文の全文", "引数を1字も変えずに",
                                     "社名・人名・数字のある行は省かない", "前もっての包括の指示",
                                     "道具を使う許可のダイアログ", "聞き直しが2回続いたら"))
        self.check(read(CONTRACT), ("引数を1字も変えずに", "道具の許可のダイアログは OK に数えない",
                                    "聞き直しが2回続いたら"))

    def test_clock_is_not_reread_between_the_two_calls(self) -> None:
        for path in (SKILLS / "synapse-request/SKILL.md", SKILLS / "synapse-progress/SKILL.md"):
            self.check(read(path), ("確認の返事を待つ間は中断ではない",))
        self.assertIn("時計を取り直さない", read(REFERENCE))
        self.assertIn("待つ間は中断に数えず", read(PLUGIN / "references/typed-record-contract-v2.md"))

    def test_unattended_run_never_confirms_itself(self) -> None:
        self.check(read(REFERENCE), ("`confirm_id` を写して送り直さない", "standing_permit_required",
                                     "共有棚への自動の書き込み", "残りの記録も送らない"))
        self.check(read(SKILLS / "news-synapse/SKILL.md"),
                   ("Bot の資格で動かす", "`standing_permit_required` か `needs_confirmation`",
                    "`confirm_id` を写して送り直さない", "確認に自分で OK しない"))

    def test_share_does_not_post_before_the_record(self) -> None:
        self.assertIn("手順6の「送って」は投稿文への", read(SKILLS / "synapse-share/SKILL.md"))
        self.assertIn("記録も投稿もしない", read(CONTRACT))

    def test_result_reference_and_generated_rules_mention_it(self) -> None:
        self.check(read(PLUGIN / "references/write-result.md"),
                   ("(shared-shelf-write.md)", "`wrong_tool_for_shelf`"))
        for path in (SETTING / "SKILL.md", SETTING / "references/base-rules.md"):
            self.check(read(path), ("`shared_with`", "`add_shared_memory`"))
        self.assertIn("この基本ルールは OK の代わりにならない", read(SETTING / "references/base-rules.md"))


if __name__ == "__main__":
    unittest.main()
