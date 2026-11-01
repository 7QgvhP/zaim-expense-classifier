# zaim-expense-classifier

## 概要
Zaim の入出金データを取得して分析用の HTML を作り、支出をルールと Claude で自動分類する、個人用の Windows ツール。仕様は README の「開発の段階」を参照。現在はフェーズ0（実現性の検証）。

## 構成と技術
- Python 3.12、仮想環境は `.venv`（venv＋`requirements.txt`）
- `zaim_tool/`: 本体のパッケージ（`config.py` 設定、`zaim_api.py` Zaim API クライアント、`summary.py` 集計）
- `tools/`: フェーズ0の検証スクリプト。`python -m tools.<名前>` で実行する
- `tests/`: 標準の unittest によるテスト
- `data/`: 取得データ・DB・ログイン状態。コミットしない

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
- `.env`（Zaim のパスワード、API キー、トークン）と `data/`（家計データ、ログイン状態）は、コミット・出力・共有しない。
- 検証スクリプトは実アカウントに接続する。Claude は実行せず、利用者が実行して結果を共有する。
- Zaim への書き込みは、必ず変更前の状態を保存してから行う。
