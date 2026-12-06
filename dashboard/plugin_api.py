"""customer_profile dashboard/desktop backend, mounted at /api/plugins/customer_profile/.

Read-only views over the per-customer SQLite files, plus a rebuild trigger.
Serves the desktop pane (and the web dashboard) via ctx.rest('/...').
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Dict, List

from fastapi import APIRouter
from hermes_constants import get_hermes_home

router = APIRouter()

_TIER_WHALE = 500.0
_TIER_CUSTOMER = 100.0


def _customers_dir() -> Path:
    return Path(get_hermes_home()) / "plugin-data" / "customer_profile" / "customers"


def _compute_tier(spend: float) -> str:
    if spend >= _TIER_WHALE:
        return "whale"
    if spend >= _TIER_CUSTOMER:
        return "customer"
    if spend > 0:
        return "ppv"
    return "freeloader"


def _one(db: Path) -> Dict[str, Any]:
    sub_id = db.stem
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    try:
        def scalar(sql, *p):
            r = c.execute(sql, p).fetchone()
            return r[0] if r else None

        sub = c.execute("SELECT * FROM subscriber WHERE sub_id=?", (sub_id,)).fetchone()
        spend = float(scalar("SELECT COALESCE(SUM(amount),0) FROM purchase WHERE sub_id=?", sub_id) or 0)
        facts = {r["key"]: r["value"] for r in c.execute(
            "SELECT key,value FROM fact WHERE sub_id=?", (sub_id,))}
        prefs = {r["key"]: r["value"] for r in c.execute(
            "SELECT key,value FROM preference WHERE sub_id=?", (sub_id,))}
        mood = c.execute(
            "SELECT AVG(happiness) h, AVG(engagement) e, AVG(flirtiness) f, COUNT(*) n "
            "FROM mood_log WHERE sub_id=? AND at >= datetime('now','-24 hours')", (sub_id,)).fetchone()
        offers = [dict(r) for r in c.execute(
            "SELECT item_id,kind,price,status FROM offer WHERE sub_id=? ORDER BY id DESC LIMIT 20",
            (sub_id,))]
        purchases = [dict(r) for r in c.execute(
            "SELECT item_id,kind,amount,at FROM purchase WHERE sub_id=? ORDER BY id DESC LIMIT 20",
            (sub_id,))]
        media = [r["media_id"] for r in c.execute(
            "SELECT media_id FROM media_sent WHERE sub_id=? ORDER BY at DESC", (sub_id,))]
        return {
            "sub_id": sub_id,
            "display_name": (sub["display_name"] if sub else None) or facts.get("name"),
            "telegram_username": sub["telegram_username"] if sub else None,
            "nickname": sub["nickname"] if sub else None,
            "tz": sub["tz"] if sub else None,
            "notes": sub["notes"] if sub else None,
            "lifetime_spend": spend,
            "tier": _compute_tier(spend),
            "facts": facts,
            "preferences": prefs,
            "mood_24h": {"happiness": mood["h"], "engagement": mood["e"],
                          "flirtiness": mood["f"], "readings": mood["n"]},
            "offers": offers,
            "purchases": purchases,
            "media_sent": media,
        }
    finally:
        c.close()


@router.get("/customers")
def customers() -> Dict[str, Any]:
    """List every customer (light summary for the list view)."""
    d = _customers_dir()
    if not d.exists():
        return {"customers": []}
    out: List[Dict[str, Any]] = []
    for f in sorted(d.glob("*.db")):
        try:
            full = _one(f)
            out.append({k: full[k] for k in (
                "sub_id", "display_name", "telegram_username", "tier",
                "lifetime_spend", "mood_24h")})
        except Exception as e:
            out.append({"sub_id": f.stem, "error": str(e)})
    out.sort(key=lambda c: (c.get("lifetime_spend") or 0), reverse=True)
    return {"customers": out, "count": len(out)}


@router.get("/customer/{sub_id}")
def customer(sub_id: str) -> Dict[str, Any]:
    """Full profile for one customer."""
    db = _customers_dir() / f"{sub_id}.db"
    if not db.exists():
        return {"error": "not found", "sub_id": sub_id}
    return _one(db)
