"""フェーズ0の補助関数のテスト（標準の unittest で実行する）。"""

import io
import tempfile
import zipfile
import unittest
from pathlib import Path

from zaim_tool.csv_inspect import find_columns, inspect_csv, pick_csv, read_csv_text
from zaim_tool.html_mask import mask_html, mask_url

SAMPLE_CSV = (
    "日付,方法,カテゴリ,カテゴリの内訳,支払元,入金先,品目,メモ,お店,支出\n"
    "2026-10-03,payment,食費,コンビニ,カードB,,おにぎり,,セブン-イレブン,150\n"
    "2026-10-01,payment,食費,食料品,,,,,スーパー,2000\n"
    "2026-10-25,income,給与,,,銀行A,,,,\n"
)


class CsvInspectTest(unittest.TestCase):
    def test_列を推測して集計する(self):
        info = inspect_csv(SAMPLE_CSV)
        self.assertEqual(info["total"], 3)
        self.assertEqual(info["columns"]["genre"], "カテゴリの内訳")
        self.assertEqual(info["by_mode"], {"payment": 2, "income": 1})
        self.assertEqual(info["by_from_account"], {"（空）": 2, "カードB": 1})
        self.assertEqual((info["date_from"], info["date_to"]), ("2026-10-01", "2026-10-25"))
        self.assertFalse(info["has_id"])

    def test_個人データを結果に含めない(self):
        info = inspect_csv(SAMPLE_CSV)
        self.assertNotIn("セブン-イレブン", repr(info))
        self.assertNotIn("おにぎり", repr(info))

    def test_無い列はNone(self):
        cols = find_columns(["日付", "金額"])
        self.assertEqual(cols["date"], "日付")
        self.assertIsNone(cols["category"])

    def test_ShiftJISも読める(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "z.csv"
            path.write_bytes(SAMPLE_CSV.encode("cp932"))
            text, enc = read_csv_text(path)
            self.assertEqual(enc, "cp932")
            self.assertEqual(inspect_csv(text)["total"], 3)


class PickCsvTest(unittest.TestCase):
    def test_家計簿のCSVだけを受け取る(self):
        self.assertEqual(pick_csv(SAMPLE_CSV.encode("cp932")), ("", SAMPLE_CSV.encode("cp932")))

    def test_スクリプトや画面は除外する(self):
        junk = b'window.cfg={rc_enable:"y", bg_snapshot_delay_ms:"500", a:1, b:2}'
        self.assertIsNone(pick_csv(junk))
        self.assertIsNone(pick_csv("<html><body>日付,a,b</body></html>".encode()))
        self.assertIsNone(pick_csv(b"\x89PNG\r\n\x1a\n\x00\x00"))
        self.assertIsNone(pick_csv(b""))

    def test_ZIPの中のCSVを取り出す(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("readme.txt", "x")
            zf.writestr("zaim_2026.csv", SAMPLE_CSV.encode("cp932"))
        self.assertEqual(pick_csv(buf.getvalue()), ("zaim_2026.csv", SAMPLE_CSV.encode("cp932")))

    def test_CSVの無いZIPや壊れたZIPは除外する(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("readme.txt", "x")
        self.assertIsNone(pick_csv(buf.getvalue()))
        self.assertIsNone(pick_csv(b"PK\x03\x04broken"))


class HtmlMaskTest(unittest.TestCase):
    def test_個人データを伏せて構造を残す(self):
        html = (
            '<div class="row" data-id="12345"><a href="/money/12345/edit?date=2026-10-03">'
            "セブン-イレブン</a><span class=\"amount\">1,500円</span>"
            '<input type="hidden" name="authenticity_token" value="SECRET">'
            "<button type=\"submit\">保存する</button><label>カテゴリ</label>"
            "<script>var data = {store: 'セブン'};</script></div>"
        )
        out = mask_html(html)
        # 個人データ・秘密の値が残っていない
        for secret in ("セブン", "1,500", "12345", "2026-10-03", "SECRET"):
            self.assertNotIn(secret, out)
        # 構造と UI の表記は残る
        self.assertIn('class="row"', out)
        self.assertIn('href="/money/00000/edit?date=＊"', out)
        self.assertIn('name="authenticity_token"', out)
        self.assertIn("保存する", out)
        self.assertIn("<label>カテゴリ</label>", out)
        self.assertNotIn("<script", out)

    def test_URLのクエリを伏せる(self):
        self.assertEqual(mask_url("https://zaim.net/money?month=202610&id=9"), "https://zaim.net/money?month=＊&id=＊")


class IsAppUrlTest(unittest.TestCase):
    def test_ログイン後の画面だけを真とする(self):
        from zaim_tool.browser import is_app_url

        self.assertTrue(is_app_url("https://zaim.net/home"))
        self.assertTrue(is_app_url("https://zaim.net/money?month=202610"))
        # ログイン画面・認証サーバー・くふうIDは、ログイン前とみなす
        self.assertFalse(is_app_url("https://zaim.net/user_session/new"))
        self.assertFalse(is_app_url("https://auth.zaim.net/users/auth"))
        self.assertFalse(is_app_url("https://id.kufu.jp/signin?return=https://zaim.net/home"))


if __name__ == "__main__":
    unittest.main()
