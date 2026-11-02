"""フェーズ0: Zaim の Web 画面から CSV を書き出せるか、その中身で足りるかを確かめる。

使い方:
  python -m tools.check_csv            # ダウンロードの入口を自動で探して試す
  python -m tools.check_csv --manual   # 開いたブラウザで、自分の手でダウンロードする

自動で見つからなかった場合も、そのまま手で操作すれば、ダウンロードを受け取る。
CSV は data/phase0/ に保存する（個人の家計データなので、コミット・共有しない）。
"""

from __future__ import annotations

import argparse
import re
import sys

from playwright.sync_api import BrowserContext, Download, Page, sync_playwright

from zaim_tool import browser as zb
from zaim_tool.config import PHASE0_DIR, ConfigError, load_settings
from zaim_tool.csv_inspect import inspect_csv, read_csv_text

# ダウンロードの入口を探す画面
START_PAGES = (zb.MONEY_URL, zb.HOME_URL)
DOWNLOAD_TEXT = re.compile("ダウンロード|CSV|書き出")


def _try_auto(page: Page, downloads: list[Download]) -> None:
    """画面から、ダウンロードの入口らしいリンク・ボタンを探して押す。"""
    for url in START_PAGES:
        page.goto(url)
        page.wait_for_load_state("networkidle")
        candidates = page.locator("a, button, input[type='submit']").filter(has_text=DOWNLOAD_TEXT)
        candidates = candidates.or_(page.locator("a[href*='download' i], a[href*='csv' i]"))
        n = candidates.count()
        if n == 0:
            continue
        print(f"{url} に、ダウンロードの入口らしきものが {n} 件ありました:")
        for i in range(min(n, 5)):
            el = candidates.nth(i)
            label = (el.inner_text() or el.get_attribute("value") or "").strip()[:40]
            print(f"  - 「{label}」 href={el.get_attribute('href')}")
        candidates.first.click()
        page.wait_for_timeout(5000)
        if downloads:
            return
        # 条件を選ぶ画面に移った場合は、その画面のダウンロードボタンを押す
        page.wait_for_load_state("networkidle")
        print(f"移動先: {page.url}")
        submit = page.locator("button, input[type='submit'], a").filter(has_text=DOWNLOAD_TEXT)
        if submit.count() > 0:
            submit.first.click()
            page.wait_for_timeout(10000)
        if downloads:
            return


def _print_result(path, text_encoding: str, info: dict) -> None:
    print()
    print(f"保存先: {path}（文字コード: {text_encoding}）")
    print(f"列: {', '.join(info['header'])}")
    print(f"件数: {info['total']} / 日付の範囲: {info['date_from']} 〜 {info['date_to']}")
    print(f"明細IDの列: {'あり' if info['has_id'] else 'なし'}")
    for key, title in (("by_mode", "種別ごと"), ("by_from_account", "支払元ごと"), ("by_to_account", "入金先ごと")):
        counts = info[key]
        if counts is None:
            print(f"{title}: 列が見つかりません")
            continue
        print(f"{title}:")
        for name, c in counts.items():
            print(f"  {c:6d} 件  {name}")
    print()
    print("確認してほしいこと:")
    print("  - 銀行・クレカなど、自動取得している口座の明細が含まれているか")
    print("  - 件数が、Zaim の画面で同じ期間を見たときの件数と合っているか")


def main() -> int:
    parser = argparse.ArgumentParser(description="Zaim の CSV 書き出しの検証")
    parser.add_argument("--manual", action="store_true", help="ダウンロードを自分の手で行う")
    parser.add_argument("--manual-login", action="store_true", help="ログインを自分の手で行う")
    args = parser.parse_args()
    settings = load_settings()
    PHASE0_DIR.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        browser = zb.launch(p)
        try:
            context: BrowserContext = zb.new_context(browser)
            downloads: list[Download] = []
            context.on("download", downloads.append)
            page = context.new_page()
            try:
                zb.ensure_login(page, settings, manual=args.manual_login)
            except (ConfigError, zb.LoginError) as e:
                print(e)
                return 1

            if not args.manual:
                _try_auto(page, downloads)
                print(f"自動でのダウンロード: {'成功' if downloads else '見つかりませんでした'}")
            if not downloads:
                print("開いたブラウザで、CSV のダウンロードを操作してください（期間はできるだけ長く）。")
                input("ダウンロードが終わったら Enter: ")
            if not downloads:
                print("ダウンロードを受け取れませんでした。")
                return 1

            download = downloads[-1]
            print(f"ダウンロードした画面: {download.page.url}")
            path = PHASE0_DIR / (download.suggested_filename or "zaim.csv")
            download.save_as(path)
        finally:
            browser.close()

    try:
        text, enc = read_csv_text(path)
    except ValueError as e:
        print(e)
        return 1
    _print_result(path, enc, inspect_csv(text))
    return 0


if __name__ == "__main__":
    sys.exit(main())
