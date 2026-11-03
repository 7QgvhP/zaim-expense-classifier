"""明細の分類（classify コマンドの本体）と、ルールの下書きづくり。

段階 3a: ルールでの判定と、書き込まずに結果を出す dry-run だけ。
（Claude での判定は 3b、Zaim への書き込みと undo は 3c で加える）

対象:
- weekly: ジャンルが「未分類」「その他」の支出（既存のジャンルは変えない）
- full: すべての支出（手動の全件チェック用）
どちらも、削除の印が付いた明細と、品目が複数ある明細は対象にしない。
"""

from __future__ import annotations

import csv
import json
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from zaim_tool.config import DATA_DIR
from zaim_tool.db import finish_run, start_run
from zaim_tool.rules import Rule, first_match, genre_lookup

CLASSIFY_DIR = DATA_DIR / "classify"
# 週次で分類し直すジャンル（まだ分類されていないとみなすもの）
UNSORTED_LABELS = ("未分類", "その他")
MODES = ("weekly", "full")

# 下書きのルールを作る条件: そのお店で、同じジャンルが何回以上・何割以上使われているか
DRAFT_MIN_COUNT = 3
DRAFT_MIN_SHARE = 0.8
DRAFT_PRIORITY = 50


@dataclass
class Judgment:
    row: dict[str, Any]
    rule: Rule | None

    @property
    def status(self) -> str:
        """same（今と同じ）/ change（変わる）/ no_rule（ルールに当てはまらない）。"""
        if self.rule is None:
            return "no_rule"
        return "same" if self.rule.genre_id == self.row["genre_id"] else "change"


def select_targets(conn: sqlite3.Connection, mode: str, start: str) -> list[dict[str, Any]]:
    """分類の対象の明細を返す。"""
    if mode not in MODES:
        raise ValueError(f"mode は {' / '.join(MODES)} のどちらかにしてください")
    sql = (
        "SELECT * FROM money WHERE mode = 'payment' AND deleted_at IS NULL AND date >= ?"
        " AND (child_ids IS NULL OR child_ids = '[]')"
    )
    params: list[Any] = [start]
    if mode == "weekly":
        sql += f" AND genre_label IN ({', '.join('?' for _ in UNSORTED_LABELS)})"
        params += list(UNSORTED_LABELS)
    return [dict(r) for r in conn.execute(sql + " ORDER BY date, id", params)]


def judge(rules: list[Rule], rows: list[dict[str, Any]]) -> list[Judgment]:
    """ルールで判定する。"""
    return [Judgment(row, first_match(rules, row)) for row in rows]


def summarize(judgments: list[Judgment]) -> dict[str, Any]:
    status = Counter(j.status for j in judgments)
    by_rule: dict[str, Counter] = defaultdict(Counter)
    for j in judgments:
        if j.rule is not None:
            by_rule[j.rule.id][j.status] += 1
    return {
        "targets": len(judgments),
        "change": status["change"],
        "same": status["same"],
        "no_rule": status["no_rule"],
        "by_rule": {k: dict(v) for k, v in sorted(by_rule.items())},
    }


STATUS_TEXT = {"change": "変える", "same": "今と同じ", "no_rule": "ルールなし（3b で Claude が判定）"}


def write_review_csv(judgments: list[Judgment], path: Path) -> Path:
    """判定の結果を、確かめるための CSV にする（Excel で開けるよう BOM 付き）。家計のデータを含む。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["明細ID", "日付", "金額", "お店", "品目", "メモ", "口座",
                    "今のカテゴリ", "今のジャンル", "判定", "ルール", "新しいカテゴリ", "新しいジャンル"])
        for j in judgments:
            r = j.row
            w.writerow([
                r["id"], r["date"], r["amount"], r["place"] or "", r["name"] or "", r["comment"] or "",
                r["from_account"] or "", r["category_name"] or "", r["genre_label"] or "",
                STATUS_TEXT[j.status], j.rule.id if j.rule else "",
                j.rule.category if j.rule else "", j.rule.subcategory if j.rule else "",
            ])
    return path


def run_dry(conn: sqlite3.Connection, rules: list[Rule], mode: str, start: str) -> tuple[dict[str, Any], Path, int]:
    """dry-run: 判定して、結果の CSV を書く。Zaim には何も書き込まない。"""
    run_id = start_run(conn, "classify", f"{mode}-dryrun")
    try:
        judgments = judge(rules, select_targets(conn, mode, start))
        summary = summarize(judgments)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        path = write_review_csv(judgments, CLASSIFY_DIR / f"{stamp}_{mode}_dryrun.csv")
    except BaseException as e:
        finish_run(conn, run_id, "error", {"error": type(e).__name__})
        raise
    finish_run(conn, run_id, "ok", summary)
    return summary, path, run_id


# ---- ルールの下書き（お店の履歴から） ----

def _yaml_str(text: str) -> str:
    """YAML のダブルクォートの文字列にする（JSON の書き方は YAML でもそのまま読める）。"""
    return json.dumps(text, ensure_ascii=False)


def draft_rules(conn: sqlite3.Connection, existing: list[Rule]) -> tuple[str, int]:
    """お店の履歴から、ルールの下書き（YAML の文字列）と、その件数を返す。

    そのお店で、同じジャンルが DRAFT_MIN_COUNT 回以上、かつ DRAFT_MIN_SHARE 以上の割合で
    使われていれば、「このお店はこのジャンル」というルールにする。
    すでにあるルールで判定できるお店と、「未分類」「その他」のジャンルは除く。
    """
    names = {gid: key for key, gid in genre_lookup(conn).items()}
    stores: dict[str, Counter] = defaultdict(Counter)
    for p in conn.execute("SELECT label, genre_id, count FROM places WHERE mode = 'payment'"):
        if p["label"] and p["genre_id"] in names:
            stores[p["label"]][p["genre_id"]] += p["count"] or 0
    lines = [
        "# お店の履歴から作った、ルールの下書き（python -m zaim_tool rules draft）",
        "# 確かめて、使うものだけを rules.yaml に写してください。このファイルは Git に入れません。",
        f"# 条件: 同じジャンルを {DRAFT_MIN_COUNT} 回以上、かつ {int(DRAFT_MIN_SHARE * 100)}% 以上使ったお店",
        "",
    ]
    count = 0
    candidates = []
    for store, genres in stores.items():
        total = sum(genres.values())
        gid, n = genres.most_common(1)[0]
        category, label = names[gid]
        if n < DRAFT_MIN_COUNT or n / total < DRAFT_MIN_SHARE or label in UNSORTED_LABELS:
            continue
        if first_match(existing, {"place": store}) is not None:
            continue
        candidates.append((total, store, category, label, n))
    for total, store, category, label, n in sorted(candidates, key=lambda c: (-c[0], c[1])):
        count += 1
        lines += [
            f"- id: d{count:03d}  # {n} / {total} 回",
            f"  match: {{ field: store, equals: {_yaml_str(store)} }}",
            f"  category: {_yaml_str(category)}",
            f"  subcategory: {_yaml_str(label)}",
            f"  priority: {DRAFT_PRIORITY}",
            "",
        ]
    return "\n".join(lines), count
