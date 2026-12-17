"""週次の自動実行（weekly コマンドの本体）。タスク スケジューラから、コンソールを出さずに実行する。

データの更新と同期 → 分類と書き込み（確認を省く）→ レポート → Windows の通知、の順に行う。
- 同期の前に、連携サービスの「データを更新する」を押し、銀行・カードからの取り込みが終わるのを待つ（refresh.py）。
  更新がうまくいかなくても、同期は続ける（通知にそのことを書く）。
- 画面（ブラウザもコンソールも）は出さない。人の入力は待たない。
- 出力は、すべて data/logs/ の記録のファイルに残す（コンソールがあれば、そこにも出す）。
- 同期に失敗したら、分類はしない（前回の同期のままの DB で書き込まないため）。分類に失敗しても、レポートは作る。
- アプリ（app）で Zaim とやり取りする処理が動いていたら、終わるまで待つ（最長 LOCK_WAIT_S 秒。lock.py）。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import traceback
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, TextIO

from zaim_tool.config import DATA_DIR, DB_PATH, REPORT_PATH
from zaim_tool.lock import LOCK_PATH, RunLock
from zaim_tool.refresh import RefreshResult

LOG_DIR = DATA_DIR / "logs"
# 残しておく記録のファイルの数（古いものから消す）
KEEP_LOGS = 30
# アプリで処理が動いていたときに、終わるのを待つ長さの上限（秒）と、確かめる間隔（秒）
LOCK_WAIT_S = 30 * 60
LOCK_POLL_S = 10
# 通知に出す、失敗の理由らしい行
_PROBLEM = re.compile(r"できませんでした|止めました|失敗|ありません|誤り")


class _Tee:
    """出力を、記録のファイルと、コンソール（あれば）の両方に書く。"""

    def __init__(self, file: TextIO, console: TextIO | None, lines: list[str]):
        self.file, self.console, self.lines = file, console, lines

    def write(self, text: str) -> int:
        self.file.write(text)
        self.file.flush()
        if self.console is not None:
            try:
                self.console.write(text)
            except (OSError, ValueError, UnicodeEncodeError):
                pass
        self.lines.extend(t for t in text.splitlines() if t.strip())
        return len(text)

    def flush(self) -> None:
        self.file.flush()
        if self.console is not None:
            try:
                self.console.flush()
            except (OSError, ValueError):
                pass

    def fileno(self) -> int:
        # Playwright などが、子のプロセスの出力先として使う
        return self.file.fileno()


@dataclass
class StepResult:
    name: str
    code: int
    problem: str = ""


@dataclass
class WeeklyResult:
    steps: list[StepResult] = field(default_factory=list)
    written: int = 0
    pending: int = 0
    cost_jpy: float = 0.0
    run_id: int | None = None
    refresh: RefreshResult | None = None

    @property
    def ok(self) -> bool:
        return all(s.code == 0 for s in self.steps)


def _step(name: str, func: Callable[[], int], lines: list[str], result: WeeklyResult) -> int:
    print(f"\n==== {name} ====")
    start = len(lines)
    try:
        code = func()
    except Exception:  # 想定していない失敗も、記録して通知する
        traceback.print_exc()
        code = 1
    problem = ""
    if code != 0:
        found = [t for t in lines[start:] if _PROBLEM.search(t)]
        problem = (found[0] if found else (lines[-1] if len(lines) > start else "")).strip()
    result.steps.append(StepResult(name, code, problem))
    return code


def _classify_numbers(result: WeeklyResult, first_run_id: int) -> None:
    """この回の分類の実行の記録と、今の確認待ちの件数を、DB から読む。"""
    from zaim_tool.db import connect
    from zaim_tool.report import build_log

    if not DB_PATH.exists():
        return
    conn = connect(DB_PATH)
    try:
        row = conn.execute(
            "SELECT id, summary FROM runs WHERE kind = 'classify' AND mode = 'weekly' AND id > ? ORDER BY id DESC LIMIT 1",
            (first_run_id,),
        ).fetchone()
        if row is not None:
            result.run_id = row["id"]
            summary = json.loads(row["summary"] or "{}")
            result.written = (summary.get("write") or {}).get("written", 0)
            result.cost_jpy = (summary.get("usage") or {}).get("cost_jpy", 0.0)
            if not result.written:
                result.written = conn.execute(
                    "SELECT COUNT(*) FROM changes WHERE run_id = ? AND status = 'verified'", (row["id"],)).fetchone()[0]
        result.pending = len(build_log(conn)["pending"])
    finally:
        conn.close()


def _last_run_id() -> int:
    from zaim_tool.db import connect

    if not DB_PATH.exists():
        return 0
    conn = connect(DB_PATH)
    try:
        return conn.execute("SELECT COALESCE(MAX(id), 0) FROM runs").fetchone()[0]
    finally:
        conn.close()


def message(result: WeeklyResult) -> tuple[str, list[str]]:
    """通知の題名と本文（2行まで）。"""
    numbers = f"書き換え {result.written} 件・確認待ち {result.pending} 件"
    if result.cost_jpy:
        numbers += f"・Claude 約 {result.cost_jpy:.1f} 円"
    notes = result.refresh.notes() if result.refresh else []
    if result.ok:
        lines = [numbers]
        if result.pending:
            notes.append("確認待ちは、レポートの分類ログを見て、Zaim で手で分類してください")
        if notes:
            lines.append(" / ".join(notes))
        return "Zaim の週次の分類が終わりました", lines
    failed = next(s for s in result.steps if s.code != 0)
    lines = [f"{failed.name}: {failed.problem or '失敗しました'}"[:120]]
    if failed.name not in ("同期", "開始"):
        lines.append(numbers)
    return "Zaim の週次の実行で問題がありました", lines


def run_weekly(notify: bool = True, log_dir: Path = LOG_DIR, refresh: bool = True, lock_path: Path = LOCK_PATH,
               sleep: Callable[[float], None] | None = None) -> int:
    """週次の実行。成功なら 0、どこかで失敗したら 1。refresh が False なら、データの更新を押さずに同期する。"""
    from zaim_tool import cli
    from zaim_tool.notify import show_toast

    log_dir.mkdir(parents=True, exist_ok=True)
    started = datetime.now()
    log_path = log_dir / f"weekly-{started:%Y%m%d-%H%M%S}.log"
    lines: list[str] = []
    result = WeeklyResult()
    old_out, old_err = sys.stdout, sys.stderr
    with log_path.open("w", encoding="utf-8", newline="\n") as f:
        sys.stdout = _Tee(f, old_out, lines)
        sys.stderr = _Tee(f, old_err, lines)
        try:
            print(f"週次の実行を始めます: {started:%Y-%m-%d %H:%M}")
            lock = RunLock("weekly", lock_path)
            if not lock.try_acquire():
                print("アプリで Zaim とやり取りする処理が動いているので、終わるのを待ちます。")
                kwargs = {"sleep": sleep} if sleep is not None else {}
                if not lock.acquire(LOCK_WAIT_S, LOCK_POLL_S, **kwargs):
                    problem = f"アプリの処理が {LOCK_WAIT_S // 60} 分で終わらず、週次を始められませんでした"
                    print(problem)
                    result.steps.append(StepResult("開始", 1, problem))
            if result.ok:
                try:
                    _run_steps(cli, result, lines, refresh)
                finally:
                    lock.release()
            title, body = message(result)
            print(f"\n{title}")
            for t in body:
                print(f"  {t}")
            print(f"記録: {log_path}")
            if notify and not show_toast(title, body, REPORT_PATH.resolve().as_uri() if REPORT_PATH.exists() else None):
                print("通知を出せませんでした。")
        finally:
            sys.stdout, sys.stderr = old_out, old_err
    _cleanup(log_dir)
    return 0 if result.ok else 1


def _run_steps(cli, result: WeeklyResult, lines: list[str], refresh: bool) -> None:
    """同期 → 分類と書き込み → レポートを順に動かし、この回の件数を読む。"""
    first = _last_run_id()
    sync_args = argparse.Namespace(all=False, from_month=None, headless=True, refresh=refresh)
    code = _step("同期", lambda: cli.cmd_sync(sync_args), lines, result)
    result.refresh = getattr(sync_args, "refresh_result", None)
    if code == 0:
        _step("分類と書き込み", lambda: cli.cmd_classify(argparse.Namespace(
            mode="weekly", dry_run=False, no_ai=False, rejudge=False, yes=True, headless=True)), lines, result)
    _step("レポート", lambda: cli.cmd_report(argparse.Namespace(open=False, output=None)), lines, result)
    try:
        _classify_numbers(result, first)
    except Exception:
        traceback.print_exc()


def _cleanup(log_dir: Path) -> None:
    logs = sorted(log_dir.glob("weekly-*.log"))
    for old in logs[:-KEEP_LOGS]:
        try:
            old.unlink()
        except OSError:
            pass
