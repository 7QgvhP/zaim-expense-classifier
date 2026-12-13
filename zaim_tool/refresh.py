"""連携サービスの「データを更新する」を押し、銀行・カードからの取り込みが終わるのを待つ。

調査（tools/explore_refresh.py）で分かったこと:
- 連携サービスの画面（/online_accounts）に、すべての口座をまとめて更新するボタンが1つある
  （フォーム POST /online_accounts/renewal。押すと確認のダイアログが出る）。
- 口座は、状態ごとのまとまり（見出し＋表）に分かれて並ぶ。取り込み中の口座は「更新中」のまとまりに入る。
- 押すとすぐ「更新中」が現れ、すべての取り込みが終わると「更新中」が無くなる（調査では約4.5分）。
- 自動取得に対応していない口座は「自分で更新」「更新再開の操作待ち」に入り、ツールからは更新できない。

明細のジャンルなど、家計のデータは変えない（取り込みを Zaim に頼むだけ）。口座やサービスの名前は読まない。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # 週次の通知の部分からも読むので、Playwright は型のためだけに読む
    from playwright.sync_api import Page

ONLINE_ACCOUNTS_URL = "https://zaim.net/online_accounts"
RENEWAL_BUTTON = 'form[action="/online_accounts/renewal"] button[type="submit"]'
# 取り込み中の口座のまとまりの見出し
UPDATING_TITLE = "更新中"
# 利用者が自分で操作しないと更新されない口座のまとまりの見出し
MANUAL_TITLES = ("自分で更新", "更新再開の操作待ち")
# 取り込みの終わりを待つ長さの上限（秒）。過ぎたら、待つのをやめて先へ進む
REFRESH_TIMEOUT_S = 15 * 60
# 状態を確かめる間隔（秒）。そのたびに画面を読み込み直す
REFRESH_POLL_S = 30

# まとまりごとに、見出しと口座の数を読む（口座の名前は読まない）
_STATUS_JS = """() => Array.from(document.querySelectorAll('[class*="OnlineAccountStatusBar-module__onlineAccountStatusBar"]'))
  .map(bar => {
    const title = bar.querySelector('[class*="OnlineAccountStatusBar-module__title"]');
    let table = bar.nextElementSibling;
    while (table && table.tagName !== 'TABLE') table = table.nextElementSibling;
    return {title: title ? title.textContent.trim() : '', rows: table ? table.querySelectorAll('tr').length : 0};
  })"""


@dataclass
class Group:
    """連携サービスの画面の、状態のまとまり。"""

    title: str
    rows: int


@dataclass
class RefreshResult:
    pressed: bool = False
    finished: bool = False
    seconds: float = 0.0
    manual: int = 0
    problem: str = ""

    def notes(self) -> list[str]:
        """通知に書くこと（何も無ければ空）。"""
        notes = []
        if self.problem:
            notes.append(self.problem)
        elif self.pressed and not self.finished:
            notes.append(f"取り込みが {REFRESH_TIMEOUT_S // 60} 分で終わらず、途中のデータで同期しました")
        if self.manual:
            notes.append(f"自分で更新が必要な口座 {self.manual} 件")
        return notes


def count_rows(groups: list[Group], titles: tuple[str, ...]) -> int:
    """見出しが titles のどれかに当たるまとまりの、口座の数の合計。"""
    return sum(g.rows for g in groups if g.title in titles)


def read_groups(page: Page) -> list[Group]:
    return [Group(g["title"], int(g["rows"])) for g in page.evaluate(_STATUS_JS)]


def _describe(groups: list[Group]) -> str:
    return "、".join(f"{g.title} {g.rows} 件" for g in groups) or "まとまりが見つかりません"


def _open(page: Page, url: str) -> list[Group]:
    page.goto(url)
    try:
        page.wait_for_load_state("networkidle", timeout=20_000)
    except Exception:  # 通信が続いていても、画面は読めるので先へ進む
        pass
    return read_groups(page)


def refresh_accounts(
    page: Page,
    out: Callable[[str], None] = print,
    url: str = ONLINE_ACCOUNTS_URL,
    timeout_s: float = REFRESH_TIMEOUT_S,
    poll_s: float = REFRESH_POLL_S,
    now: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] | None = None,
) -> RefreshResult:
    """「データを更新する」を押し、「更新中」の口座が無くなるまで（最長 timeout_s 秒）待つ。

    ボタンが無いときは、押さずに返す（problem は空。ログにだけ書く）。
    """
    sleep = sleep or (lambda s: page.wait_for_timeout(s * 1000))
    result = RefreshResult()
    groups = _open(page, url)
    out(f"押す前の連携サービスの状態: {_describe(groups)}")
    button = page.locator(RENEWAL_BUTTON)
    if button.count() == 0:
        out("「データを更新する」のボタンが見つからないので、更新せずに同期します。")
        result.manual = count_rows(groups, MANUAL_TITLES)
        return result
    page.once("dialog", lambda d: d.accept())  # 「まとめて更新します。…よろしいですか?」に OK を選ぶ
    button.first.click()
    try:
        page.wait_for_load_state("networkidle", timeout=20_000)
    except Exception:
        pass
    result.pressed = True
    start = now()
    out("「データを更新する」を押しました。取り込みが終わるのを待ちます。")
    while True:
        groups = read_groups(page)
        result.seconds = now() - start
        updating = count_rows(groups, (UPDATING_TITLE,))
        if updating == 0:
            result.finished = True
            break
        if result.seconds >= timeout_s:
            out(f"{timeout_s / 60:.0f} 分待っても「更新中」の口座が {updating} 件残っているので、待つのをやめます。")
            break
        sleep(poll_s)
        groups = _open(page, url)
        out(f"  約 {(now() - start) / 60:.1f} 分: {_describe(groups)}")
    result.manual = count_rows(groups, MANUAL_TITLES)
    if result.finished:
        out(f"取り込みが終わりました（約 {result.seconds / 60:.1f} 分）。")
    if result.manual:
        out(f"自分で更新が必要な口座が {result.manual} 件あります（Zaim の連携サービスの画面で更新してください）。")
    return result
