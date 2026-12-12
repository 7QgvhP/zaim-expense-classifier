"""段階 3c（Zaim への書き込みと取り消し）のテスト。ブラウザの代わりに、偽物の Zaim を使う。"""

import copy
import csv
import json
import tempfile
import unittest
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from unittest import mock

import yaml

from tests.test_sync import MASTERS, FakeClient, item
from zaim_tool import apply, classify
from zaim_tool.apply import Session, WriteStopped, run_apply, run_undo, undo_targets
from zaim_tool.db import connect
from zaim_tool.report import build_log
from zaim_tool.rules import parse_rules, resolve_genres
from zaim_tool.sync import sync

START = date(2025, 1, 1)
MASTERS_3C = {
    **MASTERS,
    "genres": MASTERS["genres"] + [{"id": 999, "label": "その他", "code": "9999", "category_id": 99}],
    "payment_categories": MASTERS["payment_categories"] + [{"id": 99, "name": "その他"}],
}
UNSORTED_ID = 0  # 「未分類」の品目のジャンルID（ジャンルの一覧には無い）


def receipt(money_id, genre_id, amount=100):
    return {"id": money_id, "from_account_id": 5, "date": "2025-01-05", "place": "", "calc_flag": 10,
            "items": [{"id": money_id, "genre_id": genre_id, "amount": amount, "name": "", "comment": ""}]}


class FakeZaim(FakeClient):
    """書き換えもできる、偽物の Zaim。一覧（months）と編集画面（receipts）を、同じように書き換える。"""

    def __init__(self, months):
        super().__init__(months)
        self.writes = []
        self.wrong_once = False   # 次の書き換えで、違うジャンルにしてしまう
        self.fail_write = False   # 画面の操作に失敗する

    def fetch_masters(self):
        return MASTERS_3C

    def fetch_receipt(self, money_id):
        # 本物と同じように、取得するたびに別の値を返す（後から書き換えても、取得した値は変わらない）
        return copy.deepcopy(super().fetch_receipt(money_id))

    def genre_of(self, category, label):
        cats = {c["id"]: c["name"] for c in MASTERS_3C["payment_categories"]}
        found = [g for g in MASTERS_3C["genres"] if g["label"] == label and cats.get(g["category_id"]) == category]
        assert len(found) == 1, (category, label)
        return found[0]["id"], category, label

    def set_genre(self, money_id, genre_id, category, label):
        """人が Zaim の画面で直したのと同じ状態にする（テストからも使う）。"""
        self.receipts[money_id]["items"][0]["genre_id"] = genre_id
        for items in self.months.values():
            for i, it in enumerate(items):
                if it["id"] == money_id:
                    items[i] = {**it, "category_name": category, "label": label}

    def change_genre(self, money_id, month, label, category_name):
        self.writes.append((money_id, category_name, label))
        if self.fail_write:
            raise RuntimeError("画面の操作に失敗")
        gid, category, label = self.genre_of(category_name, label)
        if self.wrong_once:
            self.wrong_once = False
            gid, category, label = 201, "日用雑貨", "消耗品"
        self.set_genre(money_id, gid, category, label)


class ApplyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = connect(Path(self.tmp.name) / "t.db")
        self.zaim = FakeZaim({"202501": [
            item(1, "2025-01-05", label="その他", category="その他", place="スーパーA"),
            item(2, "2025-01-06", label="未分類", category="その他", place="スーパーA"),
            item(3, "2025-01-07", label="その他", category="その他", place="謎の店"),  # ルールなし
        ]})
        self.zaim.receipts = {1: receipt(1, 999), 2: receipt(2, UNSORTED_ID), 3: receipt(3, 999)}
        self.sync()
        self.rules = parse_rules(yaml.safe_load(
            "- id: super\n  match: { field: store, equals: スーパーA }\n  category: 食費\n  subcategory: 食料品"))
        self.assertEqual(resolve_genres(self.rules, self.conn), [])
        self.waits = 0
        self.patch = mock.patch.object(classify, "CLASSIFY_DIR", Path(self.tmp.name) / "classify")
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.conn.close()
        self.tmp.cleanup()

    def sync(self):
        sync(self.conn, self.zaim, ["202501"], "test", START, log=lambda s: None)

    @contextmanager
    def session(self):
        def wait():
            self.waits += 1
        yield Session(self.zaim, wait)

    def run_apply(self, answer=True, mode="weekly", marked=None):
        asked = []

        def confirm_write(targets, previous):
            asked.append(([j.row["id"] for j in targets], previous))
            return answer

        summary, path, run_id = run_apply(self.conn, self.rules, mode, START, self.session, confirm_write,
                                          log=lambda s: None, marked=marked)
        return summary, run_id, asked

    def genre_label(self, money_id):
        return self.conn.execute("SELECT genre_label FROM money WHERE id = ?", (money_id,)).fetchone()[0]

    def changes(self):
        return [tuple(r) for r in self.conn.execute(
            "SELECT money_id, before_genre_id, after_genre_id, status FROM changes ORDER BY id")]

    def test_書き込んで確かめ_同期する(self):
        summary, run_id, asked = self.run_apply()
        self.assertEqual(asked, [([1, 2], 0)])
        self.assertEqual(summary["write"]["written"], 2)
        self.assertEqual(self.zaim.writes, [(1, "食費", "食料品"), (2, "食費", "食料品")])
        self.assertEqual(self.changes(), [(1, 999, 101, "verified"), (2, UNSORTED_ID, 101, "verified")])
        saved = json.loads(self.conn.execute("SELECT before_json FROM changes WHERE money_id = 1").fetchone()[0])
        self.assertEqual(saved["receipt"]["items"][0]["genre_id"], 999)  # 変更前の明細の全体を保存した
        self.assertEqual(saved["month"], "202501")
        self.assertEqual((self.genre_label(1), self.genre_label(2)), ("食料品", "食料品"))  # 書いた月を同期した
        self.assertGreaterEqual(self.waits, 1)  # 1件ごとに間隔をあけた
        run = self.conn.execute("SELECT kind, mode, status FROM runs WHERE id = ?", (run_id,)).fetchone()
        self.assertEqual(tuple(run), ("classify", "weekly", "ok"))

    def test_レポートの分類ログ(self):
        _, run_id, _ = self.run_apply()
        # 謎の店は、Claude の自信度が低く確認待ちになったとする
        self.conn.execute(
            "INSERT INTO judgments (run_id, money_id, source, genre_id, confidence, reason, state, basis, at)"
            " VALUES (?, 3, 'claude', 101, 0.4, '手がかりが少ない', 'pending', 'x', '2025-01-10T00:00:00')", (run_id,))
        log = build_log(self.conn)
        self.assertEqual([r["id"] for r in log["runs"]], [run_id])  # 試し（dry-run）の実行は入れない
        self.assertEqual([(c["money_id"], c["before"], c["after"], c["status"], c["place"]) for c in log["changes"]], [
            (2, "その他 / 未分類", "食費 / 食料品", "verified", "スーパーA"),   # 新しい順
            (1, "その他 / その他", "食費 / 食料品", "verified", "スーパーA"),
        ])
        self.assertEqual([(p["money_id"], p["suggested"], p["now"]) for p in log["pending"]],
                         [(3, "食費 / 食料品", "その他 / その他")])
        # 手で直したら、確認待ちから消える
        self.conn.execute("UPDATE money SET category_name = '食費', genre_label = '食料品' WHERE id = 3")
        self.assertEqual(build_log(self.conn)["pending"], [])

    def test_確認で断ったら書き込まない(self):
        summary, _, _ = self.run_apply(answer=False)
        self.assertEqual(self.zaim.writes, [])
        self.assertEqual(self.changes(), [])
        self.assertFalse(summary["write"]["confirmed"])

    def test_全件チェックは印が無ければ書き込めない(self):
        with self.assertRaises(ValueError):
            self.run_apply(mode="full")
        with self.assertRaises(ValueError):
            self.run_apply(mode="weekly", marked=[])

    # ---- 全件チェック（フェーズ5）: 試しの CSV で印を付けた明細だけを書き込む ----

    def dry_csv(self, marks, encoding="utf-8-sig"):
        """全件チェックの試しをして、結果の CSV の「書き込む」に印を付ける（marks: {明細ID: 印}）。"""
        _, path, _ = classify.run_dry(self.conn, self.rules, "full", START.isoformat(), log=lambda s: None)
        with path.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.reader(f))
        self.assertEqual(rows[0][0], classify.MARK_COLUMN)
        for r in rows[1:]:
            r[0] = marks.get(int(r[1]), "")
        with path.open("w", encoding=encoding, newline="") as f:
            csv.writer(f).writerows(rows)
        return path

    def test_全件チェックは印を付けた明細だけ書き込む(self):
        marked = classify.read_marked_csv(self.dry_csv({1: "1"}))
        self.assertEqual([(m.money_id, m.now, m.new) for m in marked], [(1, ("その他", "その他"), ("食費", "食料品"))])
        summary, run_id, asked = self.run_apply(mode="full", marked=marked)
        self.assertEqual(asked, [([1], 0)])
        self.assertEqual(self.zaim.writes, [(1, "食費", "食料品")])
        self.assertEqual((summary["write"]["marked"], summary["write"]["skipped_marked"]), (1, 0))
        run = self.conn.execute("SELECT mode, status FROM runs WHERE id = ?", (run_id,)).fetchone()
        self.assertEqual(tuple(run), ("full", "ok"))

    def test_全件チェックはExcelで保存し直したCSVも読める(self):
        marked = classify.read_marked_csv(self.dry_csv({1: "○", 2: "Y"}, encoding="cp932"))
        self.assertEqual([m.money_id for m in marked], [1, 2])

    def test_全件チェックはCSVのあとに変わった明細を書き込まない(self):
        marked = classify.read_marked_csv(self.dry_csv({1: "1", 2: "1"}))
        self.zaim.set_genre(2, 201, "日用雑貨", "消耗品")  # 試しのあとに、人が直して同期した
        self.sync()
        summary, _, _ = self.run_apply(mode="full", marked=marked)
        self.assertEqual(self.zaim.writes, [(1, "食費", "食料品")])
        self.assertEqual(summary["write"]["skipped_marked"], 1)

    def test_全件チェックはルールが変わった明細を書き込まない(self):
        marked = classify.read_marked_csv(self.dry_csv({1: "1"}))
        self.rules = parse_rules(yaml.safe_load(
            "- id: super\n  match: { field: store, equals: スーパーA }\n  category: 日用雑貨\n  subcategory: 消耗品"))
        resolve_genres(self.rules, self.conn)
        summary, _, asked = self.run_apply(mode="full", marked=marked)
        self.assertEqual((self.zaim.writes, asked), ([], []))
        self.assertEqual(summary["write"]["skipped_marked"], 1)

    def test_全件チェックは同じCSVでもう一度実行すると残りを書き込む(self):
        marked = classify.read_marked_csv(self.dry_csv({1: "1", 2: "1"}))
        with mock.patch.object(apply, "MAX_WRITES", 1):
            summary, _, _ = self.run_apply(mode="full", marked=marked)
            self.assertEqual((summary["write"]["written"], summary["write"]["over_limit"]), (1, 1))
            summary, _, asked = self.run_apply(mode="full", marked=marked)
        self.assertEqual(asked, [([2], 1)])  # 書き換えた 1 は飛ばす
        self.assertEqual(summary["write"]["skipped_marked"], 0)
        self.assertEqual([w[0] for w in self.zaim.writes], [1, 2])

    def test_全件チェックの印の書き間違いは止める(self):
        with self.assertRaises(ValueError) as cm:
            classify.read_marked_csv(self.dry_csv({1: "x"}))
        self.assertIn("「x」", str(cm.exception))
        with self.assertRaises(ValueError) as cm:
            classify.read_marked_csv(self.dry_csv({3: "1"}))  # 謎の店はルールなし（「変える」ではない）
        self.assertIn("判定が「変える」ではない", str(cm.exception))
        self.assertEqual(classify.read_marked_csv(self.dry_csv({})), [])

    def test_全件チェックのコマンドの誤った使い方(self):
        from zaim_tool import cli

        with mock.patch("builtins.print"):
            self.assertEqual(cli.main(["classify", "--mode", "full"]), 2)  # 印の CSV なしでは書き込まない
            self.assertEqual(cli.main(["classify", "--mode", "full", "--dry-run", "--from-csv", "a.csv"]), 2)
            self.assertEqual(cli.main(["classify", "--from-csv", "a.csv"]), 2)  # 週次では使えない
            self.assertEqual(cli.main(["classify", "--mode", "full", "--from-csv",
                                       str(Path(self.tmp.name) / "none.csv")]), 2)  # 読めない

    def test_同期のあとに人が直したものは書き込まない(self):
        self.zaim.set_genre(1, 201, "日用雑貨", "消耗品")  # DB はまだ「その他 / その他」のまま
        summary, _, _ = self.run_apply()
        self.assertEqual(summary["write"]["skipped_changed"], 1)
        self.assertEqual([w[0] for w in self.zaim.writes], [2])

    def test_一度書き換えた明細は二度と書き換えない(self):
        self.run_apply()
        self.zaim.set_genre(1, 999, "その他", "その他")  # 人が元に戻した
        self.sync()
        self.zaim.writes.clear()
        summary, _, asked = self.run_apply()
        self.assertEqual(self.zaim.writes, [])
        self.assertEqual(asked, [])  # 書き込むものが無ければ、確認もしない
        self.assertEqual(summary["write"]["skipped_previous"], 1)

    def test_上限を超えた分は次回に回す(self):
        with mock.patch.object(apply, "MAX_WRITES", 1):
            summary, _, asked = self.run_apply()
        self.assertEqual(asked[0][0], [1])
        self.assertEqual((summary["write"]["written"], summary["write"]["over_limit"]), (1, 1))

    def test_確かめで食い違ったら元に戻して止める(self):
        self.zaim.wrong_once = True
        with self.assertRaises(WriteStopped) as cm:
            self.run_apply()
        self.assertIn("違いました", str(cm.exception))
        self.assertIn("元のジャンルに戻しました", str(cm.exception))
        self.assertEqual(self.changes(), [(1, 999, 101, "failed")])  # 2件目には進まない
        self.assertEqual(self.zaim.receipts[1]["items"][0]["genre_id"], 999)
        status = self.conn.execute("SELECT status FROM runs WHERE kind = 'classify'").fetchone()[0]
        self.assertEqual(status, "error")

    def test_画面の操作に失敗したら止める(self):
        self.zaim.fail_write = True
        with self.assertRaises(WriteStopped) as cm:
            self.run_apply()
        self.assertIn("画面の操作に失敗", str(cm.exception))
        self.assertEqual(self.changes(), [(1, 999, 101, "failed")])

    def test_失敗した明細は次の回にもう一度試す(self):
        self.zaim.fail_write = True
        with self.assertRaises(WriteStopped):
            self.run_apply()
        self.zaim.fail_write = False
        summary, _, asked = self.run_apply()
        self.assertEqual(asked, [([1, 2], 0)])
        self.assertEqual(summary["write"]["written"], 2)
        self.assertEqual([c[3] for c in self.changes()], ["failed", "verified", "verified"])

    def test_取り消しはツールの付けたジャンルのままのものだけ(self):
        _, run_id, _ = self.run_apply()
        self.zaim.writes.clear()
        changes = undo_targets(self.conn, run_id=run_id)
        self.assertEqual(len(changes), 2)
        summary, _ = run_undo(self.conn, changes, START, self.session, f"run {run_id}", log=lambda s: None)
        # 1 は「その他 / その他」に戻す。2 の元のジャンル（未分類）は画面で選べないので戻さない
        self.assertEqual((summary.get("undone"), summary.get("skipped_unknown")), (1, 1))
        self.assertEqual(self.zaim.writes, [(1, "その他", "その他")])
        self.assertEqual(self.genre_label(1), "その他")
        self.assertEqual([c[3] for c in self.changes()], ["undone", "verified"])
        self.assertEqual(undo_targets(self.conn, run_id=run_id)[0]["money_id"], 2)

    def test_人が直したものは取り消さない(self):
        _, run_id, _ = self.run_apply()
        self.zaim.set_genre(1, 201, "日用雑貨", "消耗品")
        self.zaim.set_genre(2, UNSORTED_ID, "その他", "未分類")  # 人が元に戻していた
        self.zaim.writes.clear()
        summary, _ = run_undo(self.conn, undo_targets(self.conn, run_id=run_id), START, self.session, "t",
                              log=lambda s: None)
        self.assertEqual((summary.get("skipped_changed"), summary.get("already")), (1, 1))
        self.assertEqual(self.zaim.writes, [])
        self.assertEqual([c[3] for c in self.changes()], ["verified", "undone"])


if __name__ == "__main__":
    unittest.main()
