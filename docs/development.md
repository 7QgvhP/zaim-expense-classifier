# 開発者向けガイド

## 開発環境の構築

Python 3.12 が必要。PowerShell で、リポジトリのフォルダから実行する。

```powershell
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m playwright install chromium
```

依存パッケージは `requirements.txt` で版を固定している。

## テスト

```powershell
.venv\Scripts\python -m unittest discover -s tests -t .
```

標準の unittest。外部（Zaim、Claude API）には接続しない。

実データを使う確認のうち、Zaim に接続するもの（`sync`、`tools.*`、書き込み）と費用がかかるもの（Claude API を使う分類）は、利用者が手元で実行する。Zaim に接続しない確認（`report`、`rules`、`classify --dry-run --no-ai`）と、分類の結果の CSV の読み取りは、Claude が行ってよい（範囲は `CLAUDE.md`）。レポートの表示の確認は、架空のデータで作った見本で行う。

## lint / フォーマット

なし。

## ブランチ運用とコミット

全プロジェクト共通の Git 運用ルールに従う。このリポジトリ固有の事情はない。

## リリース手順

1. 更新するファイルは、[CLAUDE.md](../CLAUDE.md) の「バージョンの記録場所」を参照する。
2. GitHub Actions はない。タグを push しても、ビルドや配布は行われない（GitHub Releases は作らない）。
