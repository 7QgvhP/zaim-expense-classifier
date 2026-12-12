"""一覧の画面で明細の行を探す処理のテスト。本物の Zaim ではなく、仮想スクロールの一覧を真似た手元の HTML を、
ブラウザ（Playwright の Chromium、画面なし）で開いて確かめる。"""

import unittest

from playwright.sync_api import sync_playwright

from zaim_tool.zaim_web import ZaimWebError, find_row, select_genre

# 300 行のうち、見えている行だけを置く一覧（Zaim の SearchResult の list と同じ作り。
# 見出しの行の下に、行を入れる枠があり、スクロールするのはその枠）
VIRTUAL_LIST = """
<div class="SearchResult-module__list___x" style="height:335px; overflow-y:scroll">
  <div style="height:35px">見出し</div>
  <div id="scroller" style="height:300px; overflow:auto; position:relative">
    <div id="inner" style="height:12000px; position:relative"></div>
  </div>
</div>
<script>
  const list = document.getElementById('scroller'), inner = document.getElementById('inner');
  function render() {
    const first = Math.floor(list.scrollTop / 40), last = first + 10;
    inner.innerHTML = '';
    for (let i = first; i < Math.min(last, 300); i++) {
      const row = document.createElement('div');
      row.style.cssText = `position:absolute; top:${i * 40}px; height:40px`;
      row.innerHTML = `<i data-url="/money/${1000 + i}/edit">edit</i>`;
      inner.appendChild(row);
    }
  }
  list.addEventListener('scroll', render);
  render();
</script>
"""


class FindRowTest(unittest.TestCase):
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
        self.page.set_content(VIRTUAL_LIST)

    def tearDown(self):
        self.page.close()

    def test_見えている行はそのまま見つかる(self):
        row = find_row(self.page, 1003)
        self.assertEqual(row.get_attribute("data-url"), "/money/1003/edit")

    def test_下のほうの行はスクロールして見つける(self):
        self.assertEqual(self.page.locator('[data-url*="/money/1250/edit"]').count(), 0)  # 最初は画面に無い
        row = find_row(self.page, 1250)
        self.assertIsNotNone(row)
        self.assertEqual(row.get_attribute("data-url"), "/money/1250/edit")

    def test_無い行は最後までスクロールして諦める(self):
        self.assertIsNone(find_row(self.page, 9999))


# 編集画面のジャンルの選択欄（Zaim と同じ作り。カテゴリの見出しのあとに、そのカテゴリのジャンルが並ぶ1段の一覧）
GENRE_MENU = """
<form id="edit-receipt-form"><div class="ItemForm-module__select___x"><div>
  <input type="text" value="未分類">
  <ul class="ComboBox-module__uiMenu___x">
    <li>食費</li>
    <li class="ComboBox-module__uiSubMenuItem___x"><div><div class="ComboBox-module__label___x">食料品</div><div class="ComboBox-module__supplement___x">よく使う</div></div></li>
    <li class="ComboBox-module__uiSubMenuItem___x"><div><div class="ComboBox-module__label___x">その他</div></div></li>
    <li>娯楽</li>
    <li class="ComboBox-module__uiSubMenuItem___x"><div><div class="ComboBox-module__label___x">その他</div></div></li>
    <li>その他</li>
    <li class="ComboBox-module__uiSubMenuItem___x"><div><div class="ComboBox-module__label___x">振替</div></div></li>
    <li class="ComboBox-module__uiSubMenuItem___x"><div><div class="ComboBox-module__label___x">その他</div></div></li>
  </ul>
</div></div></form>
<script>
  document.querySelectorAll('li[class*="uiSubMenuItem"]').forEach(li => li.addEventListener('click', () => {
    let h = li.previousElementSibling;
    while (h && h.className) h = h.previousElementSibling;
    document.querySelector('input').value = li.querySelector('[class*="label"]').textContent;
    document.body.dataset.picked = h.textContent + '/' + li.querySelector('[class*="label"]').textContent;
  }));
</script>
"""


class SelectGenreTest(unittest.TestCase):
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
        self.page.set_content(GENRE_MENU)

    def tearDown(self):
        self.page.close()

    def picked(self) -> str:
        return self.page.evaluate("document.body.dataset.picked")

    def test_同じ名前のジャンルはカテゴリの見出しで選び分ける(self):
        select_genre(self.page, "その他", "その他")
        self.assertEqual(self.picked(), "その他/その他")
        select_genre(self.page, "その他", "娯楽")
        self.assertEqual(self.picked(), "娯楽/その他")

    def test_名前が1つだけのジャンルも選べる(self):
        select_genre(self.page, "食料品", "食費")
        self.assertEqual(self.picked(), "食費/食料品")

    def test_カテゴリが違えば選ばない(self):
        with self.assertRaises(ZaimWebError):
            select_genre(self.page, "食料品", "娯楽")


if __name__ == "__main__":
    unittest.main()
