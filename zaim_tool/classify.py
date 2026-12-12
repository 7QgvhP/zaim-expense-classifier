"""明細の分類（classify コマンドの本体）と、ルールの下書きづくり。

流れ（仕様 4.1）:
  1. ルール（rules.yaml）で判定する
  2. ルールで決まらなかった明細を、Claude で判定する（段階 3b）
  3. 自信度がしきい値未満のものは「確認待ち」にする（Zaim には書き込まない）
dry-run（書き込まずに結果を出す）はここで行う。Zaim への書き込みと取り消し（undo）は apply.py で行う。

対象:
- weekly: ジャンルが「未分類」と「その他 / その他」の支出（各カテゴリの「その他」は、選んで付けたものとして変えない）
- full: すべての支出（手動の全件チェック用）。ただし、今のジャンルが「優先する内訳」（交際・自己投資・仕事）のものは除く
どちらも、削除の印が付いた明細と、品目が複数ある明細は対象にしない。

Claude の判定は judgments に記録し、前提（ルール・方針・判定のしかた・明細）が変わらなければ、
次の実行で使い回す（確認待ちを、ルールの変更か人の修正があるまで判定し直さないため）。
"""

from __future__ import annotations

import csv
import hashlib
import json
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from zaim_tool import ai_judge
from zaim_tool.config import DATA_DIR
from zaim_tool.db import finish_run, now_text, start_run
from zaim_tool.rules import Rule, first_match, genre_lookup, normalize

CLASSIFY_DIR = DATA_DIR / "classify"
# 週次で分類し直すジャンル（まだ分類されていないとみなすもの）
# 「未分類」はカテゴリによらない。「その他」は、カテゴリも「その他」のものだけ
# （「住宅 / その他」などは、利用者が選んで付けたものとして扱う）
UNSORTED_LABEL = "未分類"
CATCHALL_GENRE = ("その他", "その他")
UNSORTED_SQL = "(genre_label = ? OR (category_name = ? AND genre_label = ?))"
UNSORTED_PARAMS = (UNSORTED_LABEL, *CATCHALL_GENRE)
# 品目本来のジャンルより優先するジャンル（分類の方針の「優先する内訳」）。
# お店や品目では決まらず、利用者が選んで付けたものなので、全件チェックでも変えない
PROTECTED_GENRES = (("娯楽", "交際"), ("娯楽", "自己投資"), ("その他", "仕事"))
MODES = ("weekly", "full")
# 結果の CSV で、全件チェックで書き込む明細に印を付ける列と、印として受け付ける値
MARK_COLUMN = "書き込む"
MARK_YES = frozenset({"1", "y", "yes", "o", "○", "◯", "はい"})
# Claude に渡す、同じお店の過去のジャンルの数
HISTORY_TOP = 3

# 下書きのルールを作る条件: そのお店で、同じジャンルが何回以上・何割以上使われているか
DRAFT_MIN_COUNT = 3
DRAFT_MIN_SHARE = 0.8
DRAFT_PRIORITY = 50


@dataclass
class Judgment:
    row: dict[str, Any]
    rule: Rule | None = None
    source: str | None = None      # rule / claude（どちらでも決まっていなければ None）
    genre_id: int | None = None
    confidence: float | None = None
    reason: str = ""
    state: str = "none"            # ok / pending / error / none（未判定）
    reused: bool = False           # 前回の Claude の判定を使い回した

    @property
    def status(self) -> str:
        """change（変える）/ same（今と同じ）/ pending（確認待ち）/ error / no_rule（未判定）。"""
        if self.state == "none":
            return "no_rule"
        if self.state in ("pending", "error"):
            return self.state
        return "same" if self.genre_id == self.row["genre_id"] else "change"


STATUS_TEXT = {
    "change": "変える",
    "same": "今と同じ",
    "pending": "確認待ち（自信度が低い）",
    "error": "判定できなかった",
    "no_rule": "ルールなし（Claude は使っていない）",
}


