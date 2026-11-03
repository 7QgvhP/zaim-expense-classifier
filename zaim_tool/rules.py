"""分類のルール（rules/rules.yaml）の読み込みと、明細への当てはめ。

ルールの形:
  - id: r001                       # ルールの名前（重複しないこと）
    match: { field: store, contains: "セブン-イレブン" }
    category: 食費                 # Zaim のカテゴリ名
    subcategory: コンビニ          # Zaim のジャンル名
    priority: 10                   # 小さいほど先に当てはめる（省略時は 100。同じなら書いた順）

match には、条件を1つ（辞書）か、複数（リスト。すべてに一致したときだけ当てはまる）を書く。
- field: store（お店）/ item（品目）/ memo（メモ）/ account（支払元の口座）/ amount（金額）
- 文字の条件: contains（含む）/ equals（等しい）/ regex（正規表現）。全角・半角、大文字・小文字の違いは無視する
- 金額の条件: min（以上）/ max（以下）
"""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from zaim_tool.config import ROOT_DIR

RULES_DIR = ROOT_DIR / "rules"
RULES_PATH = RULES_DIR / "rules.yaml"
GUIDELINES_PATH = RULES_DIR / "guidelines.md"
DRAFT_PATH = RULES_DIR / "rules.draft.yaml"
DEFAULT_PRIORITY = 100

# ルールの field と、DB の money の列の対応
FIELD_COLUMNS = {
    "store": "place",
    "item": "name",
    "memo": "comment",
    "account": "from_account",
    "amount": "amount",
}
TEXT_OPS = ("contains", "equals", "regex")
NUMBER_OPS = ("min", "max")


class RuleError(Exception):
    """ルールのファイルに誤りがあるときの例外。"""


def normalize(text: Any) -> str:
    """比べる前の文字の整え（全角・半角をそろえ、大文字・小文字を区別しない）。"""
    return unicodedata.normalize("NFKC", str(text or "")).casefold().strip()


@dataclass
class Condition:
    field: str
    op: str
    value: Any
    pattern: re.Pattern | None = None

    def test(self, row: dict[str, Any]) -> bool:
        raw = row.get(FIELD_COLUMNS[self.field])
        if self.op in NUMBER_OPS:
            if raw is None:
                return False
            return raw >= self.value if self.op == "min" else raw <= self.value
        text = normalize(raw)
        if self.op == "contains":
            return normalize(self.value) in text
        if self.op == "equals":
            return text == normalize(self.value)
        return bool(self.pattern and self.pattern.search(text))


@dataclass
class Rule:
    id: str
    category: str
    subcategory: str
    conditions: list[Condition]
    priority: int = DEFAULT_PRIORITY
    order: int = 0
    genre_id: int | None = None
    hits: int = field(default=0, compare=False)

    def matches(self, row: dict[str, Any]) -> bool:
        return all(c.test(row) for c in self.conditions)


def _parse_condition(rule_id: str, raw: Any) -> list[Condition]:
    if not isinstance(raw, dict):
        raise RuleError(f"{rule_id}: match の条件は「field: ...」の形で書いてください")
    fld = raw.get("field")
    if fld not in FIELD_COLUMNS:
        raise RuleError(f"{rule_id}: field は {', '.join(FIELD_COLUMNS)} のどれかにしてください（{fld!r}）")
    ops = [k for k in raw if k != "field"]
    if not ops:
        raise RuleError(f"{rule_id}: 条件（contains / equals / regex / min / max）がありません")
    out = []
    for op in ops:
        value = raw[op]
        if fld == "amount":
            if op not in NUMBER_OPS or not isinstance(value, (int, float)):
                raise RuleError(f"{rule_id}: 金額（amount）の条件は min / max と数字で書いてください")
            out.append(Condition(fld, op, value))
            continue
        if op not in TEXT_OPS or not isinstance(value, str) or not value:
            raise RuleError(f"{rule_id}: 文字の条件は contains / equals / regex と文字で書いてください（{op}）")
        pattern = None
        if op == "regex":
            try:
                pattern = re.compile(normalize(value))
            except re.error as e:
                raise RuleError(f"{rule_id}: 正規表現の誤り（{e}）") from None
        out.append(Condition(fld, op, value, pattern))
    return out


def parse_rules(data: Any) -> list[Rule]:
    """YAML から読んだ値を、ルールのリストにする（当てはめる順に並べる）。"""
    if data is None:
        return []
    if not isinstance(data, list):
        raise RuleError("rules.yaml は、ルールのリスト（「- id: ...」の並び）にしてください")
    rules: list[Rule] = []
    seen: set[str] = set()
    for n, raw in enumerate(data):
        if not isinstance(raw, dict):
            raise RuleError(f"{n + 1} 番目のルールの形が違います")
        rule_id = str(raw.get("id") or "").strip()
        if not rule_id:
            raise RuleError(f"{n + 1} 番目のルールに id がありません")
        if rule_id in seen:
            raise RuleError(f"{rule_id}: id が重複しています")
        seen.add(rule_id)
        for key in ("category", "subcategory", "match"):
            if not raw.get(key):
                raise RuleError(f"{rule_id}: {key} がありません")
        match = raw["match"]
        conds = [c for m in (match if isinstance(match, list) else [match]) for c in _parse_condition(rule_id, m)]
        priority = raw.get("priority", DEFAULT_PRIORITY)
        if not isinstance(priority, int):
            raise RuleError(f"{rule_id}: priority は整数にしてください")
        rules.append(Rule(rule_id, str(raw["category"]), str(raw["subcategory"]), conds, priority, n))
    return sorted(rules, key=lambda r: (r.priority, r.order))


def load_rules(path: Path = RULES_PATH) -> list[Rule]:
    """ルールのファイルを読む。無ければ空のリスト。"""
    if not path.exists():
        return []
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise RuleError(f"{path.name} を読めませんでした（YAML の書き方の誤り）: {e}") from None
    return parse_rules(data)


def genre_lookup(conn: sqlite3.Connection) -> dict[tuple[str, str], int]:
    """(カテゴリ名, ジャンル名) → ジャンルID（支出のジャンルだけ）。"""
    return {
        (r["category"], r["label"]): r["id"]
        for r in conn.execute(
            "SELECT g.id, g.label, c.name AS category FROM genres g"
            " JOIN categories c ON c.id = g.category_id WHERE c.mode = 'payment'"
        )
    }


def resolve_genres(rules: list[Rule], conn: sqlite3.Connection) -> list[str]:
    """ルールのカテゴリ・ジャンルを、Zaim のジャンルID に対応づける。見つからないものの説明を返す。"""
    lookup = genre_lookup(conn)
    problems = []
    for r in rules:
        r.genre_id = lookup.get((r.category, r.subcategory))
        if r.genre_id is None:
            problems.append(f"{r.id}: 「{r.category} / {r.subcategory}」は Zaim のジャンルにありません")
    return problems


def first_match(rules: list[Rule], row: dict[str, Any]) -> Rule | None:
    """最初に当てはまるルール（ジャンルID が決まっているものだけ）を返す。"""
    for r in rules:
        if r.genre_id is not None and r.matches(row):
            return r
    return None
