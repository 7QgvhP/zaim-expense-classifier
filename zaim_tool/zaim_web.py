"""Zaim の Web 画面が裏でやり取りするデータを読む・比べるための部品。

フェーズ0の調査で分かったこと:
- 明細一覧: GET /money/details?month=YYYYMM（JSON。items に明細ID 付きの明細が入る）
- 一覧の画面（/money）のスクリプトに、Genres（ジャンル）・Accounts（口座）・Places（お店の履歴）が埋め込まれている
- 編集画面: GET /money/<明細ID>/edit（HTML。スクリプトに Receipt（明細の元の値）が埋め込まれている）
- 保存: 編集画面のフォームから POST /receipts/<ID>（_method=PUT。認証の値は x-csrf-token ヘッダーで送る）

ジャンルの書き換えは、画面の操作で行う（一覧から編集画面を開き、品目のジャンルを選び、保存ボタンを押す）。
認証の値や、ジャンル以外の項目は、Zaim の画面がそのまま送るので、自分では組み立てない（フェーズ0で確認した方法）。
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import date
from typing import Any

from playwright.sync_api import Locator, Page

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


# ---- 画面の操作（ジャンルの書き換え） ----

# 一覧（SearchResult の list）は、見えている行だけを画面に置く作り（仮想スクロール）なので、
# 目的の行が出てくるまで少しずつスクロールする。
# スクロールするのは list そのものではなく、その中の、中身が枠より高い要素（見出しの行の下にある、行を入れる枠）。
# 見つからなければ、ページ全体をスクロールする
_SCROLL_JS = """() => {
  const list = document.querySelector('[class*="SearchResult-module__list"]');
  if (list) {
    const boxes = [list, ...list.querySelectorAll('*')].filter(el => {
      const y = getComputedStyle(el).overflowY;
      return (y === 'auto' || y === 'scroll') && el.scrollHeight > el.clientHeight + 1;
    });
    for (const el of boxes) {
      const before = el.scrollTop;
      el.scrollTop = before + Math.max(el.clientHeight * 0.8, 100);
      if (el.scrollTop !== before) return true;
    }
  }
  const before = window.scrollY;
  window.scrollBy(0, Math.max(window.innerHeight * 0.8, 100));
  return window.scrollY !== before;
}"""
# 行を探すときに、スクロールする回数の上限（1か月の明細が数百件でも足りる回数）
FIND_ROW_MAX_SCROLLS = 200


def find_row(page: Page, money_id: int) -> Locator | None:
    """一覧の画面で、その明細の行（編集画面を開く要素）を、スクロールしながら探す。見つからなければ None。"""
    row = page.locator(f'[data-url*="/money/{money_id}/edit"]')
    for _ in range(FIND_ROW_MAX_SCROLLS):
        if row.count() > 0:
            row.first.scroll_into_view_if_needed()
            return row.first
        if not page.evaluate(_SCROLL_JS):
            break  # いちばん下まで来た
        page.wait_for_timeout(200)
    return row.first if row.count() > 0 else None


def open_edit_modal(page: Page, money_id: int, month: str, on_missing: Callable[[], None] | None = None) -> None:
    """一覧の画面から、その明細の編集画面（モーダル）を開く。

    一覧の中に明細が見つからないときは、on_missing があれば呼び（利用者に手で開いてもらう）、無ければ例外にする。
    """
    seen: list[str] = []
    handler = lambda r: seen.append(r.url) if f"/money/{money_id}/edit" in r.url else None
    page.on("response", handler)
    try:
        page.goto(f"{MONEY_URL}?month={month}")
        page.wait_for_load_state("networkidle")
        row = find_row(page, money_id)
        if row is not None:
            row.click()
        elif on_missing is not None:
            on_missing()
        else:
            raise ZaimWebError(f"明細 {money_id} が、{month} の一覧の中に見つかりませんでした")
        page.locator("#edit-receipt-form").wait_for(state="visible", timeout=15000)
        page.wait_for_timeout(1000)
        if not seen:
            raise ZaimWebError(f"開いた編集画面が、明細 {money_id} のものか確かめられませんでした")
    finally:
        page.remove_listener("response", handler)


# ジャンルの選択肢は、カテゴリの見出し（class の無い li）のあとに、そのカテゴリのジャンル（uiSubMenuItem の li）が
# 並ぶ、1段の一覧になっている。見出しをたどって、指定のカテゴリの中の、名前がちょうど一致するジャンルに印を付ける。
# （ジャンルの名前の文字で絞ると、「その他」のように、カテゴリ名がジャンル名に含まれるときに絞れない）
_MARK_GENRE_JS = """([root, label, category]) => {
  const menu = root.querySelector('ul[class*="ComboBox-module__uiMenu"]');
  if (!menu) return -1;
  let current = null, found = 0;
  for (const li of menu.children) {
    li.removeAttribute('data-zaim-tool-target');
    if (!(li.className || '').toString().includes('uiSubMenuItem')) {
      current = (li.textContent || '').trim();
      continue;
    }
    const el = li.querySelector('[class*="ComboBox-module__label"]');
    const name = el ? (el.textContent || '').trim() : '';
    if (name === label && (!category || current === category)) {
      li.setAttribute('data-zaim-tool-target', '1');
      found += 1;
    }
  }
  return found;
}"""


def select_genre(page: Page, label: str, category_name: str) -> None:
    """編集画面の1つ目の品目のジャンルの選択欄で、指定のカテゴリの、指定のジャンルを選ぶ。"""
    field = page.locator('#edit-receipt-form [class*="ItemForm-module__select"]').first
    box = field.locator("input").first
    box.click()
    found = field.evaluate("(root, args) => (" + _MARK_GENRE_JS + ")([root, ...args])", [label, category_name])
    if found != 1:
        page.keyboard.press("Escape")
        raise ZaimWebError(f"ジャンル「{category_name} / {label}」の選択肢を1つに絞れませんでした（候補 {max(found, 0)} 件）")
    field.locator('li[data-zaim-tool-target="1"]').click()
    page.wait_for_timeout(500)
    if label not in box.input_value():
        raise ZaimWebError("ジャンルを選んだ後の表示が、選んだジャンルと一致しませんでした")


def save_form(page: Page) -> int:
    """編集画面の保存ボタンを押し、保存の通信の結果（HTTP の状態）を返す。"""
    with page.expect_response(
        lambda r: "/receipts/" in r.url and r.request.method == "POST", timeout=20000
    ) as info:
        page.locator('#edit-receipt-form input[type="submit"]').click()
    return info.value.status


class BrowserClient:
    """ログイン済みのブラウザの画面から、明細と一覧を取得し、ジャンルを書き換える。"""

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

    def change_genre(self, money_id: int, month: str, label: str, category_name: str) -> None:
        """画面の操作で、明細の（1つ目の品目の）ジャンルを書き換えて保存する。"""
        open_edit_modal(self.page, money_id, month)
        select_genre(self.page, label, category_name)
        status = save_form(self.page)
        if status != 200:
            raise ZaimWebError(f"明細 {money_id} の保存に失敗しました（HTTP {status}）")
