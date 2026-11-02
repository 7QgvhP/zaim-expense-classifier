"""Zaim から書き出した CSV の中身を調べる（フェーズ0の検証用）。

列の名前は Zaim の画面の表記に合わせて推測する。見つからない列は「なし」と報告する。
"""

from __future__ import annotations

import csv
import io
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any

# 役割ごとの、列の名前の候補（先に見つかったものを使う）
COLUMN_CANDIDATES = {
    "date": ("日付", "date"),
    "mode": ("方法", "種別", "mode"),
    "category": ("カテゴリ", "category"),
    "genre": ("カテゴリの内訳", "ジャンル", "genre"),
    "from_account": ("支払元", "出金元", "from_account"),
    "to_account": ("入金先", "to_account"),
    "id": ("ID", "id", "明細ID"),
}
# 文字コードの候補（Zaim の CSV が Shift_JIS の可能性もあるため）
ENCODINGS = ("utf-8-sig", "cp932")


def decode_bytes(raw: bytes) -> tuple[str, str]:
    """バイト列を文字列にし、(本文, 文字コード) を返す。"""
    for enc in ENCODINGS:
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    raise ValueError(f"文字コードを判定できませんでした（試したもの: {', '.join(ENCODINGS)}）")


def read_csv_text(path: Path) -> tuple[str, str]:
    """CSV を文字列として読み込み、(本文, 文字コード) を返す。"""
    return decode_bytes(path.read_bytes())


def looks_like_zaim_csv(raw: bytes) -> bool:
    """中身が、家計簿の CSV らしいか（1行目に日付の列があるか）を調べる。

    ファイルらしい応答の中には、広告や計測用のスクリプトなども混じるため、
    URL や種類ではなく、中身で見分ける。
    """
    try:
        text, _ = decode_bytes(raw)
    except ValueError:
        return False
    lines = text.splitlines()
    if not lines:
        return False
    header = next(csv.reader([lines[0]]), [])
    return len(header) >= 3 and find_columns(header)["date"] is not None


def pick_csv(raw: bytes) -> tuple[str, bytes] | None:
    """家計簿の CSV を取り出す。ZIP なら中を探す。見つからなければ None。

    戻り値は (ZIP の中のファイル名。ZIP でなければ空文字, CSV のバイト列)。
    """
    if raw[:2] == b"PK":
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                for name in zf.namelist():
                    if name.lower().endswith(".csv"):
                        member = zf.read(name)
                        if looks_like_zaim_csv(member):
                            return Path(name).name, member
        except zipfile.BadZipFile:
            return None
        return None
    return ("", raw) if looks_like_zaim_csv(raw) else None


def find_columns(header: list[str]) -> dict[str, str | None]:
    """役割ごとに、対応する列の名前を探す。"""
    stripped = [h.strip() for h in header]
    return {
        role: next((c for c in candidates if c in stripped), None)
        for role, candidates in COLUMN_CANDIDATES.items()
    }


def inspect_csv(text: str) -> dict[str, Any]:
    """CSV の本文を集計する。個人データ（店名、メモ、金額）は結果に含めない。"""
    reader = csv.DictReader(io.StringIO(text))
    header = [h.strip() for h in (reader.fieldnames or [])]
    rows = [{(k or "").strip(): (v or "").strip() for k, v in r.items()} for r in reader]
    cols = find_columns(header)

    def count(role: str) -> dict[str, int] | None:
        name = cols[role]
        if name is None:
            return None
        return dict(Counter(r.get(name, "") or "（空）" for r in rows).most_common())

    dates = sorted(r[cols["date"]] for r in rows if cols["date"] and r.get(cols["date"]))
    return {
        "header": header,
        "columns": cols,
        "total": len(rows),
        "date_from": dates[0] if dates else None,
        "date_to": dates[-1] if dates else None,
        "by_mode": count("mode"),
        "by_from_account": count("from_account"),
        "by_to_account": count("to_account"),
        "has_id": cols["id"] is not None,
    }
