"""フェーズ0: Zaim の Web 画面が、裏でどんな通信をしているかを記録する。

明細の一覧や編集で、どの URL に、どんな項目名のデータを送受信しているかを調べる。
明細ID を含むデータを受け取っていれば、それを使って取得・書き換えができる。

使い方:
  python -m tools.explore_network              # 読むだけ（Zaim のデータは変えない）
    1. 明細一覧の画面を開いて記録する
    2. 案内に従い、一覧を前の月に切り替える
    3. 案内に従い、明細を1件開く（保存はしない）
  python -m tools.explore_network --with-save  # 上に加えて、保存の通信も記録する
    4. 案内に従い、その明細のカテゴリを変えて保存する
    5. 案内に従い、カテゴリを元に戻して保存する

記録するのは、URL（数字・日本語は伏せ、クエリの値は型と形だけ）、データの項目名と型、
送ったヘッダーの名前だけ。値（店名、金額、メモ、ID、認証の値など）は残さないので、記録は共有してよい。
保存先: data/phase0/network/
"""

from __future__ import annotations

import argparse
import sys
from urllib.parse import urlparse

from playwright.sync_api import BrowserContext, Page, Request, sync_playwright

from zaim_tool import browser as zb
from zaim_tool.config import PHASE0_DIR, ConfigError, load_settings
from zaim_tool.structure import (
    describe_body,
    describe_json,
    describe_url,
    extract_embedded_json,
    summarize_scripts,
)

OUT_DIR = PHASE0_DIR / "network"
# 記録する通信の種類（画面の読み込みと、裏の通信）
RECORD_TYPES = ("document", "xhr", "fetch")
# 値も残してよいヘッダー（個人データや認証の値を含まないもの）
SHOW_HEADER_VALUES = {"accept", "content-type", "x-requested-with"}


def is_target_host(url: str) -> bool:
    """Zaim・くふうの通信だけを対象にする（広告や計測の通信は除く）。"""
    host = urlparse(url).hostname or ""
    return any(host == d or host.endswith("." + d) for d in ("zaim.net", "kufu.jp"))


def describe_headers(headers: dict[str, str]) -> str:
    """送ったヘッダーの名前を並べる（値は、安全なものだけ残す）。"""
    parts = []
    for name in sorted(headers):
        if name.startswith(":"):
            continue  # HTTP/2 の内部の項目
        if name.lower() in SHOW_HEADER_VALUES:
            parts.append(f"{name}={headers[name].split(';')[0].split(',')[0]}")
        else:
            parts.append(name)
    return ", ".join(parts)


class NetworkLog:
    """通信を貯め、区切りごとに、値を捨てた説明にして書き出す。"""

    def __init__(self, context: BrowserContext):
        self.pending: list[Request] = []
        context.on("requestfinished", self._on_finished)
        context.on("requestfailed", self._on_finished)

    def _on_finished(self, request: Request) -> None:
        if request.resource_type in RECORD_TYPES and is_target_host(request.url):
            self.pending.append(request)

    def flush(self, step: str) -> list[str]:
        """これまでに貯まった通信を説明にし、ファイルに書いて、行のリストを返す。"""
        lines: list[str] = [f"===== {step} ====="]
        for req in self.pending:
            lines += self._describe(req)
        self.pending = []
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        (OUT_DIR / f"{step}.txt").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
        return lines

    def _describe(self, req: Request) -> list[str]:
        resp = req.response() if not req.failure else None
        status = resp.status if resp else f"失敗({req.failure})"
        ctype = resp.headers.get("content-type", "").split(";")[0] if resp else ""
        lines = [f"{req.method} {status} {req.resource_type} {describe_url(req.url)} {ctype}".rstrip()]

        # 送ったヘッダー（名前だけ。認証の値などは残さない）
        if req.resource_type != "document":
            try:
                headers = req.all_headers()
            except Exception:
                headers = req.headers
            lines.append(f"  ヘッダー: {describe_headers(headers)}")

        # 送った内容
        req_type = req.headers.get("content-type", "")
        sent = describe_body(req.post_data, req_type) if req.post_data else []
        if sent:
            lines.append("  送信:")
            lines += [f"    {s}" for s in sent]

        # 受け取った内容
        if resp is None:
            return lines
        try:
            text = resp.text()
        except Exception:
            return lines  # 中身を読めない応答（リダイレクトなど）
        if req.resource_type == "document" or "html" in ctype:
            embedded = extract_embedded_json(text)
            for where, value in embedded:
                lines.append(f"  埋め込みデータ（{where}）:")
                lines += [f"    {s}" for s in describe_json(value)]
            if not embedded:
                lines.append(f"  （HTML {len(text)} 文字。埋め込みデータなし。{summarize_scripts(text)}）")
        else:
            received = describe_body(text, ctype)
            if received:
                lines.append("  受信:")
                lines += [f"    {s}" for s in received]
        return lines


def _step(log: NetworkLog, page: Page, step: str, message: str | None = None) -> None:
    """案内を出して Enter を待ち、そこまでの通信を書き出す。"""
    if message:
        print()
        print(message)
        input("終わったら Enter（とばす場合もそのまま Enter）: ")
    page.wait_for_timeout(2000)  # 最後の通信が終わるのを少し待つ
    lines = log.flush(step)
    print(f"記録: {step}（通信 {sum(1 for l in lines if not l.startswith(' ')) - 1} 件）")


def main() -> int:
    parser = argparse.ArgumentParser(description="Zaim の Web 画面の通信の記録")
    parser.add_argument("--manual-login", action="store_true", help="ログインを自分の手で行う")
    parser.add_argument("--with-save", action="store_true", help="カテゴリの保存の通信も記録する")
    args = parser.parse_args()
    settings = load_settings()

    with sync_playwright() as p:
        browser = zb.launch(p)
        try:
            context = zb.new_context(browser)
            page = context.new_page()
            try:
                zb.ensure_login(page, settings, manual=args.manual_login)
            except (ConfigError, zb.LoginError) as e:
                print(e)
                return 1

            log = NetworkLog(context)
            page.goto(zb.MONEY_URL)
            page.wait_for_load_state("networkidle")
            _step(log, page, "1_money_list")
            _step(
                log, page, "2_prev_month",
                "ブラウザの明細一覧で、前の月に切り替えてください。\n"
                "（期間を指定して表示する機能があれば、続けて、3か月ほどの期間も表示してみてください）",
            )
            _step(
                log, page, "3_open_edit",
                "ブラウザで、支出の明細を1件クリックして、編集画面を開いてください（保存はしない）。\n"
                "開いたら、ジャンルの選択欄も開いて、閉じてください。",
            )
            if args.with_save:
                _step(
                    log, page, "4_save_change",
                    "その明細のカテゴリ（ジャンル）を、別のものに変えて保存してください。\n"
                    "※ 元のカテゴリを覚えておいてください。次の手順で元に戻します。",
                )
                _step(
                    log, page, "5_save_revert",
                    "同じ明細をもう一度開き、カテゴリを元に戻して保存してください。",
                )
        finally:
            browser.close()

    print()
    print(f"{OUT_DIR} の *.txt を共有してください（値は含まれていません）。")
    if args.with_save:
        print("カテゴリを元に戻せたか、Zaim の画面で確認してください。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
