"""Read-only access to the synthetic (fictional) data set.

Loaders are lru_cached; every call returns a fresh copy so callers can mutate freely.
Regenerate the data with `python scripts/generate_synthetic_data.py`, then call clear_cache().

Types:
  - date / timestamp columns are parsed to pandas datetime64 (`trades.ts`, `trades.date`,
    `announcements.date`, `investors.account_open_date`, `kyc_applications.submitted_date`).
    Comparing a datetime column with an ISO string works in pandas (`df.date == "2026-10-20"`).
  - `dob` is kept as an ISO string (YYYY-MM-DD): it is an identity attribute compared verbatim
    with what documents say.
  - identifiers, CNIC, phone, UIN are strings; `is_pep` / `price_sensitive` are bool.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import pandas as pd

from ctower.core.db import PROJECT_ROOT

DATA_DIR = PROJECT_ROOT / "data"
SYNTHETIC_DIR = DATA_DIR / "synthetic"
KYC_DOCS_DIR = DATA_DIR / "docs" / "kyc"

_STR_COLS = ["investor_id", "uin", "cnic", "phone", "dob", "broker_id", "buyer_investor_id",
             "seller_investor_id", "buyer_broker_id", "seller_broker_id", "application_id", "subject_id",
             "entry_id", "announcement_id", "trade_id", "symbol", "aliases"]
_DATE_COLS = {
    "investors.csv": ["account_open_date"],
    "trades.csv": ["ts", "date"],
    "announcements.csv": ["date"],
    "kyc_applications.csv": ["submitted_date"],
}
_BOOL_COLS = {"investors.csv": ["is_pep"], "announcements.csv": ["price_sensitive"]}


def _to_bool(s: pd.Series) -> pd.Series:
    if s.dtype == bool:
        return s
    return s.astype(str).str.strip().str.lower().isin(["true", "1", "yes"])


@lru_cache(maxsize=None)
def _load(name: str) -> pd.DataFrame:
    path = SYNTHETIC_DIR / name
    if not path.exists():
        raise FileNotFoundError(f"{path} not found - run scripts/generate_synthetic_data.py")
    header = pd.read_csv(path, nrows=0).columns
    df = pd.read_csv(path, dtype={c: str for c in _STR_COLS if c in header}, keep_default_na=False)
    for c in _DATE_COLS.get(name, []):
        df[c] = pd.to_datetime(df[c])
    for c in _BOOL_COLS.get(name, []):
        df[c] = _to_bool(df[c])
    return df


def investors() -> pd.DataFrame:
    return _load("investors.csv").copy()


def brokers() -> pd.DataFrame:
    return _load("brokers.csv").copy()


def securities() -> pd.DataFrame:
    return _load("securities.csv").copy()


def trades() -> pd.DataFrame:
    return _load("trades.csv").copy()


def announcements() -> pd.DataFrame:
    return _load("announcements.csv").copy()


def kyc_applications() -> pd.DataFrame:
    return _load("kyc_applications.csv").copy()


def sanctions_list() -> pd.DataFrame:
    return _load("sanctions_list.csv").copy()


def pep_list() -> pd.DataFrame:
    return _load("pep_list.csv").copy()


def kyc_docs_dir(subject_id: str) -> Path:
    return KYC_DOCS_DIR / subject_id


def list_kyc_docs(subject_id: str) -> list[Path]:
    d = kyc_docs_dir(subject_id)
    if not d.is_dir():
        return []
    return sorted(p for p in d.iterdir() if p.is_file() and p.suffix.lower() == ".pdf")


def regulatory_dir() -> Path:
    return DATA_DIR / "regulatory"


def clear_cache() -> None:
    _load.cache_clear()
