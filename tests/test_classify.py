"""段階 3a（ルールでの分類と dry-run）のテスト。"""

import csv
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import yaml

from tests.test_sync import MASTERS, FakeClient, item
from zaim_tool import classify
from zaim_tool.db import connect
from zaim_tool.rules import RuleError, first_match, load_rules, parse_rules, resolve_genres
from zaim_tool.sync import sync

START = date(2025, 1, 1)


def rules_from(text):
    return parse_rules(yaml.safe_load(text))


class RuleParseTest(unittest.TestCase):
    def test_条件と優先順位(self):
        rules = rules_from("""
- id: a
  match: { field: store, contains: "ｾﾌﾞﾝ" }
  category: 食費
  subcategory: 食料品
- id: b
  match:
    - { field: store, regex: "^amazon" }
    - { field: amount, max: 1000 }
  category: 日用雑貨
  subcategory: 消耗品
  priority: 10
""")
        self.assertEqual([r.id for r in rules], ["b", "a"])  # priority の小さい順
        for r in rules:
            r.genre_id = 1
        self.assertEqual(first_match(rules, {"place": "セブン-イレブン 新宿店"}).id, "a")  # 半角カナも一致
        self.assertEqual(first_match(rules, {"place": "AMAZON.co.jp", "amount": 800}).id, "b")  # 大文字も一致
        self.assertIsNone(first_match(rules, {"place": "Amazon", "amount": 5000}))  # 金額の条件を満たさない
        self.assertIsNone(first_match(rules, {"place": None, "amount": None}))

    def test_誤りを分かりやすく知らせる(self):
        cases = {
            "- id: a\n  match: { field: shop, contains: x }\n  category: c\n  subcategory: s": "field は",
            "- id: a\n  match: { field: store, contains: x }\n  category: c": "subcategory がありません",
            "- id: a\n  match: { field: store, regex: '(' }\n  category: c\n  subcategory: s": "正規表現",
            "- id: a\n  match: { field: amount, contains: x }\n  category: c\n  subcategory: s": "金額",
            ("- id: a\n  match: { field: store, equals: x }\n  category: c\n  subcategory: s\n"
             "- id: a\n  match: { field: store, equals: y }\n  category: c\n  subcategory: s"): "重複",
            "id: a": "リスト",
        }
        for text, words in cases.items():
            with self.assertRaises(RuleError) as cm:
                rules_from(text)
            self.assertIn(words, str(cm.exception), text)

    def test_ファイルが無ければ空(self):
        self.assertEqual(load_rules(Path(tempfile.gettempdir()) / "no-such-rules.yaml"), [])
        self.assertEqual(rules_from("[]"), [])

    def test_リポジトリのルールのファイルは読める(self):
        load_rules()  # rules/rules.yaml（雛形）が誤りなく読めること


class ClassifyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = connect(Path(self.tmp.name) / "t.db")
        masters = {**MASTERS, "genres": MASTERS["genres"] + [
            {"id": 999, "label": "その他", "code": "9999", "category_id": 99},
            {"id": 298, "label": "その他", "code": "0298", "category_id": 2},  # 日用雑貨 / その他
        ], "payment_categories": MASTERS["payment_categories"] + [{"id": 99, "name": "その他"}], "places": [
            {"mode": "payment", "label": "スーパーA", "genre_id": 101, "category_id": 1, "place_uid": "", "count": 9},
            {"mode": "payment", "label": "スーパーA", "genre_id": 201, "category_id": 2, "place_uid": "", "count": 1},
            {"mode": "payment", "label": "雑貨店", "genre_id": 201, "category_id": 2, "place_uid": "", "count": 2},  # 回数が少ない
            {"mode": "payment", "label": "なんでも屋", "genre_id": 101, "category_id": 1, "place_uid": "", "count": 3},
            {"mode": "payment", "label": "なんでも屋", "genre_id": 201, "category_id": 2, "place_uid": "", "count": 3},  # 割合が低い
            {"mode": "payment", "label": "謎の店", "genre_id": 999, "category_id": 99, "place_uid": "", "count": 5},  # その他 / その他
            {"mode": "payment", "label": "雑貨屋B", "genre_id": 298, "category_id": 2, "place_uid": "", "count": 4},  # 日用雑貨 / その他（選んで付けたもの）
        ]}
        client = FakeClient({"202501": [
            item(1, "2025-01-05", label="その他", category="その他", place="スーパーA"),
            item(2, "2025-01-06", label="その他", category="その他", place="薬局"),
            item(3, "2025-01-07", place="スーパーA"),                               # 食料品（未分類ではない）
            item(4, "2025-01-08", label="消耗品", category="日用雑貨", place="スーパーA"),
            {**item(5, "2025-01-09", label="その他", category="その他", place="スーパーA"), "child_ids": [55]},  # 複数品目
            item(6, "2025-01-10", label="給与", category="給与", mode="income"),
            item(7, "2025-01-11", label="その他", category="日用雑貨", place="雑貨屋B"),  # 日用雑貨 / その他（週次の対象ではない）
            item(8, "2025-01-12", label="未分類", category="未分類", place="謎"),
            item(9, "2025-01-13", label="交際", category="娯楽", place="スーパーA"),  # 優先する内訳（全件でも対象外）
        ]})
        client.fetch_masters = lambda: masters
        client.receipts[5] = {"items": [{"id": 5, "genre_id": 199, "amount": 1}, {"id": 55, "genre_id": 101, "amount": 1}]}
        sync(self.conn, client, ["202501"], "test", START, log=lambda s: None)
        self.rules = rules_from("""
- id: super
  match: { field: store, equals: "スーパーA" }
  category: 食費
  subcategory: 食料品
- id: ghost
  match: { field: store, equals: "x" }
  category: 食費
  subcategory: 存在しないジャンル
""")
        self.problems = resolve_genres(self.rules, self.conn)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_ジャンルに対応づけられないルールを知らせる(self):
        self.assertEqual(len(self.problems), 1)
        self.assertIn("ghost", self.problems[0])

    def test_週次は未分類とその他だけ(self):
        rows = classify.select_targets(self.conn, "weekly", "2025-01-01")
        # 複数品目(5)・収入(6)・その他以外のカテゴリの「その他」(7)は対象外
        self.assertEqual([r["id"] for r in rows], [1, 2, 8])
        js = classify.judge(self.rules, rows)
        self.assertEqual([(j.row["id"], j.status) for j in js], [(1, "change"), (2, "no_rule"), (8, "no_rule")])

    def test_全件チェック(self):
        rows = classify.select_targets(self.conn, "full", "2025-01-01")
        self.assertNotIn(9, [r["id"] for r in rows])  # 交際は、ルールが当てはまっても変えない
        js = classify.judge(self.rules, rows)
        s = classify.summarize(js)
        self.assertEqual((s["targets"], s["change"], s["same"], s["no_rule"]), (6, 2, 1, 3))
        self.assertEqual(s["by_rule"], {"super": {"change": 2, "same": 1}})

    def test_dry_runは結果のCSVを書きZaimに触れない(self):
        with mock.patch.object(classify, "CLASSIFY_DIR", Path(self.tmp.name) / "classify"):
            summary, path, run_id = classify.run_dry(self.conn, self.rules, "weekly", "2025-01-01")
        self.assertEqual(summary["change"], 1)
        with path.open(encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual([r["判定"] for r in rows], ["変える"] + ["ルールなし（Claude は使っていない）"] * 2)
        self.assertEqual(rows[0]["新しいジャンル"], "食料品")
        run = self.conn.execute("SELECT kind, mode, status FROM runs WHERE id = ?", (run_id,)).fetchone()
        self.assertEqual(tuple(run), ("classify", "weekly-dryrun", "ok"))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM changes").fetchone()[0], 0)

    def test_お店の履歴からルールの下書きを作る(self):
        text, count = classify.draft_rules(self.conn, [])
        # スーパーA（9/10 回）と、雑貨屋B（日用雑貨 / その他。選んで付けたもの）。謎の店（その他 / その他）は除く
        self.assertEqual(count, 2)
        drafted = rules_from(text)
        self.assertEqual([(d.category, d.subcategory) for d in drafted], [("食費", "食料品"), ("日用雑貨", "その他")])
        self.assertIn("9 / 10 回", text)
        # すでにルールで判定できるお店は、下書きに入れない
        text, count = classify.draft_rules(self.conn, self.rules)
        self.assertEqual(count, 1)  # 雑貨屋B だけ


if __name__ == "__main__":
    unittest.main()
