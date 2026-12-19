"""DB の明細から、分析用の HTML レポート（1つのファイル）を作る（report コマンドの本体）。

集計のルール:
- 対象は支出（payment）と収入（income）。振替は除く。残高調整は Zaim の明細一覧に無い
- Zaim の「集計の設定」（calc_flag）に従う
  - 0（常に含めない）: 除く
  - 3（年ごとのみ含める）: 年の集計にだけ入れる（月の集計には入れない）
  - それ以外（10 = 常に含める、など）: 月にも年にも入れる
- 品目が複数ある明細は、品目ごとの内訳（money_items）があれば、品目ごとのジャンルと金額で集計する
- 削除の印が付いた明細は除く

HTML には、グラフの部品（plotly.js）と、月・種別・カテゴリ・ジャンルごとの合計を埋め込む。
支出・収入のタブのために、明細1件ごとのデータ（お店、メモなど）は埋め込まない。
分類ログのタブのために、分類で書き換えた明細と、確認待ちの明細だけは、1件ごとに
日付・お店・品目・金額・ジャンル・理由を埋め込む（2026-12-13 に利用者が決めた）。メモは埋め込まない。
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

from zaim_tool import __version__
from zaim_tool.classify import UNSORTED_PARAMS, UNSORTED_SQL
from zaim_tool.config import ROOT_DIR

TEMPLATE_PATH = Path(__file__).with_name("report_template.html")
# 集計の設定（calc_flag）の値
CALC_NEVER = 0
CALC_YEAR_ONLY = 3
MODES = ("payment", "income")
UNKNOWN = "（不明）"
# 支出のカテゴリとジャンルの並び（Notion の「DB_Zaim支出カテゴリ」の ID の順。利用者が 2026-12-19 に決めた）
ORDER_PATH = ROOT_DIR / "rules" / "order.yaml"


def load_order(path: Path = ORDER_PATH) -> list[tuple[str, str]]:
    """並びのファイルから、支出の (カテゴリ, ジャンル) を ID の順（数として小さい順）に返す。ファイルが無ければ空。"""
    if not path.exists():
        return []
    import yaml

    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    entries = []
    for e in data.get("payment") or []:
        number = tuple(int(x) for x in str(e["id"]).split("-"))
        entries.append((number, str(e["category"]), str(e["genre"])))
    return [(c, g) for _, c, g in sorted(entries)]


def _genre_table(conn: sqlite3.Connection) -> dict[int, tuple[str, str]]:
    """ジャンルID → (カテゴリ名, ジャンル名)。"""
    return {
        r["id"]: (r["category"] or UNKNOWN, r["label"])
        for r in conn.execute(
            "SELECT g.id, g.label, c.name AS category FROM genres g LEFT JOIN categories c ON c.id = g.category_id"
        )
    }


def build_rows(conn: sqlite3.Connection, start: str) -> tuple[list[list[Any]], dict[str, int]]:
    """集計の行 [月(YYYY-MM), 種別, カテゴリ, ジャンル, 範囲(all/year), 金額] と、除いた件数を返す。"""
    genres = _genre_table(conn)
    items: dict[int, list[sqlite3.Row]] = defaultdict(list)
    for r in conn.execute("SELECT * FROM money_items ORDER BY item_id"):
        items[r["money_id"]].append(r)

    totals: dict[tuple[str, str, str, str, str], int] = defaultdict(int)
    excluded = {"transfer": 0, "calc_never": 0}
    for m in conn.execute(
        "SELECT id, mode, date, amount, category_name, genre_label, calc_flag FROM money"
        " WHERE deleted_at IS NULL AND date >= ? ORDER BY date",
        (start,),
    ):
        if m["mode"] not in MODES:
            excluded["transfer"] += m["mode"] == "transfer"
            continue
        if m["calc_flag"] == CALC_NEVER:
            excluded["calc_never"] += 1
            continue
        month = m["date"][:7]
        scope = "year" if m["calc_flag"] == CALC_YEAR_ONLY else "all"
        category = m["category_name"] or UNKNOWN
        genre = m["genre_label"] or category
        parts = items.get(m["id"])
        if m["mode"] == "payment" and parts:
            for it in parts:
                cat, gen = genres.get(it["genre_id"], (category, genre))
                totals[(month, m["mode"], cat, gen, scope)] += it["amount"] or 0
        else:
            totals[(month, m["mode"], category, genre, scope)] += m["amount"] or 0
    rows = [[*k, v] for k, v in sorted(totals.items()) if v]
    return rows, excluded


def category_order(conn: sqlite3.Connection, rows: list[list[Any]],
                   order: list[tuple[str, str]] = ()) -> dict[str, list[str]]:
    """種別ごとのカテゴリの並び（色はこの順で割り当てる）。
    支出は、並びのファイル（order）の順。ファイルに無いカテゴリと収入は、その後ろに Zaim の ID の順。"""
    rank: dict[str, int] = {}
    for i, (category, _) in enumerate(order):
        rank.setdefault(category, i)
    result: dict[str, list[str]] = {}
    for mode in MODES:
        names = [r["name"] for r in conn.execute("SELECT name FROM categories WHERE mode = ? ORDER BY id", (mode,))]
        extra = sorted({r[2] for r in rows if r[1] == mode} - set(names))
        used = [n for n in names if any(r[1] == mode and r[2] == n for r in rows)] + extra
        if mode == "payment":  # sorted は同じ順位なら元の順（ID の順）を保つ
            used = sorted(used, key=lambda n: (0, rank[n]) if n in rank else (1, 0))
        result[mode] = used
    return result


def genre_order(conn: sqlite3.Connection, rows: list[list[Any]],
                order: list[tuple[str, str]] = ()) -> dict[str, list[str]]:
    """カテゴリごとのジャンルの並び。支出は、並びのファイル（order）の順。
    ファイルに無いジャンルと収入は、その後ろに Zaim の ID の順。"""
    rank = {pair: i for i, pair in enumerate(order)}
    ids = {r["label"]: r["id"] for r in conn.execute("SELECT id, label FROM genres ORDER BY id DESC")}
    by_cat: dict[str, set[str]] = defaultdict(set)
    for r in rows:
        by_cat[f"{r[1]}|{r[2]}"].add(r[3])

    def key(mode: str, category: str, genre: str) -> tuple:
        listed = rank.get((category, genre)) if mode == "payment" else None
        return (0, listed, "") if listed is not None else (1, ids.get(genre, 10**12), genre)

    return {k: sorted(v, key=lambda g: key(*k.split("|", 1), g)) for k, v in by_cat.items()}


def _genre_text(genres: dict[int, tuple[str, str]], genre_id: int | None, fallback: tuple[Any, Any] = (None, None)) -> str:
    """ジャンルを「カテゴリ / ジャンル」の文字にする。ID で分からなければ、fallback（カテゴリ名, ジャンル名）を使う。"""
    category, label = genres.get(genre_id, fallback) if genre_id is not None else fallback
    if not label:
        return UNKNOWN
    return f"{category or UNKNOWN} / {label}"


def build_log(conn: sqlite3.Connection) -> dict[str, Any]:
    """分類ログのタブのデータ（分類の実行、書き換えの記録、確認待ちの明細）を作る。新しい順。"""
    genres = _genre_table(conn)
    runs = [
        {"id": r["id"], "kind": r["kind"], "mode": r["mode"], "started_at": r["started_at"], "status": r["status"]}
        for r in conn.execute(
            "SELECT id, kind, mode, started_at, status FROM runs"
            " WHERE (kind = 'classify' AND mode NOT LIKE '%-dryrun') OR kind = 'undo' ORDER BY id DESC"
        )
    ]
    changes = []
    for c in conn.execute(
        "SELECT c.*, m.date, m.place, m.name, m.amount, m.category_name, m.genre_label"
        " FROM changes c LEFT JOIN money m ON m.id = c.money_id ORDER BY c.id DESC"
    ):
        detail = (json.loads(c["before_json"]).get("detail") or {})
        changes.append({
            "id": c["id"], "run": c["run_id"], "money_id": c["money_id"], "date": c["date"], "place": c["place"], "name": c["name"],
            "amount": c["amount"],
            "before": _genre_text(genres, c["before_genre_id"], (detail.get("category_name"), detail.get("label"))),
            "after": _genre_text(genres, c["after_genre_id"]),
            "now": _genre_text(genres, None, (c["category_name"], c["genre_label"])),
            "source": c["source"], "confidence": c["confidence"], "reason": c["reason"], "status": c["status"],
            "at": c["undone_at"] or c["verified_at"] or c["applied_at"],
        })
    pending = []
    for j in conn.execute(
        "SELECT j.*, m.date, m.place, m.name, m.amount, m.category_name, m.genre_label FROM judgments j"
        " JOIN money m ON m.id = j.money_id"
        " WHERE j.id = (SELECT MAX(id) FROM judgments WHERE money_id = j.money_id)"
        " AND j.state IN ('pending', 'error') AND m.mode = 'payment' AND m.deleted_at IS NULL"
        f" AND {UNSORTED_SQL.replace('genre_label', 'm.genre_label').replace('category_name', 'm.category_name')}"
        " ORDER BY m.date DESC, m.id DESC",
        UNSORTED_PARAMS,
    ):
        pending.append({
            "money_id": j["money_id"], "date": j["date"], "place": j["place"], "name": j["name"], "amount": j["amount"],
            "now": _genre_text(genres, None, (j["category_name"], j["genre_label"])),
            "suggested": _genre_text(genres, j["genre_id"]) if j["genre_id"] is not None else None,
            "confidence": j["confidence"], "reason": j["reason"], "state": j["state"], "at": j["at"],
        })
    return {"runs": runs, "changes": changes, "pending": pending}


def build_payload(conn: sqlite3.Connection, start: str,
                  order: list[tuple[str, str]] | None = None) -> dict[str, Any]:
    """HTML に埋め込むデータを作る。order を省くと、並びのファイル（rules/order.yaml）を読む。"""
    if order is None:
        order = load_order()
    rows, excluded = build_rows(conn, start)
    months = sorted({r[0] for r in rows})
    last_sync = conn.execute("SELECT MAX(finished_at) FROM runs WHERE kind = 'sync' AND status = 'ok'").fetchone()[0]
    return {
        "version": __version__,
        "generated_at": datetime.now().isoformat(timespec="minutes"),
        "last_sync": last_sync,
        "months": months,
        "categories": category_order(conn, rows, order),
        "genres": genre_order(conn, rows, order),
        "rows": rows,
        "excluded": excluded,
        "log": build_log(conn),
    }


def _json_for_script(data: Any) -> str:
    """<script> の中に安全に埋め込める JSON にする。"""
    return json.dumps(data, ensure_ascii=False).replace("</", "<\\/").replace("<!--", "<\\!--")


def render_html(payload: dict[str, Any], plotly_js: str | None = None) -> str:
    """テンプレートにデータとグラフの部品を入れて、HTML を返す。"""
    if plotly_js is None:
        from plotly.offline import get_plotlyjs

        plotly_js = get_plotlyjs()
    template = TEMPLATE_PATH.read_text(encoding="utf-8")
    return (
        template.replace("/*__PLOTLY_JS__*/", plotly_js.replace("</script", "<\\/script"))
        .replace("/*__DATA__*/null", _json_for_script(payload))
    )


def write_report(conn: sqlite3.Connection, start: str, out_path: Path) -> Path:
    """レポートを作って書き出し、その場所を返す。"""
    html = render_html(build_payload(conn, start))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html, encoding="utf-8", newline="\n")
    return out_path
