"""フェーズ0: ブラウザ操作（Playwright）で Zaim に自動ログインできるかを確かめる。

使い方:
  python -m tools.check_login            # .env のメール・パスワードで自動ログインを試す
  python -m tools.check_login --manual   # 開いたブラウザで、自分の手でログインする

ログインできたら、ログイン状態を data/session/state.json に保存し、
保存した状態だけで再びログイン済みになるか（セッションの再利用）も確かめる。
"""

from __future__ import annotations

import argparse
import sys

from playwright.sync_api import Page, sync_playwright

from zaim_tool.config import PHASE0_DIR, SESSION_DIR, ConfigError, load_settings

LOGIN_URL = "https://zaim.net/user_session/new"
HOME_URL = "https://zaim.net/home"
MONEY_URL = "https://zaim.net/money"
STATE_PATH = SESSION_DIR / "state.json"

# CAPTCHA の部品とみなす iframe
CAPTCHA_SELECTORS = (
    "iframe[src*='recaptcha']",
    "iframe[src*='hcaptcha']",
    "iframe[src*='turnstile']",
    "iframe[src*='challenges.cloudflare']",
)
# 追加認証（メールで届くコードなど）を示す語
EXTRA_AUTH_WORDS = ("認証コード", "確認コード", "ワンタイム", "二段階")


def _is_logged_in(page: Page) -> bool:
    """ログイン画面・認証サーバー以外にいれば、ログイン済みとみなす。"""
    url = page.url
    return "zaim.net" in url and "auth.zaim.net" not in url and "user_session" not in url


def _detect_obstacles(page: Page) -> list[str]:
    """CAPTCHA や追加認証が出ていないかを調べる。"""
    found = [f"CAPTCHA ({sel})" for sel in CAPTCHA_SELECTORS if page.locator(sel).count() > 0]
    body = page.locator("body").inner_text(timeout=5000)
    found += [f"追加認証らしき表示「{w}」" for w in EXTRA_AUTH_WORDS if w in body]
    return found


def _auto_login(page: Page, email: str, password: str) -> None:
    """メール・パスワードを入力して送信する（画面の作りが変わっても動くよう、ゆるく探す）。"""
    email_box = page.locator(
        "input[type='email'], input[name*='email' i], input[id*='email' i]"
    ).first
    password_box = page.locator("input[type='password']").first
    email_box.wait_for(timeout=15000)
    email_box.fill(email)
    password_box.fill(password)
    page.locator("button[type='submit'], input[type='submit']").first.click()
    try:
        page.wait_for_url(lambda u: "auth.zaim.net" not in u and "user_session" not in u, timeout=20000)
    except Exception:
        pass  # 遷移しなかった場合は、呼び出し元で原因を調べる
    page.wait_for_load_state("networkidle")


def main() -> int:
    parser = argparse.ArgumentParser(description="Zaim への自動ログインの検証")
    parser.add_argument("--manual", action="store_true", help="自分の手でログインする")
    args = parser.parse_args()

    settings = load_settings()
    if not args.manual:
        try:
            settings.require("zaim_email", "zaim_password")
        except ConfigError as e:
            print(e)
            return 1

    SESSION_DIR.mkdir(parents=True, exist_ok=True)
    PHASE0_DIR.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        context = browser.new_context(locale="ja-JP")
        page = context.new_page()
        page.goto(LOGIN_URL)

        if args.manual:
            input("開いたブラウザでログインし、ホーム画面が出たら、ここで Enter を押してください: ")
        else:
            _auto_login(page, settings.zaim_email, settings.zaim_password)
            obstacles = _detect_obstacles(page)
            if obstacles or not _is_logged_in(page):
                print("自動ログイン: 完了できませんでした")
                for o in obstacles:
                    print(f"  検出: {o}")
                page.screenshot(path=str(PHASE0_DIR / "login_blocked.png"), full_page=True)
                print(f"  画面を {PHASE0_DIR / 'login_blocked.png'} に保存しました。")
                input("ブラウザで手動でログインを完了できたら Enter（あきらめる場合もそのまま Enter）: ")
            else:
                print("自動ログイン: 成功（CAPTCHA・追加認証は出ませんでした）")

        if not _is_logged_in(page):
            page.goto(HOME_URL)
        if not _is_logged_in(page):
            print("ログインを確認できませんでした。")
            browser.close()
            return 1

        context.storage_state(path=str(STATE_PATH))
        print(f"ログイン状態を保存しました: {STATE_PATH}")
        context.close()

        # 保存したログイン状態だけで、ログイン済みになるかを確かめる
        context = browser.new_context(locale="ja-JP", storage_state=str(STATE_PATH))
        page = context.new_page()
        page.goto(MONEY_URL)
        page.wait_for_load_state("networkidle")
        reused = _is_logged_in(page)
        print(f"セッションの再利用: {'成功' if reused else '失敗（ログイン画面に戻された）'}")
        if reused:
            # 画面からの取得方式を検討するために、明細一覧の画面を保存する
            page.screenshot(path=str(PHASE0_DIR / "money_page.png"), full_page=True)
            (PHASE0_DIR / "money_page.html").write_text(page.content(), encoding="utf-8")
            print(f"明細一覧の画面を {PHASE0_DIR} に保存しました（共有しないでください）。")
        browser.close()
        return 0 if reused else 1


if __name__ == "__main__":
    sys.exit(main())
