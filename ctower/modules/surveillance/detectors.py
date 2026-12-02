"""Market-abuse detectors for PSX surveillance (PURE: no DB writes, deterministic).

Principle 1: deterministic rules detect and score; the LLM only explains. Everything here is plain
arithmetic over the trade tape, the security master, announcements and NCCPL link clusters
(cluster ids + member investor ids + reason codes only - no PII).

Detectors
  WASH_TRADE        same investor_id (beneficial owner) on both sides of a trade, or buying and selling
                    the same symbol within `surveillance.wash_trade_window_minutes`. Keyed on investor_id,
                    NOT on the link cluster (ring members trading with each other is not a wash trade).
  CONCENTRATION     low-free-float stocks (free_float_pct < `surveillance.low_free_float_pct`): per day and
                    per unit (each link cluster, plus each account not in any cluster), share = qty of trades
                    where the buyer or seller is in the unit (counted once) / total day qty. Alert if share >=
                    `surveillance.concentration_threshold_pct`.
  PRE_ANNOUNCEMENT  price-sensitive announcements: window = the N trading days strictly before the
                    announcement (N = `surveillance.pre_announcement_window_days`); price move = % change from
                    the close of the trading day immediately before the window to the close of the last window
                    day (base_price if the window starts on the first day of data). If |move| >=
                    `surveillance.pre_announcement_min_price_move_pct`, alert every unit whose share of window
                    volume >= the concentration threshold.

Close = price of the last trade of the day (by timestamp), per data/synthetic/MANIFEST.md.
"""
from __future__ import annotations

import hashlib
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterable

# ---------------------------------------------------------------- config keys / names
K_CONC = "surveillance.concentration_threshold_pct"
K_LFF = "surveillance.low_free_float_pct"
K_WIN = "surveillance.pre_announcement_window_days"
K_MOVE = "surveillance.pre_announcement_min_price_move_pct"
K_WASH = "surveillance.wash_trade_window_minutes"
SURVEILLANCE_KEYS = (K_CONC, K_LFF, K_WIN, K_MOVE, K_WASH)

WASH_TRADE = "WASH_TRADE"
CONCENTRATION = "CONCENTRATION"
PRE_ANNOUNCEMENT = "PRE_ANNOUNCEMENT"
DETECTORS = (WASH_TRADE, CONCENTRATION, PRE_ANNOUNCEMENT)

# Threshold keys each detector depends on (used for threshold_refs and config links on cases)
DETECTOR_KEYS: dict[str, tuple[str, ...]] = {
    WASH_TRADE: (K_WASH,),
    CONCENTRATION: (K_CONC, K_LFF),
    PRE_ANNOUNCEMENT: (K_WIN, K_MOVE, K_CONC),
}

# Procedure each detector implements (fictional internal procedures under data/regulatory/procedures)
DETECTOR_PROCEDURE = {WASH_TRADE: "SP-02", CONCENTRATION: "SP-04", PRE_ANNOUNCEMENT: "SP-07"}

_REASON_TEXT = {"shared_phone": "shared phone", "shared_address": "shared address",
                "shared_email": "shared e-mail"}


# ---------------------------------------------------------------- formatting helpers
def fmt_num(x: Any) -> str:
    """10 -> '10', 10.0 -> '10', 12.5 -> '12.5'."""
    try:
        f = float(x)
    except (TypeError, ValueError):
        return str(x)
    if f == int(f):
        return str(int(f))
    return f"{f:g}"


def reasons_text(reasons: Iterable[str]) -> str:
    return ", ".join(_REASON_TEXT.get(r, str(r).replace("_", " ")) for r in sorted(reasons or []))


def _stable_id(*parts: Any) -> str:
    h = hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:10].upper()
    return f"ALR-{h}"


def case_key(alert: dict) -> str:
    """Grouping key for cases: (symbol, unit) - or (WASH, unit) for wash trades."""
    group = "WASH" if alert["detector"] == WASH_TRADE else alert["symbol"]
    return f"{group}|{alert['unit_id']}"


