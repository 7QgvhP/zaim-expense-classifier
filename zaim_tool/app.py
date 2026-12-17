"""ブラウザで開くアプリ（app コマンドの本体）。

PC の中だけで動く小さなサーバー（127.0.0.1）を立て、ブラウザで画面を開く。
- ボタンを押すと、今のコマンド（python -m zaim_tool ...）を別のプロセスで動かし（jobs.py）、出力を画面に流す。
- コマンドが聞く確認（y/N、Enter）は、画面のダイアログで答える。
- Zaim とやり取りする処理は、週次の自動実行と重ならないよう、ロック（lock.py）をつかんでから動かす。

安全のため:
- 127.0.0.1 だけで待ち受け、Host ヘッダーも確かめる（ほかの名前を使った、ブラウザ越しの読み取りを防ぐ）。
- 起動のたびに合言葉（トークン）を作り、それを持たない要求は断る（ほかのサイトから操作を送り込まれないように）。
- 動かせるコマンドは、ACTIONS に書いたものだけ。
"""

from __future__ import annotations

import json
import secrets
import sys
import threading
import webbrowser
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

from zaim_tool import __version__
from zaim_tool.config import DATA_DIR, DB_PATH, REPORT_PATH
from zaim_tool.jobs import JobRunner, zaim_command
from zaim_tool.lock import LOCK_PATH, RunLock, holder

DEFAULT_PORT = 8765
# 起動中のアプリの場所と合言葉（2回目に起動したとき、同じ画面を開くため。data/ の中なので共有しない）
APP_INFO_PATH = DATA_DIR / "app.json"
# 窓を出さずに（pythonw.exe で）動かしたときの出力の記録
APP_LOG_PATH = DATA_DIR / "logs" / "app.log"
PAGE_PATH = Path(__file__).with_name("app_page.html")


@dataclass(frozen=True)
class Action:
    title: str
    args: Callable[[dict], list[str]]
    zaim: bool  # Zaim とやり取りする（ロックが要る）


def _headless(args: list[str], options: dict) -> list[str]:
    """「ブラウザの画面を出す」に印が無ければ、画面を出さない（--headless）。"""
    return args if options.get("show_browser") else args + ["--headless"]


def _sync_args(refresh: bool) -> Callable[[dict], list[str]]:
    return lambda o: _headless(["sync"] + (["--refresh"] if refresh else []), o)


def _classify_args(dry_run: bool) -> Callable[[dict], list[str]]:
    def build(options: dict) -> list[str]:
        args = ["classify"] + (["--no-ai"] if options.get("no_ai") else [])
        return args + ["--dry-run"] if dry_run else _headless(args, options)
    return build


def _number(options: dict, name: str) -> int:
    """画面から受け取った番号（実行番号・記録の番号）。正の整数でなければ ValueError。"""
    value = options.get(name)
    if isinstance(value, bool) or not isinstance(value, (int, str)) or not str(value).isdigit() or int(value) <= 0:
        raise ValueError("番号が正しくありません")
    return int(value)


def _undo_args(target: str) -> Callable[[dict], list[str]]:
    return lambda o: _headless(["undo", f"--{target}", str(_number(o, target))], o)


# 画面から動かせる処理（これ以外は受け付けない）。zaim=True のものは、週次と重ならないようロックをつかむ
# （分類の試しは Zaim に書かないが、週次と同じ DB の判定を書くので、重ねない）
ACTIONS: dict[str, Action] = {
    "refresh_sync": Action("データを更新して同期", _sync_args(True), zaim=True),
    "sync": Action("同期", _sync_args(False), zaim=True),
    "report": Action("レポートを作り直す", lambda o: ["report"], zaim=False),
    "classify_dry": Action("週次の分類を試す（書き込まない）", _classify_args(True), zaim=True),
    "classify_write": Action("週次の分類をして書き込む", _classify_args(False), zaim=True),
    "undo_run": Action("実行の書き換えをすべて取り消す", _undo_args("run"), zaim=True),
    "undo_change": Action("書き換えを1件取り消す", _undo_args("change"), zaim=True),
    "rules_check": Action("ルールを確かめる", lambda o: ["rules", "check"], zaim=False),
    "rules_draft": Action("ルールの下書きを作る", lambda o: ["rules", "draft"], zaim=False),
    "rules_genres": Action("ジャンルの一覧", lambda o: ["rules", "genres"], zaim=False),
    "schedule_install": Action("週次の自動実行を登録する", lambda o: ["schedule", "install"], zaim=False),
    "schedule_remove": Action("週次の自動実行を外す", lambda o: ["schedule", "remove"], zaim=False),
    "schedule_run": Action("週次の自動実行を今すぐ動かす", lambda o: ["schedule", "run"], zaim=False),
    "notify_test": Action("通知を試す", lambda o: ["schedule", "notify-test"], zaim=False),
}
# 週次のタスクを変える処理（終わったら、ホームの週次の表示を読み直す）
SCHEDULE_ACTIONS = ("schedule_install", "schedule_remove", "schedule_run")


