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



class StructureTest(unittest.TestCase):
    def test_JSONは項目名と型だけにする(self):
        from zaim_tool.structure import describe_json

        data = {
            "money": [
                {"id": 12345678901, "date": "2026-10-03", "place": "セブン-イレブン", "amount": 150},
                {"id": 12345678902, "date": "2026-10-04", "place": "スーパー", "amount": 2000, "genre_id": 10101},
            ],
            "byId": {"111": {"name": "食費"}, "222": {"name": "交通"}},
        }
        text = "\n".join(describe_json(data))
        for secret in ("セブン", "スーパー", "12345678901", "2026-10-03", "150", "食費"):
            self.assertNotIn(secret, text)
        self.assertIn("[2件] 要素:", text)
        self.assertIn("id: int(11桁)", text)
        self.assertIn("date: str(日付)", text)
        self.assertIn("genre_id: int(5桁)", text)  # 2件目にだけある項目も拾う
        self.assertIn("{<数字のキー> × 2件}:", text)

    def test_フォームは項目名と型だけにする(self):
        from zaim_tool.structure import describe_body

        body = "utf8=%E2%9C%93&_method=patch&items%5B0%5D%5Bgenre_id%5D=10101&items%5B0%5D%5Bname%5D=%E3%81%8A%E3%81%AB%E3%81%8E%E3%82%8A&authenticity_token=SECRET"
        lines = describe_body(body, "application/x-www-form-urlencoded")
        self.assertIn("items[0][genre_id]: str(数字5桁)", lines)
        self.assertIn('_method: "patch"', lines)
        self.assertIn("items[0][name]: str", lines)
        self.assertNotIn("SECRET", "\n".join(lines))
        self.assertNotIn("おにぎり", "\n".join(lines))

    def test_HTMLに埋め込まれたJSONを取り出す(self):
        from zaim_tool.structure import extract_embedded_json

        html = (
            '<div data-react-props="{&quot;items&quot;:[{&quot;id&quot;:1}]}"></div>'
            "<div data-props='{\"b\": 2}'></div>"
            '<script type="application/json">{"a": 1}</script>'
        )
        found = extract_embedded_json(html)
        self.assertEqual([w for w, _ in found], ["script #0（application/json）", "属性 data-react-props", "属性 data-props"])
        self.assertEqual(found[1][1], {"items": [{"id": 1}]})

    def test_スクリプトの中のJSONを取り出す(self):
        from zaim_tool.structure import extract_embedded_json, summarize_scripts

        html = (
            '<script src="/x.js"></script>'
            '<script>var genres = [{"id": 10101, "name": "食料品"}]; '
            'window.gon = {"user": {"id": 1}}; x = JSON.parse(\'{"a": [1, 2]}\');</script>'
        )
        found = extract_embedded_json(html)
        self.assertEqual([w for w, _ in found], ["script #1 の genres", "script #1 の window.gon", "script #1 の JSON.parse"])
        self.assertEqual(found[0][1][0]["id"], 10101)
        self.assertEqual(found[2][1], {"a": [1, 2]})
        self.assertIn("1 個", summarize_scripts(html))

    def test_クエリの値は型だけにする(self):
        from zaim_tool.structure import describe_url

        self.assertEqual(
            describe_url("https://zaim.net/money/details?month=202610&q=%E3%81%8A"),
            "https://zaim.net/money/details?month=str(数字6桁)&q=str",
        )

    def test_URLの日本語と数字を伏せる(self):
        self.assertEqual(mask_url("/places/セブン/123"), "/places/＊/000")
        self.assertEqual(mask_url("/places/%E3%82%BB/1"), "/places/＊/0")
        self.assertIn('data-url="/money/00000/edit"', mask_html('<i data-url="/money/12345/edit"></i>'))

    def test_ヘッダーは名前だけにする(self):
        from tools.explore_network import describe_headers

        text = describe_headers({
            "x-csrf-token": "SECRET1",
            "cookie": "session=SECRET2",
            "x-requested-with": "XMLHttpRequest",
            "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
            ":authority": "zaim.net",
        })
        self.assertEqual(
            text,
            "content-type=application/x-www-form-urlencoded, cookie, x-csrf-token, x-requested-with=XMLHttpRequest",
        )

    def test_対象の通信先(self):
        from tools.explore_network import is_target_host

        self.assertTrue(is_target_host("https://zaim.net/money"))
        self.assertTrue(is_target_host("https://content.zaim.net/x"))
        self.assertTrue(is_target_host("https://id.kufu.jp/x"))
        self.assertFalse(is_target_host("https://securepubads.g.doubleclick.net/x"))
        self.assertFalse(is_target_host("https://evilzaim.net/x"))


class ZaimWebTest(unittest.TestCase):
    def test_スクリプトの値を名前で取り出す(self):
        from zaim_tool.zaim_web import find_js_value

        html = '<script>var NotReceipt = {"x": 1}; var Receipt = {"id": 5, "items": [{"genre_id": 7}]};</script>'
        self.assertEqual(find_js_value(html, "Receipt"), {"id": 5, "items": [{"genre_id": 7}]})
        self.assertIsNone(find_js_value(html, "Genres"))

    def test_月の値(self):
        from datetime import date

        from zaim_tool.zaim_web import month_key, previous_month

        self.assertEqual(month_key(date(2026, 3, 9)), "202603")
        self.assertEqual(previous_month(date(2026, 1, 15)), date(2025, 12, 1))
        self.assertEqual(previous_month(date(2026, 11, 3)), date(2026, 10, 1))

    def test_試験に使える明細(self):
        from zaim_tool.zaim_web import pick_candidates

        items = [
            {"id": 1, "mode": "payment", "child_ids": [], "parsed_date": "2026-10-01"},
            {"id": 2, "mode": "payment", "child_ids": [], "parsed_date": "2026-10-05"},
            {"id": 3, "mode": "income", "child_ids": [], "parsed_date": "2026-10-06"},
            {"id": 4, "mode": "payment", "child_ids": [9], "parsed_date": "2026-10-07"},
        ]
        self.assertEqual([i["id"] for i in pick_candidates(items)], [2, 1])

    def test_変更先のジャンルは同じカテゴリを優先する(self):
        from zaim_tool.zaim_web import choose_other_genre

        genres = [
            {"id": 1, "category_id": 10},
            {"id": 2, "category_id": 20},
            {"id": 3, "category_id": 20},
        ]
        self.assertEqual(choose_other_genre(genres, 2)["id"], 3)
        self.assertEqual(choose_other_genre(genres, 1)["id"], 2)  # 同じカテゴリに無ければ、ほかから
        self.assertIsNone(choose_other_genre([{"id": 1, "category_id": 10}], 1))

    def test_ジャンル以外の変化を見つける(self):
        from zaim_tool.zaim_web import compare_receipts

        before = {"id": 1, "date": "2026-10-01", "place": "A", "items": [{"id": 9, "genre_id": 1, "amount": 100}]}
        same = {"id": 1, "date": "2026-10-01", "place": "A", "items": [{"id": 9, "genre_id": 2, "amount": 100}]}
        broken = {"id": 1, "date": "2026-10-01", "place": "B", "items": [{"id": 9, "genre_id": 2, "amount": 0}]}
        self.assertEqual(compare_receipts(before, same), [])
        self.assertEqual(compare_receipts(before, broken), ["place", "items[0].amount"])
        self.assertEqual(compare_receipts(before, {**same, "items": []}), ["items の件数"])


if __name__ == "__main__":
    unittest.main()
