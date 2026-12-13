"""入出金データの「更新」ボタンが、どの画面のどこにあるかを調べる（既定では読み取るだけで、押さない。--press のときだけ押す）。

週次の同期の前に、銀行・カードの明細を Zaim に取り込ませる（「更新」を押す）仕組みを作るための材料にする。
次の画面を順に開き、それぞれについて調べる。
  - ホーム（/home）、口座（/accounts）、連携サービス（/online_accounts）
  - 「更新」「再取得」「同期」「取得」などの文字を持つボタン・リンクの、要素の種類・class・リンク先の形・数
  - そのボタンを囲む要素の class（口座ごとの行か、まとめて1つかを見分けるため）
  - 画面を開いたときの通信（方法と、数字・値を伏せた URL）

使い方:
  python -m tools.explore_refresh                  # 調べるだけ（押さない）。結果は report.txt
  python -m tools.explore_refresh --press          # 「データを更新する」を押し、10分間、状態の移り変わりを記録する。
                                                   # 結果は press.txt。銀行・カードからの取り込みを頼むだけで、明細は変えない
  python -m tools.explore_refresh --press --watch 20   # 見守る時間を変える（分）

保存先: data/phase0/refresh/
  report.txt       … 上の結果（値は伏せてあるので、共有してかまわない）
  *.masked.html    … 伏せ字にした画面の HTML（共有してよい。念のため中身を見てから共有する）
画面の画像は、口座の名前や残高が写るので保存しない。
"""

from __future__ import annotations

import argparse
import re
import sys

from playwright.sync_api import Request, sync_playwright
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from zaim_tool import browser as zb
from zaim_tool.config import PHASE0_DIR, ConfigError, load_settings
from zaim_tool.html_mask import mask_html, mask_url

OUT_DIR = PHASE0_DIR / "refresh"
PAGES = (("home", "https://zaim.net/home"), ("accounts", "https://zaim.net/accounts"),
         ("online_accounts", "https://zaim.net/online_accounts"))
# 「更新」ボタンらしい文字
WORDS = ("更新", "再取得", "同期", "取得", "最新")

# 画面の中から、WORDS の文字を持つ操作できる要素を探す。文字は短いものだけ、数字を N にして返す
_FIND_JS = """(words) => {
  const pick = (s) => (s || '').trim().replace(/\\s+/g, ' ');
  const hit = (s) => words.some(w => s.includes(w));
  const els = Array.from(document.querySelectorAll(
    'button, a, input[type=button], input[type=submit], [role=button], [onclick], [data-remote]'));
  const out = [];
  for (const e of els) {
    const text = pick(e.innerText || e.value || '');
    const extra = pick([e.getAttribute('title'), e.getAttribute('aria-label'), e.getAttribute('data-confirm')]
      .filter(Boolean).join(' / '));
    if (!hit(text) && !hit(extra)) continue;
    const chain = [];
    for (let p = e.parentElement, i = 0; p && i < 6; p = p.parentElement, i++) {
      chain.push(p.tagName.toLowerCase() + (p.className && typeof p.className === 'string'
        ? '.' + p.className.trim().split(/\\s+/).slice(0, 3).join('.') : ''));
    }
    const attrs = {};
    for (const a of e.attributes) {
      if (/^(class|id|type|name|role|method|data-method|data-remote|data-confirm|data-disable-with|disabled|form|formaction)$/.test(a.name)
          || a.name.startsWith('data-')) attrs[a.name] = a.value;
    }
    out.push({
      tag: e.tagName.toLowerCase(),
      text: text.length <= 20 ? text : text.slice(0, 20) + '…',
      extra: extra.length <= 40 ? extra : extra.slice(0, 40) + '…',
      href: e.getAttribute('href') || '',
      form: e.form ? {action: e.form.getAttribute('action') || '', method: e.form.getAttribute('method') || ''} : null,
      attrs,
      visible: !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length),
      disabled: !!e.disabled,
      chain,
    });
  }
  return out;
}"""


_WORDS_RE = re.compile("(" + "|".join(map(re.escape, WORDS)) + ")")


def _mask_text(text: str) -> str:
    """WORDS の文字だけを残し、ほかの日本語などは＊に、数字は N にする（口座の名前・番号・件数を伏せる）。"""
    parts = _WORDS_RE.split(text)
    return "".join(p if i % 2 else re.sub(r"[^\x00-\x7f]+", "＊", re.sub(r"\d+", "N", p))
                   for i, p in enumerate(parts))