# ---------------------------------------------------------------- data preparation
def _to_dt(v: Any) -> datetime:
    if isinstance(v, datetime):
        return v.replace(tzinfo=None)
    if hasattr(v, "to_pydatetime"):
        return v.to_pydatetime().replace(tzinfo=None)
    return datetime.fromisoformat(str(v))


def _to_date_str(v: Any) -> str:
    if v is None or v == "":
        return ""
    if hasattr(v, "strftime"):
        return v.strftime("%Y-%m-%d")
    return str(v)[:10]


def _to_bool(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("true", "1", "yes")


def _records(obj: Any) -> list[dict]:
    if obj is None:
        return []
    if hasattr(obj, "to_dict"):
        return obj.to_dict("records")
    return [dict(r) for r in obj]


@dataclass
class MarketData:
    """Normalised, deterministic view of the inputs (build once with prepare())."""
    trades: list[dict]                            # sorted by (ts, trade_id)
    securities: dict[str, dict]                   # symbol -> {free_float_pct, base_price, issuer, sector}
    announcements: list[dict]                     # sorted by (date, announcement_id)
    calendar: list[str]                           # sorted trading dates (YYYY-MM-DD)
    closes: dict[tuple[str, str], float]          # (symbol, date) -> close
    by_id: dict[str, dict]
    by_symbol_date: dict[tuple[str, str], list[dict]]

    def close(self, symbol: str, date: str | None) -> float | None:
        """Close on `date` (or the last close before it); base_price if none; None if unknown symbol."""
        if date is not None:
            for d in reversed([c for c in self.calendar if c <= date]):
                if (symbol, d) in self.closes:
                    return self.closes[(symbol, d)]
        sec = self.securities.get(symbol)
        return float(sec["base_price"]) if sec and sec.get("base_price") is not None else None


def prepare(trades: Any = None, securities: Any = None, announcements: Any = None) -> MarketData:
    """Normalise inputs. None -> load from ctower.core.data_access (read-only CSV loaders)."""
    if trades is None or securities is None or announcements is None:
        from ctower.core import data_access  # lazy: keeps this module importable without data
        trades = data_access.trades() if trades is None else trades
        securities = data_access.securities() if securities is None else securities
        announcements = data_access.announcements() if announcements is None else announcements

    tr: list[dict] = []
    for r in _records(trades):
        ts = _to_dt(r["ts"])
        date = _to_date_str(r.get("date")) or ts.strftime("%Y-%m-%d")
        tr.append({
            "trade_id": str(r["trade_id"]), "ts": ts, "date": date, "symbol": str(r["symbol"]),
            "price": float(r["price"]), "qty": int(r["qty"]),
            "buyer": str(r["buyer_investor_id"]), "seller": str(r["seller_investor_id"]),
            "buyer_broker": str(r.get("buyer_broker_id", "")), "seller_broker": str(r.get("seller_broker_id", "")),
        })
    tr.sort(key=lambda t: (t["ts"], t["trade_id"]))

    secs: dict[str, dict] = {}
    for r in _records(securities):
        secs[str(r["symbol"])] = {"symbol": str(r["symbol"]), "free_float_pct": float(r["free_float_pct"]),
                                  "base_price": float(r["base_price"]) if r.get("base_price") not in (None, "") else None,
                                  "issuer": str(r.get("company_name", "")), "sector": str(r.get("sector", ""))}

    anns: list[dict] = []
    for r in _records(announcements):
        anns.append({"announcement_id": str(r["announcement_id"]), "date": _to_date_str(r["date"]),
                     "symbol": str(r["symbol"]), "title": str(r.get("title", "")),
                     "category": str(r.get("category", "")),
                     "price_sensitive": _to_bool(r.get("price_sensitive", False)),
                     "summary": str(r.get("summary", ""))})
    anns.sort(key=lambda a: (a["date"], a["announcement_id"]))

    closes: dict[tuple[str, str], float] = {}
    by_sd: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for t in tr:
        closes[(t["symbol"], t["date"])] = t["price"]  # sorted by ts -> last write = last trade
        by_sd[(t["symbol"], t["date"])].append(t)
    calendar = sorted({t["date"] for t in tr})
    return MarketData(trades=tr, securities=secs, announcements=anns, calendar=calendar, closes=closes,
                      by_id={t["trade_id"]: t for t in tr}, by_symbol_date=dict(by_sd))


def _default_clusters() -> list[dict]:
    # Non-auditing read of the link service (keeps detectors free of DB writes). The surveillance
    # service passes clusters it fetched through the audited link_service.get_clusters().
    from ctower.core import link_service
    return link_service.compute_clusters()


def _norm_config(config: dict[str, Any]) -> dict[str, Any]:
    """Accept {key: value} or {key: {"value": ..., "version": ...}} (config_registry.get_all_active())."""
    out = {}
    for k, v in (config or {}).items():
        out[k] = v["value"] if isinstance(v, dict) and "value" in v else v
    missing = [k for k in SURVEILLANCE_KEYS if k not in out]
    if missing:
        raise KeyError(f"Missing surveillance config keys: {', '.join(missing)}")
    return out


class _Units:
    """investor -> unit (link cluster, or the account itself when it is not in any cluster)."""

    def __init__(self, clusters: list[dict]):
        self.cluster_of: dict[str, dict] = {}
        for c in clusters or []:
            for m in c["members"]:
                self.cluster_of[str(m)] = {"cluster_id": str(c["cluster_id"]),
                                           "members": sorted(str(x) for x in c["members"]),
                                           "reasons": sorted(c.get("reasons") or [])}

    def unit_id(self, investor: str) -> str:
        c = self.cluster_of.get(investor)
        return c["cluster_id"] if c else investor

    def describe(self, unit_id: str, sample_investor: str) -> dict:
        c = self.cluster_of.get(sample_investor)
        if c:
            return {"unit_id": c["cluster_id"], "unit_type": "cluster", "members": list(c["members"]),
                    "reasons": list(c["reasons"])}
        return {"unit_id": unit_id, "unit_type": "account", "members": [unit_id], "reasons": []}


def _unit_label(u: dict) -> str:
    if u["unit_type"] == "cluster":
        return (f"Linked cluster {u['unit_id']} ({reasons_text(u['reasons'])}; "
                f"{len(u['members'])} accounts)")
    return f"Account {u['unit_id']}"


# ---------------------------------------------------------------- detectors
def detect_wash_trades(md: MarketData, cfg: dict[str, Any]) -> list[dict]:
    window_min = float(cfg[K_WASH])
    window_s = window_min * 60
    legs: dict[tuple[str, str], list[tuple[datetime, str, dict]]] = defaultdict(list)
    for t in md.trades:
        legs[(t["buyer"], t["symbol"])].append((t["ts"], "buy", t))
        legs[(t["seller"], t["symbol"])].append((t["ts"], "sell", t))

    # (investor, symbol, date) -> {trade_ids, self_trades, gaps}
    hits: dict[tuple[str, str, str], dict] = {}

    def hit(inv: str, sym: str, date: str) -> dict:
        return hits.setdefault((inv, sym, date), {"trades": {}, "self": set(), "gaps": []})

    for (inv, sym), rows in legs.items():
        rows.sort(key=lambda x: (x[0], x[2]["trade_id"], x[1]))
        for t in (r[2] for r in rows):
            if t["buyer"] == t["seller"] == inv:
                h = hit(inv, sym, t["date"])
                h["trades"][t["trade_id"]] = t
                h["self"].add(t["trade_id"])
        for i, (ts_i, side_i, t_i) in enumerate(rows):
            for ts_j, side_j, t_j in rows[i + 1:]:
                gap = (ts_j - ts_i).total_seconds()
                if gap > window_s:
                    break
                if side_i == side_j or t_i["trade_id"] == t_j["trade_id"]:
                    continue
                h = hit(inv, sym, t_i["date"])
                h["trades"][t_i["trade_id"]] = t_i
                h["trades"][t_j["trade_id"]] = t_j
                h["gaps"].append(gap)

    alerts = []
    for (inv, sym, date), h in sorted(hits.items()):
        trades = sorted(h["trades"].values(), key=lambda t: (t["ts"], t["trade_id"]))
        ids = [t["trade_id"] for t in trades]
        brokers = sorted({t["buyer_broker"] for t in trades if t["buyer"] == inv}
                         | {t["seller_broker"] for t in trades if t["seller"] == inv})
        qty = sum(t["qty"] for t in trades)
        min_gap = int(min(h["gaps"])) if h["gaps"] else None
        metrics = {"n_trades": len(trades), "self_trades": len(h["self"]), "total_qty": qty,
                   "brokers": brokers, "n_brokers": len(brokers), "min_gap_seconds": min_gap,
                   "window_minutes": window_min,
                   "trades": [{"trade_id": t["trade_id"], "ts": t["ts"].isoformat(), "price": t["price"],
                               "qty": t["qty"]} for t in trades]}
        parts = [f"Investor {inv} was on both sides of {len(trades)} {sym} trade{'s' if len(trades) != 1 else ''} "
                 f"on {date} ({', '.join(ids)}; {qty:,} shares) using {len(brokers)} "
                 f"broker{'s' if len(brokers) != 1 else ''} ({', '.join(brokers)})"]
        if min_gap is not None:
            parts.append(f"offsetting executions {min_gap} seconds apart, within the "
                         f"{fmt_num(window_min)}-minute wash-trade window")
        parts.append("no change in beneficial ownership")
        alerts.append({
            "alert_id": _stable_id(WASH_TRADE, sym, inv, date),
            "detector": WASH_TRADE, "symbol": sym, "dates": [date],
            "unit_id": inv, "unit_type": "account", "members": [inv],
            "metrics": metrics, "trade_ids": ids,
            "threshold_refs": {K_WASH: cfg[K_WASH]},
            "procedure": DETECTOR_PROCEDURE[WASH_TRADE],
            "explanation": "; ".join(parts) + ".",
        })
    return alerts


def _unit_volumes(trades: Iterable[dict], units: _Units) -> tuple[int, dict[str, dict]]:
    total = 0
    acc: dict[str, dict] = {}
    for t in trades:
        total += t["qty"]
        touched = {units.unit_id(t["buyer"]): t["buyer"], units.unit_id(t["seller"]): t["seller"]}
        for uid, sample in touched.items():
            a = acc.setdefault(uid, {"qty": 0, "trade_ids": [], "sample": sample, "internal": 0,
                                     "member_qty": defaultdict(int), "brokers": set()})
            a["qty"] += t["qty"]
            a["trade_ids"].append(t["trade_id"])
            in_b = units.unit_id(t["buyer"]) == uid
            in_s = units.unit_id(t["seller"]) == uid
            if in_b and in_s:
                a["internal"] += 1
            if in_b:
                a["member_qty"][t["buyer"]] += t["qty"]
                a["brokers"].add(t["buyer_broker"])
            if in_s and t["seller"] != t["buyer"]:
                a["member_qty"][t["seller"]] += t["qty"]
            if in_s:
                a["brokers"].add(t["seller_broker"])
    return total, acc


def detect_concentration(md: MarketData, cfg: dict[str, Any], units: _Units) -> list[dict]:
    thr = float(cfg[K_CONC])
    lff = float(cfg[K_LFF])
    low = sorted(s for s, sec in md.securities.items() if sec["free_float_pct"] < lff)
    alerts = []
    for sym in low:
        ff = md.securities[sym]["free_float_pct"]
        for date in md.calendar:
            day = md.by_symbol_date.get((sym, date), [])
            if not day:
                continue
            total, acc = _unit_volumes(day, units)
            if total <= 0:
                continue
            for uid in sorted(acc):
                a = acc[uid]
                share = 100.0 * a["qty"] / total
                if share < thr:
                    continue
                u = units.describe(uid, a["sample"])
                max_member = max(a["member_qty"].values()) if a["member_qty"] else 0
                metrics = {"share_pct": round(share, 2), "unit_qty": a["qty"], "total_qty": total,
                           "n_trades": len(a["trade_ids"]), "internal_trades": a["internal"],
                           "active_members": sorted(a["member_qty"]),
                           "max_single_member_share_pct": round(100.0 * max_member / total, 2),
                           "brokers": sorted(a["brokers"]), "n_brokers": len(a["brokers"]),
                           "free_float_pct": ff, "close": md.closes.get((sym, date)),
                           "cluster_reasons": u["reasons"]}
                expl = (f"{_unit_label(u)} took {share:.2f}% of {sym} volume on {date} "
                        f"({a['qty']:,} of {total:,} shares), at or above the {fmt_num(thr)}% threshold for "
                        f"stocks with free float < {fmt_num(lff)}% ({sym} free float {fmt_num(ff)}%).")
                alerts.append({
                    "alert_id": _stable_id(CONCENTRATION, sym, uid, date),
                    "detector": CONCENTRATION, "symbol": sym, "dates": [date],
                    "unit_id": uid, "unit_type": u["unit_type"], "members": u["members"],
                    "metrics": metrics, "trade_ids": list(a["trade_ids"]),
                    "threshold_refs": {K_CONC: cfg[K_CONC], K_LFF: cfg[K_LFF]},
                    "procedure": DETECTOR_PROCEDURE[CONCENTRATION],
                    "explanation": expl,
                })
    return alerts


def announcement_window(md: MarketData, ann_date: str, n_days: int) -> dict:
    """Window = the n trading days strictly before ann_date; pre_date = trading day just before it."""
    before = [d for d in md.calendar if d < ann_date]
    window = before[-n_days:] if n_days > 0 else []
    idx = len(before) - len(window)
    pre_date = before[idx - 1] if idx >= 1 else None
    return {"window": window, "pre_date": pre_date}


def price_move(md: MarketData, symbol: str, ann_date: str, n_days: int) -> dict | None:
    w = announcement_window(md, ann_date, n_days)
    if not w["window"]:
        return None
    start = md.close(symbol, w["pre_date"]) if w["pre_date"] else md.close(symbol, None)
    end = md.close(symbol, w["window"][-1])
    if not start or end is None:
        return None
    return {**w, "close_before": start, "close_end": end,
            "move_pct": round(100.0 * (end / start - 1.0), 2)}


def detect_pre_announcement(md: MarketData, cfg: dict[str, Any], units: _Units) -> list[dict]:
    n = int(cfg[K_WIN])
    min_move = float(cfg[K_MOVE])
    thr = float(cfg[K_CONC])
    alerts = []
    for ann in md.announcements:
        if not ann["price_sensitive"]:
            continue
        sym = ann["symbol"]
        pm = price_move(md, sym, ann["date"], n)
        if pm is None or abs(pm["move_pct"]) < min_move:
            continue
        trades = [t for d in pm["window"] for t in md.by_symbol_date.get((sym, d), [])]
        total, acc = _unit_volumes(trades, units)
        if total <= 0:
            continue
        direction = "rose" if pm["move_pct"] >= 0 else "fell"
        for uid in sorted(acc):
            a = acc[uid]
            share = 100.0 * a["qty"] / total
            if share < thr:
                continue
            u = units.describe(uid, a["sample"])
            days_active = sorted({md.by_id[i]["date"] for i in a["trade_ids"]})
            metrics = {"announcement_id": ann["announcement_id"], "announcement_date": ann["date"],
                       "announcement_title": ann["title"], "window_days": n,
                       "window_start": pm["window"][0], "window_end": pm["window"][-1],
                       "pre_window_date": pm["pre_date"], "close_before": pm["close_before"],
                       "close_end": pm["close_end"], "price_move_pct": pm["move_pct"],
                       "share_pct": round(share, 2), "unit_qty": a["qty"], "window_qty": total,
                       "n_trades": len(a["trade_ids"]), "internal_trades": a["internal"],
                       "days_active": days_active, "n_days_active": len(days_active),
                       "brokers": sorted(a["brokers"]), "n_brokers": len(a["brokers"]),
                       "cluster_reasons": u["reasons"]}
            expl = (f"{_unit_label(u)} accounted for {share:.2f}% of {sym} volume ({a['qty']:,} of {total:,} "
                    f"shares) in the {n} trading days before the price-sensitive announcement of {ann['date']} "
                    f"(\"{ann['title']}\"), while the price {direction} {abs(pm['move_pct']):.2f}% "
                    f"({pm['close_before']:.2f} to {pm['close_end']:.2f}); both are at or above the thresholds "
                    f"(price move {fmt_num(min_move)}%, participation {fmt_num(thr)}%).")
            alerts.append({
                "alert_id": _stable_id(PRE_ANNOUNCEMENT, sym, uid, ann["announcement_id"]),
                "detector": PRE_ANNOUNCEMENT, "symbol": sym, "dates": list(pm["window"]),
                "unit_id": uid, "unit_type": u["unit_type"], "members": u["members"],
                "metrics": metrics, "trade_ids": list(a["trade_ids"]),
                "threshold_refs": {K_WIN: cfg[K_WIN], K_MOVE: cfg[K_MOVE], K_CONC: cfg[K_CONC]},
                "procedure": DETECTOR_PROCEDURE[PRE_ANNOUNCEMENT],
                "announcement_id": ann["announcement_id"],
                "explanation": expl,
            })
    return alerts


def run_detectors(config: dict[str, Any], *, trades: Any = None, securities: Any = None,
                  announcements: Any = None, clusters: list[dict] | None = None,
                  market: MarketData | None = None) -> list[dict]:
    """Run all detectors with `config` ({key: value}). Deterministic; no DB writes.

    Inputs default to the synthetic data set; `market` (from prepare()) skips re-normalisation.
    """
    cfg = _norm_config(config)
    md = market or prepare(trades, securities, announcements)
    units = _Units(_default_clusters() if clusters is None else clusters)
    alerts = (detect_wash_trades(md, cfg) + detect_concentration(md, cfg, units)
              + detect_pre_announcement(md, cfg, units))
    order = {d: i for i, d in enumerate(DETECTORS)}
    alerts.sort(key=lambda a: (order[a["detector"]], a["symbol"], a["dates"][0] if a["dates"] else "",
                               a["unit_id"]))
    return alerts


# ---------------------------------------------------------------- evidence helpers (pure)
def unit_daily_shares(md: MarketData, symbol: str, members: Iterable[str],
                      dates: Iterable[str] | None = None) -> list[dict]:
    """Per trading day: qty of `symbol` trades with a member on either side / total day qty."""
    mem = set(members)
    rows = []
    for date in (list(dates) if dates is not None else md.calendar):
        day = md.by_symbol_date.get((symbol, date), [])
        total = sum(t["qty"] for t in day)
        uq = sum(t["qty"] for t in day if t["buyer"] in mem or t["seller"] in mem)
        rows.append({"date": date, "unit_qty": uq, "total_qty": total,
                     "share_pct": round(100.0 * uq / total, 2) if total else 0.0,
                     "close": md.closes.get((symbol, date))})
    return rows


def price_path(md: MarketData, symbol: str) -> list[dict]:
    rows = []
    prev = md.close(symbol, None)
    for date in md.calendar:
        c = md.closes.get((symbol, date))
        if c is None:
            continue
        rows.append({"date": date, "close": c,
                     "change_pct": round(100.0 * (c / prev - 1.0), 2) if prev else None})
        prev = c
    return rows


# ---------------------------------------------------------------- impact simulation
def summarize(alerts: list[dict]) -> dict:
    by_det = {d: 0 for d in DETECTORS}
    units: dict[str, dict] = {}
    keys: set[str] = set()
    for a in alerts:
        by_det[a["detector"]] = by_det.get(a["detector"], 0) + 1
        keys.add(case_key(a))
        u = units.setdefault(a["unit_id"], {"unit_id": a["unit_id"], "unit_type": a["unit_type"],
                                            "members": list(a["members"]), "symbols": set(),
                                            "detectors": set(), "alert_count": 0, "dates": set()})
        u["symbols"].add(a["symbol"])
        u["detectors"].add(a["detector"])
        u["dates"].update(a["dates"])
        u["alert_count"] += 1
    unit_list = [{**u, "symbols": sorted(u["symbols"]), "detectors": sorted(u["detectors"]),
                  "dates": sorted(u["dates"])} for _, u in sorted(units.items())]
    return {"total_alerts": len(alerts), "by_detector": by_det, "units": unit_list,
            "case_keys": sorted(keys), "cases": len(keys),
            "alert_ids": sorted(a["alert_id"] for a in alerts)}


def _norm_overrides(proposed: Any) -> dict[str, Any]:
    """{key: value} or a list of {key, new_value} (e.g. a config.change_bundle payload's 'changes')."""
    if isinstance(proposed, dict) and "changes" in proposed and isinstance(proposed["changes"], list):
        proposed = proposed["changes"]
    if isinstance(proposed, list):
        return {ch["key"]: ch.get("new_value", ch.get("value")) for ch in proposed}
    return dict(proposed or {})


def preview_impact(proposed_overrides: Any, *, base_config: dict[str, Any] | None = None,
                   trades: Any = None, securities: Any = None, announcements: Any = None,
                   clusters: list[dict] | None = None, market: MarketData | None = None) -> dict:
    """Impact simulation BEFORE approving a config change: detectors under the active config vs
    active + overrides. Read-only (reads the registry, writes nothing)."""
    if base_config is None:
        from ctower.core import config_registry
        base_config = {k: v["value"] for k, v in config_registry.get_all_active().items()}
    base = _norm_config(base_config)
    overrides = _norm_overrides(proposed_overrides)
    unknown = [k for k in overrides if k not in base]
    if unknown:
        raise ValueError(f"Unknown config key(s): {', '.join(unknown)}")
    proposed_cfg = {**base, **overrides}
    md = market or prepare(trades, securities, announcements)
    cl = _default_clusters() if clusters is None else clusters
    cur_alerts = run_detectors(base, clusters=cl, market=md)
    new_alerts = run_detectors(proposed_cfg, clusters=cl, market=md)
    cur, prop = summarize(cur_alerts), summarize(new_alerts)
    cur_units = {u["unit_id"] for u in cur["units"]}
    prop_units = {u["unit_id"] for u in prop["units"]}
    cur_ids, prop_ids = set(cur["alert_ids"]), set(prop["alert_ids"])
    return {
        "config": {"current": {k: base[k] for k in SURVEILLANCE_KEYS},
                   "proposed": {k: proposed_cfg[k] for k in SURVEILLANCE_KEYS},
                   "changed_keys": sorted(k for k in overrides if base.get(k) != overrides[k])},
        "current": cur,
        "proposed": prop,
        "new_units": [u for u in prop["units"] if u["unit_id"] not in cur_units],
        "removed_units": [u for u in cur["units"] if u["unit_id"] not in prop_units],
        "new_alerts": [{"alert_id": a["alert_id"], "detector": a["detector"], "symbol": a["symbol"],
                        "unit_id": a["unit_id"], "explanation": a["explanation"]}
                       for a in new_alerts if a["alert_id"] not in cur_ids],
        "removed_alerts": [{"alert_id": a["alert_id"], "detector": a["detector"], "symbol": a["symbol"],
                            "unit_id": a["unit_id"], "explanation": a["explanation"]}
                           for a in cur_alerts if a["alert_id"] not in prop_ids],
        "new_case_keys": sorted(set(prop["case_keys"]) - set(cur["case_keys"])),
        "removed_case_keys": sorted(set(cur["case_keys"]) - set(prop["case_keys"])),
    }