def classify_log(db_path: Path) -> dict[str, Any]:
    """分類のタブに出す、確認待ちの明細と、書き換えの記録（新しい順）。DB は読むだけ。"""
    if not db_path.exists():
        return {"runs": [], "changes": [], "pending": []}
    from zaim_tool.db import connect
    from zaim_tool.report import build_log

    conn = connect(db_path)
    try:
        return build_log(conn)
    finally:
        conn.close()


# 週次のタスクの状態を読み直す間隔（秒）。ホームは15秒ごとに状態を読むので、schtasks を毎回は動かさない
WEEKLY_CACHE_S = 60
_weekly_cache: tuple[float, dict[str, str] | None] | None = None


def forget_weekly() -> None:
    """週次のタスクを変えたあと、次にホームを読むときに読み直すようにする。"""
    global _weekly_cache
    _weekly_cache = None


def _weekly_summary() -> dict[str, str] | None:
    global _weekly_cache
    import time

    from zaim_tool import schedule

    now = time.monotonic()
    if _weekly_cache is not None and now - _weekly_cache[0] < WEEKLY_CACHE_S:
        return _weekly_cache[1]
    try:
        value = schedule.summary()
    except Exception:  # タスク スケジューラを読めなくても、ホームは出す
        value = None
    _weekly_cache = (now, value)
    return value


def home_status(db_path: Path, report_path: Path, weekly: Callable[[], dict | None] = _weekly_summary,
                lock_path: Path = LOCK_PATH) -> dict[str, Any]:
    """ホームに出す情報（最後の同期、確認待ちの件数、週次の予定、レポートの有無）。DB は読むだけ。"""
    status: dict[str, Any] = {"version": __version__, "db": db_path.exists(), "last_sync": None,
                              "last_classify": None, "pending": None, "report": None,
                              "weekly": weekly(), "busy": holder(lock_path)}
    if report_path.exists():
        from datetime import datetime

        status["report"] = datetime.fromtimestamp(report_path.stat().st_mtime).isoformat(timespec="seconds")
    if not db_path.exists():
        return status
    from zaim_tool.db import connect
    from zaim_tool.report import build_log

    conn = connect(db_path)
    try:
        for kind, key in (("sync", "last_sync"), ("classify", "last_classify")):
            row = conn.execute(
                "SELECT id, mode, started_at, finished_at, status, summary FROM runs WHERE kind = ?"
                + (" AND mode NOT LIKE '%-dryrun'" if kind == "classify" else "") + " ORDER BY id DESC LIMIT 1",
                (kind,),
            ).fetchone()
            if row is not None:
                summary = json.loads(row["summary"] or "{}")
                status[key] = {"id": row["id"], "mode": row["mode"], "started_at": row["started_at"],
                               "finished_at": row["finished_at"], "status": row["status"],
                               "summary": {k: v for k, v in summary.items() if isinstance(v, (int, float))}}
        status["pending"] = len(build_log(conn)["pending"])
    finally:
        conn.close()
    return status


