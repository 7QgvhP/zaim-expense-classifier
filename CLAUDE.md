# zaim-expense-classifier

コミットの書式、バージョン、タグ、CHANGELOG の規約（全プロジェクト共通）は、ここには書かない。このファイルは、このリポジトリ固有の事実だけを書く。

## 概要
Zaim の入出金データを取得して分析用の HTML を作り、支出をルールと Claude で自動分類する、個人用の Windows ツール。フェーズ5（全件チェックでの書き込み）まで、予定した段階はすべて完了。段階の一覧は [docs/spec.md](docs/spec.md#開発の段階)。

## 技術スタックと主要ディレクトリ
- Python 3.12、仮想環境は `.venv`（venv ＋ `requirements.txt`）。Playwright、plotly、PyYAML、anthropic、python-dotenv。
- `zaim_tool/`: 本体のパッケージ（`cli.py` コマンドの入口、`sync.py` 同期、`report.py` レポート、`classify.py` 分類、`apply.py` 書き込みと取り消し、`ai_judge.py` Claude での判定、`weekly.py` 週次の自動実行、`refresh.py` 連携サービスのデータの更新、`app.py`・`app_page.html` ブラウザで開くアプリ、`jobs.py` アプリからのコマンドの起動、`lock.py` 週次とアプリが重ならないためのロック、`notify.py` 通知、`schedule.py` タスク スケジューラへの登録、`rules.py` ルール、`db.py` DB、`zaim_web.py` Zaim の画面のデータの読み取り、`browser.py` ログイン）
- `rules/`: 分類のルール（`rules.yaml`）と方針（`guidelines.md`）。お店の名前が入るが Git に入れる（リポジトリは非公開）。下書き（`rules.draft.yaml`）は入れない。
- `tools/`: フェーズ0の検証スクリプトと、CSV との照合（`python -m tools.<名前>`）
- `tests/`: 標準の unittest によるテスト
- 詳細は [docs/architecture.md](docs/architecture.md)

## コマンド
```
.venv\Scripts\python -m unittest discover -s tests -t .   # テスト
.venv\Scripts\python -m zaim_tool --help                  # コマンドの一覧
```
- ビルド: なし。lint: なし。
- 実際の家計データの扱い（利用者が 2026-12-10 に決めた範囲）:
  - Claude が実行してよい（Zaim に接続せず、費用もかからない）: `report`、`rules check`、`rules draft`、`rules genres`、`classify --dry-run --no-ai`。
  - Claude が直接読んでよい: 分類の結果の CSV（`data/classify/`）と、上のコマンドの出力。
  - 利用者が実行する: `sync`、`tools.*`（Zaim の実アカウントにログインする）、Zaim への書き込みと取り消し、Claude API を使う分類（`--no-ai` の無い `classify`。費用がかかる）、`weekly`、`schedule`（`notify-test` を除く。タスク スケジューラを変える）、`app`（実データの画面を出し、ボタンで同期などを動かす）。Claude がアプリの画面を確かめるときは、架空のデータの DB と、偽物のコマンドで起動する。
- ※ 自動対応でコマンドを実行するには、dev-hub の `tools\claude-auto\config.ps1` の `$ExtraTools` で許可が必要。

## コーディング規約
- コメント・docstring・メッセージは日本語。型ヒントを付け、`from __future__ import annotations` を使う。
- 分類の決まり: 週次は「未分類」「その他 / その他」の支出だけ（既存のジャンルは変えない）。全件チェックでも「交際」「自己投資」「仕事」は変えず、書き込むのは利用者が試しの CSV で印を付けた明細だけ。ツールが一度書き換えた明細は、二度と自動では書き換えない。収入は分類しない。品目が複数ある明細は対象外。人が直したジャンルは上書きしない。
- `CHANGELOG.md` の箇条書きは `-` で、文体は「だ・である」。

## バージョンの記録場所
リリースのときに、次をすべて同じコミットで更新する。
- `zaim_tool/__init__.py` の `__version__`
- `README.md` の冒頭の「バージョン」の行
- `CHANGELOG.md` の見出し（`## [X.Y.Z] - YYYY-MM-DD`）

GitHub Releases は作らない（配布物がないため、タグだけでリリースとする）。

## ドキュメント更新ルール
今後の開発で、次の変更を行う際は、同じ作業の中で該当ドキュメントも更新すること。
- 機能の追加・変更・削除 → `docs/spec.md`、`docs/usage.md`、`CHANGELOG.md`
- 構成や設計の変更 → `docs/architecture.md`
- 設定項目の追加・変更 → `docs/configuration.md`
- 技術選定や設計方針を変える判断 → 新しい ADR を `docs/adr/` に追加する（既存の ADR は書き換えず、ステータスを Superseded にして、新しい ADR から参照する）
- バージョンを上げるとき → `CHANGELOG.md` に新しいバージョンの節（`## [X.Y.Z] - YYYY-MM-DD`）を追加し、「バージョンの記録場所」のファイルをすべて同じコミットで更新する

## 注意事項
- `.env`（Zaim のパスワード、Claude の API キー）と、ログイン状態のファイル（`data/` の中）は、読まない・出力しない・共有しない。
- `data/`（家計データ、DB、ログイン状態）と `output/`（レポート）は、コミットしない。家計データを Claude が読むのは、上の「実際の家計データの扱い」の範囲だけとする。
- Claude は実データのレポートを開かない。表示の確認は、架空のデータで作った見本で行う。
- Zaim への書き込みは、必ず変更前の状態を保存してから行う。
- Zaim とのやり取りは、すべてブラウザ操作（Playwright）で行う。Zaim API は 2026-12-07 に提供が終わるため使わない（[ADR 0002](docs/adr/0002-browser-automation-instead-of-api.md)）。
