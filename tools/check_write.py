"""フェーズ0: 明細のジャンルを、プログラムで変えて、元に戻せるかを確かめる。

方法（推奨案 B）: 一覧の画面から編集画面を開き、品目のジャンルの選択欄を操作して、画面の保存ボタンで送る。
認証の値や、ジャンル以外の項目は、Zaim の画面がそのまま送るので、自分では組み立てない。

流れ:
  1. 今月と前の月の明細から、試験に使う明細（支出で、品目が1つ）を選んでもらう
  2. 変更前の値を data/phase0/write_test/ に保存する
  3. ジャンルを別のものに変えて保存し、ジャンルだけが変わったことを確かめる
  4. 元のジャンルに戻して保存し、すべてが元どおりになったことを確かめる

使い方:
  python -m tools.check_write

画面に出る明細の一覧（日付・金額・ジャンル）は、共有しないでください。
共有してよいのは data/phase0/write_test/report.txt（確認の結果だけ。値は含まない）です。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date, datetime

from playwright.sync_api import Page, sync_playwright

from zaim_tool import browser as zb
from zaim_tool.config import PHASE0_DIR, ConfigError, load_settings
from zaim_tool.zaim_web import (
    DETAILS_URL,
    choose_other_genre,
    compare_receipts,
    find_js_value,
    month_key,
    pick_candidates,
    previous_month,
    receipt_genre_ids,
)

OUT_DIR = PHASE0_DIR / "write_test"
# 一覧の明細のうち、ジャンルを変えると変わってよい項目
DETAIL_GENRE_FIELDS = {"category_class", "category_color", "category_name", "label"}
# 保存の間にあける時間（ミリ秒）。Zaim に負担をかけないため
WAIT_MS = 3000


class WriteTestError(Exception):
    """試験を続けられないときの例外。"""


class Report:
    """確認の結果を貯めて、値を含まない形で書き出す。"""

    def __init__(self) -> None:
        self.lines: list[str] = []
        self.failed = False

    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        mark = "OK " if ok else "NG "
        self.lines.append(f"{mark} {name}{'（' + detail + '）' if detail else ''}")
        print(self.lines[-1])
        self.failed |= not ok
        return ok

    def note(self, text: str) -> None:
        self.lines.append(f"    {text}")
        print(self.lines[-1])

    def write(self) -> None:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        (OUT_DIR / "report.txt").write_text("\n".join(self.lines) + "\n", encoding="utf-8", newline="\n")


# ---- Zaim からの読み込み（Zaim の画面の中から、画面自身と同じように fetch で呼ぶ） ----

_FETCH_JS = """async ([url, headers]) => {
  const r = await fetch(url, {headers, credentials: 'same-origin'});
  return [r.status, await r.text()];
}"""


def page_fetch(page: Page, url: str, headers: dict[str, str] | None = None) -> tuple[int, str]:
    """Zaim の画面の中から GET し、(HTTP の状態, 本文) を返す。"""
    page.wait_for_load_state("networkidle")  # 画面の移動中は呼べないため
    status, text = page.evaluate(_FETCH_JS, [url, headers or {}])
    return status, text


def fetch_details(page: Page, month: str) -> list[dict]:
    """その月の明細一覧を返す。"""
    status, text = page_fetch(page, f"{DETAILS_URL}?month={month}")
    if status != 200:
        raise WriteTestError(f"明細一覧を取得できませんでした（{status}）")
    try:
        return json.loads(text).get("items", [])
    except ValueError:
        raise WriteTestError("明細一覧の形が想定と違いました（ログインが切れた可能性）") from None


def fetch_edit(page: Page, money_id: int, csrf: str) -> tuple[dict, dict]:
    """編集画面の HTML から、明細（Receipt）と入力用の情報（ジャンルなど）を返す。"""
    status, html = page_fetch(
        page,
        f"https://zaim.net/money/{money_id}/edit",
        {"X-Requested-With": "XMLHttpRequest", "X-CSRF-Token": csrf},
    )
    if status != 200:
        raise WriteTestError(f"編集画面を取得できませんでした（{status}）")
    receipt = find_js_value(html, "Receipt")
    variables = find_js_value(html, "PaymentInputVariables")
    if not isinstance(receipt, dict) or not isinstance(variables, dict):
        raise WriteTestError("編集画面に、明細のデータが見つかりませんでした（画面の作りが変わった可能性）")
    return receipt, variables


def find_detail(items: list[dict], money_id: int) -> dict | None:
    return next((i for i in items if i.get("id") == money_id), None)


# ---- 画面の操作 ----

def open_edit_modal(page: Page, money_id: int, month: str) -> None:
    """一覧の画面から、その明細の編集画面（モーダル）を開く。"""
    seen: list[str] = []
    handler = lambda r: seen.append(r.url) if f"/money/{money_id}/edit" in r.url else None
    page.on("response", handler)
    try:
        page.goto(f"{zb.MONEY_URL}?month={month}")
        page.wait_for_load_state("networkidle")
        row = page.locator(f'[data-url*="/money/{money_id}/edit"]')
        if row.count() > 0:
            row.first.click()
        else:
            print("一覧の中に、対象の明細が自動で見つかりませんでした。")
            input("ブラウザで、上で選んだ明細をクリックして、編集画面を開いたら Enter: ")
        page.locator("#edit-receipt-form").wait_for(state="visible", timeout=15000)
        page.wait_for_timeout(1000)
        if not seen:
            raise WriteTestError("開いた編集画面が、選んだ明細のものか確かめられませんでした")
    finally:
        page.remove_listener("response", handler)


def select_genre(page: Page, genre: dict, category_name: str) -> None:
    """1つ目の品目のジャンルの選択欄で、指定のジャンルを選ぶ。"""
    label = genre["label"]
    field = page.locator('#edit-receipt-form [class*="ItemForm-module__select"]').first
    box = field.locator("input").first
    box.click()
    exact = re.compile(rf"^\s*{re.escape(label)}\s*$")
    options = field.locator('li[class*="uiSubMenuItem"]').filter(
        has=page.locator('[class*="ComboBox-module__label"]', has_text=exact)
    )
    if options.count() > 1 and category_name:
        # 同じ名前のジャンルが複数のカテゴリにある場合は、カテゴリ名で絞る
        options = options.filter(has_text=category_name)
    if options.count() != 1:
        page.keyboard.press("Escape")
        raise WriteTestError(f"ジャンルの選択肢を1つに絞れませんでした（候補 {options.count()} 件）")
    options.first.click()
    page.wait_for_timeout(500)
    if label not in box.input_value():
        raise WriteTestError("ジャンルを選んだ後の表示が、選んだジャンルと一致しませんでした")


def save_form(page: Page) -> int:
    """編集画面の保存ボタンを押し、保存の通信の結果（HTTP の状態）を返す。"""
    with page.expect_response(
        lambda r: "/receipts/" in r.url and r.request.method == "POST", timeout=20000
    ) as info:
        page.locator('#edit-receipt-form input[type="submit"]').click()
    status = info.value.status
    page.wait_for_timeout(WAIT_MS)
    return status


def change_genre(page: Page, money_id: int, month: str, genre: dict, category_name: str) -> int:
    open_edit_modal(page, money_id, month)
    select_genre(page, genre, category_name)
    return save_form(page)


# ---- 試験の本体 ----

def choose_target(page: Page) -> tuple[dict, str]:
    """試験に使う明細を、利用者に選んでもらう。戻り値は (一覧の明細, 月)。"""
    today = date.today()
    candidates: list[tuple[dict, str]] = []
    for d in (today, previous_month(today)):
        key = month_key(d)
        candidates += [(item, key) for item in pick_candidates(fetch_details(page, key))]
    if not candidates:
        raise WriteTestError("試験に使える明細（支出で、品目が1つ）が、今月と前の月にありませんでした")
    candidates = candidates[:10]
    print()
    print("試験に使う明細を選んでください（この一覧は共有しないでください）:")
    for n, (item, _) in enumerate(candidates, 1):
        print(f"  [{n}] {item.get('parsed_date')}  {item.get('amount')}円  {item.get('category_name')} / {item.get('label')}")
    answer = input("番号（やめる場合はそのまま Enter）: ").strip()
    if not answer.isdigit() or not 1 <= int(answer) <= len(candidates):
        raise WriteTestError("試験をやめました")
    return candidates[int(answer) - 1]


def run(page: Page, report: Report) -> None:
    page.goto(zb.MONEY_URL)
    page.wait_for_load_state("networkidle")
    csrf = page.locator('meta[name="csrf-token"]').get_attribute("content") or ""

    detail, month = choose_target(page)
    money_id = detail["id"]
    before, variables = fetch_edit(page, money_id, csrf)
    if len(before.get("items", [])) != 1:
        raise WriteTestError("選んだ明細は品目が1つではないため、試験に使えません")
    genres = variables.get("genres") or []
    category_map = variables.get("categoryMap") or {}
    original_id = receipt_genre_ids(before)[0]
    original = next((g for g in genres if g.get("id") == original_id), None)
    target = choose_other_genre(genres, original_id)
    if original is None or target is None:
        raise WriteTestError("ジャンルの一覧から、今のジャンル、または変更先のジャンルが見つかりませんでした")

    def category_name(genre: dict) -> str:
        return (category_map.get(str(genre.get("category_id"))) or {}).get("name", "")

    print()
    print(f"ジャンルを「{original['label']}」から「{target['label']}」に変えて保存し、その後、元に戻します。")
    if input("よろしいですか？ (y/N): ").strip().lower() != "y":
        raise WriteTestError("試験をやめました")

    # 変更前の値を保存する（共有しない）
    month_before = fetch_details(page, month)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    snapshot = OUT_DIR / f"{stamp}_before.json"
    snapshot.write_text(
        json.dumps({"receipt": before, "detail": detail, "original_genre": original}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"変更前の値を保存しました: {snapshot}")

    # 変える（途中で何が起きても、finally で今のジャンルを確かめ、変わっていれば元に戻す）
    try:
        print()
        print("ジャンルを変えています…")
        status = change_genre(page, money_id, month, target, category_name(target))
        report.check("変更: 保存の通信が成功した", status == 200, f"HTTP {status}")
        changed, _ = fetch_edit(page, money_id, csrf)
        report.check("変更: ジャンルが変更先になった", receipt_genre_ids(changed) == [target["id"]])
        diff = compare_receipts(before, changed)
        report.check("変更: ジャンル以外の項目は変わっていない", not diff, ", ".join(diff))
        after_detail = find_detail(fetch_details(page, month), money_id) or {}
        other = sorted(k for k in set(detail) | set(after_detail)
                       if k not in DETAIL_GENRE_FIELDS and detail.get(k) != after_detail.get(k))
        report.check("変更: 一覧でも、ジャンル以外の項目は変わっていない", not other, ", ".join(other))
        # 一覧の label がジャンル名かどうかは、分類の結果を一覧から読むときの手がかり（合否には使わない）
        report.note(f"一覧の label は変更先のジャンル名と{'同じ' if after_detail.get('label') == target['label'] else '違う'}")
    finally:
        print()
        current, _ = fetch_edit(page, money_id, csrf)
        if receipt_genre_ids(current) != [original_id]:
            print("ジャンルを元に戻しています…")
            try:
                status = change_genre(page, money_id, month, original, category_name(original))
            except WriteTestError as e:
                report.check("戻す: 画面の操作", False, str(e))
                raise
            report.check("戻す: 保存の通信が成功した", status == 200, f"HTTP {status}")
        else:
            report.note("ジャンルは元のままだったので、戻す保存はしなかった")
    restored, _ = fetch_edit(page, money_id, csrf)
    report.check("戻す: ジャンルが元に戻った", receipt_genre_ids(restored) == [original_id])
    diff = compare_receipts(before, restored)
    report.check("戻す: ほかの項目も元のまま", not diff, ", ".join(diff))
    month_after = fetch_details(page, month)
    report.check(
        "戻す: その月の明細一覧が、試験の前とまったく同じ",
        month_before == month_after,
        f"{len(month_before)} 件 → {len(month_after)} 件",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Zaim のジャンルの書き換えの検証")
    parser.add_argument("--manual-login", action="store_true", help="ログインを自分の手で行う")
    args = parser.parse_args()
    settings = load_settings()
    report = Report()

    with sync_playwright() as p:
        browser = zb.launch(p)
        try:
            context = zb.new_context(browser)
            page = context.new_page()
            try:
                zb.ensure_login(page, settings, manual=args.manual_login)
                run(page, report)
            except (ConfigError, zb.LoginError, WriteTestError) as e:
                print()
                print(f"中断: {e}")
                report.note(f"中断: {e}")
        finally:
            report.write()
            browser.close()

    print()
    print(f"結果: {OUT_DIR / 'report.txt'}（値は含まれていないので、共有してかまいません）")
    if report.failed or any(l.strip().startswith("中断") for l in report.lines):
        print("※ 途中で止まった、または確認が NG の場合は、Zaim の画面で、試験に使った明細のジャンルを確認してください。")
        print(f"  元のジャンルは {OUT_DIR} の *_before.json の original_genre にあります。")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
