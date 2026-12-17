"""週次の自動実行を、Windows のタスク スケジューラに登録する（schedule コマンドの本体）。

- 毎週日曜の 9:00 に、python -m zaim_tool weekly を、画面（コンソール）を出さずに実行する。
- その時刻に PC が切れていたら、次に起動したときに実行する。
- ログオンしているときだけ実行する（通知と、ブラウザのログイン状態を使うため。パスワードは登録しない）。
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path
from xml.sax.saxutils import escape

from zaim_tool.config import ROOT_DIR

TASK_NAME = "zaim-expense-classifier-weekly"
DAY_OF_WEEK = "Sunday"
START_TIME = "09:00:00"
# 1回の実行の時間の上限（同期と書き込みで、通常は数分）
TIME_LIMIT = "PT2H"


def python_command() -> Path:
    """コンソールを出さない Python（pythonw.exe）。今の仮想環境のものを使う。"""
    exe = Path(sys.executable)
    w = exe.with_name("pythonw.exe")
    return w if w.exists() else exe


def task_xml(user: str, command: Path, workdir: Path) -> str:
    """タスク スケジューラに登録するタスクの定義（XML）。"""
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Zaim の明細を同期し、支出を分類して書き込み、レポートを作る（zaim-expense-classifier）</Description>
  </RegistrationInfo>
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>2026-01-04T{START_TIME}</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByWeek>
        <DaysOfWeek><{DAY_OF_WEEK} /></DaysOfWeek>
        <WeeksInterval>1</WeeksInterval>
      </ScheduleByWeek>
    </CalendarTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{escape(user)}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>true</RunOnlyIfNetworkAvailable>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>{TIME_LIMIT}</ExecutionTimeLimit>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(str(command))}</Command>
      <Arguments>-m zaim_tool weekly</Arguments>
      <WorkingDirectory>{escape(str(workdir))}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def _schtasks(*args: str) -> subprocess.CompletedProcess:
    # 窓の無いアプリ（pythonw.exe）から呼んでも、コンソールの窓を一瞬出さないようにする
    return subprocess.run(["schtasks", *args], capture_output=True, text=True, encoding="mbcs", errors="replace",
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def current_user() -> str:
    import os

    domain, name = os.environ.get("USERDOMAIN", ""), os.environ.get("USERNAME", "")
    return f"{domain}\\{name}" if domain else name


def install() -> tuple[bool, str]:
    """タスクを登録する（あれば置き換える）。"""
    xml = task_xml(current_user(), python_command(), ROOT_DIR)
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "task.xml"
        path.write_text(xml, encoding="utf-16")
        r = _schtasks("/Create", "/TN", TASK_NAME, "/XML", str(path), "/F")
    return r.returncode == 0, (r.stdout + r.stderr).strip()


def remove() -> tuple[bool, str]:
    """タスクを削除する。"""
    r = _schtasks("/Delete", "/TN", TASK_NAME, "/F")
    return r.returncode == 0, (r.stdout + r.stderr).strip()


def status() -> tuple[bool, str]:
    """タスクの状態（次の実行日時、前回の結果など）。"""
    r = _schtasks("/Query", "/TN", TASK_NAME, "/V", "/FO", "LIST")
    return r.returncode == 0, (r.stdout + r.stderr).strip()


def run_now() -> tuple[bool, str]:
    """登録したタスクを、今すぐ実行する（動作の確認用）。"""
    r = _schtasks("/Run", "/TN", TASK_NAME)
    return r.returncode == 0, (r.stdout + r.stderr).strip()


def summary() -> dict[str, str] | None:
    """タスクの次の実行日時・前回の実行日時・前回の結果（アプリのホームに出す）。登録されていなければ None。

    schtasks の CSV の列の順は、表示の言語によらず決まっている（2: 次回の実行時刻、3: 状態、5: 前回の実行時刻、6: 前回の結果）。
    """
    import csv
    import io

    r = _schtasks("/Query", "/TN", TASK_NAME, "/V", "/FO", "CSV", "/NH")
    if r.returncode != 0:
        return None
    rows = [row for row in csv.reader(io.StringIO(r.stdout)) if len(row) > 6]
    if not rows:
        return None
    row = rows[0]
    return {"next_run": row[2], "state": row[3], "last_run": row[5], "last_result": row[6]}
