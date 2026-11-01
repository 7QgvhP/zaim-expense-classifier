"""フェーズ0の補助関数のテスト（標準の unittest で実行する）。"""

import tempfile
import unittest
from pathlib import Path

from zaim_tool.config import update_env_file
from zaim_tool.summary import summarize_money
from zaim_tool.zaim_api import parse_verifier


class ParseVerifierTest(unittest.TestCase):
    def test_URL全体から取り出せる(self):
        url = "https://zaim.net/?oauth_token=abc&oauth_verifier=xyz123"
        self.assertEqual(parse_verifier(url), "xyz123")

    def test_値だけでも受け付ける(self):
        self.assertEqual(parse_verifier("  xyz123 \n"), "xyz123")

    def test_読み取れない入力はエラー(self):
        with self.assertRaises(ValueError):
            parse_verifier("https://zaim.net/home")
        with self.assertRaises(ValueError):
            parse_verifier("")


class SummarizeMoneyTest(unittest.TestCase):
    def test_種別と口座ごとに数える(self):
        accounts = [{"id": 1, "name": "銀行A"}, {"id": 2, "name": "カードB"}]
        items = [
            {"id": 1, "mode": "payment", "date": "2026-10-03", "from_account_id": 2},
            {"id": 2, "mode": "payment", "date": "2026-10-01", "from_account_id": 0},
            {"id": 3, "mode": "income", "date": "2026-10-25", "to_account_id": 1},
            {"id": 4, "mode": "payment", "date": "2026-10-10", "from_account_id": 2},
        ]
        s = summarize_money(items, accounts)
        self.assertEqual(s["total"], 4)
        self.assertEqual(s["by_mode"], {"payment": 3, "income": 1})
        self.assertEqual(s["by_account"]["カードB"], 2)
        self.assertEqual(s["by_account"]["銀行A"], 1)
        self.assertEqual(s["by_account"]["（口座の指定なし）"], 1)
        self.assertEqual((s["date_from"], s["date_to"]), ("2026-10-01", "2026-10-25"))

    def test_空でも動く(self):
        s = summarize_money([], [])
        self.assertEqual(s["total"], 0)
        self.assertIsNone(s["date_from"])


class UpdateEnvFileTest(unittest.TestCase):
    def test_既存キーは置き換え_無いキーは追加(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / ".env"
            path.write_text("# メモ\nZAIM_ACCESS_TOKEN=\nOTHER=1\n", encoding="utf-8")
            update_env_file({"ZAIM_ACCESS_TOKEN": "t1", "ZAIM_ACCESS_TOKEN_SECRET": "s1"}, path)
            self.assertEqual(
                path.read_text(encoding="utf-8"),
                "# メモ\nZAIM_ACCESS_TOKEN=t1\nOTHER=1\nZAIM_ACCESS_TOKEN_SECRET=s1\n",
            )


if __name__ == "__main__":
    unittest.main()
