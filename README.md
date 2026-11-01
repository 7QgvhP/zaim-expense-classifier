# Zaim 家計分析・自動分類ツール

Zaim の入出金データを取得して、カテゴリ別にグラフ化し、支出をルールと Claude で自動分類するツールです（自分の Windows PC 上だけで使う）。

- バージョン: 1.0.1（`zaim_tool/__init__.py` の `__version__`）
- 現在の段階: **フェーズ0（実現性の検証）**。取得・書き込みの方式を、実アカウントで確かめるためのスクリプトだけがあります。

## セットアップ

Python 3.12 が必要です。PowerShell で、リポジトリのフォルダから実行します。

```powershell
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m playwright install chromium
Copy-Item .env.example .env
```

`.env` には認証情報を書きます。**コミットされません**（`.gitignore` で除外）。人に見せないでください。

## フェーズ0の検証手順

### 1. Zaim Developers でアプリを登録する

1. https://dev.zaim.net/ に Zaim のアカウントでログインする。
2. 「新しいアプリケーションを追加」から、アプリを登録する（画面の表記は変わっている可能性があります）。
   - 種類: クライアントアプリ（自分のPCで動かすため）
   - サービスのURL（コールバック先）: `https://zaim.net/` など。`.env` の `ZAIM_CALLBACK_URL` と同じ値にする
   - アクセスレベル: **家計簿の記録の読み込み・書き込みの両方**（カテゴリの書き換えを試すため）
3. 表示されたコンシューマキー・コンシューマシークレットを、`.env` の `ZAIM_CONSUMER_KEY`・`ZAIM_CONSUMER_SECRET` に書く。

### 2. アクセストークンを取得する

```powershell
python -m tools.get_token
```

ブラウザで認可画面が開くので「許可する」を押し、移動先のページの URL 全体をコピーして、ターミナルに貼り付けます。トークンは `.env` に自動で保存されます（画面には表示しません）。

### 3. API で何が取れるかを確かめる

```powershell
python -m tools.check_api --months 3
```

口座ごとの明細の件数が表示されます。**銀行・クレカなど自動取得している口座が出ているか**、件数が Zaim の画面と合っているかを確認してください。生データは `data/phase0/` に保存されます。

### 4. API でカテゴリを書き換えられるかを確かめる

`data/phase0/money.json` から、支出の明細を1件選びます（できれば、手入力のもの1件と、自動取得のもの1件の両方で試してください）。`data/phase0/genres.json` から、一時的に設定するジャンルを選びます。

```powershell
python -m tools.check_api --write-test <明細のid> --date <明細のdate> --to-genre <ジャンルのid>
```

確認のあと、ジャンルを書き換え、反映を確かめてから、すぐ元に戻します。変更前の状態は、書き込む前に `data/phase0/write_test_backup_<id>.json` に保存されます。

### 5. ブラウザでの自動ログインを確かめる

```powershell
python -m tools.check_login
```

ブラウザが開き、`.env` のメール・パスワードでログインを試します。CAPTCHA や追加認証が出たら表示し、手動でのログインに切り替えられます。ログイン状態は `data/session/state.json` に保存され、それを再利用できるかも確かめます。自分の手でログインしたい場合は `--manual` を付けてください。

### 6. 結果を共有する

各スクリプトが画面に出した結果（件数、成功・失敗）を共有してください。**`data/` の中身や `.env` は共有しないでください**（個人の家計データと認証情報を含むため）。
Zaim の利用規約で、ブラウザの自動操作が許されているかは、ご自身で確認してください。

## テスト

```powershell
python -m unittest discover -s tests -t .
```

## フォルダ構成

| 場所 | 内容 |
|---|---|
| `zaim_tool/` | 本体のパッケージ（設定の読み込み、Zaim API クライアント、集計） |
| `tools/` | フェーズ0の検証スクリプト |
| `tests/` | テスト |
| `data/` | 取得データ・ログイン状態（コミットされない） |

## 開発の段階

0. 実現性の検証 ← いまここ
1. データ取得と DB 保存（`sync`）
2. HTML レポート（`report`）
3. 分類機能（ルール＋Claude、分類ログ、`--dry-run`、`undo`）
4. 週次の自動実行と通知
5. 全件チェックモード
