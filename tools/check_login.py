"""フェーズ0: ブラウザ操作（Playwright）で Zaim に自動ログインできるかを確かめる。

使い方:
  python -m tools.check_login            # .env のメール・パスワードで自動ログインを試す
  python -m tools.check_login --manual   # 開いたブラウザで、自分の手でログインする

保存済みのログイン状態は使わず、毎回ログインからやり直して確かめる。
ログインできたら状態を data/session/state.json に保存し、
保存した状態だけで再びログイン済みになるか（再利用）も確かめる。
"""

from __future__ import annotations

import argparse
import sys

from playwright.sync_api import sync_playwright

from zaim_tool import browser as zb
from zaim_tool.config import ConfigError, load_settings


def main() -> int:
    parser = argparse.ArgumentParser(description="Zaim への自動ログインの検証")
    parser.add_argument("--manual", action="store_true", help="自分の手でログインする")
    args = parser.parse_args()
    settings = load_settings()

    with sync_playwright() as p:
        browser = zb.launch(p)
        try:
            # 1. 保存済みの状態を使わずにログインする
            context = zb.new_context(browser, use_saved_state=False)
            try:
                zb.ensure_login(context.new_page(), settings, manual=args.manual)
            except (ConfigError, zb.LoginError) as e:
                print(e)
                return 1
            context.close()

            # 2. 保存した状態だけで、ログイン済みになるかを確かめる
            context = zb.new_context(browser, use_saved_state=True)
            page = context.new_page()
            page.goto(zb.MONEY_URL)
            page.wait_for_load_state("networkidle")
            reused = zb.is_logged_in(page)
            print(f"ログイン状態の再利用: {'成功' if reused else '失敗（ログイン画面に戻された）'}")
            return 0 if reused else 1
        finally:
            browser.close()


if __name__ == "__main__":
    sys.exit(main())
