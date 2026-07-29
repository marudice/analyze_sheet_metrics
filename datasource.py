"""yfinance からの取得とローカルキャッシュの読み書き。

キャッシュ構成（nca プロジェクトと同じレイアウト）::

    <cache_dir>/info/<code>_info.json
    <cache_dir>/income-stmt/<code>_income.csv
    <cache_dir>/balance-sheet/<code>_bs.csv

株価・予想は日々変わるが財務諸表は年1回しか更新されないため、
info と財務諸表で別々の有効期限を持たせている。
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

log = logging.getLogger(__name__)

# 既存キャッシュは shift_jis、本スクリプトが新規に書くものは utf-8
READ_ENCODINGS = ("utf-8", "cp932")
WRITE_ENCODING = "utf-8"

# エスケープされていないバックスラッシュを含む壊れた JSON が混ざっているため補修する
_BAD_ESCAPE = re.compile(r'(?<!\\)\\(?![\\/"bfnrtu])')


@dataclass
class Bundle:
    """1銘柄分の生データ。"""

    code: str
    info: dict
    income: pd.DataFrame | None
    balance: pd.DataFrame | None


class Store:
    def __init__(
        self,
        cache_dir: Path,
        seed_dir: Path | None = None,
        info_max_age_hours: float = 24.0,
        financials_max_age_days: float = 30.0,
        sleep_sec: float = 0.6,
    ) -> None:
        self.cache_dir = Path(cache_dir)
        self.seed_dir = Path(seed_dir) if seed_dir else None
        self.info_max_age = info_max_age_hours * 3600
        self.financials_max_age = financials_max_age_days * 86400
        self.sleep_sec = sleep_sec
        for sub in ("info", "income-stmt", "balance-sheet"):
            (self.cache_dir / sub).mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ paths
    def _paths(self, code: str, root: Path) -> dict[str, Path]:
        return {
            "info": root / "info" / f"{code}_info.json",
            "income": root / "income-stmt" / f"{code}_income.csv",
            "balance": root / "balance-sheet" / f"{code}_bs.csv",
        }

    def _resolve(self, code: str, kind: str) -> Path | None:
        """書き込み用キャッシュ→読み取り専用キャッシュの順で既存ファイルを探す。"""
        primary = self._paths(code, self.cache_dir)[kind]
        if primary.exists():
            return primary
        if self.seed_dir:
            fallback = self._paths(code, self.seed_dir)[kind]
            if fallback.exists():
                return fallback
        return None

    def _is_fresh(self, code: str, kind: str, max_age: float) -> bool:
        path = self._resolve(code, kind)
        if path is None:
            return False
        return (time.time() - path.stat().st_mtime) <= max_age

    # ------------------------------------------------------------------- read
    @staticmethod
    def _read_text(path: Path) -> str:
        for encoding in READ_ENCODINGS:
            try:
                return path.read_text(encoding=encoding)
            except UnicodeDecodeError:
                continue
        return path.read_text(encoding=READ_ENCODINGS[-1], errors="replace")

    def load_info(self, code: str) -> dict:
        path = self._resolve(code, "info")
        if path is None:
            return {}
        try:
            return json.loads(_BAD_ESCAPE.sub(r"\\\\", self._read_text(path)))
        except json.JSONDecodeError as exc:
            log.warning("%s: info json 解析失敗 (%s)", code, exc)
            return {}

    def load_frame(self, code: str, kind: str) -> pd.DataFrame | None:
        path = self._resolve(code, kind)
        if path is None:
            return None
        for encoding in READ_ENCODINGS:
            try:
                df = pd.read_csv(path, index_col=0, encoding=encoding)
                break
            except UnicodeDecodeError:
                continue
        else:
            return None
        if df.empty:
            return None
        # 数値列以外（空セル等）が紛れ込むことがあるので明示的に変換する
        return df.apply(pd.to_numeric, errors="coerce")

    def load(self, code: str) -> Bundle:
        return Bundle(
            code=code,
            info=self.load_info(code),
            income=self.load_frame(code, "income"),
            balance=self.load_frame(code, "balance"),
        )

    # --------------------------------------------------------------- download
    def download(self, code: str, force: bool = False) -> bool:
        """期限切れの分だけ yfinance から取得する。取得したら True。"""
        need_info = force or not self._is_fresh(code, "info", self.info_max_age)
        need_fin = force or not (
            self._is_fresh(code, "income", self.financials_max_age)
            and self._is_fresh(code, "balance", self.financials_max_age)
        )
        if not (need_info or need_fin):
            return False

        import yfinance as yf  # 取得が不要なときに import コストを払わない

        out = self._paths(code, self.cache_dir)
        ticker = yf.Ticker(f"{code}.T")
        try:
            if need_info:
                info = ticker.info
                out["info"].write_text(
                    json.dumps(info, ensure_ascii=False, indent=4), encoding=WRITE_ENCODING
                )
            if need_fin:
                for kind, frame in (("income", ticker.income_stmt), ("balance", ticker.balance_sheet)):
                    if frame is not None and not frame.empty:
                        frame.to_csv(out[kind], encoding=WRITE_ENCODING)
        except Exception as exc:  # ネットワーク断・銘柄廃止などで個別に失敗する
            log.warning("%s: 取得失敗 (%s)", code, exc)
            return False

        time.sleep(self.sleep_sec)  # レート制限対策
        return True
