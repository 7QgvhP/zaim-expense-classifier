# zaim-expense-classifier

## 概要
Zaim の入出金データを取得して分析用の HTML を作り、支出をルールと Claude で自動分類する、個人用の Windows ツール。仕様は README の「開発の段階」を参照。現在はフェーズ3（分類）の段階 3b（ルールと Claude での判定と dry-run。3c で書き込みと undo、3d でレポートの分類ログを加える）。

## 構成と技術
- Python 3.12、仮想環境は `.venv`（venv＋`requirements.txt`）
- `zaim_tool/`: 本体のパッケージ（`config.py` 設定、`browser.py` ログインとログイン状態の再利用、`csv_inspect.py` CSV の集計、`html_mask.py` 画面の HTML の伏せ字処理、`structure.py` 通信の中身から項目名と型だけを取り出す処理、`zaim_web.py` Zaim の画面が裏でやり取りするデータの読み取りと比較。調査で分かった通信の一覧も、ここに書いてある。`db.py` DB の表の定義、`sync.py` 同期の本体、`report.py` レポートの集計と HTML の生成、`report_template.html` レポートの画面（グラフは plotly.js。色は役割ごとの CSS 変数で定義し、ダークモードにも対応）、`rules.py` 分類のルールの読み込みと当てはめ、`classify.py` 分類の本体とルールの下書き、`ai_judge.py` Claude での判定（プロンプト・答えの形・費用）、`cli.py` コマンドの入口（`python -m zaim_tool <コマンド>`））
- `rules/`: 分類のルール（`rules.yaml`）と方針（`guidelines.md`）。お店の名前が入るが、Git に入れる（リポジトリは private）。下書き（`rules.draft.yaml`）は入れない
- 分類の決まり: 週次は「未分類」「その他」の支出だけ（既存のジャンルは変えない）。収入は分類しない。品目が複数ある明細は対象外。Claude のモデルは Claude Haiku 5.5、自信度のしきい値は 0.7。人が直したジャンルは上書きしない
- Zaim とのやり取りは、すべてブラウザ操作（Playwright）で行う。Zaim API は 2026-12-07 に提供終了のため使わない。ログインは「くふうID」（id.kufu.jp）の画面で行われる
- `tools/`: フェーズ0の検証スクリプトと、CSV との照合（`compare_csv`）。`python -m tools.<名前>` で実行する
- `tests/`: 標準の unittest によるテスト
- `data/`: 取得データ・DB（`data/zaim.db`）・ログイン状態。コミットしない
- `output/`: レポート（`output/report.html`）。家計のデータを含むため、コミットしない。Claude は実データのレポートを開かない（表示の確認は、架空のデータで作った見本で行う）
- 同期の対象は 2025-01-01 以降（`config.py` の `SYNC_START`）。週次は今月と前の月（`WEEKLY_MONTHS`）

## ビルド・テストの手順
```
.venv\Scripts\python -m unittest discover -s tests -t .
```

## バージョンの記録場所
- `zaim_tool/__init__.py` の `__version__`
- `CHANGELOG.md` の見出し
- `README.md` の「バージョン」の行

GitHub Releases は作らない（配布物がないため、タグだけでリリースとする）。

## 注意事項
- `.env`（Zaim のパスワード、Claude の API キー）と `data/`（家計データ、ログイン状態）は、コミット・出力・共有しない。
- 検証スクリプトは実アカウントに接続する。Claude は実行せず、利用者が実行して結果を共有する。
- Zaim への書き込みは、必ず変更前の状態を保存してから行う。
