"""フェーズ2（HTML レポート）のテスト。偽の明細を DB に入れて集計を確かめる。"""

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from tests.test_sync import FakeClient, item
from zaim_tool.db import connect
from zaim_tool.report import ORDER_PATH, build_payload, build_rows, load_order, render_html
from zaim_tool.sync import sync

START = date(2025, 1, 1)


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = connect(Path(self.tmp.name) / "t.db")
        multi = {**item(5, "2025-01-20", amount=900), "child_ids": [52]}
        client = FakeClient({
            "202501": [
                item(1, "2025-01-05", amount=100),                                              # 食費 / 食料品
                item(2, "2025-01-06", amount=200, label="消耗品", category="日用雑貨"),
                {**item(3, "2025-01-07", amount=5000), "calc_flag": 0},                        # 常に含めない
                {**item(4, "2025-01-08", amount=7000), "calc_flag": 3},                        # 年ごとのみ
                multi,                                                                          # 品目が2つ
                item(6, "2025-01-25", amount=300000, label="給与", category="給与", mode="income"),
                item(7, "2025-01-26", amount=1000, mode="transfer", label=None, category=None),
            ],
            "202502": [item(8, "2025-02-03", amount=400)],
        })
        client.receipts[5] = {"id": 5, "items": [
            {"id": 51, "genre_id": 101, "amount": 600, "name": ""},
            {"id": 52, "genre_id": 201, "amount": 300, "name": ""},
        ]}
        sync(self.conn, client, ["202501", "202502"], "test", START, log=lambda s: None)
        client.months["202502"] = []  # 2月の明細が消えた → 削除の印（集計に入れない）
        client.months["202502"] = [item(9, "2025-02-04", amount=50)]
        sync(self.conn, client, ["202501", "202502"], "test", START, log=lambda s: None)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_集計のルール(self):
        rows, excluded = build_rows(self.conn, "2025-01-01")
        table = {tuple(r[:5]): r[5] for r in rows}
        self.assertEqual(table[("2025-01", "payment", "食費", "食料品", "all")], 100 + 600)  # 品目ごとの内訳を使う
        self.assertEqual(table[("2025-01", "payment", "日用雑貨", "消耗品", "all")], 200 + 300)
        self.assertEqual(table[("2025-01", "payment", "食費", "食料品", "year")], 7000)  # 年ごとのみ
        self.assertEqual(table[("2025-01", "income", "給与", "給与", "all")], 300000)
        self.assertEqual(table[("2025-02", "payment", "食費", "食料品", "all")], 50)  # 消えた明細(8)は入れない
        self.assertEqual(excluded, {"transfer": 1, "calc_never": 1})
        self.assertNotIn(5000, table.values())

    def test_埋め込むデータ(self):
        payload = build_payload(self.conn, "2025-01-01", order=[])
        self.assertEqual(payload["months"], ["2025-01", "2025-02"])
        self.assertEqual(payload["categories"]["payment"], ["食費", "日用雑貨"])  # 並びの指定が無ければ Zaim の ID の順
        self.assertEqual(payload["categories"]["income"], ["給与"])
        self.assertEqual(payload["genres"]["payment|食費"], ["食料品"])
        self.assertNotIn("last_sync", payload)  # 作成日時などの行は出さない（平均の計算に使う作成日時だけ埋め込む）
        # 分類していなければ、明細1件ごとのデータ（お店など）は埋め込まない
        self.assertNotIn("スーパー", json.dumps(payload, ensure_ascii=False))
        self.assertEqual(payload["log"], {"runs": [], "changes": [], "pending": []})

    def test_並びのファイルの順に並べる(self):
        rows = [["2025-01", "payment", c, g, "all", 1] for c, g in (
            ("食費", "食料品"), ("日用雑貨", "消耗品"), ("食費", "外食"), ("未知", "何か"), ("食費", "おやつ"))]
        rows.append(["2025-01", "income", "給与", "給与", "all", 1])
        order = [("日用雑貨", "消耗品"), ("食費", "外食"), ("食費", "食料品")]
        payload = build_payload(self.conn, "2025-01-01", order=order)
        from zaim_tool.report import category_order, genre_order
        cats = category_order(self.conn, rows, order)
        self.assertEqual(cats["payment"], ["日用雑貨", "食費", "未知"])  # 無いカテゴリは後ろ
        self.assertEqual(cats["income"], ["給与"])
        genres = genre_order(self.conn, rows, order)
        self.assertEqual(genres["payment|食費"], ["外食", "食料品", "おやつ"])  # 無いジャンルは後ろ
        self.assertEqual(payload["categories"]["payment"], ["日用雑貨", "食費"])

    def test_並びのファイルは_ID_を数として並べる(self):
        order = load_order(ORDER_PATH)
        self.assertEqual(order[0], ("生活", "食料品・消耗品"))
        self.assertEqual(order[2], ("生活", "その他"))  # 1-99 は 1-2 の後、2-1 の前
        self.assertEqual(order[3][0], "被服")
        self.assertEqual(order[-1], ("その他", "その他"))  # 99-99 が最後
        self.assertEqual(len(order), len(set(order)))

    def test_HTMLに安全に埋め込む(self):
        payload = build_payload(self.conn, "2025-01-01")
        payload["categories"]["payment"].append("</script><b>")
        html = render_html(payload, plotly_js="/* plotly */")
        self.assertIn("/* plotly */", html)
        self.assertNotIn("</script><b>", html)
        self.assertNotIn("/*__DATA__*/", html)
        data_line = next(line for line in html.splitlines() if line.startswith("const DATA = "))
        self.assertEqual(json.loads(data_line[len("const DATA = "):-1])["months"], ["2025-01", "2025-02"])


if __name__ == "__main__":
    unittest.main()
