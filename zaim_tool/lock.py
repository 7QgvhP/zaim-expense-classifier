"""Zaim とやり取りする処理を、同時に1つしか動かさないための印（ロック）。

アプリ（app）の処理と、週次の自動実行（weekly）が重ならないようにする。
data/run.lock をファイルのロックでつかむ。つかんだプロセスが終われば、OS がロックを外すので、
途中で落ちても、印が残ったままにはならない。だれがつかんでいるかは data/run.owner に書く。
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

from zaim_tool.config import DATA_DIR

LOCK_PATH = DATA_DIR / "run.lock"


class RunLock:
    """ファイルのロック。with でも使える。"""

    def __init__(self, label: str, path: Path = LOCK_PATH):
        self.label, self.path = label, path
        self.owner_path = path.with_suffix(".owner")
        self._file = None

    def try_acquire(self) -> bool:
        """つかめたら True。ほかのプロセスがつかんでいたら False（待たない）。"""
        if self._file is not None:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        f = open(self.path, "a+b")
        try:
            if sys.platform == "win32":
                import msvcrt

                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            return False
        self._file = f
        if not self.label:  # 調べるためだけにつかんだときは、持ち主を書かない
            return True
        try:
            self.owner_path.write_text(f"{self.label}\n{os.getpid()}\n", encoding="utf-8", newline="\n")
        except OSError:
            pass
        return True

    def acquire(self, timeout_s: float, poll_s: float = 10.0, sleep=time.sleep) -> bool:
        """最長 timeout_s 秒、つかめるまで待つ。つかめたら True。"""
        waited = 0.0
        while not self.try_acquire():
            if waited >= timeout_s:
                return False
            sleep(poll_s)
            waited += poll_s
        return True

    def release(self) -> None:
        if self._file is None:
            return
        try:
            if sys.platform == "win32":
                import msvcrt

                self._file.seek(0)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._file.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        self._file.close()
        self._file = None

    def __enter__(self) -> RunLock:
        if not self.try_acquire():
            raise RuntimeError(f"ほかの処理（{holder(self.path) or '不明'}）が動いています")
        return self

    def __exit__(self, *exc) -> None:
        self.release()


def holder(path: Path = LOCK_PATH) -> str:
    """今ロックをつかんでいるもの（weekly / app）。だれもつかんでいなければ空。"""
    probe = RunLock("", path)
    if probe.try_acquire():
        probe.release()
        return ""
    try:
        return probe.owner_path.read_text(encoding="utf-8").splitlines()[0]
    except (OSError, IndexError):
        return "不明"
