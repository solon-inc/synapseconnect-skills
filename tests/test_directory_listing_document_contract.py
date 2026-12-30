"""SYN-1514 前半: 自動の記録は本人の決まりがあるときだけ、社内の受入の手順は包みの外、会社名をそろえる。"""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins/sc-skills"
SKILLS = PLUGIN / "skills"
COMPANY = "SynapseConnect株式会社"


def read(name: str) -> str:
    return (SKILLS / name / "SKILL.md").read_text(encoding="utf-8")


def description(name: str) -> str:
    return re.search(r"(?m)^description: (.*)$", read(name)).group(1)


class DirectoryListingDocumentContractTest(unittest.TestCase):
    def test_descriptions_do_not_ask_for_unrequested_use(self) -> None:
        for name in ("save-synapse", "load-synapse"):
            with self.subTest(skill=name):
                text = description(name)
                self.assertNotIn("頼まれなくても", text)
                self.assertIn("その決まりに従", text)
                self.assertLessEqual(len(text), 1024)
        self.assertIn("会話につき1回だけ尋ねる", description("save-synapse"))
        self.assertIn("質問を受けたとき", description("load-synapse"))

    def test_save_asks_once_only_without_user_rules(self) -> None:
        content = read("save-synapse")
        for term in ("## 記録の決まりが無い会話での尋ね方", "問いに内容と棚を入れる",
                     "その問いに挙げた分だけの許可", "その会話では再び尋ねない",
                     "ここの尋ね方を使わない"):
            with self.subTest(term=term):
                self.assertIn(term, content)

    def test_help_mentions_setting_only_when_available(self) -> None:
        for line in read("help-synapse").splitlines():
            if "setting-synapse" in line:
                with self.subTest(line=line[:40]):
                    self.assertIn("使えるときは", line)

    def test_help_offers_listing_only_when_it_is_listed(self) -> None:
        line = next(x for x in read("help-synapse").splitlines() if x.startswith("| つなぎたい |"))
        for term in ("一覧に SynapseConnect が出るときは", "出ないときは、管理者から届いた接続先 URL", "個人プランの方は"):
            with self.subTest(term=term):
                self.assertIn(term, line)

    def test_package_has_no_internal_acceptance_or_issue_ids(self) -> None:
        for path in PLUGIN.rglob("*"):
            if path.suffix in {".md", ".json", ".py"}:
                with self.subTest(path=path.name):
                    self.assertIsNone(re.search(r"(SYN|SCO|SCS)-\d+", path.read_text(encoding="utf-8")))
        for name in ("synapse-team-week.md", "development-team-shelf.md"):
            self.assertTrue((ROOT / "docs/acceptance" / name).is_file())

    def test_company_name_is_the_same_everywhere(self) -> None:
        plugin = json.loads((PLUGIN / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))
        market = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text(encoding="utf-8"))
        self.assertEqual(plugin["author"]["name"], COMPANY)
        self.assertEqual(market["owner"]["name"], COMPANY)
        self.assertIn(f"© {COMPANY}", (ROOT / "README.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
