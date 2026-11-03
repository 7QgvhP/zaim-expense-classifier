"""SQLite の DB（data/zaim.db）の表の定義と、共通の読み書き。

表:
- money: Zaim の明細（明細ID ごとに1行）。Zaim から消えた明細も消さずに、deleted_at を付けて残す
- money_items: 品目が複数ある明細の、品目ごとのジャンルと金額（編集画面から取得）
- money_events: 同期で見つけた変化（追加・更新・削除・復活）の履歴。人の手でのジャンルの変更もここで分かる
- genres / categories / accounts / places: Zaim の画面に埋め込まれた一覧（同期のたびに入れ替える）
- runs: 実行の履歴（同期・分類・取り消し）
- judgments: Claude による判定の記録（ルールと方針、明細が変わらなければ使い回す。確認待ちを毎回判定し直さないため）
- changes: 分類による書き換えの記録（フェーズ3で使う。undo はこれを使う）
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 3

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,            -- sync / classify / undo
    mode TEXT,                     -- weekly / all / range など
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,          -- running / ok / error
    summary TEXT                   -- 件数などの結果（JSON）
);

CREATE TABLE IF NOT EXISTS money (
    id INTEGER PRIMARY KEY,        -- Zaim の明細ID
    month TEXT NOT NULL,           -- 取得に使った月（YYYYMM）
    mode TEXT,                     -- payment / income / transfer など
    date TEXT,                     -- 日付（YYYY-MM-DD）
    amount INTEGER,
    category_name TEXT,
    genre_label TEXT,              -- ジャンル名（一覧の label）
    genre_id INTEGER,              -- ジャンル名とカテゴリ名から決めた ID（決められなければ NULL）
    from_account TEXT,
    to_account TEXT,
    place TEXT,
    name TEXT,
    comment TEXT,
    calc_flag INTEGER,
    child_ids TEXT,                -- 品目が複数ある明細の、ほかの品目の ID（JSON の配列）
    raw_json TEXT NOT NULL,        -- 取得した元のデータ
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,      -- 中身が最後に変わった日時
    deleted_at TEXT                -- Zaim から消えていた日時（消えていなければ NULL）
);
CREATE INDEX IF NOT EXISTS money_month ON money(month);
CREATE INDEX IF NOT EXISTS money_date ON money(date);

CREATE TABLE IF NOT EXISTS money_items (
    item_id INTEGER PRIMARY KEY,   -- 品目の ID
    money_id INTEGER NOT NULL,     -- 明細（一覧の1件）の ID
    genre_id INTEGER,
    amount INTEGER,
    name TEXT,
    synced_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS money_items_money ON money_items(money_id);

CREATE TABLE IF NOT EXISTS money_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES runs(id),
    money_id INTEGER NOT NULL,
    kind TEXT NOT NULL,            -- added / updated / deleted / restored
    fields TEXT,                   -- 変わった項目の名前（カンマ区切り）
    old_json TEXT,                 -- 変わった項目の、前の値
    new_json TEXT,                 -- 変わった項目の、後の値
    at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS money_events_money ON money_events(money_id);

CREATE TABLE IF NOT EXISTS categories (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    mode TEXT NOT NULL,            -- payment / income
    synced_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS genres (
    id INTEGER PRIMARY KEY,
    label TEXT NOT NULL,
    code TEXT,
    category_id INTEGER,
    synced_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    synced_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS places (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mode TEXT,
    label TEXT,                    -- お店の名前
    genre_id INTEGER,
    category_id INTEGER,
    place_uid TEXT,
    count INTEGER,                 -- このお店で、このジャンルを使った回数
    synced_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS judgments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES runs(id),
    money_id INTEGER NOT NULL,
    source TEXT NOT NULL,          -- claude
    genre_id INTEGER,              -- 判定したジャンル（判定できなければ NULL）
    confidence REAL,
    reason TEXT,
    state TEXT NOT NULL,           -- ok（しきい値以上）/ pending（確認待ち）/ error（判定できなかった）
    basis TEXT NOT NULL,           -- 判定の前提（ルール・方針・判定のしかたの版と、明細の中身）
    at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS judgments_money ON judgments(money_id);

CREATE TABLE IF NOT EXISTS changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES runs(id),
    money_id INTEGER NOT NULL,
    before_genre_id INTEGER,
    after_genre_id INTEGER,
    before_json TEXT NOT NULL,     -- 書き換える前の明細（編集画面の Receipt）の全体
    source TEXT NOT NULL,          -- rule / claude
    reason TEXT,
    confidence REAL,
    status TEXT NOT NULL,          -- planned / applied / verified / failed / undone
    applied_at TEXT,
    verified_at TEXT,
    undone_at TEXT
);
CREATE INDEX IF NOT EXISTS changes_run ON changes(run_id);
"""


def now_text() -> str:
    """いまの日時を、DB に書く形（秒まで）で返す。"""
    return datetime.now().isoformat(timespec="seconds")


def connect(path: Path) -> sqlite3.Connection:
    """DB を開き、表が無ければ作る。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version > SCHEMA_VERSION:
        conn.close()
        raise RuntimeError(f"DB の版（{version}）が、このツールの版（{SCHEMA_VERSION}）より新しいため開けません")
    conn.executescript(SCHEMA)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    conn.commit()
    return conn


def start_run(conn: sqlite3.Connection, kind: str, mode: str) -> int:
    """実行の履歴を1行追加し、その ID を返す（すぐに確定する）。"""
    cur = conn.execute(
        "INSERT INTO runs (kind, mode, started_at, status) VALUES (?, ?, ?, 'running')",
        (kind, mode, now_text()),
    )
    conn.commit()
    return int(cur.lastrowid)


def finish_run(conn: sqlite3.Connection, run_id: int, status: str, summary: dict[str, Any]) -> None:
    """実行の履歴に、終わった日時と結果を書く（すぐに確定する）。"""
    conn.execute(
        "UPDATE runs SET finished_at = ?, status = ?, summary = ? WHERE id = ?",
        (now_text(), status, json.dumps(summary, ensure_ascii=False), run_id),
    )
    conn.commit()