def _mask_attr(name: str, value: str) -> str:
    if name in ("href", "formaction", "data-url", "data-path", "action") or value.startswith(("/", "http")):
        return mask_url(value)
    return _mask_text(value)[:60]


# 連携サービスの画面の、状態のまとまり（見出しと、その下の口座の数・補足の文字）を読む。
# 口座やサービスの名前は読まない
_STATUS_JS = """() => {
  const bars = Array.from(document.querySelectorAll('[class*="OnlineAccountStatusBar-module__onlineAccountStatusBar"]'));
  return bars.map(bar => {
    const title = bar.querySelector('[class*="OnlineAccountStatusBar-module__title"]');
    let table = bar.nextElementSibling;
    while (table && table.tagName !== 'TABLE') table = table.nextElementSibling;
    const rows = table ? Array.from(table.querySelectorAll('tr')) : [];
    const muted = rows.map(r => {
      const m = r.querySelector('[class*="OnlineAccountSummary-module__textMuted"]');
      return m ? m.textContent.trim() : '';
    });
    return {title: title ? title.textContent.trim() : '', rows: rows.length, muted};
  });
}"""

# 画面の上に出るお知らせ（flash など）の文字
_FLASH_JS = """() => Array.from(document.querySelectorAll('[class*="flash"], [class*="alert"], [class*="notice"], [role=alert]'))
  .map(e => (e.textContent || '').trim().replace(/\\s+/g, ' ')).filter(t => t && t.length <= 200)"""

RENEWAL_BUTTON = 'form[action="/online_accounts/renewal"] button[type="submit"]'


def _digits(text: str) -> str:
    """数字を N にする（日時や件数の形だけを残す）。"""
    return re.sub(r"\d+", "N", text)


def _status_lines(page) -> list[str]:
    """連携サービスの画面の状態を、名前を含めずに文字の行にする。"""
    lines = []
    for s in page.evaluate(_STATUS_JS):
        kinds: dict[str, int] = {}
        for m in s["muted"]:
            key = _digits(m)[:60]
            kinds[key] = kinds.get(key, 0) + 1
        lines.append(f"  見出し「{_digits(s['title'])}」: 口座 {s['rows']} 件。補足の文字の形: {kinds}")
    for f in page.evaluate(_FLASH_JS):
        lines.append(f"  お知らせ: {_digits(f)[:120]}")
    return lines


def _settle(page, out) -> None:
    """画面の読み込みを待つ。通信が続いて静かにならなくても、止めずに先へ進む。"""
    try:
        page.wait_for_load_state("networkidle", timeout=20_000)
    except PlaywrightTimeout:
        out("  （20秒待っても通信が続いていたので、待つのをやめて先へ進みました）")


def _watch(page, out, minutes: int, zaim_requests: list[str]) -> None:
    """「データを更新する」を押し、そのあとの画面の状態の移り変わりを記録する。"""
    page.goto("https://zaim.net/online_accounts")
    _settle(page, out)
    out("=== 押す前の状態")
    for line in _status_lines(page):
        out(line)
    dialogs: list[str] = []

    def on_dialog(d) -> None:
        dialogs.append(f"{d.type}「{_digits(d.message)[:80]}」")
        d.accept()

    page.on("dialog", on_dialog)
    zaim_requests.clear()
    button = page.locator(RENEWAL_BUTTON)
    out(f"「データを更新する」のボタン: {button.count()} 個")
    button.first.click()
    _settle(page, out)
    page.wait_for_timeout(3000)
    out(f"=== 押した直後: 確認のダイアログ {dialogs}、URL の形 {mask_url(page.url)}")
    for line in _status_lines(page):
        out(line)
    # 1分間は再読み込みせず、画面が自分で状態を問い合わせるかを見る
    page.wait_for_timeout(60_000)
    out("押してから1分間の zaim.net との通信:")
    for r in sorted(set(zaim_requests)):
        out(f"  {r}")
    previous: list[str] = []
    for n in range(1, minutes * 2 + 1):
        page.goto("https://zaim.net/online_accounts")
        _settle(page, out)
        now = _status_lines(page)
        if now != previous:
            out(f"=== 押してから約 {1 + (n - 1) * 0.5:.1f} 分後（変わったときだけ記録）")
            for line in now:
                out(line)
            previous = now
        page.wait_for_timeout(30_000)
    out(f"=== {minutes} 分見守って終わりました")


