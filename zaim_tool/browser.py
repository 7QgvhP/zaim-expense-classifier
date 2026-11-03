"""Zaim の Web 画面をブラウザ（Playwright）で操作するための共通部品。

ログイン、ログイン状態（storage_state）の保存と再利用、CAPTCHA・追加認証の検出を受け持つ。
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import Browser, BrowserContext, Download, Page, Playwright

from zaim_tool.config import PHASE0_DIR, SESSION_DIR, Settings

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


class LoginError(Exception):
    """ログインを完了できなかったときの例外。"""


def launch(p: Playwright, headless: bool = False) -> Browser:
    """Chromium を起動する。確認のため、既定では画面を表示する。"""
    return p.chromium.launch(headless=headless)


def new_context(browser: Browser, use_saved_state: bool = True) -> BrowserContext:
    """ブラウザの作業領域を作る。保存済みのログイン状態があれば読み込む。"""
    if use_saved_state and STATE_PATH.exists():
        return browser.new_context(locale="ja-JP", storage_state=str(STATE_PATH), accept_downloads=True)
    return browser.new_context(locale="ja-JP", accept_downloads=True)


def collect_downloads(context: BrowserContext) -> list[Download]:
    """作業領域の全タブのダウンロードを、受け取った順に集めるリストを返す。

    ダウンロードの知らせは作業領域ではなく各タブに届くため、
    これから開くタブにも、受け取りの処理を付ける。
    """
    downloads: list[Download] = []

    def watch(page: Page) -> None:
        page.on("download", lambda d: downloads.append(d))

    for page in context.pages:
        watch(page)
    context.on("page", watch)
    return downloads


def save_state(context: BrowserContext) -> Path:
    """ログイン状態を保存する。"""
    SESSION_DIR.mkdir(parents=True, exist_ok=True)
    context.storage_state(path=str(STATE_PATH))
    return STATE_PATH


def is_app_url(url: str) -> bool:
    """ログイン後の Zaim の画面の URL かどうか。

    ログインは「くふうID」（id.kufu.jp）の画面で行われるため、
    zaim.net のうち、認証サーバーとログイン画面以外を、ログイン後とみなす。
    """
    parsed = urlparse(url)
    host = parsed.hostname or ""
    return (
        (host == "zaim.net" or host.endswith(".zaim.net"))
        and host != "auth.zaim.net"
        and "user_session" not in parsed.path
    )


def is_logged_in(page: Page) -> bool:
    """ログイン後の Zaim の画面にいれば、ログイン済みとみなす。"""
    return is_app_url(page.url)


def detect_obstacles(page: Page) -> list[str]:
    """CAPTCHA や追加認証が出ていないかを調べる。"""
    found = [f"CAPTCHA ({sel})" for sel in CAPTCHA_SELECTORS if page.locator(sel).count() > 0]
    body = page.locator("body").inner_text(timeout=5000)
    found += [f"追加認証らしき表示「{w}」" for w in EXTRA_AUTH_WORDS if w in body]
    return found


def auto_login(page: Page, email: str, password: str) -> None:
    """メール・パスワードを入力して送信する（画面の作りが変わっても動くよう、ゆるく探す）。"""
    page.goto(LOGIN_URL)
    email_box = page.locator(
        "input[type='email'], input[name*='email' i], input[id*='email' i]"
    ).first
    password_box = page.locator("input[type='password']").first
    email_box.wait_for(timeout=15000)
    email_box.fill(email)
    password_box.fill(password)
    # くふうIDのログインボタン（#login-button）を優先し、無ければ送信ボタンを探す
    button = page.locator("#login-button")
    if button.count() == 0:
        button = page.locator("button[type='submit'], input[type='submit']")
    button.first.click()
    try:
        page.wait_for_url(is_app_url, timeout=20000)
    except Exception:
        pass  # 遷移しなかった場合は、呼び出し元で原因を調べる
    page.wait_for_load_state("networkidle")


def ensure_login(page: Page, settings: Settings, manual: bool = False, interactive: bool = True) -> None:
    """ログイン済みの状態にする。

    1. 保存済みのログイン状態で入れれば、そのまま使う。
    2. 入れなければ、.env のメール・パスワードで自動ログインする（manual なら手で）。
    3. CAPTCHA や追加認証で止まったら、画面を保存し、手動での完了を待つ。
       interactive が False（画面を出さない実行や、自動実行）のときは、待たずに LoginError にする。
    """
    page.goto(HOME_URL)
    page.wait_for_load_state("networkidle")
    if is_logged_in(page):
        print("ログイン: 保存済みのログイン状態で入れました")
        return

    if manual:
        page.goto(LOGIN_URL)
        input("開いたブラウザでログインし、ホーム画面が出たら、ここで Enter を押してください: ")
    else:
        settings.require("zaim_email", "zaim_password")
        auto_login(page, settings.zaim_email, settings.zaim_password)
        if not is_logged_in(page):
            # 画面の移動が遅れているだけのこともあるので、少し待つ
            try:
                page.wait_for_url(is_app_url, timeout=10000)
            except Exception:
                pass
        if is_logged_in(page):
            # ログイン後の画面には広告が載り、CAPTCHA 用の部品を読み込むことがあるため、
            # ログインできたときは CAPTCHA などを調べない
            print("自動ログイン: 成功")
        else:
            print("自動ログイン: 完了できませんでした")
            for o in detect_obstacles(page):
                print(f"  検出: {o}")
            PHASE0_DIR.mkdir(parents=True, exist_ok=True)
            # ログイン前の画面だけを保存する（ログイン後の家計の画面は保存しない）
            page.screenshot(path=str(PHASE0_DIR / "login_blocked.png"), full_page=True)
            print(f"  画面を {PHASE0_DIR / 'login_blocked.png'} に保存しました。")
            if not interactive:
                raise LoginError("自動ログインを完了できませんでした。画面を表示する設定で実行し、手動でログインしてください")
            input("ブラウザで手動でログインを完了できたら Enter（あきらめる場合もそのまま Enter）: ")

    if not is_logged_in(page):
        page.goto(HOME_URL)
    if not is_logged_in(page):
        raise LoginError("ログインを確認できませんでした")
    print(f"ログイン状態を保存しました: {save_state(page.context)}")
