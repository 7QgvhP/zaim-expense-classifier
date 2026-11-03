"""Zaim の明細を DB に同期する（sync コマンドの本体）。

Zaim との通信は client に任せる（ブラウザ版は zaim_web.BrowserClient）。
client は次の2つを持てばよいので、テストでは偽物に差し替えられる。
- fetch_masters() -> dict: ジャンル・カテゴリ・口座・お店の履歴
- fetch_month(month: "YYYYMM") -> list[dict]: その月の明細
- fetch_receipt(money_id) -> dict: 編集画面の明細（品目ごとのジャンルと金額。品目が複数ある明細だけに使う）
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable, Protocol

from zaim_tool.db import finish_run, now_text, start_run

# 明細のうち、変化を追う項目（DB の列名）
TRACKED_FIELDS = (
    "mode", "date", "amount", "category_name", "genre_label", "genre_id",
    "from_account", "to_account", "place", "name", "comment", "calc_flag", "child_ids",
)
# 消えた明細が多すぎるときは、取得の失敗を疑い、削除の印を付けない
SUSPICIOUS_MIN = 5
SUSPICIOUS_RATIO = 0.5


class Client(Protocol):
    def fetch_masters(self) -> dict[str, Any]: ...
    def fetch_month(self, month: str) -> list[dict]: ...
    def fetch_receipt(self, money_id: int) -> dict: ...


@dataclass
class MonthResult:
    month: str
    fetched: int = 0
    ignored: int = 0          # 対象の期間より前の明細
    outside: int = 0          # 指定した月の外の日付だった明細（念のため数える）
    added: int = 0
    updated: int = 0
    unchanged: int = 0
    restored: int = 0
    deleted: int = 0
    deletion_skipped: bool = False
    receipts: int = 0         # 品目ごとの内訳を取得した明細


@dataclass
class SyncResult:
    run_id: int
    months: list[MonthResult] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def total(self, name: str) -> int:
        return sum(getattr(m, name) for m in self.months)

    def summary(self) -> dict[str, Any]:
        keys = ("fetched", "ignored", "outside", "added", "updated", "unchanged", "restored", "deleted", "receipts")
        return {
            "months": [m.month for m in self.months],
            **{k: self.total(k) for k in keys},
            "warnings": self.warnings,
        }


# ---- 月の計算 ----

def parse_month(text: str) -> date:
    """「2025-01」「202501」を、その月の1日にする。"""
    digits = text.replace("-", "").replace("/", "")
    if len(digits) != 6 or not digits.isdigit():
        raise ValueError(f"月は YYYY-MM の形で指定してください: {text}")
    return date(int(digits[:4]), int(digits[4:]), 1)


def months_between(start: date, end: date) -> list[str]:
    """start の月から end の月まで（両端を含む）の YYYYMM のリスト。"""
    y, m = start.year, start.month
    out = []
    while (y, m) <= (end.year, end.month):
        out.append(f"{y:04d}{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def recent_months(today: date, count: int, floor: date) -> list[str]:
    """今月を含む直近 count か月（floor の月より前は含めない）。"""
    y, m = today.year, today.month
    for _ in range(count - 1):
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return months_between(max(date(y, m, 1), date(floor.year, floor.month, 1)), today)


# ---- 一覧（マスタ）の保存とジャンルID の決め方 ----

def save_masters(conn: sqlite3.Connection, masters: dict[str, Any]) -> None:
    """ジャンル・カテゴリ・口座・お店の履歴を、取得したもので入れ替える。"""
    at = now_text()
    conn.execute("DELETE FROM categories")
    for mode, key in (("payment", "payment_categories"), ("income", "income_categories")):
        for c in masters.get(key) or []:
            conn.execute(
                "INSERT OR REPLACE INTO categories (id, name, mode, synced_at) VALUES (?, ?, ?, ?)",
                (c["id"], c["name"], mode, at),
            )
    conn.execute("DELETE FROM genres")
    for g in masters.get("genres") or []:
        conn.execute(
            "INSERT OR REPLACE INTO genres (id, label, code, category_id, synced_at) VALUES (?, ?, ?, ?, ?)",
            (g["id"], g["label"], g.get("code"), g.get("category_id"), at),
        )
    conn.execute("DELETE FROM accounts")
    for a in masters.get("accounts") or []:
        conn.execute(
            "INSERT OR REPLACE INTO accounts (id, name, synced_at) VALUES (?, ?, ?)", (a["id"], a["name"], at)
        )
    conn.execute("DELETE FROM places")
    for p in masters.get("places") or []:
        conn.execute(
            "INSERT INTO places (mode, label, genre_id, category_id, place_uid, count, synced_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (p.get("mode"), p.get("label"), p.get("genre_id"), p.get("category_id"),
             p.get("place_uid"), p.get("count"), at),
        )


def genre_resolver(conn: sqlite3.Connection) -> Callable[[str | None, str | None], int | None]:
    """(カテゴリ名, ジャンル名) からジャンルID を返す関数を作る。1つに決まらなければ None。"""
    table: dict[tuple[str, str], list[int]] = {}
    for row in conn.execute(
        "SELECT g.id, g.label, c.name FROM genres g LEFT JOIN categories c ON c.id = g.category_id"
    ):
        table.setdefault((row["name"] or "", row["label"]), []).append(row["id"])

    def resolve(category_name: str | None, label: str | None) -> int | None:
        ids = table.get((category_name or "", label or ""), [])
        return ids[0] if len(ids) == 1 else None

    return resolve


# ---- 明細の保存 ----

def to_row(item: dict, month: str, resolve: Callable[[str | None, str | None], int | None]) -> dict[str, Any]:
    """一覧の明細（JSON）を、DB の列の形にする。"""
    return {
        "id": item["id"],
        "month": month,
        "mode": item.get("mode"),
        "date": item.get("parsed_date"),
        "amount": item.get("amount"),
        "category_name": item.get("category_name"),
        "genre_label": item.get("label"),
        "genre_id": resolve(item.get("category_name"), item.get("label")),
        "from_account": item.get("from_account_name"),
        "to_account": item.get("to_account_name"),
        "place": item.get("place"),
        "name": item.get("name"),
        "comment": item.get("comment"),
        "calc_flag": item.get("calc_flag"),
        "child_ids": json.dumps(item.get("child_ids") or []),
        "raw_json": json.dumps(item, ensure_ascii=False, sort_keys=True),
    }


def _event(conn, run_id, money_id, kind, fields=None, old=None, new=None) -> None:
    conn.execute(
        "INSERT INTO money_events (run_id, money_id, kind, fields, old_json, new_json, at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (run_id, money_id, kind, ",".join(fields) if fields else None,
         json.dumps(old, ensure_ascii=False) if old is not None else None,
         json.dumps(new, ensure_ascii=False) if new is not None else None, now_text()),
    )


def upsert(conn: sqlite3.Connection, run_id: int, row: dict[str, Any]) -> str:
    """明細を1件、追加または更新する。結果（added / updated / unchanged / restored）を返す。"""
    at = now_text()
    old = conn.execute("SELECT * FROM money WHERE id = ?", (row["id"],)).fetchone()
    if old is None:
        cols = list(row) + ["first_seen_at", "last_seen_at", "updated_at"]
        conn.execute(
            f"INSERT INTO money ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
            [*row.values(), at, at, at],
        )
        _event(conn, run_id, row["id"], "added")
        return "added"

    changed = [f for f in TRACKED_FIELDS if old[f] != row[f]]
    was_deleted = old["deleted_at"] is not None
    sets = {k: v for k, v in row.items() if k != "id"}
    sets["last_seen_at"] = at
    sets["deleted_at"] = None
    if changed:
        sets["updated_at"] = at
    conn.execute(
        f"UPDATE money SET {', '.join(f'{k} = ?' for k in sets)} WHERE id = ?",
        [*sets.values(), row["id"]],
    )
    if was_deleted:
        _event(conn, run_id, row["id"], "restored")
    if changed:
        _event(conn, run_id, row["id"], "updated", changed,
               {f: old[f] for f in changed}, {f: row[f] for f in changed})
    return "restored" if was_deleted else "updated" if changed else "unchanged"


def mark_deleted(conn: sqlite3.Connection, run_id: int, result: MonthResult, seen: set[int],
                 warnings: list[str]) -> None:
    """その月の明細のうち、今回の取得で見つからなかったものに、削除の印を付ける。"""
    rows = conn.execute(
        "SELECT id FROM money WHERE month = ? AND deleted_at IS NULL", (result.month,)
    ).fetchall()
    missing = [r["id"] for r in rows if r["id"] not in seen]
    if not missing:
        return
    if result.fetched == 0 or (len(missing) >= SUSPICIOUS_MIN and len(missing) > len(rows) * SUSPICIOUS_RATIO):
        # 取得の失敗（ログイン切れなど）で、まとめて消えたように見えている可能性がある
        result.deletion_skipped = True
        warnings.append(
            f"{result.month}: 見つからない明細が {len(missing)} / {len(rows)} 件と多いため、削除の印を付けませんでした"
        )
        return
    at = now_text()
    for money_id in missing:
        conn.execute("UPDATE money SET deleted_at = ? WHERE id = ?", (at, money_id))
        _event(conn, run_id, money_id, "deleted")
    result.deleted = len(missing)


def needs_items(conn: sqlite3.Connection, money_id: int, outcome: str, child_ids: str) -> bool:
    """品目ごとの内訳を（取り直す）必要があるか。品目が複数で、新しい・変わった・未取得のとき。"""
    if child_ids in ("[]", "", None):
        return False
    if outcome != "unchanged":
        return True
    return conn.execute("SELECT 1 FROM money_items WHERE money_id = ? LIMIT 1", (money_id,)).fetchone() is None


def save_items(conn: sqlite3.Connection, money_id: int, receipt: dict) -> None:
    """編集画面の明細から、品目ごとのジャンルと金額を保存する（その明細の分を入れ替える）。"""
    items = receipt.get("items")
    if not isinstance(items, list) or not items:
        raise ValueError("品目が見つかりません")
    at = now_text()
    conn.execute("DELETE FROM money_items WHERE money_id = ?", (money_id,))
    for it in items:
        conn.execute(
            "INSERT OR REPLACE INTO money_items (item_id, money_id, genre_id, amount, name, synced_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (it["id"], money_id, it.get("genre_id"), it.get("amount"), it.get("name"), at),
        )


# ---- 同期の本体 ----

def sync(
    conn: sqlite3.Connection,
    client: Client,
    months: list[str],
    mode: str,
    start: date,
    wait: Callable[[], None] = lambda: None,
    log: Callable[[str], None] = print,
) -> SyncResult:
    """指定した月の明細を取得して DB に保存する。

    明細の保存は、全部の月を取得し終えてから、まとめて確定する（途中で失敗したら何も変えない）。
    実行の履歴（runs）だけは、失敗しても残す。
    """
    run_id = start_run(conn, "sync", mode)
    result = SyncResult(run_id=run_id)
    start_text = start.isoformat()
    try:
        save_masters(conn, client.fetch_masters())
        resolve = genre_resolver(conn)
        seen: set[int] = set()
        item_targets: list[tuple[MonthResult, int]] = []
        for n, month in enumerate(months):
            if n:
                wait()
            items = client.fetch_month(month)
            mr = MonthResult(month=month, fetched=len(items))
            prefix = f"{month[:4]}-{month[4:]}"
            for item in items:
                day = str(item.get("parsed_date") or "")
                if day < start_text:
                    mr.ignored += 1
                    continue
                if not day.startswith(prefix):
                    mr.outside += 1
                seen.add(item["id"])
                row = to_row(item, month, resolve)
                outcome = upsert(conn, run_id, row)
                setattr(mr, outcome, getattr(mr, outcome) + 1)
                if needs_items(conn, item["id"], outcome, row["child_ids"]):
                    item_targets.append((mr, item["id"]))
                elif row["child_ids"] == "[]":
                    conn.execute("DELETE FROM money_items WHERE money_id = ?", (item["id"],))
            result.months.append(mr)
            log(f"{prefix}: 取得 {mr.fetched} 件（追加 {mr.added}、更新 {mr.updated}、"
                f"変化なし {mr.unchanged}、復活 {mr.restored}、対象外 {mr.ignored}）")
            if mr.outside:
                result.warnings.append(f"{month}: 指定した月の外の日付の明細が {mr.outside} 件ありました")
        if item_targets:
            log(f"品目が複数ある明細の内訳を取得します（{len(item_targets)} 件）")
        for mr, money_id in item_targets:
            wait()
            try:
                save_items(conn, money_id, client.fetch_receipt(money_id))
                mr.receipts += 1
            except Exception as e:
                # 1件の失敗で同期全体を止めない（レポートでは、代表のジャンルで集計される）
                result.warnings.append(f"明細 {money_id} の品目の内訳を取得できませんでした（{type(e).__name__}）")
        for mr in result.months:
            mark_deleted(conn, run_id, mr, seen, result.warnings)
        conn.commit()
    except BaseException as e:
        conn.rollback()
        finish_run(conn, run_id, "error", {**result.summary(), "error": type(e).__name__})
        raise
    finish_run(conn, run_id, "ok", result.summary())
    return result
