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
import zipfile
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import BrowserContext, Download, Page, Response, sync_playwright

from zaim_tool import browser as zb
from zaim_tool.config import PHASE0_DIR, ConfigError, load_settings
from zaim_tool.csv_inspect import inspect_csv, read_csv_text
from zaim_tool.html_mask import mask_html, mask_url

# ダウンロードの入口を探す画面
START_PAGES = (zb.MONEY_URL, zb.HOME_URL)
DOWNLOAD_TEXT = re.compile("ダウンロード|CSV|書き出")
# ファイルとみなす応答の種類
FILE_CONTENT_TYPES = ("csv", "octet-stream", "zip", "excel", "spreadsheet")
STRUCTURE_DIR = PHASE0_DIR / "structure"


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


def _is_file_response(resp: Response) -> bool:
    """CSV・ZIP などのファイルらしい応答かどうか。"""
    ct = resp.headers.get("content-type", "").lower()
    cd = resp.headers.get("content-disposition", "").lower()
    path = urlparse(resp.url).path.lower()
    return (
        any(t in ct for t in FILE_CONTENT_TYPES)
        or "attachment" in cd
        or path.endswith((".csv", ".zip"))
    )


class _Recorder:
    """ログイン後の通信を記録し、ファイルらしい応答を取っておく。

    記録には、数字とクエリの値を伏せた URL だけを残す（共有できるように）。
    """

    def __init__(self, context: BrowserContext):
        self.events: list[str] = []
        self.files: list[Response] = []
        context.on("response", self._on_response)
        context.on("page", lambda pg: self.events.append("新しいタブが開いた"))

    def _on_response(self, resp: Response) -> None:
        file_like = _is_file_response(resp)
        rtype = resp.request.resource_type
        if file_like:
            self.files.append(resp)
        if file_like or rtype in ("document", "xhr", "fetch"):
            ct = resp.headers.get("content-type", "").split(";")[0]
            cd = "attachment" if "attachment" in resp.headers.get("content-disposition", "") else ""
            self.events.append(
                f"{resp.request.method} {resp.status} {rtype} {mask_url(resp.url)} {ct} {cd}".rstrip()
            )


def _wait_for_file(page: Page, downloads: list[Download], recorder: _Recorder) -> None:
    """Enter の後も、最大15秒はファイルが届くのを待つ。"""
    for _ in range(15):
        if downloads or recorder.files:
            return
        page.wait_for_timeout(1000)


def _save_download(downloads: list[Download]) -> Path | None:
    """ダウンロードとして届いたファイルを保存する。"""
    for download in reversed(downloads):
        failure = download.failure()
        if failure:
            print(f"ダウンロードが失敗していました: {failure}")
            continue
        path = PHASE0_DIR / (download.suggested_filename or "zaim.csv")
        download.save_as(path)
        print(f"ダウンロードとして受け取りました（画面: {mask_url(download.page.url)}）")
        return path
    return None


def _save_response(recorder: _Recorder) -> Path | None:
    """ダウンロード扱いにならなかったファイルらしい応答を、中身から直接保存する。"""
    for resp in reversed(recorder.files):
        try:
            body = resp.body()
        except Exception:
            continue  # ダウンロードとして処理された応答は、中身を読めない
        if not body:
            continue
        name = Path(urlparse(resp.url).path).name or "zaim_response"
        path = PHASE0_DIR / name
        path.write_bytes(body)
        print(f"ダウンロード扱いではない応答から、ファイルを保存しました（{mask_url(resp.url)}）")
        return path
    return None


def _extract_csv(path: Path) -> Path:
    """ZIP なら、中の最初の CSV を取り出す。ZIP でなければ、そのまま返す。"""
    if not zipfile.is_zipfile(path):
        return path
    with zipfile.ZipFile(path) as zf:
        names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
        print(f"ZIP でした。中のファイル: {', '.join(zf.namelist())}")
        if not names:
            return path
        out = PHASE0_DIR / Path(names[0]).name
        out.write_bytes(zf.read(names[0]))
        return out


def _report_failure(context: BrowserContext, recorder: _Recorder) -> None:
    """ファイルを受け取れなかったときに、原因調べの材料を保存して表示する。"""
    print("ファイルを受け取れませんでした。原因を調べるための記録を保存します。")
    log_path = PHASE0_DIR / "csv_network_log.txt"
    log_path.write_text("\n".join(recorder.events) + "\n", encoding="utf-8")
    STRUCTURE_DIR.mkdir(parents=True, exist_ok=True)
    for i, pg in enumerate(context.pages):
        out = STRUCTURE_DIR / f"csv_page_{i}.masked.html"
        out.write_text(mask_html(pg.content()), encoding="utf-8")
        print(f"  タブ{i}: {mask_url(pg.url)} → {out.name}")
    print()
    print("ボタンを押した後の通信（最後の30件。URL の数字とクエリの値は伏せてあります）:")
    for line in recorder.events[-30:]:
        print(f"  {line}")
    print()
    print(f"共有してほしいもの: 上の表示、{log_path.name}、{STRUCTURE_DIR.name}/csv_page_*.masked.html")
    print("あわせて、ボタンを押した後に画面に何が表示されたか（メッセージなど）を教えてください。")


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
            downloads = zb.collect_downloads(context)
            page = context.new_page()
            try:
                zb.ensure_login(page, settings, manual=args.manual_login)
            except (ConfigError, zb.LoginError) as e:
                print(e)
                return 1

            # ログイン後の通信を記録する（ダウンロードが届かなかったときの原因調べ用）
            recorder = _Recorder(context)

            if not args.manual:
                _try_auto(page, downloads)
                print(f"自動でのダウンロード: {'成功' if downloads else '見つかりませんでした'}")
            if not downloads and not recorder.files:
                print("開いたブラウザで、CSV のダウンロードを操作してください（期間はできるだけ長く）。")
                input("ダウンロードが終わったら（画面に変化がなくなったら）Enter: ")
                _wait_for_file(page, downloads, recorder)

            path = _save_download(downloads) or _save_response(recorder)
            if path is None:
                _report_failure(context, recorder)
                return 1
        finally:
            browser.close()

    path = _extract_csv(path)
    try:
        text, enc = read_csv_text(path)
    except ValueError as e:
        print(e)
        return 1
    _print_result(path, enc, inspect_csv(text))
    return 0


if __name__ == "__main__":
    sys.exit(main())
