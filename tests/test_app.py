"""ブラウザで開くアプリ（app）のテスト。本物の Zaim・タスク スケジューラは使わない。
コマンドの代わりに、確認の質問を出す小さな Python のスクリプトを動かす。"""

import http.client
import io
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from zaim_tool import app as zapp
from zaim_tool import cli
from zaim_tool.db import connect, finish_run, start_run
from zaim_tool.jobs import Job, JobRunner, start_process
from zaim_tool.lock import RunLock, holder

# 確認を2回聞き、答えを出力する、コマンドの代わり
ASKER = r"""
import sys
print("Claude で判定する明細: 3 件")
a = input("Claude で判定しますか？ (y/N): ")
print("答え:", a)
b = input("ブラウザで手動でログインを完了できたら Enter（あきらめる場合もそのまま Enter）: ")
print("おわり")
sys.exit(0 if a == "y" else 3)
"""


def wait_until(cond, timeout=15.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


class JobTest(unittest.TestCase):
    def run_asker(self) -> Job:
        job = Job(1, "試し", [sys.executable, "-u", "-c", ASKER])
        start_process(job)
        return job

    def test_確認の質問を見つけて答えを返す(self):
        job = self.run_asker()
        self.assertTrue(wait_until(lambda: job.question is not None))
        self.assertEqual(job.question.kind, "yesno")
        self.assertIn("3 件", job.question.text)
        self.assertTrue(job.answer("yes"))
        self.assertTrue(wait_until(lambda: job.question is not None and job.question.kind == "enter"))
        self.assertTrue(job.answer("enter"))
        self.assertTrue(wait_until(lambda: not job.running))
        self.assertEqual(job.code, 0)
        text, offset = job.read_from(0)
        self.assertIn("答え: y", text)
        self.assertIn("おわり", text)
        self.assertEqual(job.read_from(offset)[0], "")  # 渡した分は、もう渡さない

    def test_いいえと答える(self):
        job = self.run_asker()
        self.assertTrue(wait_until(lambda: job.question is not None))
        job.answer("no")
        wait_until(lambda: job.question is not None)
        job.answer("enter")
        self.assertTrue(wait_until(lambda: not job.running))
        self.assertEqual(job.code, 3)

    def test_止める(self):
        job = Job(1, "長い", [sys.executable, "-c", "import time; time.sleep(30)"])
        start_process(job)
        job.stop()
        self.assertTrue(wait_until(lambda: not job.running))
        self.assertTrue(job.stopped)

    def test_同時に1つしか動かさない(self):
        runner = JobRunner()
        first = runner.start("長い", [sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            with self.assertRaises(RuntimeError):
                runner.start("次", [sys.executable, "-c", "pass"])
        finally:
            first.stop()
            wait_until(lambda: not first.running)
        second = runner.start("次", [sys.executable, "-c", "print('ok')"])
        self.assertTrue(wait_until(lambda: not second.running))
        self.assertEqual(second.code, 0)

    def test_出力の上限を超えても読み出しの位置がずれない(self):
        job = Job(1, "多い", [])
        with mock.patch("zaim_tool.jobs.MAX_OUTPUT", 10):
            job._append("0123456789")
            text, offset = job.read_from(0)
            job._append("abcde")
            self.assertEqual(job.read_from(offset), ("abcde", 15))


class LockTest(unittest.TestCase):
    def test_ほかがつかんでいたらつかめない(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "run.lock"
            a, b = RunLock("app", path), RunLock("weekly", path)
            self.assertTrue(a.try_acquire())
            self.assertFalse(b.try_acquire())
            self.assertEqual(holder(path), "app")
            self.assertFalse(b.acquire(20, poll_s=10, sleep=lambda s: None))
            a.release()
            self.assertEqual(holder(path), "")
            self.assertTrue(b.try_acquire())
            b.release()


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.db = d / "t.db"
        conn = connect(self.db)
        run_id = start_run(conn, "sync", "weekly")
        finish_run(conn, run_id, "ok", {"added": 2, "updated": 1, "deleted": 0, "warnings": []})
        conn.close()
        (d / "report.html").write_text("<html>架空のレポート</html>", encoding="utf-8")
        self.lock_path = d / "run.lock"
        self.commands: list[list[str]] = []

        def command(args):
            self.commands.append(args)
            return [sys.executable, "-c", "print('動きました')"]

        self.app = zapp.App(db_path=self.db, report_path=d / "report.html", lock_path=self.lock_path,
                            weekly=lambda: {"next_run": "2026/12/20 9:00:00", "state": "準備完了",
                                            "last_run": "2026/12/13 9:00:00", "last_result": "0"},
                            command=command)
        self.server = zapp.make_server(self.app, port=0)
        import threading
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        job = self.app.runner.current
        if job is not None:
            job.stop()
            wait_until(lambda: not job.running)
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def request(self, method, path, body=None, token=True, host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.app.port, timeout=10)
        headers = {"Content-Type": "application/json"}
        if token:
            headers["X-Token"] = self.app.token
        if host:
            headers["Host"] = host
        conn.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers)
        r = conn.getresponse()
        data = r.read().decode("utf-8")
        conn.close()
        return r.status, data

    def test_合言葉が無ければ断る(self):
        self.assertEqual(self.request("GET", "/api/status", token=False)[0], 403)
        self.assertEqual(self.request("POST", "/api/jobs", {"action": "report"}, token=False)[0], 403)
        self.assertEqual(self.commands, [])
        self.assertEqual(self.request("GET", f"/?t={self.app.token}", token=False)[0], 200)

    def test_ほかの名前では断る(self):
        self.assertEqual(self.request("GET", "/api/status", host=f"evil.example:{self.app.port}")[0], 403)

    def test_画面に合言葉を埋め込む(self):
        status, html = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(f'const TOKEN = "{self.app.token}"', html)

    def test_ホームの状態(self):
        status, text = self.request("GET", "/api/status")
        self.assertEqual(status, 200)
        data = json.loads(text)
        self.assertEqual(data["last_sync"]["status"], "ok")
        self.assertEqual(data["last_sync"]["summary"], {"added": 2, "updated": 1, "deleted": 0})
        self.assertEqual(data["pending"], 0)
        self.assertEqual(data["weekly"]["last_result"], "0")
        self.assertEqual(data["busy"], "")
        self.assertIsNotNone(data["report"])

    def test_レポートを返す(self):
        status, html = self.request("GET", "/report")
        self.assertEqual(status, 200)
        self.assertIn("架空のレポート", html)

    def test_決まった操作だけを動かす(self):
        self.assertEqual(self.request("POST", "/api/jobs", {"action": "rm -rf"})[0], 400)
        status, text = self.request("POST", "/api/jobs", {"action": "refresh_sync", "options": {"show_browser": False}})
        self.assertEqual(status, 200, text)
        self.assertEqual(self.commands, [["sync", "--refresh", "--headless"]])
        self.assertTrue(wait_until(lambda: not self.app.runner.current.running))
        status, text = self.request("GET", "/api/job?offset=0")
        self.assertIn("動きました", json.loads(text)["output"])
        self.assertEqual(holder(self.lock_path), "")  # 終わったらロックを外す
        self.request("POST", "/api/jobs", {"action": "sync", "options": {"show_browser": True}})
        self.assertEqual(self.commands[-1], ["sync"])

    def finish_job(self):
        self.assertTrue(wait_until(lambda: not self.app.runner.current.running))

    def test_段階2の操作のコマンド(self):
        cases = [
            ("classify_dry", {"no_ai": True}, ["classify", "--no-ai", "--dry-run"]),
            ("classify_dry", {}, ["classify", "--dry-run"]),
            ("classify_write", {}, ["classify", "--headless"]),
            ("classify_write", {"no_ai": True, "show_browser": True}, ["classify", "--no-ai"]),
            ("undo_run", {"run": 18}, ["undo", "--run", "18", "--headless"]),
            ("undo_change", {"change": "7", "show_browser": True}, ["undo", "--change", "7"]),
            ("rules_check", {}, ["rules", "check"]),
            ("rules_draft", {}, ["rules", "draft"]),
            ("rules_genres", {}, ["rules", "genres"]),
            ("schedule_install", {}, ["schedule", "install"]),
            ("schedule_remove", {}, ["schedule", "remove"]),
            ("schedule_run", {}, ["schedule", "run"]),
            ("notify_test", {}, ["schedule", "notify-test"]),
        ]
        for action, options, expected in cases:
            status, text = self.request("POST", "/api/jobs", {"action": action, "options": options})
            self.assertEqual(status, 200, (action, text))
            self.assertEqual(self.commands[-1], expected)
            self.finish_job()

    def test_取り消しの番号がおかしければ動かさない(self):
        for value in (None, "", "abc", "-1", 0, "1; rm", True, 1.5, ["1"]):
            status, text = self.request("POST", "/api/jobs", {"action": "undo_run", "options": {"run": value}})
            self.assertEqual(status, 400, value)
            self.assertIn("番号が正しくありません", json.loads(text)["error"])
        self.assertEqual(self.commands, [])
        self.assertEqual(holder(self.lock_path), "")  # 番号の誤りでは、ロックをつかまない

    def test_分類の記録(self):
        conn = connect(self.db)
        run_id = start_run(conn, "classify", "weekly")
        finish_run(conn, run_id, "ok", {})
        conn.close()
        status, text = self.request("GET", "/api/log")
        self.assertEqual(status, 200)
        data = json.loads(text)
        self.assertEqual([r["id"] for r in data["runs"]], [run_id])
        self.assertEqual((data["changes"], data["pending"]), ([], []))

    def test_週次が動いていたら同期を始めない(self):
        weekly_lock = RunLock("weekly", self.lock_path)
        self.assertTrue(weekly_lock.try_acquire())
        try:
            status, text = self.request("POST", "/api/jobs", {"action": "sync"})
            self.assertEqual(status, 409)
            self.assertIn("週次の自動実行が動いています", json.loads(text)["error"])
            self.assertEqual(json.loads(self.request("GET", "/api/status")[1])["busy"], "weekly")
            self.assertEqual(self.request("POST", "/api/jobs", {"action": "classify_write"})[0], 409)
            self.assertEqual(self.request("POST", "/api/jobs", {"action": "undo_run", "options": {"run": 1}})[0], 409)
            # レポートやルールは Zaim とやり取りしないので、動かせる
            self.assertEqual(self.request("POST", "/api/jobs", {"action": "report"})[0], 200)
        finally:
            weekly_lock.release()


class WindowlessTest(unittest.TestCase):
    def test_子のコマンドには_python_exe_を使う(self):
        from zaim_tool import jobs
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "python.exe").write_text("", encoding="utf-8")
            with mock.patch.object(jobs.sys, "executable", str(Path(d) / "pythonw.exe")):
                self.assertEqual(jobs.console_python(), str(Path(d) / "python.exe"))
            with mock.patch.object(jobs.sys, "executable", str(Path(d) / "python.exe")):
                self.assertEqual(jobs.console_python(), str(Path(d) / "python.exe"))

    def test_窓が無いときは出力を記録のファイルに書く(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "logs" / "app.log"
            with mock.patch.object(zapp, "APP_LOG_PATH", log), mock.patch("sys.stdout", None), \
                    mock.patch("sys.stderr", None):
                zapp._log_to_file_if_windowless()
                print("起動しました")
                sys.stderr.write("エラーの記録\n")
                sys.stdout.close()
            self.assertEqual(log.read_text(encoding="utf-8"), "起動しました\nエラーの記録\n")


class NoConsoleWindowTest(unittest.TestCase):
    def test_タスク_スケジューラを窓なしで呼ぶ(self):
        from zaim_tool import schedule
        with mock.patch.object(schedule.subprocess, "run") as run:
            schedule._schtasks("/Query")
        self.assertEqual(run.call_args.kwargs["creationflags"], getattr(schedule.subprocess, "CREATE_NO_WINDOW", 0))

    def test_週次の状態は毎回は読まない(self):
        calls = []
        with mock.patch("zaim_tool.schedule.summary", lambda: calls.append(1) or {"next_run": "x"}), \
                mock.patch.object(zapp, "_weekly_cache", None):
            zapp._weekly_summary()
            zapp._weekly_summary()
        self.assertEqual(len(calls), 1)


class CliTest(unittest.TestCase):
    def test_sync_の_refresh(self):
        args = cli.build_parser().parse_args(["sync", "--refresh", "--headless"])
        self.assertTrue(args.refresh)
        self.assertTrue(args.headless)
        self.assertFalse(cli.build_parser().parse_args(["sync"]).refresh)

    def test_app_のオプション(self):
        args = cli.build_parser().parse_args(["app", "--port", "9000", "--no-browser"])
        self.assertEqual((args.port, args.no_browser, args.shortcut), (9000, True, False))


if __name__ == "__main__":
    unittest.main()
