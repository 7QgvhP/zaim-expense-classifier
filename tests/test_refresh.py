"""連携サービスの「データを更新する」を押して待つ処理のテスト。本物の Zaim ではなく、
連携サービスの画面を真似た手元の HTML を、ブラウザ（Playwright の Chromium、画面なし）で開いて確かめる。"""

import unittest

from playwright.sync_api import sync_playwright

from zaim_tool.refresh import MANUAL_TITLES, Group, RefreshResult, count_rows, refresh_accounts

URL = "https://zaim.net/online_accounts"


def page_html(groups: list[tuple[str, int]], button: bool = True) -> str:
    """状態のまとまり（見出しと口座の数）を並べた、連携サービスの画面の真似。"""
    body = ""
    for title, rows in groups:
        body += (f'<div class="OnlineAccountStatusBar-module__onlineAccountStatusBar___a">'
                 f'<span class="OnlineAccountStatusBar-module__title___b">{title}</span></div>'
                 f'<table class="OnlineAccountList-module__table___c">{"<tr><td>口座</td></tr>" * rows}</table>')
    form = ('<form action="/online_accounts/renewal" method="post">'
            '<button type="submit" onclick="return confirm(\'まとめて更新します。よろしいですか?\')">データを更新する</button>'
            '</form>') if button else ""
    return f"<html><body>{form}{body}</body></html>"


class FakeZaim:
    """画面を開くたびに、用意した状態を順に返す。押されたか（POST が来たか）も覚える。"""

    def __init__(self, states: list[list[tuple[str, int]]], button: bool = True):
        self.states, self.button, self.opened, self.posted = states, button, 0, False

    def handle(self, route):
        if route.request.method == "POST":
            self.posted = True
        state = self.states[min(self.opened, len(self.states) - 1)]
        self.opened += 1
        route.fulfill(status=200, content_type="text/html; charset=utf-8", body=page_html(state, self.button))


class RefreshTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def setUp(self):
        self.page = self.browser.new_page()
        self.clock = 0.0
        self.log: list[str] = []

    def tearDown(self):
        self.page.close()

    def sleep(self, seconds: float) -> None:
        self.clock += seconds

    def run_refresh(self, zaim: FakeZaim, timeout_s: float = 900) -> RefreshResult:
        self.page.route("https://zaim.net/**", zaim.handle)
        return refresh_accounts(self.page, out=self.log.append, timeout_s=timeout_s, poll_s=30,
                                now=lambda: self.clock, sleep=self.sleep)

    def test_更新中が無くなるまで待つ(self):
        zaim = FakeZaim([
            [("更新再開の操作待ち", 1), ("3日以内に更新予定", 9)],  # 押す前
            [("更新中", 7), ("更新再開の操作待ち", 1), ("3日以内に更新予定", 2)],  # 押した直後
            [("更新中", 1), ("更新再開の操作待ち", 1), ("3日以内に更新予定", 8)],
            [("自分で更新", 1), ("3日以内に更新予定", 9)],
        ])
        result = self.run_refresh(zaim)
        self.assertTrue(zaim.posted)
        self.assertTrue(result.pressed)
        self.assertTrue(result.finished)
        self.assertEqual(result.seconds, 60)
        self.assertEqual(result.manual, 1)
        self.assertEqual(result.notes(), ["自分で更新が必要な口座 1 件"])

    def test_時間の上限を過ぎたら待つのをやめる(self):
        zaim = FakeZaim([[("3日以内に更新予定", 5)], [("更新中", 5)]])
        result = self.run_refresh(zaim, timeout_s=90)
        self.assertTrue(result.pressed)
        self.assertFalse(result.finished)
        self.assertEqual(result.seconds, 90)
        self.assertIn("15 分で終わらず", result.notes()[0])

    def test_ボタンが無ければ押さない(self):
        zaim = FakeZaim([[("自分で更新", 2), ("3日以内に更新予定", 5)]], button=False)
        result = self.run_refresh(zaim)
        self.assertFalse(zaim.posted)
        self.assertFalse(result.pressed)
        self.assertEqual(result.manual, 2)
        self.assertEqual(result.notes(), ["自分で更新が必要な口座 2 件"])
        self.assertIn("ボタンが見つからない", self.log[-1])

    def test_自分で更新の口座を数える(self):
        groups = [Group("自分で更新", 1), Group("更新再開の操作待ち", 2), Group("更新中", 3)]
        self.assertEqual(count_rows(groups, MANUAL_TITLES), 3)


if __name__ == "__main__":
    unittest.main()
