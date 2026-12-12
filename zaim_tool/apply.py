"""判定の結果を Zaim に書き込む・書き込みを取り消す（段階 3c、全件チェックはフェーズ5）。

書き込みの決まり:
- 書き込むのは「変える」（ルール、または自信度がしきい値以上の Claude の判定）だけ。確認待ちには触れない
- 全件チェックでは、結果の CSV で利用者が印を付けた明細のうち、今も同じ判定のものだけを書き込む
- ツールが一度書き換えた明細（changes に、書き換えた・取り消した記録がある明細）は、二度と自動では書き換えない
  （人が直したあとや、取り消したあとに、人とジャンルを取り合わないため）。
  書き換えに失敗した明細（failed）は、次の回にもう一度試す（書き込む直前に、前回の同期と同じ状態かを確かめるので、
  元に戻せずにジャンルが変わったままのものには書き込まない）
- 書き込む直前に、一覧と編集画面から今の状態を取り、前回の同期のあとに人が直していれば書き込まない
- 変更前の状態（編集画面の明細の全体）を changes に保存して確定してから、画面の操作で書き換える
- 書き込んだあとに、ジャンルが変わり、ほかの項目は変わっていないことを確かめる
- 確かめで食い違ったら、その明細を元に戻すことを1回試し、その回の書き込みをすべて止める
- 1回の実行で MAX_WRITES 件まで。1件ごとに間隔をあける（Zaim に負担をかけないため）

取り消し（undo）は、今のジャンルがツールの付けたジャンルのままの明細だけを、元のジャンルに戻す。

changes の状態: planned（記録した）→ applied（保存した）→ verified（確かめた）/ failed（食い違った）→ undone（取り消した）
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Protocol

from zaim_tool import ai_judge
from zaim_tool.classify import Judgment, MarkedRow, decide, error_summary, pick_marked, save_review
from zaim_tool.db import finish_run, now_text, start_run
from zaim_tool.rules import Rule, genre_lookup
from zaim_tool.sync import sync
from zaim_tool.zaim_web import compare_receipts, receipt_genre_ids

# 1回の実行で書き込む（取り消す）件数の上限
MAX_WRITES = 50
# 1件ごとにあける間隔（ミリ秒）
WRITE_WAIT_MS = 3000


class Writer(Protocol):
    """Zaim の読み書き（本番は zaim_web.BrowserClient、テストは偽物）。"""

    def fetch_masters(self) -> dict[str, Any]: ...
    def fetch_month(self, month: str) -> list[dict]: ...
    def fetch_receipt(self, money_id: int) -> dict: ...
    def change_genre(self, money_id: int, month: str, label: str, category_name: str) -> None: ...


@dataclass
class Session:
    """ログイン済みの Zaim と、1件ごとに間隔をあける関数。"""

    writer: Writer
    wait: Callable[[], None]


class WriteStopped(Exception):
    """確かめで食い違ったなどで、その回の書き込みを止めたときの例外。"""


# ---- 書き込む対象 ----

# 「書き換えた」とみなす changes の状態（failed は、もう一度試してよい）
WRITTEN_STATUSES = ("planned", "applied", "verified", "undone")


def changed_before(conn: sqlite3.Connection) -> set[int]:
    """ツールが一度書き換えた（または書き換えた可能性がある）明細の ID。

    planned（記録したが、保存したかどうか分からない）も、念のため書き換えたものとみなす。
    """
    marks = ", ".join("?" for _ in WRITTEN_STATUSES)
    return {r[0] for r in conn.execute(
        f"SELECT DISTINCT money_id FROM changes WHERE status IN ({marks})", WRITTEN_STATUSES)}


def write_targets(conn: sqlite3.Connection, judgments: list[Judgment]) -> tuple[list[Judgment], int]:
    """書き込む判定と、以前に書き換えたため除いた件数を返す。"""
    changes = [j for j in judgments if j.status == "change"]
    done = changed_before(conn)
    targets = [j for j in changes if j.row["id"] not in done]
    return targets, len(changes) - len(targets)


# ---- 書き込み ----

class _MonthCache:
    """月ごとの一覧（明細ID → 一覧の明細）を、1回の実行で1度だけ取得する。"""

    def __init__(self, writer: Writer):
        self.writer = writer
        self.months: dict[str, dict[int, dict]] = {}

    def get(self, month: str, money_id: int) -> dict | None:
        if month not in self.months:
            self.months[month] = {d.get("id"): d for d in self.writer.fetch_month(month)}
        return self.months[month].get(money_id)


def _same_as_db(detail: dict | None, row: dict[str, Any]) -> bool:
    """一覧の今の明細が、DB（前回の同期）と同じジャンルで、品目が1つか。"""
    if detail is None or detail.get("child_ids"):
        return False
    return (detail.get("category_name"), detail.get("label")) == (row["category_name"], row["genre_label"])


def _set_status(conn: sqlite3.Connection, change_id: int, status: str, column: str | None = None) -> None:
    if column:
        conn.execute(f"UPDATE changes SET status = ?, {column} = ? WHERE id = ?", (status, now_text(), change_id))
    else:
        conn.execute("UPDATE changes SET status = ? WHERE id = ?", (status, change_id))
    conn.commit()


def _try_restore(writer: Writer, money_id: int, month: str, before: dict, detail: dict, log: Callable[[str], None]) -> str:
    """書き込みが食い違ったときに、元のジャンルに戻すことを1回試す。結果の説明を返す。"""
    try:
        current = writer.fetch_receipt(money_id)
        if receipt_genre_ids(current) == receipt_genre_ids(before):
            return "ジャンルは元のままでした"
        writer.change_genre(money_id, month, detail.get("label") or "", detail.get("category_name") or "")
        restored = writer.fetch_receipt(money_id)
    except Exception as e:  # 戻す途中の失敗は、利用者に手で戻してもらう
        return f"元に戻せませんでした（{e}）。Zaim の画面で、ジャンルを「{detail.get('category_name')} / {detail.get('label')}」に戻してください"
    if receipt_genre_ids(restored) == receipt_genre_ids(before) and not compare_receipts(before, restored):
        log(f"  明細 {money_id} を元のジャンルに戻しました")
        return "元のジャンルに戻しました"
    return f"元に戻せたか確かめられませんでした。Zaim の画面で、ジャンルが「{detail.get('category_name')} / {detail.get('label')}」か確かめてください"


def apply_changes(
    conn: sqlite3.Connection,
    run_id: int,
    targets: list[Judgment],
    session: Session,
    names: dict[int, tuple[str, str]],
    limit: int | None = None,
    log: Callable[[str], None] = print,
) -> dict[str, Any]:
    """判定のとおりに、Zaim のジャンルを書き換える。戻り値は件数と、書き込んだ月。

    確かめで食い違ったら WriteStopped を投げる（それまでの結果は changes に記録してある）。
    """
    writer = session.writer
    cache = _MonthCache(writer)
    counts: Counter = Counter()
    months: set[str] = set()
    todo = targets[:MAX_WRITES if limit is None else limit]
    for n, j in enumerate(todo):
        if n:
            session.wait()
        row = j.row
        money_id, month = row["id"], row["month"]
        detail = cache.get(month, money_id)
        if not _same_as_db(detail, row):
            counts["skipped_changed"] += 1
            log(f"  明細 {money_id}: 前回の同期のあとに変わっていたため、書き込みませんでした")
            continue
        before = writer.fetch_receipt(money_id)
        before_ids = receipt_genre_ids(before)
        if len(before_ids) != 1:
            counts["skipped_changed"] += 1
            log(f"  明細 {money_id}: 品目が1つではないため、書き込みませんでした")
            continue
        category, label = names[j.genre_id]
        cur = conn.execute(
            "INSERT INTO changes (run_id, money_id, before_genre_id, after_genre_id, before_json, source, reason,"
            " confidence, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'planned')",
            (run_id, money_id, before_ids[0], j.genre_id,
             json.dumps({"month": month, "detail": detail, "receipt": before}, ensure_ascii=False),
             j.source, j.rule.id if j.rule else j.reason, j.confidence),
        )
        conn.commit()  # 変更前の状態を、書き換える前に確定する
        change_id = int(cur.lastrowid)
        months.add(month)
        log(f"  明細 {money_id} を「{category} / {label}」に書き換えています（{n + 1} / {len(todo)}）")
        error = ""
        try:
            writer.change_genre(money_id, month, label, category)
            _set_status(conn, change_id, "applied", "applied_at")
        except Exception as e:
            error = f"画面の操作に失敗しました（{e}）"
        if not error:
            after = writer.fetch_receipt(money_id)
            diff = compare_receipts(before, after)
            if receipt_genre_ids(after) != [j.genre_id]:
                error = "保存したあとのジャンルが、書き込んだジャンルと違いました"
            elif diff:
                error = f"ジャンル以外の項目が変わりました（{', '.join(diff)}）"
        if error:
            _set_status(conn, change_id, "failed")
            counts["failed"] += 1
            restore = _try_restore(writer, money_id, month, before, detail or {}, log)
            raise WriteStopped(f"明細 {money_id}（書き換えの記録 {change_id}）: {error}。{restore}")
        _set_status(conn, change_id, "verified", "verified_at")
        counts["written"] += 1
    return {**counts, "months": sorted(months)}


# ---- 取り消し ----

def undo_targets(conn: sqlite3.Connection, run_id: int | None = None, change_id: int | None = None) -> list[sqlite3.Row]:
    """取り消せる書き換え（確かめが済んだもの）を返す。"""
    if change_id is not None:
        return conn.execute("SELECT * FROM changes WHERE id = ? AND status = 'verified'", (change_id,)).fetchall()
    return conn.execute(
        "SELECT * FROM changes WHERE run_id = ? AND status = 'verified' ORDER BY id", (run_id,)
    ).fetchall()


def apply_undo(
    conn: sqlite3.Connection,
    changes: list[sqlite3.Row],
    session: Session,
    names: dict[int, tuple[str, str]],
    limit: int | None = None,
    log: Callable[[str], None] = print,
) -> dict[str, Any]:
    """書き換えを取り消す。今のジャンルがツールの付けたジャンルのままのものだけ、元に戻す。"""
    writer = session.writer
    counts: Counter = Counter()
    months: set[str] = set()
    todo = changes[:MAX_WRITES if limit is None else limit]
    for n, c in enumerate(todo):
        if n:
            session.wait()
        saved = json.loads(c["before_json"])
        money_id, month = c["money_id"], saved["month"]
        detail = saved.get("detail") or {}
        current = writer.fetch_receipt(money_id)
        ids = receipt_genre_ids(current)
        if ids == [c["before_genre_id"]]:
            _set_status(conn, c["id"], "undone", "undone_at")
            counts["already"] += 1
            log(f"  明細 {money_id}: すでに元のジャンルでした")
            continue
        if ids != [c["after_genre_id"]]:
            counts["skipped_changed"] += 1
            log(f"  明細 {money_id}: 書き換えたあとに人が直していたため、戻しませんでした")
            continue
        if c["before_genre_id"] not in names:
            counts["skipped_unknown"] += 1
            log(f"  明細 {money_id}: 元のジャンル（{detail.get('category_name')} / {detail.get('label')}）は"
                "画面で選べないため、戻しませんでした。Zaim の画面で戻してください")
            continue
        category, label = names[c["before_genre_id"]]
        months.add(month)
        log(f"  明細 {money_id} を「{category} / {label}」に戻しています（{n + 1} / {len(todo)}）")
        try:
            writer.change_genre(money_id, month, label, category)
        except Exception as e:
            raise WriteStopped(f"明細 {money_id}（書き換えの記録 {c['id']}）: 画面の操作に失敗しました（{e}）") from None
        after = writer.fetch_receipt(money_id)
        diff = compare_receipts(current, after)
        if receipt_genre_ids(after) != [c["before_genre_id"]] or diff:
            raise WriteStopped(f"明細 {money_id}（書き換えの記録 {c['id']}）: 戻したあとの明細が想定と違いました。"
                               "Zaim の画面で確かめてください")
        _set_status(conn, c["id"], "undone", "undone_at")
        counts["undone"] += 1
    return {**counts, "months": sorted(months)}


# ---- 実行の全体 ----

def _resync(conn: sqlite3.Connection, session: Session, months: list[str], start: date, log: Callable[[str], None]) -> None:
    """書き換えた月を同期して、DB を Zaim と同じにする。"""
    if months:
        log("書き換えた月を同期しています…")
        sync(conn, session.writer, months, "after-write", start, wait=session.wait, log=log)


def run_apply(
    conn: sqlite3.Connection,
    rules: list[Rule],
    mode: str,
    start: date,
    open_session: Callable[[], AbstractContextManager[Session]],
    confirm_write: Callable[[list[Judgment], int], bool],
    judge_ai: ai_judge.ClaudeJudge | None = None,
    rules_text: str = "",
    guidelines: str = "",
    rejudge: bool = False,
    confirm: Callable[[int, float], bool] = lambda n, yen: True,
    log: Callable[[str], None] = print,
    marked: list[MarkedRow] | None = None,
) -> tuple[dict[str, Any], Path, int]:
    """判定して、Zaim に書き込む。戻り値は (結果の要約, 結果の CSV, 実行番号)。

    週次は「変える」をすべて書き込む。全件チェック（full）は、利用者が結果の CSV で印を付けた明細（marked）のうち、
    今も同じ判定のものだけを書き込む（利用者が付けたジャンルを、1件ずつ確かめずに上書きしないため）。
    confirm_write(書き込む判定, 以前に書き換えたため除いた件数) が False なら書き込まない。
    書き込みを止めたときは WriteStopped を投げる（実行の履歴には、それまでの結果を残す）。
    """
    if mode == "full" and marked is None:
        raise ValueError("全件チェックで書き込むには、結果の CSV で「書き込む」に印を付けた明細が必要です")
    if mode != "full" and marked is not None:
        raise ValueError("CSV の印で書き込むのは、全件チェック（--mode full）だけです")
    run_id = start_run(conn, "classify", mode)
    summary: dict[str, Any] = {}
    try:
        judgments, summary = decide(conn, run_id, rules, mode, start.isoformat(), judge_ai, rules_text,
                                    guidelines, rejudge, confirm, log)
        path = save_review(conn, judgments, mode, "apply")
        names = {gid: key for key, gid in genre_lookup(conn).items()}
        chosen = judgments
        skipped_marked: list[tuple[int, str]] = []
        marked_previous = 0
        if marked is not None:
            # 以前に書き換えた明細（上限で次回に回した残りを、同じ CSV で書き込むときなど）は、先に除く
            done = changed_before(conn)
            left = [m for m in marked if m.money_id not in done]
            marked_previous = len(marked) - len(left)
            chosen, skipped_marked = pick_marked(judgments, left, names)
            for money_id, why in skipped_marked:
                log(f"  明細 {money_id}: {why}")
        targets, previous = write_targets(conn, chosen)
        previous += marked_previous
        summary["write"] = {"targets": len(targets), "skipped_previous": previous,
                            "over_limit": max(0, len(targets) - MAX_WRITES), "confirmed": False}
        if marked is not None:
            summary["write"].update({"marked": len(marked), "skipped_marked": len(skipped_marked)})
        if targets and confirm_write(targets[:MAX_WRITES], previous):
            summary["write"]["confirmed"] = True
            with open_session() as session:
                try:
                    result = apply_changes(conn, run_id, targets, session, names, log=log)
                except WriteStopped:
                    # 止めたときも、書き込んだ月は同期しておく
                    months = [r[0] for r in conn.execute(
                        "SELECT DISTINCT json_extract(before_json, '$.month') FROM changes WHERE run_id = ?", (run_id,))]
                    _resync(conn, session, months, start, log)
                    raise
                summary["write"].update(result)
                _resync(conn, session, result["months"], start, log)
    except BaseException as e:
        finish_run(conn, run_id, "error", {**summary, **error_summary(e, judge_ai)})
        raise
    finish_run(conn, run_id, "ok", summary)
    return summary, path, run_id


def run_undo(
    conn: sqlite3.Connection,
    changes: list[sqlite3.Row],
    start: date,
    open_session: Callable[[], AbstractContextManager[Session]],
    target_text: str,
    log: Callable[[str], None] = print,
) -> tuple[dict[str, Any], int]:
    """書き換えを取り消す。戻り値は (結果の要約, 実行番号)。"""
    run_id = start_run(conn, "undo", target_text)
    summary: dict[str, Any] = {"targets": len(changes), "over_limit": max(0, len(changes) - MAX_WRITES)}
    try:
        names = {gid: key for key, gid in genre_lookup(conn).items()}
        with open_session() as session:
            try:
                result = apply_undo(conn, changes, session, names, log=log)
            except WriteStopped:
                months = sorted({json.loads(c["before_json"])["month"] for c in changes})
                _resync(conn, session, months, start, log)
                raise
            summary.update(result)
            _resync(conn, session, result["months"], start, log)
    except BaseException as e:
        finish_run(conn, run_id, "error", {**summary, "error": type(e).__name__})
        raise
    finish_run(conn, run_id, "ok", summary)
    return summary, run_id


def iter_judgment_lines(targets: list[Judgment], names: dict[int, tuple[str, str]]) -> Iterator[str]:
    """書き込む前の確認で見せる、ジャンルの変わり方ごとの件数。"""
    counts = Counter(
        (f"{j.row['category_name'] or ''} / {j.row['genre_label'] or ''}",
         " / ".join(names.get(j.genre_id, ("?", "?"))), "ルール" if j.source == "rule" else "Claude")
        for j in targets
    )
    for (old, new, how), n in counts.most_common():
        yield f"  {old} → {new}（{how}）: {n} 件"
