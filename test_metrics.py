"""python -m pytest test_metrics.py で実行する。"""

from __future__ import annotations

import math
from pathlib import Path

import pandas as pd
import pytest

from datasource import Store
from metrics import compute, fit_geometric_growth
from sheet import COLUMNS, col_letter, normalize_code

SEED = Path("D:/home/Development/ivs/nca/nca/data")


def _row(values: list[float], years: list[str]) -> pd.Series:
    return pd.Series(values, index=years)


def test_完全な等比数列は公比どおりの成長率になる():
    years = ["2022-03-31", "2023-03-31", "2024-03-31", "2025-03-31"]
    fit = fit_geometric_growth(_row([100.0, 110.0, 121.0, 133.1], years))
    assert fit.growth_pct == pytest.approx(10.0, abs=1e-6)
    assert fit.r2 == pytest.approx(1.0, abs=1e-9)
    assert fit.n == 4


def test_列の並び順に依存しない():
    asc = ["2022-03-31", "2023-03-31", "2024-03-31"]
    desc = list(reversed(asc))
    a = fit_geometric_growth(_row([100.0, 120.0, 144.0], asc))
    d = fit_geometric_growth(_row([144.0, 120.0, 100.0], desc))
    assert a.growth_pct == pytest.approx(d.growth_pct)


def test_赤字期があると成長率を出さない():
    years = ["2023-03-31", "2024-03-31", "2025-03-31"]
    fit = fit_geometric_growth(_row([100.0, -20.0, 130.0], years))
    assert fit.growth_pct is None and "非正値" in fit.note


def test_期数が足りなければ成長率を出さない():
    fit = fit_geometric_growth(_row([100.0, 110.0], ["2024-03-31", "2025-03-31"]))
    assert fit.growth_pct is None and "期数不足" in fit.note


def test_欠損期は無視して回帰する():
    years = ["2022-03-31", "2023-03-31", "2024-03-31", "2025-03-31"]
    fit = fit_geometric_growth(_row([100.0, float("nan"), 121.0, 133.1], years))
    assert fit.n == 3 and fit.growth_pct == pytest.approx(10.0, abs=1e-6)


def test_1333の指標が手計算と一致する():
    store = Store(Path("data"), SEED)
    bundle = store.load("1333")
    if not bundle.info:
        pytest.skip("1333 のキャッシュが無い")
    m = compute("1333", bundle.info, bundle.income, bundle.balance)
    assert m.per_forward == pytest.approx(1511.0 / 262.3, rel=1e-6)  # 株価 / forwardEps
    assert m.pbr == pytest.approx(1511.0 / 1583.672, rel=1e-6)  # 株価 / BPS
    assert m.dividend_yield_pct == pytest.approx(40.67 / 1511.0 * 100, rel=1e-6)
    assert m.payout_ratio_pct == pytest.approx(40.67 / 262.3 * 100, rel=1e-6)
    assert m.equity_ratio_pct == pytest.approx(229568 / 681211 * 100, rel=1e-6)  # 自己資本 / 総資産
    assert m.revenue_growth_pct == pytest.approx(6.885, abs=0.01)
    assert m.pretax_growth_pct == pytest.approx(14.947, abs=0.01)
    assert m.eps_basis == "予想"


def test_株価と桁の合わない配当は利回り側を採用する():
    # 1949: 誤った株式分割の記録により dividendRate が総額のような値になっている
    store = Store(Path("data"), SEED)
    bundle = store.load("1949")
    if not bundle.info:
        pytest.skip("1949 のキャッシュが無い")
    m = compute("1949", bundle.info, bundle.income, bundle.balance)
    assert m.dividend_yield_pct is not None and 0 < m.dividend_yield_pct < 10
    assert m.per_forward is None  # PER も壊れているので出さない
    assert "不整合" in m.note


def test_債務超過銘柄はPBRを出さない():
    info = {"quoteType": "EQUITY", "currentPrice": 1000.0, "bookValue": -18.9, "trailingEps": 10.0}
    m = compute("9999", info, None, None)
    assert m.pbr is None and "債務超過" in m.note


def test_無配銘柄は利回りと配当性向が0になる():
    info = {"quoteType": "EQUITY", "currentPrice": 1000.0, "bookValue": 500.0, "forwardEps": 50.0}
    m = compute("9999", info, None, None)
    assert m.dividend_yield_pct == 0.0 and m.payout_ratio_pct == 0.0


def test_列番号と証券コードの正規化():
    assert [col_letter(i) for i in (0, 7, 25, 26, 27)] == ["A", "H", "Z", "AA", "AB"]
    assert normalize_code("1333.T") == "1333"
    assert normalize_code(" 1333 ") == "1333"
    assert normalize_code("1333.0") == "1333"
    assert normalize_code("130a") == "130A"


class _FakeWorksheet:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def update(self, **kwargs) -> None:
        self.calls.append(kwargs)


def _fake_sheet(**overrides):
    """gspread の認証を経由せずに書き込みロジックだけを組み立てる。"""
    from sheet import SheetIO

    io = SheetIO.__new__(SheetIO)
    io.ws = _FakeWorksheet()
    io.header_row = 1
    io.code_column = "A"
    io.output_start_column = "H"
    io.include_diagnostics = False
    for key, value in overrides.items():
        setattr(io, key, value)
    return io


def test_シート書き込みは見出しと対象行を1回で更新する():
    io = _fake_sheet()
    m = compute("9999", {"quoteType": "EQUITY", "currentPrice": 1000.0, "bookValue": 500.0, "forwardEps": 50.0}, None, None)
    io.write([(2, m), (4, m)])  # 3行目は対象外

    (call,) = io.ws.calls
    assert call["range_name"] == "H1:N4"  # 見出し行から最終対象行まで
    values = call["values"]
    assert values[0][0] == "PER（予）" and len(values[0]) == 7  # 診断列は含めない
    assert values[1][0] == 20.0  # 1000 / 50
    assert values[2] == [""] * 7  # 対象外の行は空欄で上書きし、古い値を残さない
    assert values[3][0] == 20.0


def test_診断列を有効にすると備考まで書き込む():
    io = _fake_sheet(include_diagnostics=True, output_start_column="C", header_row=3)
    m = compute("9999", {"quoteType": "EQUITY"}, None, None)
    io.write([(4, m)])

    (call,) = io.ws.calls
    assert call["range_name"] == "C3:M4"
    assert call["values"][0][-1] == "備考"
    assert "EPS欠損" in call["values"][1][-1]


def test_出力列の属性名がMetricsに存在する():
    m = compute("9999", {"quoteType": "EQUITY"}, None, None)
    for _, attr, _, _ in COLUMNS:
        assert hasattr(m, attr), attr
