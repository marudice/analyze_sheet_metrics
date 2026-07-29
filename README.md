# analyze_sheet_metrics

Google Spreadsheet に並んだ日本株の証券コードを読み、yfinance（Yahoo Finance）から取得した
データで以下の指標を算出してシートに書き戻す。

| 列 | 算出方法 |
|---|---|
| PER（予） | 株価 ÷ forwardEps（欠損時は trailingEps → 損益計算書の実績EPS） |
| PBR | 株価 ÷ bookValue（1株当たり純資産） |
| 配当利回り（予）% | dividendRate ÷ 株価 |
| 配当性向（予）% | dividendRate ÷ EPS |
| 売上成長率% | Total Revenue を等比数列に近似した年率 |
| 経常利益成長率% | Pretax Income を等比数列に近似した年率 |
| 自己資本比率% | Stockholders Equity ÷ Total Assets（最新期） |

診断列（既定で出力、`include_diagnostics = false` で抑制）:
EPS基準 / 売上R2 / 経常R2 / 備考。

## 成長率の求め方

各期の実績 y を等比数列 `y = a * r^t` に当てはめる。両辺の対数を取ると
`ln(y) = ln(a) + t * ln(r)` と線形になるので、`ln(y)` を経過年数 t に対して
最小二乗回帰し、傾き b から `年率成長率 = exp(b) - 1` を得る。
R2 は対数空間での決定係数で、1 に近いほどきれいな等比数列に乗っている。

- t は決算日の経過月数 ÷ 12。決算期変更があっても間隔が正しく扱われる。
- yfinance の年次財務諸表は原則4期分しか無いため、実質3〜4点の回帰になる。
- どこか1期でも赤字（非正値）だと対数が取れないため空欄にする。実サンプルでは
  経常利益で約3割が該当した。

## セットアップ

必要なパッケージ: `yfinance`, `gspread`, `pandas`（テストは `pytest`）。

1. Google Cloud でサービスアカウントを作成し、鍵 JSON を `service_account.json` として置く
   （Google Sheets API と Google Drive API を有効化しておく）。
2. 対象スプレッドシートを、そのサービスアカウントのメールアドレスに **編集者** で共有する。
3. `config.toml` を編集する（スプレッドシート URL、ワークシート名、コード列、出力開始列）。

## 使い方

```bash
# シートに触らず、キャッシュだけで動作確認
python main.py --codes 1333,7203 --dry-run --no-download

# 全銘柄をキャッシュから算出して CSV に出す
python main.py --no-download --csv out.csv --dry-run

# 取得 → 算出 → シート書き込み（本番）
python main.py

python -m pytest test_metrics.py -q
```

主なオプション: `--limit N`（先頭N銘柄）、`--force-download`（期限を無視して再取得）、
`--csv PATH`（CSV も保存）、`--dry-run`（書き込まない）、`-v`（詳細ログ）。

`--codes` / `--codes-file` で銘柄を直接指定した場合は、行番号がシート上の位置と
対応しないため書き込みを行わない。

## キャッシュ

`config.toml` の `[cache]` で設定する。株価・予想（info）は既定24時間、
財務諸表は30日で期限切れとして再取得する。`seed_dir` に読み取り専用の既存キャッシュ
（nca プロジェクトの `data/`）を指定でき、そちらにあるファイルは再取得しない。

## Yahoo データの注意点

- **「予」はアナリスト予想**であり会社予想ではない。サンプル356銘柄では forwardEps が
  存在したのは 149 銘柄（42%）で、残りは実績EPSでの代替になった。EPS基準列で判別できる。
- **壊れたデータが混ざる**。例: 1949 は誤った株式分割 `1:1048714` が記録され、
  sharesOutstanding が 33 株、EPS と dividendRate が桁ごと壊れている。
  対策として (1) dividendRate と info の配当利回りが食い違う場合は利回りを採用、
  (2) PER が 0.1〜5000 の範囲を外れる場合は算出しない、を入れている。
  いずれも備考列に理由が残る。
- **経常利益の行が無い**。米国式のため `Pretax Income`（税引前利益）で代用している。
  特別損益を含むぶん、実際の経常利益とはずれる。
- 債務超過（bookValue が負）の銘柄は PBR を空欄にする。
