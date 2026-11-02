# CHANGELOG

## [1.1.2] - 2026-11-02

### 修正
- `tools/check_csv.py` で、Zaim の画面でダウンロードボタンを押しても、ファイルを受け取れなかった問題に対応した。原因が分からないため、次の受け取り方を足し、受け取れなかったときに原因を調べる材料を残すようにした。
  - ダウンロード扱いにならない応答（画面の裏の通信で CSV を取得する場合など）も、ファイルらしいもの（CSV・ZIP・添付）なら中身を直接保存する。
  - ZIP で届いた場合は、中の CSV を取り出す。
  - Enter の後も、最大15秒はファイルが届くのを待つ。失敗したダウンロードは、その理由を表示する。
  - 受け取れなかった場合は、ボタンを押した後の通信の記録（URL の数字とクエリの値は伏せる）を `data/phase0/csv_network_log.txt` に、開いているタブの画面構造（伏せ字）を `data/phase0/structure/csv_page_*.masked.html` に保存する。
- 偽のページで、添付・別タブ表示・ZIP・画面の裏の通信・受付だけ、の5通りを確かめた。

## [1.1.1] - 2026-11-02

### 修正
- `tools/check_csv.py` が起動直後に `AttributeError` で止まる不具合を修正。ダウンロードの知らせは作業領域（BrowserContext）ではなく各タブ（Page）に届くのに、作業領域で受け取ろうとしていた。受け取りの処理を `zaim_tool/browser.py` の `collect_downloads` にまとめ、後から開いたタブのダウンロードも受け取れるようにした。

## [1.1.0] - 2026-11-02

### 変更
- Zaim とのやり取りを、Zaim API からブラウザ操作（Playwright）に切り替えた。Zaim API が 2026-12-07 に提供終了となり、後継の API もないため（https://content.zaim.net/notices/show/2280 ）。API で取得したデータは終了後に削除する義務もあるため、取得もカテゴリの書き換えも、Web 画面の操作で行う方針とした。
- Zaim のログインが「くふうID」（id.kufu.jp）の画面に移っていたため、ログイン後の判定を「認証サーバー・ログイン画面以外の zaim.net にいるか」に直した。あわせて、ログイン画面のうちに「移動が終わった」と判断してしまう不具合を直した。
- ログインの処理を `zaim_tool/browser.py` にまとめ、保存済みのログイン状態を各スクリプトで再利用するようにした。

### 追加
- `tools/check_csv.py`: Web 画面から CSV を書き出せるかを試し、列・件数・支払元ごとの件数を表示する。入口が自動で見つからなければ、手で操作したダウンロードを受け取る。
- `tools/explore_pages.py`: 明細一覧・編集画面・カテゴリ選択の画面を、店名・金額・ID などを伏せ字にした HTML で保存する。ブラウザでカテゴリを書き換える仕組みを作る材料にする。

### 削除
- Zaim API 関連（`tools/get_token.py`、`tools/check_api.py`、`zaim_tool/zaim_api.py`、`zaim_tool/summary.py`）と、`.env.example` の API キーの欄。
- 依存ライブラリ `requests-oauthlib`。

## [1.0.1] - 2026-11-02

### 追加
- issue 用のフォーム（機能追加・改善、不具合）を `.github/ISSUE_TEMPLATE/` に追加。dev-hub の管理対象（issue 起点の自動対応の対象）に加えたため。フォームで作った issue には `claude:auto` ラベルが付き、PCへのログオンか画面ロックの解除のときに、Claude が自動で対応する。
- ツールの動作に変更はない。

## [1.0.0] - 2026-11-02

### 追加
- リポジトリの土台（README、`.gitignore`、`.gitattributes`、`.env.example`、`requirements.txt`）。
- フェーズ0（実現性の検証）のスクリプト。
  - `tools/get_token.py`: Zaim API の OAuth 1.0a 認証を行い、アクセストークンを `.env` に保存する（値は画面に出さない）。
  - `tools/check_api.py`: API でカテゴリ・ジャンル・口座・明細を取得し、口座ごとの件数を集計する。自動取得分（銀行・クレカ）が API で取れるかの判断材料にする。`--write-test` で、支出1件のジャンルを一時的に書き換え、反映を確かめてから元に戻す。書き込む前に、変更前の状態を `data/phase0/` に保存する。
  - `tools/check_login.py`: Playwright で Zaim に自動ログインし、CAPTCHA や追加認証の有無を確かめる。ログイン状態（storage_state）を保存し、再利用できるかも確かめる。
- Zaim API の最小限のクライアント（`zaim_tool/zaim_api.py`）。明細の単体取得の API が無いため、日付で絞った一覧から ID で探す方式にした。
- 補助関数の単体テスト（標準の unittest）。
