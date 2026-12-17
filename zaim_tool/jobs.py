"""アプリのボタンから、今のコマンド（python -m zaim_tool ...）を別のプロセスで動かす。

- 出力は、少しずつ読み、画面のログの欄に流せるように貯める。
- コマンドがコンソールで聞く確認（「(y/N): 」や「Enter」）を見つけたら、質問として画面に渡し、
  画面の答えをコマンドの入力に書く。コマンドの作りを変えずに、画面から確認できるようにするため。
- 同時に動かすのは1つだけ（JobRunner）。
"""

from __future__ import annotations

import codecs
import os
import re
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from datetime import datetime

from zaim_tool.config import ROOT_DIR

# 確認の質問の形（行の終わりが、改行ではなくこの形のとき、入力を待っているとみなす）
_YES_NO = re.compile(r"\(y/N\):\s*$")
_ENTER = re.compile(r"Enter[^\n]*:\s*$")
# 画面に渡す出力の上限（文字）。古いものから捨てる
MAX_OUTPUT = 400_000


@dataclass
class Question:
    kind: str  # yesno / enter
    text: str  # 質問の直前の数行（何を聞かれているかが分かるように）


@dataclass
class Job:
    id: int
    title: str
    argv: list[str]
    started_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    finished_at: str | None = None
    code: int | None = None
    stopped: bool = False
    output: str = ""
    dropped: int = 0  # 上限を超えて捨てた文字の数（読み出しの位置をずらさないため）
    question: Question | None = None
    _proc: subprocess.Popen | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)

    @property
    def running(self) -> bool:
        return self.code is None

    def _append(self, text: str) -> None:
        with self._lock:
            self.output += text
            if len(self.output) > MAX_OUTPUT:
                cut = len(self.output) - MAX_OUTPUT
                self.output = self.output[cut:]
                self.dropped += cut
            tail = self.output[self.output.rfind("\n") + 1:]
            kind = "yesno" if _YES_NO.search(tail) else "enter" if _ENTER.search(tail) else None
            if kind:
                lines = self.output.rstrip().splitlines()[-8:]
                self.question = Question(kind, "\n".join(lines))

    def read_from(self, offset: int) -> tuple[str, int]:
        """offset（これまでに渡した文字数）より後の出力と、次の offset を返す。"""
        with self._lock:
            start = max(offset - self.dropped, 0)
            return self.output[start:], self.dropped + len(self.output)

    def answer(self, value: str) -> bool:
        """質問に答える（yes / no / enter）。質問が無ければ False。"""
        with self._lock:
            q = self.question
            if q is None or self._proc is None or self._proc.stdin is None:
                return False
            self.question = None
        text = {"yes": "y", "no": "n"}.get(value, "") if q.kind == "yesno" else ""
        try:
            self._proc.stdin.write((text + "\n").encode("utf-8"))
            self._proc.stdin.flush()
        except OSError:
            return False
        self._append(text + "\n")  # 答えもログに残す
        return True

    def stop(self) -> None:
        """止める（プロセスを終わらせる）。"""
        if self._proc is not None and self.running:
            self.stopped = True
            self._proc.terminate()

    def to_dict(self, offset: int = 0) -> dict:
        text, next_offset = self.read_from(offset)
        q = self.question
        return {
            "id": self.id, "title": self.title, "started_at": self.started_at, "finished_at": self.finished_at,
            "running": self.running, "code": self.code, "stopped": self.stopped,
            "output": text, "offset": next_offset,
            "question": {"kind": q.kind, "text": q.text} if q else None,
        }


def console_python() -> str:
    """出力を読むための Python（python.exe）。アプリが pythonw.exe で動いていても、子には python.exe を使う
    （窓は CREATE_NO_WINDOW で出さない）。"""
    exe = sys.executable
    if exe.lower().endswith("pythonw.exe"):
        candidate = exe[: -len("pythonw.exe")] + "python.exe"
        if os.path.exists(candidate):
            return candidate
    return exe


def zaim_command(args: list[str]) -> list[str]:
    """python -m zaim_tool <args> のコマンド（出力を溜めずに流すため -u を付ける）。"""
    return [console_python(), "-u", "-m", "zaim_tool", *args]


def start_process(job: Job, on_exit=None) -> None:
    """job.argv を動かし、出力を読む糸（スレッド）を始める。on_exit は終わったときに呼ぶ。"""
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    job._proc = subprocess.Popen(
        job.argv, cwd=ROOT_DIR, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        creationflags=flags,
    )

    def pump() -> None:
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        stream = job._proc.stdout
        while True:
            chunk = stream.read1(4096)
            if not chunk:
                break
            job._append(decoder.decode(chunk).replace("\r\n", "\n"))
        job._append(decoder.decode(b"", final=True))
        code = job._proc.wait()
        for pipe in (job._proc.stdin, job._proc.stdout):
            try:
                pipe.close()
            except OSError:
                pass
        job.code = code
        job.question = None
        job.finished_at = datetime.now().isoformat(timespec="seconds")
        if on_exit is not None:
            on_exit(job)

    threading.Thread(target=pump, daemon=True).start()


class JobRunner:
    """同時に1つだけ、ジョブを動かす。"""

    def __init__(self, starter=start_process):
        self._starter = starter
        self._lock = threading.Lock()
        self._next_id = 1
        self.current: Job | None = None

    def start(self, title: str, argv: list[str], before=None, after=None) -> Job:
        """ジョブを始める。動いているものがあれば RuntimeError。
        before はプロセスを始める前に呼ぶ（ロックをつかむ。失敗なら例外）。after は終わったあとに呼ぶ。"""
        with self._lock:
            if self.current is not None and self.current.running:
                raise RuntimeError(f"「{self.current.title}」が動いています。終わってから始めてください")
            if before is not None:
                before()
            job = Job(self._next_id, title, argv)
            self._next_id += 1
            try:
                self._starter(job, after)
            except Exception:
                if after is not None:
                    after(job)
                raise
            self.current = job
            return job
