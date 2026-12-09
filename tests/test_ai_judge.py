"""段階 3b（Claude での判定）のテスト。Claude の代わりに、決まった答えを返す偽物を使う（API は呼ばない）。"""

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests.test_sync import FakeClient, item
from zaim_tool import ai_judge, classify
from zaim_tool.ai_judge import ClaudeJudge, Genre
from zaim_tool.db import connect, finish_run, start_run
from zaim_tool.sync import sync

START = date(2025, 1, 1)
GENRES = [Genre(101, "食費", "食料品"), Genre(199, "食費", "その他"), Genre(201, "日用雑貨", "消耗品")]


class FakeMessages:
    """messages.create / count_tokens の偽物。answer(items) で答えを決める。"""

    def __init__(self, answer, stop_reason="end_turn"):
        self.answer = answer
        self.stop_reason = stop_reason
        self.calls = []

    def create(self, **kw):
        self.calls.append(kw)
        text = kw["messages"][0]["content"]
        items = json.loads(text[text.index("\n") + 1:])
        body = json.dumps({"results": self.answer(items)}, ensure_ascii=False)
        usage = SimpleNamespace(input_tokens=1000, output_tokens=200, cache_creation_input_tokens=0,
                                cache_read_input_tokens=3000)
        return SimpleNamespace(stop_reason=self.stop_reason, usage=usage,
                               content=[SimpleNamespace(type="text", text=body)])

    def count_tokens(self, **kw):
        return SimpleNamespace(input_tokens=2000)


def make_judge(answer, stop_reason="end_turn"):
    fake = FakeMessages(answer, stop_reason)
    return ClaudeJudge(SimpleNamespace(messages=fake), GENRES, "コンビニは食料品にする"), fake


def answer_all(genre="食費 / 食料品", conf=0.9):
    return lambda items: [{"key": it["key"], "genre": genre, "confidence": conf, "reason": "テスト"} for it in items]


class ClaudeJudgeTest(unittest.TestCase):
    def test_プロンプトと答えの形(self):
        judge, fake = make_judge(answer_all())
        res = judge.judge_batch([{"key": "m0", "store": "店"}])
        self.assertEqual((res["m0"].genre_id, res["m0"].confidence, res["m0"].error), (101, 0.9, ""))
        call = fake.calls[0]
        self.assertEqual(call["model"], "claude-haiku-5-5")
        self.assertEqual(call["output_config"]["effort"], "low")
        schema = call["output_config"]["format"]["schema"]
        enum = schema["properties"]["results"]["items"]["properties"]["genre"]["enum"]
        self.assertEqual(enum, ["食費 / 食料品", "食費 / その他", "日用雑貨 / 消耗品"])
        system = call["system"][0]
        self.assertEqual(system["cache_control"], {"type": "ephemeral"})
        self.assertIn("コンビニは食料品にする", system["text"])  # 分類の方針を渡す
        self.assertEqual(judge.usage.requests, 1)
        self.assertAlmostEqual(judge.usage.cost_jpy(), (1000 * 0.10 + 200 * 0.50 + 3000 * 0.01) / 1e6 * 155)

    def test_おかしな答えは判定できなかった扱い(self):
        def answer(items):
            return [
                {"key": "m0", "genre": "存在しない", "confidence": 0.9, "reason": ""},
                {"key": "m9", "genre": "食費 / 食料品", "confidence": 0.9, "reason": ""},  # 頼んでいない key
                {"key": "m1", "genre": "食費 / 食料品", "confidence": 5, "reason": ""},    # 1 を超える自信度
            ]
        judge, _ = make_judge(answer)
        res = judge.judge_batch([{"key": "m0"}, {"key": "m1"}, {"key": "m2"}])
        self.assertIn("一覧に無い", res["m0"].error)
        self.assertEqual(res["m1"].confidence, 1.0)
        self.assertIn("答えが無かった", res["m2"].error)
        self.assertNotIn("m9", res)

    def test_断られたら判定できなかった扱い(self):
        judge, _ = make_judge(answer_all(), stop_reason="refusal")
        res = judge.judge_batch([{"key": "m0"}])
        self.assertIn("断った", res["m0"].error)

    def test_費用の見込み(self):
        judge, _ = make_judge(answer_all())
        items = [{"key": f"m{i}"} for i in range(30)]  # 2 回に分けて送る
        expected_usd = (100 * 30 * 0.10 + (30 * 80 + 2 * 300) * 0.50) / 1e6  # 1件あたり入力 2000/20 = 100
        self.assertAlmostEqual(judge.estimate_jpy(items), expected_usd * 155)


class ApplyAiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = connect(Path(self.tmp.name) / "t.db")
        self.client = FakeClient({"202501": [
            item(1, "2025-01-05", label="その他", category="その他", place="コンビニA"),
            item(2, "2025-01-06", label="その他", category="その他", place="謎の店"),
            item(3, "2025-01-07", label="食料品", place="コンビニA"),  # 過去の分類の例（週次の対象ではない）
            item(4, "2025-01-08", label="食料品", place="コンビニA"),
        ]})
        sync(self.conn, self.client, ["202501"], "test", START, log=lambda s: None)
        self.patch = mock.patch.object(classify, "CLASSIFY_DIR", Path(self.tmp.name) / "classify")
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.conn.close()
        self.tmp.cleanup()

    def run_dry(self, judge, rules_text="", rejudge=False, confirm=lambda n, y: True):
        return classify.run_dry(self.conn, [], "weekly", "2025-01-01", judge, rules_text, "", rejudge, confirm,
                                log=lambda s: None)

    def test_しきい値未満は確認待ち(self):
        def answer(items):
            return [{"key": it["key"], "genre": "食費 / 食料品", "confidence": 0.95 if it["store"] == "コンビニA" else 0.4,
                     "reason": "r"} for it in items]
        judge, fake = make_judge(answer)
        summary, path, run_id = self.run_dry(judge)
        self.assertEqual((summary["change"], summary["pending"]), (1, 1))
        self.assertEqual(summary["usage"]["requests"], 1)
        states = [r[0] for r in self.conn.execute("SELECT state FROM judgments ORDER BY money_id")]
        self.assertEqual(states, ["ok", "pending"])
        # Claude に渡したものに、日付は無く、同じお店の過去のジャンルがある
        items = json.loads(fake.calls[0]["messages"][0]["content"].split("\n", 1)[1])
        self.assertNotIn("date", items[0])
        self.assertEqual(items[0]["history"], [{"genre": "食費 / 食料品", "count": 2}])
        self.assertEqual(items[1]["history"], [])

    def test_前提が同じなら判定を使い回す(self):
        judge, fake = make_judge(answer_all(conf=0.4))
        self.run_dry(judge)
        self.assertEqual(len(fake.calls), 1)
        summary, _, _ = self.run_dry(judge)  # 確認待ちも、判定し直さない
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual((summary["pending"], summary["ai"]["reused"]), (2, 2))
        self.run_dry(judge, rejudge=True)  # --rejudge
        self.assertEqual(len(fake.calls), 2)
        self.run_dry(judge, rules_text="- id: new")  # ルールが変わった
        self.assertEqual(len(fake.calls), 3)
        # 人が Zaim で明細を直した（明細の更新日時が変わった）ものだけ、判定し直す
        self.client.months["202501"][1] = item(2, "2025-01-06", label="その他", category="その他", place="謎の店", amount=999)
        sync(self.conn, self.client, ["202501"], "test", START, log=lambda s: None)
        self.run_dry(judge, rules_text="- id: new")
        self.assertEqual(len(fake.calls), 4)
        items = json.loads(fake.calls[3]["messages"][0]["content"].split("\n", 1)[1])
        self.assertEqual([it["store"] for it in items], ["謎の店"])

    def test_確認で断ったら送らない(self):
        judge, fake = make_judge(answer_all())
        summary, _, _ = self.run_dry(judge, confirm=lambda n, yen: False)
        self.assertEqual(fake.calls, [])
        self.assertTrue(summary["ai"]["skipped"])
        self.assertEqual(summary["no_rule"], 2)

    def test_月の費用の合計(self):
        run_id = start_run(self.conn, "classify", "weekly-dryrun")
        finish_run(self.conn, run_id, "ok", {"usage": {"cost_jpy": 1.5}})
        run_id = start_run(self.conn, "classify", "weekly-dryrun")
        finish_run(self.conn, run_id, "error", {"usage": {"cost_jpy": 0.5}})  # 失敗した回の費用も数える
        month = self.conn.execute("SELECT substr(started_at, 1, 7) FROM runs").fetchone()[0]
        self.assertAlmostEqual(classify.month_cost_jpy(self.conn, month), 2.0)


if __name__ == "__main__":
    unittest.main()
