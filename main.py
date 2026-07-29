"""Google Spreadsheet の銘柄リストに対して yfinance 由来の指標を算出し書き戻す。

使い方::

    python main.py --dry-run --codes 1333,7203   # シートに触らず標準出力で確認
    python main.py --no-download --csv out.csv   # 既存キャッシュのみで一括算出
    python main.py                               # 取得 → 算出 → シート書き込み
"""

from __future__ import annotations

import argparse
import csv
import logging
import sys
import tomllib
from pathlib import Path

from datasource import Store
from metrics import Metrics, compute
from sheet import COLUMNS, SheetIO, normalize_code

log = logging.getLogger("analyze")


def load_config(path: Path) -> dict:
    with path.open("rb") as f:
        return tomllib.load(f)


def resolve_codes(args: argparse.Namespace, sheet: SheetIO | None) -> list[tuple[int, str]]:
    if args.codes:
        return [(i + 2, normalize_code(c)) for i, c in enumerate(args.codes.split(","))]
    if args.codes_file:
        lines = Path(args.codes_file).read_text(encoding="utf-8").splitlines()
        return [(i + 2, normalize_code(c)) for i, c in enumerate(lines) if c.strip()]
    if sheet is None:
        sys.exit("銘柄コードの取得元がありません（--codes / --codes-file / シート設定のいずれかが必要）")
    return sheet.read_codes()


def write_csv(path: Path, results: list[Metrics]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["コード", "銘柄名"] + [header for header, _, _, _ in COLUMNS])
        for m in results:
            writer.writerow(
                [m.code, m.name or ""]
                + [
                    "" if getattr(m, attr) is None else getattr(m, attr)
                    for _, attr, _, _ in COLUMNS
                ]
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", default="config.toml", help="設定ファイル (既定: config.toml)")
    parser.add_argument("--codes", help="対象銘柄をカンマ区切りで直接指定（シートを読まない）")
    parser.add_argument("--codes-file", help="1行1コードのテキストファイルから読む")
    parser.add_argument("--limit", type=int, help="先頭 N 銘柄だけ処理する")
    parser.add_argument("--no-download", action="store_true", help="キャッシュのみを使い通信しない")
    parser.add_argument("--force-download", action="store_true", help="期限に関わらず再取得する")
    parser.add_argument("--csv", help="結果を CSV にも保存する")
    parser.add_argument("--dry-run", action="store_true", help="シートに書き込まない")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(message)s",
    )

    config = load_config(Path(args.config))
    cache_config = config.get("cache", {})
    store = Store(
        cache_dir=Path(cache_config.get("dir", "data")),
        seed_dir=Path(cache_config["seed_dir"]) if cache_config.get("seed_dir") else None,
        info_max_age_hours=cache_config.get("info_max_age_hours", 24),
        financials_max_age_days=cache_config.get("financials_max_age_days", 30),
        sleep_sec=cache_config.get("sleep_sec", 0.6),
    )

    # --codes / --codes-file の行番号はシート上の位置と対応しないため、
    # 銘柄をシートから読んだときだけ書き戻す
    from_sheet = not (args.codes or args.codes_file)
    sheet = SheetIO(config["sheet"]) if from_sheet else None
    targets = resolve_codes(args, sheet)
    if args.limit:
        targets = targets[: args.limit]
    log.info("対象 %d 銘柄", len(targets))

    min_points = config.get("calc", {}).get("min_points", 3)
    results: list[Metrics] = []
    rows: list[tuple[int, Metrics]] = []
    downloaded = 0
    for index, (row_number, code) in enumerate(targets, 1):
        if not args.no_download and store.download(code, force=args.force_download):
            downloaded += 1
        bundle = store.load(code)
        if not bundle.info:
            log.warning("%s: info が無いためスキップ", code)
            continue
        if bundle.info.get("quoteType") != "EQUITY":
            log.info("%s: 株式でない (%s) のためスキップ", code, bundle.info.get("quoteType"))
            continue
        m = compute(code, bundle.info, bundle.income, bundle.balance, min_points=min_points)
        results.append(m)
        rows.append((row_number, m))
        if index % 50 == 0:
            log.info("%d/%d 処理済み（取得 %d 件）", index, len(targets), downloaded)

    log.info("算出完了: %d 銘柄（新規取得 %d 件）", len(results), downloaded)

    if args.csv:
        write_csv(Path(args.csv), results)
        log.info("CSV を書き出しました: %s", args.csv)

    if args.dry_run or not from_sheet:
        if not from_sheet and not args.dry_run:
            log.info("--codes/--codes-file 指定時はシートに書き込みません（--csv で保存できます）")
        for m in results[:20]:
            log.info(
                "%s %s PER=%s PBR=%s 利回り=%s 性向=%s 売上=%s 経常=%s 自己資本=%s %s",
                m.code,
                m.name,
                _fmt(m.per_forward),
                _fmt(m.pbr),
                _fmt(m.dividend_yield_pct),
                _fmt(m.payout_ratio_pct),
                _fmt(m.revenue_growth_pct),
                _fmt(m.pretax_growth_pct),
                _fmt(m.equity_ratio_pct),
                m.note,
            )
        return

    sheet.write(rows)


def _fmt(value: float | None) -> str:
    return "-" if value is None else f"{value:.2f}"


if __name__ == "__main__":
    main()
