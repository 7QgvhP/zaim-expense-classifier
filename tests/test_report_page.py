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


# 凡例の操作を真似るため、グラフの部品の代わりに、受け取ったデータ・レイアウトと見張りの登録を覚えるものを使う
FAKE_PLOTLY = """window.Plotly = {
    react(id, data, layout) {
        const gd = document.getElementById(id); gd.data = data; gd.layout = layout;
        if (!gd.on) { gd.handlers = {}; gd.on = (ev, f) => { gd.handlers[ev] = f; }; } },
    relayout(gd, update) { Object.assign(gd.layout, update); } };"""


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

    def test_推移で1つのカテゴリだけにするとジャンル別に掘り下げる(self):
        # 凡例の操作を真似るため、グラフの部品の代わりに、受け取ったデータと見張りの登録を覚えるものを使う
        rows = [["2026-11", "payment", "食費", "食料品", "all", 3000], ["2026-11", "payment", "食費", "外食", "all", 2000],
                ["2026-11", "payment", "交通", "電車", "all", 1000]]
        payload = {**self.payload, "months": ["2026-11"], "rows": rows,
                   "categories": {"payment": ["食費", "交通"], "income": []},
                   "genres": {"payment|食費": ["食料品", "外食"], "payment|交通": ["電車"]}}
        errors: list[str] = []
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                page = browser.new_page()
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.set_content(render_html(payload, plotly_js=FAKE_PLOTLY))
                names = lambda: page.evaluate("document.getElementById('c-trend').data.map(t => t.name)")
                self.assertEqual(names(), ["食費", "交通"])
                self.assertTrue(page.locator("#trend-back").is_hidden())
                # 「交通」を凡例で隠し、「食費」だけにする
                page.evaluate("""() => { const gd = document.getElementById('c-trend');
                    gd.data[1].visible = 'legendonly'; gd.handlers.plotly_restyle(); }""")
                self.assertEqual(page.input_value("#category"), "食費")
                self.assertEqual(sorted(names()), ["外食", "食料品"])
                self.assertEqual(page.text_content("#t-trend"), "支出の推移")  # 見出しは変えない
                self.assertIn("「食費」のジャンル別", page.text_content("#s-trend"))
                self.assertIn("「食費」のジャンル別", page.text_content("#t-share"))  # ほかのグラフも切り替わる
                # ジャンル別のときは、凡例で1つにしても、さらには掘り下げない
                page.evaluate("""() => { const gd = document.getElementById('c-trend');
                    gd.data[1].visible = 'legendonly'; gd.handlers.plotly_restyle(); }""")
                self.assertEqual(page.input_value("#category"), "食費")
                page.click("#trend-back")
                self.assertEqual(page.input_value("#category"), "")
                self.assertEqual(names(), ["食費", "交通"])
                self.assertTrue(page.locator("#trend-back").is_hidden())
            finally:
                browser.close()
        self.assertEqual(errors, [])

    def test_構成比で1つのカテゴリだけにするとジャンル別に掘り下げる(self):
        rows = [["2026-11", "payment", "食費", "食料品", "all", 3000], ["2026-11", "payment", "食費", "外食", "all", 2000],
                ["2026-11", "payment", "交通", "電車", "all", 1000], ["2026-11", "payment", "娯楽", "本", "all", 500]]
        payload = {**self.payload, "months": ["2026-11"], "rows": rows,
                   "categories": {"payment": ["食費", "交通", "娯楽"], "income": []},
                   "genres": {"payment|食費": ["食料品", "外食"], "payment|交通": ["電車"], "payment|娯楽": ["本"]}}
        errors: list[str] = []
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                page = browser.new_page()
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.set_content(render_html(payload, plotly_js=FAKE_PLOTLY))
                labels = lambda: page.evaluate("document.getElementById('c-share').data[0].labels")
                hide = lambda names: page.evaluate("""(names) => {
                    document.getElementById('c-share').handlers.plotly_relayout({ hiddenlabels: names }); }""", names)
                self.assertEqual(labels(), ["食費", "交通", "娯楽"])
                self.assertTrue(page.locator("#share-back").is_hidden())
                hide(["交通"])  # まだ2つ残っているので、掘り下げない
                self.assertEqual(page.input_value("#category"), "")
                hide(["交通", "娯楽"])  # 「食費」だけになった
                self.assertEqual(page.input_value("#category"), "食費")
                self.assertEqual(labels(), ["食料品", "外食"])
                self.assertIn("「食費」のジャンル別", page.text_content("#s-trend"))  # 推移も切り替わる
                self.assertEqual(page.text_content("#t-trend"), "支出の推移")
                hide(["外食"])  # ジャンル別のときは、さらには掘り下げない
                self.assertEqual(page.input_value("#category"), "食費")
                page.click("#share-back")
                self.assertEqual(page.input_value("#category"), "")
                self.assertEqual(labels(), ["食費", "交通", "娯楽"])
            finally:
                browser.close()
        self.assertEqual(errors, [])

    def test_推移に今月を除いた平均を点線で出す(self):
        rows = [["2026-10", "payment", "食費", "食料品", "all", 3000], ["2026-10", "payment", "交通", "電車", "all", 1000],
                ["2026-11", "payment", "食費", "食料品", "all", 5000],
                ["2026-12", "payment", "食費", "食料品", "all", 100]]  # 今月（途中）は平均に含めない
        payload = {**self.payload, "generated_at": "2026-12-20T09:00", "months": ["2026-10", "2026-11", "2026-12"],
                   "rows": rows, "categories": {"payment": ["食費", "交通"], "income": []},
                   "genres": {"payment|食費": ["食料品"], "payment|交通": ["電車"]}}
        errors: list[str] = []
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                page = browser.new_page()
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.set_content(render_html(payload, plotly_js=FAKE_PLOTLY))
                mark = lambda: page.evaluate("document.getElementById('c-trend').layout.shapes.map(s => s.y0)")
                self.assertEqual(mark(), [4500])  # (3000+1000+5000) / 2か月
                # 凡例で「交通」を隠すと、表示中の「食費」だけで計算し直す
                page.evaluate("""() => { const gd = document.getElementById('c-trend');
                    gd.data[1].visible = 'legendonly'; gd.handlers.plotly_restyle(); }""")
                self.assertEqual(page.input_value("#category"), "食費")  # 1つになったので掘り下げる
                self.assertEqual(mark(), [4000])
                # 単位を「年」にすると、今年しかないので平均を出さない
                page.click('#unit-seg button[data-value="year"]')
                self.assertEqual(mark(), [])
            finally:
                browser.close()
        self.assertEqual(errors, [])

    def test_記録が無くても動く(self):
        errors, result = self.open(self.payload)
        self.assertEqual(errors, [])
        self.assertEqual((result["pending"], result["changes"]), (0, 0))


if __name__ == "__main__":
    unittest.main()
