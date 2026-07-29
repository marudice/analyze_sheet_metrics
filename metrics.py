"""yfinance の info / income_stmt / balance_sheet から投資指標を算出する。

Yahoo Finance の財務諸表は米国式のため経常利益の行が無い。
本モジュールでは Pretax Income（税引前利益）を経常利益の代用とする。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import pandas as pd

# yfinance の行名は銘柄によって揺れるので候補を順に探す
REVENUE_ROWS = ("Total Revenue", "Operating Revenue")
PRETAX_ROWS = ("Pretax Income",)
EQUITY_ROWS = ("Stockholders Equity", "Common Stock Equity")
ASSETS_ROWS = ("Total Assets",)
EPS_ROWS = ("Basic EPS", "Diluted EPS")

MIN_POINTS = 3  # 成長率の回帰に必要な最低期数
EPS_DIVERGENCE = 3.0  # forwardEps/trailingEps がこの倍率を超えたら警告

# Yahoo 側のデータ破損対策。
# 例: 1949 は誤った株式分割(1:1048714)が記録され sharesOutstanding が 33 株になっており、
# EPS・配当・時価総額が桁ごと壊れている（損益計算書側も同じ値で壊れているため突合では検出できない）。
# 現実的な範囲を外れた PER は算出せず、備考に理由を残す。
PER_SANITY_RANGE = (0.1, 5000.0)


@dataclass
class GrowthFit:
    """対数最小二乗による等比数列近似の結果。"""

    growth_pct: float | None = None  # 年率成長率(%) = (exp(slope) - 1) * 100
    r2: float | None = None  # 決定係数（対数空間）
    n: int = 0  # 回帰に使った期数
    note: str = ""  # 算出できなかった理由


def _first_row(df: pd.DataFrame, names: tuple[str, ...]) -> pd.Series | None:
    for name in names:
        if name in df.index:
            # 同名行が複数あると DataFrame が返るので先頭を採る
            row = df.loc[name]
            if isinstance(row, pd.DataFrame):
                row = row.iloc[0]
            return row
    return None


def _latest_value(df: pd.DataFrame, names: tuple[str, ...]) -> float | None:
    """最新期（左端の列）から順に、値が入っている最初のセルを返す。"""
    row = _first_row(df, names)
    if row is None:
        return None
    for value in row:
        if pd.notna(value):
            return float(value)
    return None


def fit_geometric_growth(row: pd.Series | None, min_points: int = MIN_POINTS) -> GrowthFit:
    """各期の実績を等比数列 y = a * r^t に近似し、公比 r から年率成長率を返す。

    対数を取ると ln(y) = ln(a) + t * ln(r) と線形になるため、
    ln(y) を t（決算日の年差）に対して最小二乗回帰し、slope から r = exp(slope) を得る。
    """
    if row is None:
        return GrowthFit(note="行が見つからない")

    series = pd.Series(row).dropna()
    if series.empty:
        return GrowthFit(note="データ無し")

    dates = pd.to_datetime(pd.Index(series.index), errors="coerce")
    series = series[dates.notna()]
    dates = dates[dates.notna()]
    if len(series) < min_points:
        return GrowthFit(n=len(series), note=f"期数不足({len(series)})")

    order = dates.argsort()  # 古い順に並べ替え
    dates = dates[order]
    values = [float(v) for v in series.iloc[order]]

    if any(v <= 0 for v in values):
        # 赤字期があると対数が取れない（等比数列近似そのものが成立しない）
        return GrowthFit(n=len(values), note="非正値あり")

    # 決算期変更（15ヶ月決算など）に備えて経過月数で間隔を測る。
    # 日数ベースにするとうるう年で等間隔にならず、成長率がわずかにずれる。
    base = dates[0]
    ts = [((d.year - base.year) * 12 + (d.month - base.month)) / 12 for d in dates]
    ys = [math.log(v) for v in values]

    t_mean = sum(ts) / len(ts)
    y_mean = sum(ys) / len(ys)
    s_tt = sum((t - t_mean) ** 2 for t in ts)
    if s_tt == 0:
        return GrowthFit(n=len(values), note="決算日が同一")
    s_ty = sum((t - t_mean) * (y - y_mean) for t, y in zip(ts, ys))
    slope = s_ty / s_tt

    ss_tot = sum((y - y_mean) ** 2 for y in ys)
    ss_res = sum((y - (y_mean + slope * (t - t_mean))) ** 2 for t, y in zip(ts, ys))
    r2 = 1.0 if ss_tot == 0 else 1 - ss_res / ss_tot

    return GrowthFit(growth_pct=(math.exp(slope) - 1) * 100, r2=r2, n=len(values))


@dataclass
class Metrics:
    """1銘柄分の算出結果。値が None の項目はシート上で空欄になる。"""

    code: str
    name: str | None = None
    per_forward: float | None = None
    pbr: float | None = None
    dividend_yield_pct: float | None = None
    payout_ratio_pct: float | None = None
    revenue_growth_pct: float | None = None
    pretax_growth_pct: float | None = None
    equity_ratio_pct: float | None = None
    eps_basis: str = ""  # 予想 / 実績（forwardEps が無く trailingEps で代替した場合）
    revenue_r2: float | None = None
    pretax_r2: float | None = None
    notes: list[str] = field(default_factory=list)

    @property
    def note(self) -> str:
        return " / ".join(self.notes)


def _pick(info: dict, *keys: str) -> float | None:
    for key in keys:
        value = info.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            return float(value)
    return None


def _dividend_yield_pct(info: dict) -> float | None:
    """info の配当利回りを % に正規化する。

    yfinance 0.2.5x 以降の dividendYield は % 表記（2.69 = 2.69%）だが、
    旧版は小数表記だったため、常に小数表記の trailingAnnualDividendYield と
    比べて桁を判定する。
    """
    dy = _pick(info, "dividendYield")
    if dy is None:
        return None
    tdy = _pick(info, "trailingAnnualDividendYield")
    if tdy and tdy > 0 and dy / tdy < 10:
        return dy * 100  # 小数表記
    return dy  # % 表記


def compute(
    code: str,
    info: dict,
    income: pd.DataFrame | None,
    balance: pd.DataFrame | None,
    name: str | None = None,
    min_points: int = MIN_POINTS,
) -> Metrics:
    m = Metrics(code=code, name=name or info.get("shortName") or info.get("longName"))

    price = _pick(info, "currentPrice", "regularMarketPrice", "previousClose", "regularMarketPreviousClose")
    if price is None:
        m.notes.append("株価取得不可")

    # --- EPS: forwardEps → trailingEps → 損益計算書の実績EPS の順に採用する ---
    forward_eps = _pick(info, "forwardEps")
    trailing_eps = _pick(info, "trailingEps", "epsTrailingTwelveMonths")
    reported_eps = _latest_value(income, EPS_ROWS) if income is not None else None

    if forward_eps is not None:
        eps, m.eps_basis = forward_eps, "予想"
    elif trailing_eps is not None:
        eps, m.eps_basis = trailing_eps, "実績TTM"
        m.notes.append("forwardEps欠損のためtrailingEpsで代替")
    elif reported_eps is not None:
        eps, m.eps_basis = reported_eps, "実績本決算"
        m.notes.append("info側EPS欠損のため損益計算書の実績EPSで代替")
    else:
        eps = None
        m.notes.append("EPS欠損")

    # forward が実績から極端に乖離している銘柄は分割調整ミス等が疑われるので目視確認用に警告
    if forward_eps and trailing_eps:
        if trailing_eps <= 0 < forward_eps:
            m.notes.append("予想EPS乖離(赤字→黒字)")
        elif trailing_eps > 0:
            ratio = forward_eps / trailing_eps
            if ratio > EPS_DIVERGENCE or ratio < 1 / EPS_DIVERGENCE:
                m.notes.append(f"予想EPS乖離(x{ratio:.1f})")

    # --- PER（予）---
    if price is not None and eps is not None and eps > 0:
        per = price / eps
        if PER_SANITY_RANGE[0] <= per <= PER_SANITY_RANGE[1]:
            m.per_forward = per
        else:
            eps = None  # 配当性向にも使わせない
            m.notes.append(f"PER異常値({per:.3g})のため無効化")
    elif eps is not None and eps <= 0:
        m.notes.append("EPS赤字")

    # --- PBR ---
    book_value = _pick(info, "bookValue")  # 1株当たり純資産
    if book_value is not None and book_value <= 0:
        m.notes.append("債務超過")  # PBR は意味を成さないので空欄
    elif price is not None and book_value:
        m.pbr = price / book_value
    else:
        price_to_book = _pick(info, "priceToBook")
        m.pbr = price_to_book if price_to_book and price_to_book > 0 else None

    # --- 配当利回り（予）---
    # 1株当たり配当(dividendRate)から自前計算し、info の利回りと突き合わせて破損を検出する
    dividend_rate = _pick(info, "dividendRate")
    yield_pct = _dividend_yield_pct(info)
    if dividend_rate is not None and price:
        computed = dividend_rate / price * 100
        if yield_pct is not None and abs(computed - yield_pct) > max(0.5, 0.5 * yield_pct):
            # dividendRate が総額や誤単位になっている銘柄がある（例: 1949）
            m.notes.append(f"dividendRate({dividend_rate:.6g})が利回り({yield_pct:.3g}%)と不整合のため利回りを採用")
            dividend_rate = yield_pct / 100 * price
    if dividend_rate is None and yield_pct is not None and price:
        dividend_rate = yield_pct / 100 * price
    if dividend_rate is None:
        trailing_rate = _pick(info, "trailingAnnualDividendRate")
        if trailing_rate:
            dividend_rate = trailing_rate
            m.notes.append("配当は実績値")
    if dividend_rate is None and info.get("quoteType") == "EQUITY":
        dividend_rate = 0.0  # 配当関連の項目が一切無い＝無配

    if dividend_rate is not None and price:
        m.dividend_yield_pct = dividend_rate / price * 100

    # --- 配当性向（予）---
    if dividend_rate is not None and eps is not None and eps > 0:
        m.payout_ratio_pct = dividend_rate / eps * 100

    # --- 売上・経常（税引前）利益の成長率 ---
    if income is not None and not income.empty:
        revenue = fit_geometric_growth(_first_row(income, REVENUE_ROWS), min_points)
        pretax = fit_geometric_growth(_first_row(income, PRETAX_ROWS), min_points)
        m.revenue_growth_pct, m.revenue_r2 = revenue.growth_pct, revenue.r2
        m.pretax_growth_pct, m.pretax_r2 = pretax.growth_pct, pretax.r2
        if revenue.note:
            m.notes.append(f"売上:{revenue.note}")
        if pretax.note:
            m.notes.append(f"経常:{pretax.note}")
    else:
        m.notes.append("損益計算書無し")

    # --- 自己資本比率 ---
    if balance is not None and not balance.empty:
        equity = _latest_value(balance, EQUITY_ROWS)  # 少数株主持分を除く自己資本
        assets = _latest_value(balance, ASSETS_ROWS)
        if equity is not None and assets:
            m.equity_ratio_pct = equity / assets * 100
        else:
            m.notes.append("自己資本比率:行欠損")
    else:
        m.notes.append("貸借対照表無し")

    return m