class App:
    """アプリの状態（合言葉、ジョブ、ロック）と、要求の処理。"""

    def __init__(self, db_path: Path = DB_PATH, report_path: Path = REPORT_PATH, lock_path: Path = LOCK_PATH,
                 runner: JobRunner | None = None, weekly: Callable[[], dict | None] = _weekly_summary,
                 command: Callable[[list[str]], list[str]] = zaim_command):
        self.token = secrets.token_urlsafe(24)
        self.db_path, self.report_path, self.lock_path = db_path, report_path, lock_path
        self.runner = runner or JobRunner()
        self.weekly = weekly
        self.command = command
        self.port = 0

    def start_job(self, name: str, options: dict) -> dict:
        action = ACTIONS.get(name)
        if action is None:
            raise ValueError("その操作はありません")
        lock = RunLock("app", self.lock_path) if action.zaim else None

        def before() -> None:
            if lock is not None and not lock.try_acquire():
                who = holder(self.lock_path)
                raise RuntimeError("週次の自動実行が動いています。終わってから始めてください" if who == "weekly"
                                   else f"ほかの処理（{who}）が動いています。終わってから始めてください")

        def after(job) -> None:
            if lock is not None:
                lock.release()
            if name in SCHEDULE_ACTIONS:
                forget_weekly()

        argv = self.command(action.args(options))  # 番号の誤りなどは、ロックをつかむ前に止める
        job = self.runner.start(action.title, argv, before=before, after=after)
        return job.to_dict()


