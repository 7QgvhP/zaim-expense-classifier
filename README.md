# Zaim 家計分析・自動分類ツール

Zaim の入出金データを取得してグラフ化し、支出のジャンルをルールと Claude で自動分類する、個人用の Windows ツール。

- バージョン: 1.17.0
- 現在の段階: フェーズ5（全件チェックでの書き込み）まで完了（[docs/spec.md](docs/spec.md#開発の段階)）

## 概要

家計簿アプリ Zaim の明細を、ブラウザ操作で取得して手元の DB（SQLite）に蓄積する。
蓄積した明細から、カテゴリ別の推移などを見られる HTML レポートを作る。
「未分類」「その他 / その他」の支出のジャンルを、ルールと Claude で判定し、Zaim に書き込む（取り消しもできる）。
自分の PC 上だけで使う。

## 主な機能

- ブラウザで開くアプリで、ボタンから同期・分類・取り消し・ルール・週次の登録を動かし、レポートを見る（`app`。全件チェックはコマンド）
- Zaim の明細を、月ごとに取得して DB に保存する（`sync`）
- DB から、分析用の HTML レポートを作る（`report`）
- 支出のジャンルを、ルールと Claude で判定し、Zaim に書き込む（`classify`。`--dry-run` で書き込まずに試す）
- すでに付いているジャンルも見直す全件チェック。試しの CSV で選んだ明細だけを書き込む（`classify --mode full`）
- 書き込みを取り消す（`undo`）
- 分類のルールの確認・下書き（`rules`）
- 毎週日曜に、データの更新（銀行・カードの取り込み）・同期・分類と書き込み・レポートを自動で動かし、Windows の通知で知らせる（`weekly`、`schedule`）

## クイックスタート

前提：Windows、Python 3.12、Zaim のアカウント。PowerShell で、リポジトリのフォルダから実行する。

```powershell
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m playwright install chromium
Copy-Item .env.example .env   # ZAIM_EMAIL と ZAIM_PASSWORD を記入する
python -m zaim_tool sync --all
python -m zaim_tool report --open
python -m zaim_tool app --shortcut   # デスクトップに、アプリを開くショートカットを作る
```

詳しくは [docs/usage.md](docs/usage.md) を参照。

## ドキュメント

| ファイル | 内容 |
|---|---|
| [docs/spec.md](docs/spec.md) | 仕様（何をするか。開発の段階を含む） |
| [docs/usage.md](docs/usage.md) | 使用方法（アプリ、同期、レポート、分類、フェーズ0の検証手順） |
| [docs/architecture.md](docs/architecture.md) | 設計（どう作っているか。DB の構成を含む） |
| [docs/development.md](docs/development.md) | 開発者向けガイド |
| [docs/configuration.md](docs/configuration.md) | 設定リファレンス（`.env`、ルール、コマンドラインオプション） |
| [docs/adr/](docs/adr/README.md) | 設計判断記録（ADR） |
| [CHANGELOG.md](CHANGELOG.md) | 変更履歴 |

## ライセンス

ライセンスは定めていない（非公開のリポジトリ）。
