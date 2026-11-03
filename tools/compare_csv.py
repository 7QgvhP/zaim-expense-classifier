"""同期した DB の明細を、Zaim から書き出した CSV と、月ごと・種別ごとに照らし合わせる。

取りこぼしや、余計な明細が無いかを確かめるために使う。
比べるのは、件数と、金額の合計が一致するかどうかだけ（金額そのものは出さない）。

数え方の違い:
- CSV は品目ごとに1行だが、明細一覧は1つのレシートを1件にまとめる。そのため DB 側は
  「1＋ほかの品目の数（child_ids の数）」で数える。金額は、レシート全体の金額で一致する。
- 残高調整（balance）は、Zaim の明細一覧に含まれないため、比べずに件数だけ表示する。

使い方:
  python -m tools.compare_csv                 # data/phase0/ の最新の CSV と比べる
  python -m tools.compare_csv <CSV のパス>

結果は data/phase0/compare_csv.txt にも保存する（件数だけなので、共有してよい）。
CSV の書き出しより後の月は、CSV に無いので比べない。
"""

from __future__ import annotations

import csv
import io
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

from zaim_tool.config import DB_PATH, PHASE0_DIR, SYNC_START
from zaim_tool.csv_inspect import find_columns, read_csv_text

OUT_PATH = PHASE0_DIR / "compare_csv.txt"
# 明細一覧に含まれないため、比べない種別
NOT_IN_LIST_MODES = {"balance"}
# CSV の種別ごとの、金額の列
AMOUNT_COLUMNS = {"payment": "支出", "income": "収入", "transfer": "振替", "balance": "残高調整"}

Key = tuple[str, str]  # (YYYY-MM, 種別)


def _to_int(text: str) -> int:
    text = (text or "").replace(",", "").strip()
    try:
        return int(float(text)) if text else 0
    except ValueError:
        return 0


def csv_totals(text: str, start: str) -> tuple[dict[Key, list[int]], str | None]:
    """CSV を、(月, 種別) ごとの [件数, 金額の合計] にする。戻り値の2つ目は CSV の最後の日付。"""
    reader = csv.DictReader(io.StringIO(text))
    rows = [{(k or "").strip(): (v or "").strip() for k, v in r.items()} for r in reader]
    cols = find_columns([h.strip() for h in reader.fieldnames or []])
    if cols["date"] is None or cols["mode"] is None:
        raise ValueError("CSV に、日付か方法（種別）の列が見つかりません")
    totals: dict[Key, list[int]] = defaultdict(lambda: [0, 0])
    last = None
    for r in rows:
        day = r.get(cols["date"], "").replace("/", "-")
        if not day:
            continue
        last = max(last or day, day)
        if day < start:
            continue
        mode = r.get(cols["mode"], "")
        t = totals[(day[:7], mode)]
        t[0] += 1
        t[1] += _to_int(r.get(AMOUNT_COLUMNS.get(mode, ""), ""))
    return dict(totals), last


def db_totals(conn: sqlite3.Connection, start: str, end: str) -> dict[Key, list[int]]:
    """DB の明細（削除の印が無いもの）を、(月, 種別) ごとの [件数, 金額の合計] にする。

    件数は、CSV に合わせて品目の数（1＋child_ids の数）で数える。
    """
    rows = conn.execute(
        "SELECT substr(date, 1, 7) AS m, mode,"
        " SUM(1 + COALESCE(json_array_length(child_ids), 0)) AS n, COALESCE(SUM(amount), 0) AS s FROM money"
        " WHERE deleted_at IS NULL AND date >= ? AND date <= ? GROUP BY m, mode",
        (start, end),
    ).fetchall()
    return {(r["m"], r["mode"]): [r["n"], r["s"]] for r in rows}


def compare(csv_t: dict[Key, list[int]], db_t: dict[Key, list[int]]) -> tuple[list[str], int]:
    """比べた結果の行と、食い違いの数を返す。明細一覧に含まれない種別は、最後に件数だけ示す。"""
    lines = ["月       種別        CSV件数  DB件数  件数  金額の合計"]
    mismatches = 0
    skipped = sum(v[0] for k, v in csv_t.items() if k[1] in NOT_IN_LIST_MODES)
    for key in sorted(k for k in set(csv_t) | set(db_t) if k[1] not in NOT_IN_LIST_MODES):
        c_n, c_s = csv_t.get(key, [0, 0])
        d_n, d_s = db_t.get(key, [0, 0])
        count_ok = c_n == d_n
        sum_ok = c_s == d_s
        mismatches += (not count_ok) + (not sum_ok)
        lines.append(
            f"{key[0]}  {key[1]:<10}  {c_n:7d}  {d_n:6d}  {'一致' if count_ok else '違う'}  "
            f"{'一致' if sum_ok else '違う'}"
        )
    if skipped:
        lines.append(f"（比べていない: {'・'.join(sorted(NOT_IN_LIST_MODES))} {skipped} 件。Zaim の明細一覧に含まれないため）")
    return lines, mismatches


def latest_csv() -> Path | None:
    files = sorted(PHASE0_DIR.glob("*.csv"), key=lambda p: p.stat().st_mtime)
    return files[-1] if files else None


def main() -> int:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else latest_csv()
    if path is None or not path.exists():
        print("CSV が見つかりません。python -m tools.check_csv で書き出すか、パスを指定してください。")
        return 1
    if not DB_PATH.exists():
        print("DB がありません。先に python -m zaim_tool sync --all を実行してください。")
        return 1
    text, _ = read_csv_text(path)
    start = SYNC_START.isoformat()
    csv_t, last = csv_totals(text, start)
    if last is None:
        print("CSV に明細がありません。")
        return 1
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        db_t = db_totals(conn, start, last)
    finally:
        conn.close()

    lines, mismatches = compare(csv_t, db_t)
    lines.insert(0, f"比べた期間: {start} 〜 {last}（CSV の最後の日付まで）")
    lines.append("")
    lines.append(f"食い違い: {mismatches} 件" if mismatches else "すべて一致しました")
    print("\n".join(lines))
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"\n結果を保存しました: {OUT_PATH}（件数と一致・不一致だけなので、共有してかまいません）")
    return 0 if not mismatches else 1


if __name__ == "__main__":
    sys.exit(main())
