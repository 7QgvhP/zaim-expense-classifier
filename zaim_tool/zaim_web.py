"""Zaim の Web 画面が裏でやり取りするデータを読む・比べるための部品。

フェーズ0の調査で分かったこと:
- 明細一覧: GET /money/details?month=YYYYMM（JSON。items に明細ID 付きの明細が入る）
- 一覧の画面（/money）のスクリプトに、Genres（ジャンル）・Accounts（口座）・Places（お店の履歴）が埋め込まれている
- 編集画面: GET /money/<明細ID>/edit（HTML。スクリプトに Receipt（明細の元の値）が埋め込まれている）
- 保存: 編集画面のフォームから POST /receipts/<ID>（_method=PUT。認証の値は x-csrf-token ヘッダーで送る）
"""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Any

from playwright.sync_api import Page

MONEY_URL = "https://zaim.net/money"
DETAILS_URL = "https://zaim.net/money/details"

# Receipt のうち、カテゴリの変更で変わってはいけない項目
RECEIPT_FIELDS = ("id", "from_account_id", "date", "place", "calc_flag")
ITEM_FIELDS = ("id", "name", "amount", "comment")


def find_js_value(html: str, name: str) -> Any | None:
    """HTML のスクリプトの中の「name = {…}」「name: […]」の値を、JSON として読んで返す。"""
    decoder = json.JSONDecoder()
    for m in re.finditer(rf"(?<![\w$.]){re.escape(name)}\s*[=:]\s*(?=[\[{{])", html):
        try:
            value, _ = decoder.raw_decode(html, m.end())
        except ValueError:
            continue
        return value
    return None


def month_key(d: date) -> str:
    """明細一覧の取得に使う月の値（YYYYMM）を返す。"""
    return f"{d.year:04d}{d.month:02d}"


def previous_month(d: date) -> date:
    """前の月の1日を返す。"""
    return date(d.year - 1, 12, 1) if d.month == 1 else date(d.year, d.month - 1, 1)


def pick_candidates(items: list[dict]) -> list[dict]:
    """書き換えの試験に使える明細（支出で、品目が1つのもの）を、新しい順に返す。"""
    found = [
        i for i in items
        if i.get("mode") == "payment" and not i.get("child_ids") and i.get("id")
    ]
    return sorted(found, key=lambda i: str(i.get("parsed_date", "")), reverse=True)


def choose_other_genre(genres: list[dict], current_id: int) -> dict | None:
    """今のジャンルとは別のジャンルを選ぶ（同じカテゴリの中を優先する）。"""
    current = next((g for g in genres if g.get("id") == current_id), None)
    others = [g for g in genres if g.get("id") != current_id]
    if current is not None:
        same = [g for g in others if g.get("category_id") == current.get("category_id")]
        if same:
            return same[0]
    return others[0] if others else None


def receipt_genre_ids(receipt: dict) -> list[int]:
    """明細の各品目のジャンルID を返す。"""
    return [item.get("genre_id") for item in receipt.get("items", [])]


def compare_receipts(before: dict, after: dict) -> list[str]:
    """ジャンル以外で、変わってしまった項目の名前を返す（値は返さない）。"""
    changed = [f for f in RECEIPT_FIELDS if before.get(f) != after.get(f)]
    b_items, a_items = before.get("items", []), after.get("items", [])
    if len(b_items) != len(a_items):
        return changed + ["items の件数"]
    for n, (b, a) in enumerate(zip(b_items, a_items)):
        changed += [f"items[{n}].{f}" for f in ITEM_FIELDS if b.get(f) != a.get(f)]
    return changed


# ---- ブラウザでの取得（Zaim の画面の中から、画面自身と同じように fetch で呼ぶ） ----

class ZaimWebError(Exception):
    """Zaim の画面から、想定した形のデータを取れなかったときの例外。"""


_FETCH_JS = """async ([url, headers]) => {
  const r = await fetch(url, {headers, credentials: 'same-origin'});
  return [r.status, await r.text()];
}"""


def page_fetch(page: Page, url: str, headers: dict[str, str] | None = None) -> tuple[int, str]:
    """Zaim の画面の中から GET し、(HTTP の状態, 本文) を返す。"""
    page.wait_for_load_state("networkidle")  # 画面の移動中は呼べないため
    status, text = page.evaluate(_FETCH_JS, [url, headers or {}])
    return status, text


# 一覧の画面（/money）に埋め込まれた一覧の名前と、DB 側の名前
MASTER_NAMES = {
    "Genres": "genres",
    "PaymentCategories": "payment_categories",
    "IncomeCategories": "income_categories",
    "Accounts": "accounts",
    "Places": "places",
}


def parse_masters(html: str) -> dict[str, Any]:
    """一覧の画面の HTML から、ジャンル・カテゴリ・口座・お店の履歴を取り出す。"""
    masters = {key: find_js_value(html, name) for name, key in MASTER_NAMES.items()}
    if not isinstance(masters["genres"], list) or not masters["genres"]:
        raise ZaimWebError("一覧の画面に、ジャンルの一覧が見つかりませんでした（画面の作りが変わった可能性）")
    return {k: v if isinstance(v, list) else [] for k, v in masters.items()}


class BrowserClient:
    """ログイン済みのブラウザの画面から、明細と一覧を取得する。"""

    def __init__(self, page: Page):
        self.page = page
        if not page.url.startswith(MONEY_URL):
            page.goto(MONEY_URL)

    def fetch_masters(self) -> dict[str, Any]:
        status, html = page_fetch(self.page, MONEY_URL)
        if status != 200:
            raise ZaimWebError(f"一覧の画面を取得できませんでした（{status}）")
        return parse_masters(html)

    def fetch_receipt(self, money_id: int) -> dict:
        """編集画面に埋め込まれた明細（品目ごとのジャンルと金額を含む）を返す。"""
        csrf = self.page.locator('meta[name="csrf-token"]').first.get_attribute("content") or ""
        status, html = page_fetch(
            self.page,
            f"https://zaim.net/money/{money_id}/edit",
            {"X-Requested-With": "XMLHttpRequest", "X-CSRF-Token": csrf},
        )
        if status != 200:
            raise ZaimWebError(f"明細 {money_id} の編集画面を取得できませんでした（{status}）")
        receipt = find_js_value(html, "Receipt")
        if not isinstance(receipt, dict):
            raise ZaimWebError(f"明細 {money_id} の編集画面に、明細のデータが見つかりませんでした")
        return receipt

    def fetch_month(self, month: str) -> list[dict]:
        status, text = page_fetch(self.page, f"{DETAILS_URL}?month={month}")
        if status != 200:
            raise ZaimWebError(f"{month} の明細を取得できませんでした（{status}）")
        try:
            data = json.loads(text)
        except ValueError:
            raise ZaimWebError(f"{month} の明細の形が想定と違いました（ログインが切れた可能性）") from None
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise ZaimWebError(f"{month} の明細の形が想定と違いました")
        return items
