# CHANGELOG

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