# ---- 対象とルール ----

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
        sql += f" AND {UNSORTED_SQL}"
        params += list(UNSORTED_PARAMS)
    else:
        for category, label in PROTECTED_GENRES:
            sql += " AND NOT (COALESCE(category_name, '') = ? AND COALESCE(genre_label, '') = ?)"
            params += [category, label]
    return [dict(r) for r in conn.execute(sql + " ORDER BY date, id", params)]


def judge(rules: list[Rule], rows: list[dict[str, Any]]) -> list[Judgment]:
    """ルールで判定する。"""
    out = []
    for row in rows:
        rule = first_match(rules, row)
        if rule is None:
            out.append(Judgment(row))
        else:
            out.append(Judgment(row, rule, "rule", rule.genre_id, None, "", "ok"))
    return out


# ---- Claude での判定 ----

# 判定の前提に含める、明細の項目（これが変われば、人が直したとみなして判定し直す）
BASIS_FIELDS = ("place", "name", "comment", "from_account", "amount", "genre_id")


def basis_of(rules_text: str, guidelines: str, row: dict[str, Any]) -> str:
    """判定の前提。これが同じなら、前回の Claude の判定を使い回す。

    前半はルール・方針・判定のしかたの版、後半は明細の中身から作る。
    """
    setting = hashlib.sha256(
        "\0".join([ai_judge.MODEL, ai_judge.PROMPT_VERSION, rules_text, guidelines]).encode("utf-8")
    ).hexdigest()[:16]
    content = hashlib.sha256(
        json.dumps([row.get(f) for f in BASIS_FIELDS], ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:16]
    return f"{setting}|{content}"


def place_history(conn: sqlite3.Connection) -> dict[str, Counter]:
    """お店（整えた名前）ごとの、過去に使ったジャンルの回数（「未分類」と「その他 / その他」は除く）。"""
    hist: dict[str, Counter] = defaultdict(Counter)
    for r in conn.execute(
        "SELECT place, genre_id FROM money WHERE mode = 'payment' AND deleted_at IS NULL"
        f" AND genre_id IS NOT NULL AND NOT {UNSORTED_SQL}",
        UNSORTED_PARAMS,
    ):
        if r["place"]:
            hist[normalize(r["place"])][r["genre_id"]] += 1
    return hist


def ai_item(key: str, row: dict[str, Any], hist: dict[str, Counter], names: dict[int, str]) -> dict[str, Any]:
    """Claude に渡す1件（日付は渡さない）。"""
    counts = Counter(hist.get(normalize(row["place"]), Counter()))
    if row["genre_id"] in counts:
        counts[row["genre_id"]] -= 1  # その明細自身の分は数えない
    history = [{"genre": names[g], "count": n} for g, n in counts.most_common(HISTORY_TOP) if n > 0 and g in names]
    current = f"{row['category_name'] or ''} / {row['genre_label'] or ''}"
    return {
        "key": key, "store": row["place"] or "", "item": row["name"] or "", "memo": row["comment"] or "",
        "account": row["from_account"] or "", "amount": row["amount"], "current": current, "history": history,
    }


def latest_claude(conn: sqlite3.Connection, money_id: int, basis: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM judgments WHERE money_id = ? AND source = 'claude' AND basis = ? AND state != 'error'"
        " ORDER BY id DESC LIMIT 1",
        (money_id, basis),
    ).fetchone()


def apply_ai(
    conn: sqlite3.Connection,
    run_id: int,
    judgments: list[Judgment],
    judge_ai: ai_judge.ClaudeJudge | None,
    rules_text: str,
    guidelines: str,
    rejudge: bool,
    confirm: Callable[[int, float], bool],
    log: Callable[[str], None] = print,
) -> dict[str, Any]:
    """ルールで決まらなかった明細を、Claude で判定する（使い回せる判定は使い回す）。"""
    todo: list[tuple[Judgment, str]] = []
    reused = 0
    for j in judgments:
        if j.source is not None:
            continue
        basis = basis_of(rules_text, guidelines, j.row)
        prev = None if rejudge else latest_claude(conn, j.row["id"], basis)
        if prev is not None:
            j.source, j.genre_id, j.confidence, j.reason, j.state, j.reused = (
                "claude", prev["genre_id"], prev["confidence"], prev["reason"], prev["state"], True)
            reused += 1
        else:
            todo.append((j, basis))
    info: dict[str, Any] = {"reused": reused, "asked": 0, "skipped": False}
    if not todo or judge_ai is None:
        info["skipped"] = bool(todo)
        return info

    names = {g.id: g.key for g in judge_ai.genres}
    hist = place_history(conn)
    items = [ai_item(f"m{n}", j.row, hist, names) for n, (j, _) in enumerate(todo)]
    estimate = judge_ai.estimate_jpy(items)
    info["estimate_jpy"] = round(estimate, 2)
    if not confirm(len(items), estimate):
        info["skipped"] = True
        return info

    by_key = {f"m{n}": pair for n, pair in enumerate(todo)}
    size = ai_judge.BATCH_SIZE
    for start in range(0, len(items), size):
        batch = items[start:start + size]
        log(f"Claude で判定しています… {start + len(batch)} / {len(items)} 件")
        results = judge_ai.judge_batch(batch)
        at = now_text()
        for key, res in results.items():
            j, basis = by_key[key]
            state = "error" if res.error else ("ok" if res.confidence >= ai_judge.CONFIDENCE_THRESHOLD else "pending")
            j.source, j.genre_id, j.confidence, j.state = "claude", res.genre_id, res.confidence, state
            j.reason = res.error or res.reason
            conn.execute(
                "INSERT INTO judgments (run_id, money_id, source, genre_id, confidence, reason, state, basis, at)"
                " VALUES (?, ?, 'claude', ?, ?, ?, ?, ?, ?)",
                (run_id, j.row["id"], res.genre_id, res.confidence, j.reason, state, basis, at),
            )
        conn.commit()  # まとまりごとに確定する（途中で止まっても、判定した分の費用を無駄にしない）
        info["asked"] += len(batch)
    return info


# ---- 結果のまとめ ----

def summarize(judgments: list[Judgment]) -> dict[str, Any]:
    status = Counter(j.status for j in judgments)
    by_rule: dict[str, Counter] = defaultdict(Counter)
    claude: Counter = Counter()
    for j in judgments:
        if j.rule is not None:
            by_rule[j.rule.id][j.status] += 1
        if j.source == "claude":
            claude[j.status] += 1
    return {
        "targets": len(judgments),
        **{k: status[k] for k in STATUS_TEXT},
        "by_rule": {k: dict(v) for k, v in sorted(by_rule.items())},
        "claude": dict(claude),
    }


def write_review_csv(judgments: list[Judgment], names: dict[int, tuple[str, str]], path: Path) -> Path:
    """判定の結果を、確かめるための CSV にする（Excel で開けるよう BOM 付き）。家計のデータを含む。

    先頭の「書き込む」の列は空にしておき、全件チェックで書き込む明細に、利用者が印を付ける（フェーズ5）。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow([MARK_COLUMN, "明細ID", "日付", "金額", "お店", "品目", "メモ", "口座", "今のカテゴリ", "今のジャンル",
                    "判定", "判定方法", "ルール", "新しいカテゴリ", "新しいジャンル", "自信度", "理由"])
        for j in judgments:
            r = j.row
            category, label = names.get(j.genre_id, ("", "")) if j.genre_id is not None else ("", "")
            method = {"rule": "ルール", "claude": "Claude（前回の判定）" if j.reused else "Claude"}.get(j.source or "", "")
            w.writerow([
                "", r["id"], r["date"], r["amount"], r["place"] or "", r["name"] or "", r["comment"] or "",
                r["from_account"] or "", r["category_name"] or "", r["genre_label"] or "",
                STATUS_TEXT[j.status], method, j.rule.id if j.rule else "", category, label,
                "" if j.confidence is None else f"{j.confidence:.2f}", j.reason,
            ])
    return path


@dataclass
class MarkedRow:
    """結果の CSV で、利用者が「書き込む」に印を付けた行。"""

    money_id: int
    now: tuple[str, str]     # 試しのときの（カテゴリ, ジャンル）
    new: tuple[str, str]     # 書き込む（カテゴリ, ジャンル）


def _read_csv_text(path: Path) -> str:
    """CSV を読む。Excel で保存し直すと Shift_JIS になることがあるので、それも受け付ける。"""
    data = path.read_bytes()
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp932")


def read_marked_csv(path: Path) -> list[MarkedRow]:
    """結果の CSV から、「書き込む」に印を付けた行を読む。

    印は MARK_YES のどれか。空の行は書き込まない。それ以外の値や、「変える」以外の行への印は、
    書き間違いの可能性があるので ValueError にする（どの行かを示す）。
    """
    reader = csv.DictReader(_read_csv_text(path).splitlines())
    need = (MARK_COLUMN, "明細ID", "今のカテゴリ", "今のジャンル", "判定", "新しいカテゴリ", "新しいジャンル")
    missing = [c for c in need if c not in (reader.fieldnames or [])]
    if missing:
        raise ValueError(f"CSV に {'・'.join(missing)} の列がありません（classify --dry-run で作った CSV を使ってください）")
    out: list[MarkedRow] = []
    problems: list[str] = []
    seen: set[int] = set()
    for line, r in enumerate(reader, start=2):
        mark = (r[MARK_COLUMN] or "").strip()
        if not mark:
            continue
        if mark.lower() not in MARK_YES:
            problems.append(f"{line} 行目: 「書き込む」の値「{mark}」が分かりません（{' / '.join(sorted(MARK_YES))} のどれかにしてください）")
            continue
        if (r["判定"] or "").strip() != STATUS_TEXT["change"]:
            problems.append(f"{line} 行目: 判定が「{STATUS_TEXT['change']}」ではない行に印が付いています")
            continue
        try:
            money_id = int((r["明細ID"] or "").strip())
        except ValueError:
            problems.append(f"{line} 行目: 明細ID が数字ではありません")
            continue
        if money_id in seen:
            problems.append(f"{line} 行目: 明細ID {money_id} が2回出てきます")
            continue
        seen.add(money_id)
        out.append(MarkedRow(money_id, (r["今のカテゴリ"].strip(), r["今のジャンル"].strip()),
                             (r["新しいカテゴリ"].strip(), r["新しいジャンル"].strip())))
    if problems:
        raise ValueError("CSV の印に問題があります。直してから、もう一度実行してください。\n" + "\n".join(problems))
    return out


def pick_marked(
    judgments: list[Judgment], marked: list[MarkedRow], names: dict[int, tuple[str, str]],
) -> tuple[list[Judgment], list[tuple[int, str]]]:
    """印を付けた明細のうち、今も同じ判定のものを返す。戻り値は (書き込む判定, 飛ばした明細と理由)。

    CSV を作ってから書き込むまでに、同期やルールの変更で状況が変わっていたら、書き込まない。
    """
    by_id = {j.row["id"]: j for j in judgments}
    picked: list[Judgment] = []
    skipped: list[tuple[int, str]] = []
    for m in marked:
        j = by_id.get(m.money_id)
        if j is None:
            skipped.append((m.money_id, "全件チェックの対象ではありません（削除された・品目が複数になった・優先する内訳に直したなど）"))
            continue
        now = (j.row["category_name"] or "", j.row["genre_label"] or "")
        if now != m.now:
            skipped.append((m.money_id, f"CSV を作ったあとに、ジャンルが「{' / '.join(now)}」に変わっていました"))
            continue
        if j.status != "change":
            skipped.append((m.money_id, "今の判定では「変える」になりません（ルールや方針が変わった可能性があります）。"
                                        "--dry-run で試し直してください"))
            continue
        if names.get(j.genre_id) != m.new:
            skipped.append((m.money_id, "今の判定のジャンルが、CSV の新しいジャンルと違います。--dry-run で試し直してください"))
            continue
        picked.append(j)
    return picked, skipped


def month_cost_jpy(conn: sqlite3.Connection, month: str) -> float:
    """その月（YYYY-MM）の分類で、Claude に使った費用の合計（円）。"""
    total = 0.0
    for r in conn.execute("SELECT summary FROM runs WHERE kind = 'classify' AND started_at LIKE ?", (f"{month}%",)):
        try:
            total += float((json.loads(r["summary"] or "{}").get("usage") or {}).get("cost_jpy") or 0)
        except (ValueError, AttributeError):
            continue
    return total


def decide(
    conn: sqlite3.Connection,
    run_id: int,
    rules: list[Rule],
    mode: str,
    start: str,
    judge_ai: ai_judge.ClaudeJudge | None = None,
    rules_text: str = "",
    guidelines: str = "",
    rejudge: bool = False,
    confirm: Callable[[int, float], bool] = lambda n, yen: True,
    log: Callable[[str], None] = print,
) -> tuple[list[Judgment], dict[str, Any]]:
    """対象を選び、ルールと Claude で判定する。戻り値は (判定, 結果の要約)。"""
    judgments = judge(rules, select_targets(conn, mode, start))
    ai_info = apply_ai(conn, run_id, judgments, judge_ai, rules_text, guidelines, rejudge, confirm, log)
    summary = summarize(judgments)
    summary["ai"] = ai_info
    if judge_ai is not None:
        summary["usage"] = judge_ai.usage.to_dict()
    return judgments, summary


def save_review(conn: sqlite3.Connection, judgments: list[Judgment], mode: str, kind: str) -> Path:
    """判定の結果の CSV を data/classify/ に書く。kind は dryrun / apply。"""
    names = {gid: key for key, gid in genre_lookup(conn).items()}
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return write_review_csv(judgments, names, CLASSIFY_DIR / f"{stamp}_{mode}_{kind}.csv")


def error_summary(e: BaseException, judge_ai: ai_judge.ClaudeJudge | None) -> dict[str, Any]:
    """失敗した実行の、履歴に残す要約（使った費用は、失敗しても記録する）。"""
    partial: dict[str, Any] = {"error": type(e).__name__}
    if judge_ai is not None:
        partial["usage"] = judge_ai.usage.to_dict()
    return partial


def run_dry(
    conn: sqlite3.Connection,
    rules: list[Rule],
    mode: str,
    start: str,
    judge_ai: ai_judge.ClaudeJudge | None = None,
    rules_text: str = "",
    guidelines: str = "",
    rejudge: bool = False,
    confirm: Callable[[int, float], bool] = lambda n, yen: True,
    log: Callable[[str], None] = print,
) -> tuple[dict[str, Any], Path, int]:
    """dry-run: 判定して、結果の CSV を書く。Zaim には何も書き込まない。

    judge_ai が None なら、ルールだけで判定する（Claude は使わない）。
    """
    run_id = start_run(conn, "classify", f"{mode}-dryrun")
    try:
        judgments, summary = decide(conn, run_id, rules, mode, start, judge_ai, rules_text, guidelines,
                                    rejudge, confirm, log)
        path = save_review(conn, judgments, mode, "dryrun")
    except BaseException as e:
        finish_run(conn, run_id, "error", error_summary(e, judge_ai))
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
    すでにあるルールで判定できるお店と、「未分類」「その他 / その他」のジャンルは除く。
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
    candidates = []
    for store, genres in stores.items():
        total = sum(genres.values())
        gid, n = genres.most_common(1)[0]
        category, label = names[gid]
        if n < DRAFT_MIN_COUNT or n / total < DRAFT_MIN_SHARE or label == UNSORTED_LABEL or (category, label) == CATCHALL_GENRE:
            continue
        if first_match(existing, {"place": store}) is not None:
            continue
        candidates.append((total, store, category, label, n))
    count = 0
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