def main() -> int:
    parser = argparse.ArgumentParser(description="入出金データの「更新」ボタンの場所を調べる")
    parser.add_argument("--manual-login", action="store_true", help="ログインを自分の手で行う")
    parser.add_argument("--press", action="store_true",
                        help="「データを更新する」を実際に押し、そのあとの状態の移り変わりを記録する（家計のデータは変えない）")
    parser.add_argument("--watch", type=int, default=10, metavar="分", help="--press のあとに見守る時間（既定: 10 分）")
    args = parser.parse_args()
    lines: list[str] = []
    report = OUT_DIR / ("press.txt" if args.press else "report.txt")

    def out(text: str = "") -> None:
        """画面に出し、記録のファイルにも書く（途中で止まっても、そこまでの記録を残すため毎回書く）。"""
        print(text)
        lines.append(text)
        report.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")

    try:
        settings = load_settings()
    except ConfigError as e:
        print(e)
        return 1
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out(f"開始: {'--press（押して見守る）' if args.press else '調べるだけ'}")
    with sync_playwright() as p:
        browser = zb.launch(p)
        try:
            page = zb.new_context(browser).new_page()
            zb.ensure_login(page, settings, manual=args.manual_login)
            requests: list[str] = []
            zaim_requests: list[str] = []

            def on_request(req: Request) -> None:
                if req.resource_type in ("xhr", "fetch", "document"):
                    text = f"{req.method} {mask_url(req.url)}（{req.resource_type}）"
                    requests.append(text)
                    if req.url.startswith("https://zaim.net/"):
                        zaim_requests.append(text)

            page.on("request", on_request)
            if args.press:
                _watch(page, out, args.watch, zaim_requests)
                return_text = "「データを更新する」を押しました（銀行・カードからの取り込みを頼んだだけで、明細は変えていません）。"
            else:
                return_text = "ボタンは押していないので、Zaim のデータは変わっていません。"
            for name, url in ([] if args.press else PAGES):
                requests.clear()
                page.goto(url)
                page.wait_for_load_state("networkidle")
                page.wait_for_timeout(2000)
                out(f"=== {name}: 開いた URL の形 {mask_url(page.url)}")
                (OUT_DIR / f"{name}.masked.html").write_text(mask_html(page.content()), encoding="utf-8", newline="\n")
                found = page.evaluate(_FIND_JS, list(WORDS))
                out(f"「{'・'.join(WORDS)}」の文字を持つボタン・リンク: {len(found)} 個")
                for n, f in enumerate(found, 1):
                    attrs = {k: _mask_attr(k, v) for k, v in f["attrs"].items()}
                    out(f"  [{n}] <{f['tag']}> 文字「{_mask_text(f['text'])}」"
                        + (f" 補足「{_mask_text(f['extra'])}」" if f["extra"] else "")
                        + (f" リンク先 {mask_url(f['href'])}" if f["href"] else "")
                        + (f" フォーム {f['form']['method'] or 'get'} {mask_url(f['form']['action'])}" if f["form"] else "")
                        + f" 見える {f['visible']} 押せない {f['disabled']}")
                    out(f"      属性: {attrs}")
                    out(f"      囲む要素: {' < '.join(_mask_text(c) for c in f['chain'])}")
                uniq = sorted(set(requests))
                out(f"開いたときの通信: {len(uniq)} 種類")
                for r in uniq[:40]:
                    out(f"  {r}")
                out("連携サービスの状態:" if name == "online_accounts" else "")
                if name == "online_accounts":
                    for line in _status_lines(page):
                        out(line)
                out()
        except (ConfigError, zb.LoginError) as e:
            out(f"ログインできませんでした: {e}")
            return_text = ""
        except Exception as e:  # 調べるためのスクリプトなので、何が起きたかを記録に残して終える
            out(f"途中で止まりました: {type(e).__name__}: {_digits(str(e))[:500]}")
            return_text = ""
        finally:
            browser.close()
    print(f"結果: {report}（口座の名前は含まず、数字は伏せてあるので、共有してかまいません）")
    if return_text:
        print(return_text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
