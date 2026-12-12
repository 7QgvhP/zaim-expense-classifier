"""一覧の画面で、明細の行を探せるかを調べる（読み取るだけ。クリックも保存もしない）。

書き込みで「一覧の中に見つかりませんでした」と止まったときに、原因を見分けるために使う。
  - 一覧が、指定した月を表示しているか
  - 行に付いている data-url の形（数字は N に置き換える）
  - 一覧の枠とページ全体の、スクロールの様子
  - スクロールしながら見えた行の数と、目的の明細が見えたか

使い方:
  python -m tools.check_list --month 202610 --id 10352431425

結果は data/phase0/check_list.txt に保存する。金額・お店などの値は含まず、
数字を伏せた形と件数だけなので、共有してかまわない（明細の番号だけは含む）。
"""

from __future__ import annotations

import argparse
import re
import sys

from playwright.sync_api import sync_playwright

from zaim_tool import browser as zb
from zaim_tool.config import PHASE0_DIR, ConfigError, load_settings
from zaim_tool.zaim_web import MONEY_URL, _SCROLL_JS

OUT = PHASE0_DIR / "check_list.txt"

_STATE_JS = """() => {
  const el = document.querySelector('[class*="SearchResult-module__list"]');
  const title = document.querySelector('[class*="MoneySearchBar-module__monthTitle"]');
  return {
    title: title ? title.textContent.trim() : null,
    list: el ? {scrollTop: el.scrollTop, scrollHeight: el.scrollHeight, clientHeight: el.clientHeight,
                overflowY: getComputedStyle(el).overflowY} : null,
    window: {scrollY: window.scrollY, scrollHeight: document.documentElement.scrollHeight,
             innerHeight: window.innerHeight},
    urls: Array.from(document.querySelectorAll('[data-url]')).map(e => e.getAttribute('data-url') || ''),
  };
}"""

_EXTRA_JS = """() => {
  const root = document.getElementById('root') || document.body;
  const list = document.querySelector('[class*="SearchResult-module__list"]');
  const sel = root.querySelector('select');
  const texts = Array.from(root.querySelectorAll('button, a, [role=button]'))
    .map(e => (e.textContent || '').trim().replace(/[0-9]+/g, 'N')).filter(t => t && t.length <= 20);
  const pagers = Array.from(document.querySelectorAll('[class]'))
    .map(e => e.className.toString())
    .filter(c => /pag|more|next|load/i.test(c)).slice(0, 20);
  return {
    rows: document.querySelectorAll('[class*="SearchResult-module__body"]').length,
    innerHeights: list ? Array.from(list.children).map(c => c.getBoundingClientRect().height) : null,
    order: sel ? {index: sel.selectedIndex, count: sel.options.length} : null,
    controls: Array.from(new Set(texts)).slice(0, 40),
    pagers: Array.from(new Set(pagers)),
  };
}"""


def mask(url: str) -> str:
    """数字を N にして、形だけにする。"""
    return re.sub(r"\d+", "N", url)


def main() -> int:
    parser = argparse.ArgumentParser(description="一覧の画面で、明細の行を探せるかを調べる")
    parser.add_argument("--month", required=True, help="YYYYMM")
    parser.add_argument("--id", type=int, required=True, help="明細の番号")
    args = parser.parse_args()
    lines: list[str] = []

    def out(text: str) -> None:
        print(text)
        lines.append(text)

    try:
        settings = load_settings()
    except ConfigError as e:
        print(e)
        return 1
    with sync_playwright() as p:
        browser = zb.launch(p)
        try:
            page = zb.new_context(browser).new_page()
            zb.ensure_login(page, settings)
            page.goto(f"{MONEY_URL}?month={args.month}")
            page.wait_for_load_state("networkidle")
            page.wait_for_timeout(2000)
            out(f"開いた URL の形: {mask(page.url)}（指定した月が URL に残っている: {args.month in page.url}）")
            state = page.evaluate(_STATE_JS)
            out(f"一覧の上に表示されている月: {state['title']}")
            out(f"一覧の枠: {state['list']}")
            out(f"ページ全体: {state['window']}")
            shapes = sorted({mask(u) for u in state["urls"]})
            out(f"data-url の付いた要素: {len(state['urls'])} 個。形: {shapes[:10]}")
            seen: set[str] = set()
            target = False
            steps = 0
            for steps in range(1, 301):
                state = page.evaluate(_STATE_JS)
                seen |= {m.group(1) for u in state["urls"] if (m := re.search(r"/money/(\d+)", u))}
                target |= any(str(args.id) in u for u in state["urls"])
                if target or not page.evaluate(_SCROLL_JS):
                    break
                page.wait_for_timeout(200)
            state = page.evaluate(_STATE_JS)
            out(f"スクロールの回数: {steps}。止まったときの一覧の枠: {state['list']}、ページ全体: {state['window']}")
            out(f"スクロールしながら見えた明細の数: {len(seen)}")
            out(f"目的の明細（{args.id}）が見えた: {target}")
            out(f"目的の明細の番号が、ページの HTML のどこかにある: {str(args.id) in page.content()}")
            # 一番下で少し待ち、続きが読み込まれるか（無限スクロール）を見る
            page.wait_for_load_state("networkidle")
            page.wait_for_timeout(3000)
            after = page.evaluate(_STATE_JS)
            out(f"一番下で3秒待ったあと: data-url {len(after['urls'])} 個、ページ全体: {after['window']}")
            extra = page.evaluate(_EXTRA_JS)
            out(f"一覧の行の数（SearchResult の body）: {extra['rows']}")
            out(f"一覧の中の行を入れる箱の高さ: {extra['innerHeights']}")
            out(f"並び順の選択: {extra['order']}")
            out(f"一覧のまわりのボタン・リンクの文字（数字は N）: {extra['controls']}")
            out(f"ページ送りらしい要素の class: {extra['pagers']}")
        except zb.LoginError as e:
            out(f"ログインできませんでした: {e}")
        finally:
            browser.close()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"結果: {OUT}（値は含まれていないので、共有してかまいません）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