class Handler(BaseHTTPRequestHandler):
    app: App  # サーバーを作るときに、クラスの属性として渡す

    def log_message(self, format: str, *args: Any) -> None:  # 要求ごとの記録は出さない（画面の読み込みで流れるため）
        pass

    # ---- 共通 ----

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").lower()
        return host in (f"127.0.0.1:{self.app.port}", f"localhost:{self.app.port}")

    def _token_ok(self, query: dict) -> bool:
        given = self.headers.get("X-Token") or (query.get("t") or [""])[0]
        return secrets.compare_digest(given, self.app.token)

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data: Any, status: int = 200) -> None:
        self._send(status, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _text(self, status: int, text: str) -> None:
        self._send(status, text.encode("utf-8"), "text/plain; charset=utf-8")

    def _check(self) -> dict | None:
        """Host と合言葉を確かめる。だめなら答えを返して None。"""
        url = urlparse(self.path)
        query = parse_qs(url.query)
        if not self._host_ok():
            self._text(HTTPStatus.FORBIDDEN, "この名前では開けません。アプリが開いた画面を使ってください。")
            return None
        if not self._token_ok(query):
            self._text(HTTPStatus.FORBIDDEN, "合言葉が違います。python -m zaim_tool app で開き直してください。")
            return None
        return query

    # ---- GET ----

    def do_GET(self) -> None:
        query = self._check()
        if query is None:
            return
        path = urlparse(self.path).path
        app = self.app
        if path == "/":
            html = PAGE_PATH.read_text(encoding="utf-8").replace("__TOKEN__", app.token)
            self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
        elif path == "/report":
            if not app.report_path.exists():
                self._send(200, "<p style='font-family:sans-serif'>レポートがまだありません。「レポートを作り直す」を押してください。</p>"
                           .encode("utf-8"), "text/html; charset=utf-8")
            else:
                self._send(200, app.report_path.read_bytes(), "text/html; charset=utf-8")
        elif path == "/api/status":
            try:
                status = home_status(app.db_path, app.report_path, app.weekly, app.lock_path)
            except Exception as e:
                self._json({"error": f"状態を読めませんでした: {e}"}, 500)
                return
            job = app.runner.current
            status["job"] = {"title": job.title, "running": job.running} if job else None
            self._json(status)
        elif path == "/api/log":
            try:
                self._json(classify_log(app.db_path))
            except Exception as e:
                self._json({"error": f"分類の記録を読めませんでした: {e}"}, 500)
        elif path == "/api/job":
            job = app.runner.current
            offset = int((query.get("offset") or ["0"])[0] or 0)
            self._json(job.to_dict(offset) if job else None)
        else:
            self._text(HTTPStatus.NOT_FOUND, "ありません")

    # ---- POST ----

    def do_POST(self) -> None:
        query = self._check()
        if query is None:
            return
        path = urlparse(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}") if length else {}
        except ValueError:
            self._json({"error": "要求の形が違います"}, 400)
            return
        app = self.app
        job = app.runner.current
        try:
            if path == "/api/jobs":
                self._json(app.start_job(str(body.get("action", "")), body.get("options") or {}))
            elif path == "/api/job/answer":
                if job is None or not job.answer(str(body.get("answer", ""))):
                    self._json({"error": "答える質問がありません"}, 409)
                else:
                    self._json({"ok": True})
            elif path == "/api/job/stop":
                if job is not None:
                    job.stop()
                self._json({"ok": True})
            elif path == "/api/quit":
                self._json({"ok": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
            else:
                self._text(HTTPStatus.NOT_FOUND, "ありません")
        except ValueError as e:
            self._json({"error": str(e)}, 400)
        except RuntimeError as e:
            self._json({"error": str(e)}, 409)


def make_server(app: App, port: int = DEFAULT_PORT) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"app": app})
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    server.daemon_threads = True
    app.port = server.server_address[1]
    return server


def app_url(app: App) -> str:
    return f"http://127.0.0.1:{app.port}/?t={app.token}"


def _running_url() -> str | None:
    """すでに起動しているアプリがあれば、その URL。"""
    import urllib.request

    try:
        info = json.loads(APP_INFO_PATH.read_text(encoding="utf-8"))
        url = f"http://127.0.0.1:{int(info['port'])}/api/status?t={info['token']}"
        with urllib.request.urlopen(url, timeout=2) as r:
            if r.status == 200:
                return f"http://127.0.0.1:{int(info['port'])}/?t={info['token']}"
    except Exception:
        return None
    return None


def _log_to_file_if_windowless() -> None:
    """pythonw.exe で動かすと、出力先（stdout / stderr）が無い。そのときは、出力を記録のファイルに書く
    （サーバーの思わぬエラーの記録も、ここに残る）。"""
    if sys.stdout is not None and sys.stderr is not None:
        return
    APP_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    log = open(APP_LOG_PATH, "a", encoding="utf-8", buffering=1, newline="\n")
    sys.stdout = sys.stdout or log
    sys.stderr = sys.stderr or log


def run_app(port: int = DEFAULT_PORT, open_browser: bool = True) -> int:
    """アプリを起動し、終わるまで待つ。"""
    _log_to_file_if_windowless()
    existing = _running_url()
    if existing:
        print("アプリはすでに起動しています。その画面を開きます。")
        if open_browser:
            webbrowser.open(existing)
        return 0
    app = App()
    try:
        server = make_server(app, port)
    except OSError as e:
        print(f"ポート {port} を使えませんでした（{e}）。--port で別の番号を指定してください。")
        return 1
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    APP_INFO_PATH.write_text(json.dumps({"port": app.port, "token": app.token}), encoding="utf-8")
    url = app_url(app)
    print(f"アプリを起動しました: http://127.0.0.1:{app.port}/")
    print("画面の「アプリを終了」を押すと終わります（コンソールで起動したときは、Ctrl+C でも終わります）。")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        job = app.runner.current
        if job is not None and job.running:
            job.stop()
        server.server_close()
        try:
            APP_INFO_PATH.unlink()
        except OSError:
            pass
    print("アプリを終了しました。")
    return 0


def windowless_python() -> Path:
    """窓を出さない Python（pythonw.exe）。今の仮想環境のものを使う。"""
    exe = Path(sys.executable)
    w = exe.with_name("pythonw.exe")
    return w if w.exists() else exe


def create_shortcut() -> tuple[bool, str]:
    """デスクトップに、アプリを開くショートカットを作る。pythonw.exe で動かすので、ターミナルの窓は出ない。"""
    import subprocess

    from zaim_tool.config import ROOT_DIR

    python = windowless_python()
    script = (
        "$d=[Environment]::GetFolderPath('Desktop');"
        "$s=(New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $d 'Zaim 家計ツール.lnk'));"
        f"$s.TargetPath='{python}';$s.Arguments='-m zaim_tool app';$s.WorkingDirectory='{ROOT_DIR}';"
        "$s.WindowStyle=1;$s.Description='Zaim 家計分析・自動分類ツール';$s.Save();"
        "Write-Output (Join-Path $d 'Zaim 家計ツール.lnk')"
    )
    r = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True,
                       encoding="mbcs", errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return r.returncode == 0, (r.stdout + r.stderr).strip()
