"""Google Spreadsheet の読み書き（gspread / サービスアカウント）。"""

from __future__ import annotations

import logging
import re

import gspread

log = logging.getLogger(__name__)

# 出力列の定義（見出し, Metrics の属性名, 小数桁数, 診断用列か）
COLUMNS: list[tuple[str, str, int | None, bool]] = [
    ("PER（予）", "per_forward", 2, False),
    ("PBR", "pbr", 2, False),
    ("配当利回り（予）%", "dividend_yield_pct", 2, False),
    ("配当性向（予）%", "payout_ratio_pct", 1, False),
    ("売上成長率%", "revenue_growth_pct", 1, False),
    ("経常利益成長率%", "pretax_growth_pct", 1, False),
    ("自己資本比率%", "equity_ratio_pct", 1, False),
    ("EPS基準", "eps_basis", None, True),
    ("売上R2", "revenue_r2", 3, True),
    ("経常R2", "pretax_r2", 3, True),
    ("備考", "note", None, True),
]


def normalize_code(raw: object) -> str:
    """シート上の表記ゆれ（1333.T / 1333.0 / 全角空白）を4桁の証券コードに寄せる。"""
    text = str(raw).strip().replace("　", "")
    text = re.sub(r"\.T$", "", text, flags=re.IGNORECASE)
    if re.fullmatch(r"\d+\.0", text):  # 数値として読み込まれた場合
        text = text[:-2]
    return text.upper()


def col_letter(index: int) -> str:
    """0始まりの列番号を A, B, ... AA 形式に変換する。"""
    letters = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def _format(value: object, digits: int | None) -> object:
    if value is None or value == "":
        return ""
    if digits is None:
        return value
    if isinstance(value, (int, float)):
        return round(float(value), digits)
    return value


class SheetIO:
    def __init__(self, config: dict) -> None:
        client = gspread.service_account(filename=config["credentials"])
        key_or_url = config["spreadsheet"]
        book = (
            client.open_by_url(key_or_url)
            if key_or_url.startswith("http")
            else client.open_by_key(key_or_url)
        )
        self.ws = book.worksheet(config["worksheet"])
        self.header_row = int(config.get("header_row", 1))
        self.code_column = config.get("code_column", "A").upper()
        self.output_start_column = config.get("output_start_column", "H").upper()
        self.include_diagnostics = bool(config.get("include_diagnostics", True))

    @property
    def columns(self) -> list[tuple[str, str, int | None, bool]]:
        return [c for c in COLUMNS if self.include_diagnostics or not c[3]]

    def read_codes(self) -> list[tuple[int, str]]:
        """(シートの行番号, 証券コード) を上から順に返す。"""
        values = self.ws.get_all_values()
        col_index = gspread.utils.a1_to_rowcol(f"{self.code_column}1")[1] - 1
        codes: list[tuple[int, str]] = []
        for row_number in range(self.header_row + 1, len(values) + 1):
            row = values[row_number - 1]
            if col_index >= len(row):
                continue
            code = normalize_code(row[col_index])
            if code:
                codes.append((row_number, code))
        return codes

    def write(self, rows: list[tuple[int, object]]) -> None:
        """算出結果を1回の API コールで書き込む（見出し行も更新する）。"""
        if not rows:
            return
        columns = self.columns
        start = gspread.utils.a1_to_rowcol(f"{self.output_start_column}1")[1] - 1
        end_letter = col_letter(start + len(columns) - 1)

        first_row = min(r for r, _ in rows)
        last_row = max(r for r, _ in rows)
        by_row = {r: m for r, m in rows}

        values = [[header for header, _, _, _ in columns]]
        for row_number in range(first_row, last_row + 1):
            metrics = by_row.get(row_number)
            if metrics is None:
                values.append([""] * len(columns))  # 対象外の行は空欄で上書き
                continue
            values.append([_format(getattr(metrics, attr), digits) for _, attr, digits, _ in columns])

        range_name = f"{self.output_start_column}{self.header_row}:{end_letter}{last_row}"
        self.ws.update(values=values, range_name=range_name, value_input_option="RAW")
        log.info("シートに書き込みました: %s (%d行)", range_name, len(values) - 1)
