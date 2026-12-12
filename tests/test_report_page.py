"""レポートの HTML を、ブラウザ（Playwright の Chromium、画面なし）で開いて、画面の処理が動くかを確かめる。
データは架空のもの。グラフの部品（plotly.js）は、大きいので、何もしない代わりのものにする。"""

import tempfile
import unittest
from pathlib import Path

from playwright.sync_api import sync_playwright

from zaim_tool.db import connect
from zaim_tool.report import build_payload, render_html

LOG = {
    "runs": [{"id": 16, "kind": "classify", "mode": "weekly", "started_at": "2026-12-12T21:40:00", "status": "error"},
             {"id": 18, "kind": "classify", "mode": "weekly", "started_at": "2026-12-12T22:30:00", "status": "ok"}],
    "changes": [
        {"run": 18, "money_id": 111, "date": "2026-12-03", "place": "架空回線", "name": None, "amount": 5280,
         "before": "その他 / 未分類", "after": "生活インフラ / インターネット", "now": "生活インフラ / インターネット",
         "source": "rule", "confidence": None, "reason": "ルール net", "status": "verified", "at": "x"},
        {"run": 16, "money_id": 112, "date": "2026-10-14", "place": "架空スポーツ店<b>", "name": "ケース", "amount": 1980,
         "before": "その他 / 未分類", "after": "娯楽 / スポーツ・アウトドア", "now": "娯楽 / その他",
         "source": "claude", "confidence": 0.85, "reason": "スポーツ用品", "status": "verified", "at": "x"},
    ],
    "pending": [
        {"money_id": 201, "date": "2026-12-05", "place": "架空商事", "name": None, "amount": 3300, "now": "その他 / 未分類",
         "suggested": None, "confidence": None, "reason": None, "state": "error", "at": "x"},
    ],
}


class ReportPageTest(unittest.TestCase):
    def setUp(self):
        with tempfile.TemporaryDirectory() as d:
            conn = connect(Path(d) / "t.db")
            self.payload = build_payload(conn, "2025-01-01")
            conn.close()

    def open(self, payload):
        errors: list[str] = []
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                page = browser.new_page()
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.set_content(render_html(payload, plotly_js="window.Plotly = { react() {} };"))
                page.click('nav.tabs button[data-tab="log"]')
                result = {
                    "pending": page.locator("#pending tbody tr").count(),
                    "changes": page.locator("#changes tbody tr").count(),
                    "runs": page.locator("#log-run option").count(),
                    "bold": page.locator("#changes b").count(),
                    "now": page.locator("#changes", has_text="今は 娯楽 / その他").count(),
                }
                if result["runs"] > 1:
                    page.select_option("#log-run", "16")
                    result["changes_16"] = page.locator("#changes tbody tr").count()
            finally:
                browser.close()
        return errors, result

    def test_分類ログを表示する(self):
        errors, result = self.open({**self.payload, "log": LOG})
        self.assertEqual(errors, [])
        self.assertEqual(result, {"pending": 1, "changes": 2, "runs": 3, "bold": 0, "now": 1, "changes_16": 1})

    def test_記録が無くても動く(self):
        errors, result = self.open(self.payload)
        self.assertEqual(errors, [])
        self.assertEqual((result["pending"], result["changes"]), (0, 0))


if __name__ == "__main__":
    unittest.main()
