"""customer_profile dashboard/desktop backend, mounted at /api/plugins/customer_profile/.

Read-only views over the per-customer SQLite files, plus a self-contained HTML
page so the whole thing is reachable from a plain browser URL (open-in-browser,
no file copying):

    /api/plugins/customer_profile/ui      → a full clickable page

The JSON endpoints (/customers, /customer/<id>) back both this page and the
desktop pane.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Dict, List

from fastapi import APIRouter
from fastapi.responses import HTMLResponse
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
    """List every customer (light summary)."""
    d = _customers_dir()
    if not d.exists():
        return {"customers": [], "count": 0}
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


@router.get("/ui", response_class=HTMLResponse)
def ui() -> str:
    """A standalone clickable page — open this URL in any browser."""
    return _PAGE


_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Customers — customer_profile</title>
<style>
  * { box-sizing: border-box; }
  body { margin: 0; font: 14px/1.4 system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
         background: #0e0f12; color: #e7e9ee; display: flex; height: 100vh; }
  #list { width: 280px; flex: 0 0 280px; border-right: 1px solid #23262d; overflow: auto; }
  #detail { flex: 1; overflow: auto; padding: 16px 20px; }
  .row { padding: 9px 12px; cursor: pointer; border-bottom: 1px solid #191b20; }
  .row:hover { background: #171a20; }
  .row.sel { background: #1d2330; }
  .top { display: flex; justify-content: space-between; gap: 8px; align-items: baseline; }
  .name { font-weight: 600; }
  .uname { color: #7f8694; font-size: 12px; }
  .tier { font-size: 11px; font-weight: 600; padding: 1px 6px; border-radius: 4px; }
  .whale { color: #d7b46a; border: 1px solid #4a3d21; }
  .customer { color: #9ecbff; border: 1px solid #26374a; }
  .ppv { color: #9fe0b0; border: 1px solid #1f3a2a; }
  .freeloader { color: #7f8694; border: 1px solid #2a2d34; }
  h1 { font-size: 18px; margin: 0 0 12px; }
  h2 { font-size: 11px; text-transform: uppercase; letter-spacing: .05em;
       color: #7f8694; margin: 18px 0 6px; }
  .grid { display: grid; grid-template-columns: repeat(2, minmax(0,1fr)); gap: 12px; }
  .fld label { display: block; font-size: 11px; color: #7f8694; }
  .fld div { word-break: break-word; }
  .empty { color: #7f8694; padding: 16px; }
  .muted { color: #7f8694; }
</style>
</head>
<body>
  <div id="list"><div class="empty">loading…</div></div>
  <div id="detail"><div class="empty">select a customer</div></div>
<script>
const base = '/api/plugins/customer_profile';
let selected = null;

function esc(s){ return String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])); }
function money(n){ return '$' + (Number(n)||0).toFixed(2); }

async function loadList(){
  const r = await fetch(base + '/customers').then(r=>r.json()).catch(()=>({customers:[]}));
  const el = document.getElementById('list');
  const cs = r.customers || [];
  if (!cs.length){ el.innerHTML = '<div class="empty">no customers yet</div>'; return; }
  el.innerHTML = cs.map(c => {
    const nm = esc(c.display_name || (c.telegram_username ? '@'+c.telegram_username : c.sub_id));
    const un = c.telegram_username ? '@'+esc(c.telegram_username) : '';
    const t = esc(c.tier||'');
    return `<div class="row ${c.sub_id===selected?'sel':''}" data-id="${esc(c.sub_id)}">
      <div class="top"><span class="name">${nm}</span><span class="tier ${t}">${t}</span></div>
      <div class="top"><span class="uname">${un}</span><span class="uname">${money(c.lifetime_spend)}</span></div>
    </div>`;
  }).join('');
  el.querySelectorAll('.row').forEach(row => row.onclick = () => pick(row.dataset.id));
}

function factsHTML(o){ const ks = Object.keys(o||{}); if(!ks.length) return '<div class="muted">—</div>';
  return ks.map(k=>`<div class="muted">${esc(k)}: ${esc(Array.isArray(o[k])?o[k].join(', '):o[k])}</div>`).join(''); }

async function pick(id){
  selected = id; loadList();
  const p = await fetch(base + '/customer/' + encodeURIComponent(id)).then(r=>r.json());
  const m = p.mood_24h || {};
  const mood = m.readings ? `happy ${(+m.happiness).toFixed(1)} · engage ${(+m.engagement).toFixed(1)} · flirty ${(+m.flirtiness).toFixed(1)} (${m.readings})` : 'no readings in 24h';
  document.getElementById('detail').innerHTML = `
    <h1>${esc(p.display_name || p.sub_id)} <span class="tier ${esc(p.tier)}">${esc(p.tier)}</span></h1>
    <div class="grid">
      <div class="fld"><label>Telegram</label><div>${p.telegram_username?'@'+esc(p.telegram_username):'—'}</div></div>
      <div class="fld"><label>Spend</label><div>${money(p.lifetime_spend)}</div></div>
      <div class="fld"><label>Mood (24h)</label><div>${mood}</div></div>
      <div class="fld"><label>Timezone</label><div>${esc(p.tz||'—')}</div></div>
    </div>
    <h2>Facts</h2>${factsHTML(p.facts)}
    <h2>Preferences</h2>${factsHTML(p.preferences)}
    <h2>Offers</h2>${(p.offers||[]).map(o=>`<div class="muted">${esc(o.item_id)} · $${o.price??'—'} · ${esc(o.status)}</div>`).join('')||'<div class="muted">—</div>'}
    <h2>Purchases</h2>${(p.purchases||[]).map(x=>`<div class="muted">${esc(x.item_id)} · ${money(x.amount)} · ${esc(String(x.at).slice(0,16))}</div>`).join('')||'<div class="muted">—</div>'}
    <h2>Media sent</h2>${(p.media_sent||[]).map(x=>`<div class="muted">${esc(x)}</div>`).join('')||'<div class="muted">—</div>'}
  `;
}

loadList();
setInterval(loadList, 5000);
</script>
</body>
</html>"""
