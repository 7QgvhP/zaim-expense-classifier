"""フェーズ1（同期と DB）のテスト。Zaim の代わりに偽の client を使う。"""

import argparse
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from zaim_tool.db import connect
from zaim_tool.sync import months_between, parse_month, recent_months, sync

START = date(2025, 1, 1)

MASTERS = {
    "genres": [
        {"id": 101, "label": "食料品", "code": "0101", "category_id": 1},
        {"id": 199, "label": "その他", "code": "0199", "category_id": 1},
        {"id": 299, "label": "その他", "code": "0299", "category_id": 1},  # 同じカテゴリに同じ名前（決められない）
        {"id": 201, "label": "消耗品", "code": "0201", "category_id": 2},
    ],
    "payment_categories": [{"id": 1, "name": "食費"}, {"id": 2, "name": "日用雑貨"}],
    "income_categories": [{"id": 9, "name": "給与"}],
    "accounts": [{"id": 5, "name": "財布"}],
    "places": [{"mode": "payment", "label": "スーパー", "genre_id": 101, "category_id": 1, "place_uid": "u", "count": 3}],
}


def item(money_id, day, label="食料品", category="食費", amount=100, place="スーパー", mode="payment"):
    return {
        "id": money_id, "mode": mode, "label": label, "amount": amount, "category_name": category,
        "calc_flag": 10, "child_ids": [], "parsed_date": day, "from_account_name": "財布",
        "to_account_name": None, "place": place, "name": "", "comment": "",
    }


class FakeClient:
    def __init__(self, months):
        self.months = months  # {"YYYYMM": [明細, ...]}
        self.fail_on = None
        self.receipts = {}    # {明細ID: 編集画面の明細}
        self.receipt_calls = []

    def fetch_masters(self):
        return MASTERS

    def fetch_month(self, month):
        if month == self.fail_on:
            raise RuntimeError("取得に失敗")
        return list(self.months.get(month, []))

    def fetch_receipt(self, money_id):
        self.receipt_calls.append(money_id)
        if money_id not in self.receipts:
            raise RuntimeError("編集画面を取得できない")
        return self.receipts[money_id]


class MonthTest(unittest.TestCase):
    def test_月の範囲(self):
        self.assertEqual(months_between(date(2025, 11, 5), date(2026, 2, 1)), ["202511", "202512", "202601", "202602"])
        self.assertEqual(parse_month("2025-01"), date(2025, 1, 1))
        self.assertEqual(parse_month("202503"), date(2025, 3, 1))
        with self.assertRaises(ValueError):
            parse_month("2025")

    def test_週次は今月と前の月(self):
        self.assertEqual(recent_months(date(2026, 1, 3), 2, START), ["202512", "202601"])
        self.assertEqual(recent_months(date(2025, 1, 20), 2, START), ["202501"])  # 対象の始まりより前は含めない

    def test_コマンドの月の選び方(self):
        from zaim_tool.cli import choose_months

        today = date(2026, 11, 3)
        ns = lambda **kw: argparse.Namespace(**{"all": False, "from_month": None, **kw})
        self.assertEqual(choose_months(ns(), today), (["202610", "202611"], "weekly"))
        months, mode = choose_months(ns(all=True), today)
        self.assertEqual((months[0], months[-1], len(months), mode), ("202501", "202611", 23, "all"))
        self.assertEqual(choose_months(ns(from_month="2024-06"), today)[0][0], "202501")  # 対象より前は切り上げる


class SyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = connect(Path(self.tmp.name) / "t.db")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def run_sync(self, client, months):
        return sync(self.conn, client, months, "test", START, log=lambda s: None)

    def money(self, money_id):
        return self.conn.execute("SELECT * FROM money WHERE id = ?", (money_id,)).fetchone()

    def events(self, money_id):
        return [r["kind"] for r in self.conn.execute(
            "SELECT kind FROM money_events WHERE money_id = ? ORDER BY id", (money_id,))]

    def test_追加と一覧の保存(self):
        client = FakeClient({"202501": [
            item(1, "2025-01-05"),
            item(2, "2025-01-06", label="その他"),              # 同じ名前が2つ → ジャンルID は決めない
            item(3, "2024-12-31"),                              # 対象の期間より前 → 保存しない
            item(4, "2025-01-07", label="消耗品", category="日用雑貨"),
        ]})
        r = self.run_sync(client, ["202501"])
        self.assertEqual((r.total("added"), r.total("ignored")), (3, 1))
        self.assertEqual(self.money(1)["genre_id"], 101)
        self.assertIsNone(self.money(2)["genre_id"])
        self.assertIsNone(self.money(3))
        self.assertEqual(self.money(4)["genre_id"], 201)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM genres").fetchone()[0], 4)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM categories WHERE mode = 'income'").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM places").fetchone()[0], 1)
        run = self.conn.execute("SELECT * FROM runs WHERE id = ?", (r.run_id,)).fetchone()
        self.assertEqual((run["kind"], run["status"]), ("sync", "ok"))
        self.assertEqual(json.loads(run["summary"])["added"], 3)

    def test_更新は変わった項目を記録する(self):
        client = FakeClient({"202501": [item(1, "2025-01-05")]})
        self.run_sync(client, ["202501"])
        client.months["202501"] = [item(1, "2025-01-05", label="消耗品", category="日用雑貨")]  # 人がジャンルを変えた
        r = self.run_sync(client, ["202501"])
        self.assertEqual(r.total("updated"), 1)
        self.assertEqual(self.money(1)["genre_id"], 201)
        ev = self.conn.execute("SELECT * FROM money_events WHERE kind = 'updated'").fetchone()
        self.assertEqual(ev["fields"], "category_name,genre_label,genre_id")
        self.assertEqual(json.loads(ev["old_json"])["genre_id"], 101)
        r = self.run_sync(client, ["202501"])
        self.assertEqual(r.total("unchanged"), 1)

    def test_消えた明細は印を付けて残し復活もできる(self):
        client = FakeClient({"202501": [item(1, "2025-01-05"), item(2, "2025-01-06")]})
        self.run_sync(client, ["202501"])
        client.months["202501"] = [item(1, "2025-01-05")]
        r = self.run_sync(client, ["202501"])
        self.assertEqual(r.total("deleted"), 1)
        self.assertIsNotNone(self.money(2)["deleted_at"])
        client.months["202501"] = [item(1, "2025-01-05"), item(2, "2025-01-06")]
        r = self.run_sync(client, ["202501"])
        self.assertEqual(r.total("restored"), 1)
        self.assertIsNone(self.money(2)["deleted_at"])
        self.assertEqual(self.events(2), ["added", "deleted", "restored"])

    def test_同期しなかった月の明細は消さない(self):
        client = FakeClient({"202501": [item(1, "2025-01-05")], "202502": [item(2, "2025-02-05")]})
        self.run_sync(client, ["202501", "202502"])
        client.months["202501"] = []
        self.run_sync(client, ["202502"])
        self.assertIsNone(self.money(1)["deleted_at"])

    def test_まとめて消えたときは削除の印を付けない(self):
        client = FakeClient({"202501": [item(i, "2025-01-05") for i in range(1, 11)]})
        self.run_sync(client, ["202501"])
        client.months["202501"] = []  # ログイン切れなどで空になった
        r = self.run_sync(client, ["202501"])
        self.assertEqual(r.total("deleted"), 0)
        self.assertTrue(r.warnings)
        client.months["202501"] = [item(1, "2025-01-05")]  # 9件消えた（半分より多い）
        r = self.run_sync(client, ["202501"])
        self.assertEqual(r.total("deleted"), 0)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM money WHERE deleted_at IS NULL").fetchone()[0], 10)

    def test_月をまたいで移った明細は消さない(self):
        client = FakeClient({"202501": [item(1, "2025-01-31")], "202502": []})
        self.run_sync(client, ["202501", "202502"])
        client.months = {"202501": [], "202502": [item(1, "2025-02-01")]}  # 日付が変えられた
        r = self.run_sync(client, ["202501", "202502"])
        self.assertIsNone(self.money(1)["deleted_at"])
        self.assertEqual(self.money(1)["month"], "202502")
        self.assertEqual(r.total("deleted"), 0)

    def test_途中で失敗したら何も変えない(self):
        client = FakeClient({"202501": [item(1, "2025-01-05")], "202502": [item(2, "2025-02-05")]})
        client.fail_on = "202502"
        with self.assertRaises(RuntimeError):
            self.run_sync(client, ["202501", "202502"])
        self.assertIsNone(self.money(1))
        run = self.conn.execute("SELECT status FROM runs ORDER BY id DESC").fetchone()
        self.assertEqual(run["status"], "error")


    def test_複数品目の明細は品目ごとの内訳を取る(self):
        multi = {**item(1, "2025-01-05", amount=900), "child_ids": [12]}
        client = FakeClient({"202501": [multi, item(2, "2025-01-06")]})
        client.receipts[1] = {"id": 1, "items": [
            {"id": 11, "genre_id": 101, "amount": 600, "name": ""},
            {"id": 12, "genre_id": 201, "amount": 300, "name": ""},
        ]}
        r = self.run_sync(client, ["202501"])
        self.assertEqual(r.total("receipts"), 1)
        self.assertEqual(client.receipt_calls, [1])  # 品目が1つの明細は取得しない
        rows = self.conn.execute("SELECT item_id, genre_id, amount FROM money_items ORDER BY item_id").fetchall()
        self.assertEqual([tuple(r) for r in rows], [(11, 101, 600), (12, 201, 300)])

        self.run_sync(client, ["202501"])  # 変化が無く、内訳も取得済みなら、取り直さない
        self.assertEqual(client.receipt_calls, [1])

        client.months["202501"] = [{**multi, "child_ids": []}, item(2, "2025-01-06")]  # 品目が1つになった
        self.run_sync(client, ["202501"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM money_items").fetchone()[0], 0)

    def test_内訳を取れなくても同期は続ける(self):
        client = FakeClient({"202501": [{**item(1, "2025-01-05"), "child_ids": [12]}]})
        r = self.run_sync(client, ["202501"])
        self.assertEqual((r.total("added"), r.total("receipts")), (1, 0))
        self.assertTrue(any("内訳" in w for w in r.warnings))
        self.assertEqual(client.receipt_calls, [1])
        self.run_sync(client, ["202501"])  # 未取得のままなので、次の同期で取り直す
        self.assertEqual(client.receipt_calls, [1, 1])


class ParseMastersTest(unittest.TestCase):
    def test_一覧の画面から取り出す(self):
        from zaim_tool.zaim_web import ZaimWebError, parse_masters

        html = (
            '<script>var Genres = [{"id": 1, "label": "食料品", "code": "0101", "category_id": 2}];\n'
            'var PaymentCategories = [{"id": 2, "name": "食費"}];\n'
            'var PaymentInputVariables = {"genres": []};</script>'
        )
        m = parse_masters(html)
        self.assertEqual(m["genres"][0]["id"], 1)
        self.assertEqual(m["payment_categories"], [{"id": 2, "name": "食費"}])
        self.assertEqual(m["places"], [])
        with self.assertRaises(ZaimWebError):
            parse_masters("<script>var X = {};</script>")


class CompareCsvTest(unittest.TestCase):
    def test_月と種別ごとに比べる(self):
        from tools.compare_csv import compare, csv_totals

        text = (
            "日付,方法,カテゴリ,支出,収入,振替,残高調整\n"
            "2024-12-31,payment,食費,100,,,\n"
            "2025-01-05,payment,食費,\"1,000\",,,\n"
            "2025-01-06,payment,食費,200,,,\n"
            "2025-01-25,income,給与,,300000,,\n"
        )
        csv_t, last = csv_totals(text, "2025-01-01")
        self.assertEqual(last, "2025-01-25")
        self.assertEqual(csv_t, {("2025-01", "payment"): [2, 1200], ("2025-01", "income"): [1, 300000]})
        lines, mismatches = compare(csv_t, {("2025-01", "payment"): [2, 1200], ("2025-01", "income"): [1, 1]})
        self.assertEqual(mismatches, 1)
        self.assertNotIn("300000", "\n".join(lines))  # 金額そのものは出さない

    def test_複数品目は品目の数で数え残高調整は比べない(self):
        from tools.compare_csv import compare, db_totals

        tmp = tempfile.TemporaryDirectory()
        conn = connect(Path(tmp.name) / "t.db")
        client = FakeClient({"202501": [
            {**item(1, "2025-01-05", amount=900), "child_ids": [11, 12]},  # 3品目のレシート
            item(2, "2025-01-06", amount=100),
        ]})
        sync(conn, client, ["202501"], "test", START, log=lambda s: None)
        db_t = db_totals(conn, "2025-01-01", "2025-01-31")
        conn.close()
        tmp.cleanup()
        self.assertEqual(db_t, {("2025-01", "payment"): [4, 1000]})
        csv_t = {("2025-01", "payment"): [4, 1000], ("2025-01", "balance"): [3, 50]}
        lines, mismatches = compare(csv_t, db_t)
        self.assertEqual(mismatches, 0)
        self.assertIn("balance 3 件", lines[-1])


if __name__ == "__main__":
    unittest.main()
