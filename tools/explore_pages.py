"""フェーズ0: 明細一覧と編集画面の構造を、個人データを伏せた形で保存する。

ブラウザでカテゴリを書き換える仕組みを作るための材料にする。
使い方:
  python -m tools.explore_pages
    1. 明細一覧の画面を保存する
    2. 開いたブラウザで、支出の明細を1件クリックして編集画面を開く（保存はしない）
    3. Enter を押すと、編集画面を保存する
    4. カテゴリ・ジャンルの選択を開いて Enter を押すと、その状態も保存する

保存先: data/phase0/structure/
  *.masked.html  … 伏せ字にした HTML（共有してよい。念のため中身を見てから共有する）
  *.png          … 画面の画像（個人データが写るので、共有しない）
"""

from __future__ import annotations

import argparse
import sys

from playwright.sync_api import Page, sync_playwright

from zaim_tool import browser as zb
from zaim_tool.config import PHASE0_DIR, ConfigError, load_settings
from zaim_tool.html_mask import mask_url, mask_html

OUT_DIR = PHASE0_DIR / "structure"


def _snapshot(page: Page, name: str) -> None:
    """今の画面を、伏せ字の HTML と画像で保存する。"""
    page.wait_for_load_state("networkidle")
    masked = mask_html(page.content())
    (OUT_DIR / f"{name}.masked.html").write_text(masked, encoding="utf-8")
    page.screenshot(path=str(OUT_DIR / f"{name}.png"), full_page=True)
    print(f"保存: {name}（URL の形: {mask_url(page.url)}）")


def main() -> int:
    parser = argparse.ArgumentParser(description="Zaim の画面構造の保存")
    parser.add_argument("--manual-login", action="store_true", help="ログインを自分の手で行う")
    args = parser.parse_args()
    settings = load_settings()
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        browser = zb.launch(p)
        try:
            page = zb.new_context(browser).new_page()
            try:
                zb.ensure_login(page, settings, manual=args.manual_login)
            except (ConfigError, zb.LoginError) as e:
                print(e)
                return 1

            page.goto(zb.MONEY_URL)
            _snapshot(page, "1_money_list")

            print()
            print("開いたブラウザで、支出の明細を1件クリックして、編集画面を開いてください。")
            print("※ 保存ボタンは押さないでください。")
            input("編集画面が出たら Enter（とばす場合もそのまま Enter）: ")
            # 新しいタブで開いた場合に備え、最後に開いたタブを対象にする
            page = page.context.pages[-1]
            _snapshot(page, "2_money_edit")

            input("カテゴリ・ジャンルの選択を開いたら Enter（とばす場合もそのまま Enter）: ")
            _snapshot(page, "3_category_select")
        finally:
            browser.close()

    print()
    print(f"{OUT_DIR} の *.masked.html を共有してください（*.png は共有しないでください）。")
    print("編集画面は閉じただけなので、明細は変わっていません。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
