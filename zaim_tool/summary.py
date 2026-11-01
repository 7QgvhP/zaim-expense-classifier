"""フェーズ0の検証用に、取得した明細を集計する。"""

from __future__ import annotations

from collections import Counter
from typing import Any, Iterable


def _account_of(item: dict[str, Any]) -> int:
    """明細の口座IDを返す（支出は出金元、収入は入金先。0 は口座の指定なし）。"""
    if item.get("mode") == "income":
        return int(item.get("to_account_id") or 0)
    return int(item.get("from_account_id") or 0)


def summarize_money(
    items: Iterable[dict[str, Any]], accounts: Iterable[dict[str, Any]]
) -> dict[str, Any]:
    """明細を、種別・口座ごとの件数と、日付の範囲にまとめる。"""
    items = list(items)
    account_names = {int(a["id"]): a.get("name", "") for a in accounts}
    account_names.setdefault(0, "（口座の指定なし）")

    by_mode = Counter(i.get("mode", "?") for i in items)
    by_account = Counter(
        account_names.get(_account_of(i), f"不明な口座 (id={_account_of(i)})") for i in items
    )
    dates = sorted(i["date"] for i in items if i.get("date"))
    fields_seen = sorted({k for i in items for k in i.keys()})

    return {
        "total": len(items),
        "by_mode": dict(by_mode),
        "by_account": dict(by_account.most_common()),
        "date_from": dates[0] if dates else None,
        "date_to": dates[-1] if dates else None,
        "fields_seen": fields_seen,
    }
