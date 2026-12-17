"""週次の自動実行（weekly）、通知、タスク スケジューラの定義のテスト。
本物の Zaim・Claude・通知・タスク スケジューラは使わない。"""

import io
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

from zaim_tool import cli, notify, schedule, weekly
from zaim_tool.db import connect, finish_run, start_run
from zaim_tool.lock import RunLock
from zaim_tool.refresh import RefreshResult


class WeeklyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db = self.dir / "t.db"
        connect(self.db).close()
        self.calls: list[tuple[str, object]] = []
        self.toasts: list[tuple] = []
        self.patches = [
            mock.patch.object(weekly, "DB_PATH", self.db),
            mock.patch.object(weekly, "REPORT_PATH", self.dir / "report.html"),
            mock.patch.object(notify, "show_toast", lambda *a: self.toasts.append(a) or True),
            mock.patch("sys.stdout", io.StringIO()),  # テストの出力を静かにする
            mock.patch("sys.stderr", io.StringIO()),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def run_weekly(self, sync=0, classify=0, classify_effect=None, refresh_result=None, refresh=True):
        def fake_sync(args):
            self.calls.append(("sync", args))
            if args.refresh and refresh_result is not None:
                args.refresh_result = refresh_result
            if sync:
                print("同期できませんでした: ログインできませんでした")
            return sync

        def fake_classify(args):
            self.calls.append(("classify", args))
            if classify_effect:
                classify_effect()
            return classify

        def fake_report(args):
            self.calls.append(("report", args))
            return 0

        with mock.patch.object(cli, "cmd_sync", fake_sync), mock.patch.object(cli, "cmd_classify", fake_classify), \
                mock.patch.object(cli, "cmd_report", fake_report):
            return weekly.run_weekly(log_dir=self.dir / "logs", refresh=refresh, lock_path=self.dir / "run.lock",
                                     sleep=lambda s: None)

    def log_text(self):
        return next((self.dir / "logs").glob("weekly-*.log")).read_text(encoding="utf-8")

    def test_同期_分類_レポート_通知の順に動く(self):
        def classified():
            conn = connect(self.db)
            run_id = start_run(conn, "classify", "weekly")
            finish_run(conn, run_id, "ok", {"write": {"written": 3}, "usage": {"cost_jpy": 1.25}})
            conn.close()

        self.assertEqual(self.run_weekly(classify_effect=classified), 0)
        self.assertEqual([c[0] for c in self.calls], ["sync", "classify", "report"])
        sync_args, classify_args = self.calls[0][1], self.calls[1][1]
        self.assertTrue(sync_args.headless)
        self.assertTrue(sync_args.refresh)  # 同期の前にデータの更新を押す
        self.assertFalse(sync_args.all)
        self.assertEqual((classify_args.mode, classify_args.dry_run, classify_args.yes, classify_args.headless,
                          classify_args.no_ai), ("weekly", False, True, True, False))
        title, lines, _ = self.toasts[0]
        self.assertIn("終わりました", title)
        self.assertEqual(lines, ["書き換え 3 件・確認待ち 0 件・Claude 約 1.2 円"])
        self.assertIn("==== 分類と書き込み ====", self.log_text())

    def test_同期に失敗したら分類しない(self):
        self.assertEqual(self.run_weekly(sync=1), 1)
        self.assertEqual([c[0] for c in self.calls], ["sync", "report"])  # レポートは作る
        title, lines, _ = self.toasts[0]
        self.assertIn("問題がありました", title)
        self.assertEqual(lines, ["同期: 同期できませんでした: ログインできませんでした"])

    def test_想定外の失敗も記録して通知する(self):
        def boom():
            raise RuntimeError("想定外")

        self.assertEqual(self.run_weekly(classify_effect=boom), 1)
        self.assertIn("RuntimeError: 想定外", self.log_text())
        self.assertIn("問題がありました", self.toasts[0][0])
        self.assertEqual(self.calls[-1][0], "report")

    def test_自分で更新が必要な口座と待ちきれなかったことを通知に書く(self):
        result = RefreshResult(pressed=True, finished=False, manual=1)
        self.assertEqual(self.run_weekly(refresh_result=result), 0)
        title, lines, _ = self.toasts[0]
        self.assertIn("終わりました", title)
        self.assertEqual(lines[1], "取り込みが 15 分で終わらず、途中のデータで同期しました / 自分で更新が必要な口座 1 件")

    def test_更新を押さない指定(self):
        self.assertEqual(self.run_weekly(refresh=False, refresh_result=RefreshResult(manual=3)), 0)
        self.assertFalse(self.calls[0][1].refresh)
        self.assertEqual(self.toasts[0][1], ["書き換え 0 件・確認待ち 0 件"])

    def test_アプリの処理が終わらなければ始めない(self):
        app_lock = RunLock("app", self.dir / "run.lock")
        self.assertTrue(app_lock.try_acquire())
        try:
            self.assertEqual(self.run_weekly(), 1)
        finally:
            app_lock.release()
        self.assertEqual(self.calls, [])  # 同期も分類もしない
        title, lines, _ = self.toasts[0]
        self.assertIn("問題がありました", title)
        self.assertEqual(lines, ["開始: アプリの処理が 30 分で終わらず、週次を始められませんでした"])

    def test_週次の間はロックをつかみ_終わったら外す(self):
        held: list[str] = []

        def classified():
            from zaim_tool.lock import holder
            held.append(holder(self.dir / "run.lock"))

        self.run_weekly(classify_effect=classified)
        self.assertEqual(held, ["weekly"])
        from zaim_tool.lock import holder
        self.assertEqual(holder(self.dir / "run.lock"), "")

    def test_古い記録のファイルを消す(self):
        logs = self.dir / "logs"
        logs.mkdir()
        for i in range(weekly.KEEP_LOGS + 5):
            (logs / f"weekly-2026010{i:02d}.log").write_text("x", encoding="utf-8")
        self.run_weekly()
        self.assertEqual(len(list(logs.glob("weekly-*.log"))), weekly.KEEP_LOGS)


class NotifyAndScheduleTest(unittest.TestCase):
    def test_通知の中身は文字をエスケープする(self):
        xml = notify.toast_xml("題<名>", ["a & b", "2行目", "3行目は出さない"], "file:///C:/x/report.html?a=1&b=2")
        root = ET.fromstring(xml)
        self.assertEqual([t.text for t in root.iter("text")], ["題<名>", "a & b", "2行目"])
        self.assertEqual(root.get("launch"), "file:///C:/x/report.html?a=1&b=2")
        self.assertEqual(root.get("activationType"), "protocol")

    def test_タスクの定義(self):
        xml = schedule.task_xml("PC\\user", Path(r"C:\app\.venv\Scripts\pythonw.exe"), Path(r"C:\app"))
        root = ET.fromstring(xml.replace('encoding="UTF-16"', ""))
        ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
        self.assertEqual(root.find(".//t:StartWhenAvailable", ns).text, "true")
        self.assertIsNotNone(root.find(".//t:DaysOfWeek/t:Sunday", ns))
        self.assertTrue(root.find(".//t:StartBoundary", ns).text.endswith("T09:00:00"))
        self.assertEqual(root.find(".//t:LogonType", ns).text, "InteractiveToken")
        self.assertEqual(root.find(".//t:Command", ns).text, r"C:\app\.venv\Scripts\pythonw.exe")
        self.assertEqual(root.find(".//t:Arguments", ns).text, "-m zaim_tool weekly")
        self.assertEqual(root.find(".//t:WorkingDirectory", ns).text, r"C:\app")


if __name__ == "__main__":
    unittest.main()
