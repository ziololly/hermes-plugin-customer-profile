"""SQLite data layer for the fanmem plugin.

One file, one table per concern. Nothing here is inferred by an LLM: every row
is written by an explicit tool call from a real event (a payment, a send, a
mood reading). The spending tier is COMPUTED from the purchase log on read,
never stored as a hand-set fact — so it can never drift from reality.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

_SCHEMA = """
-- Exact identity fields that are LATEST-WINS (overwrite on change).
-- sub_id is the immutable key (platform user id). display_name is the human
-- label — the customer's name once known — used for lookup and display.
-- telegram_username is the @handle (no @), if the customer has one.
CREATE TABLE IF NOT EXISTS subscriber (
    sub_id            TEXT PRIMARY KEY,
    display_name      TEXT,
    telegram_username TEXT,
    nickname          TEXT,
    tz                TEXT,
    notes             TEXT,
    updated_at        TEXT DEFAULT (datetime('now'))
);

-- Personal facts. `fact` holds the LATEST value per (sub_id,key); every value
-- ever seen is also appended to `fact_history`, so a changed fact keeps its past
-- ("likes cats" -> "likes burgers" both survive, timestamped).
CREATE TABLE IF NOT EXISTS fact (
    sub_id     TEXT NOT NULL,
    key        TEXT NOT NULL,
    value      TEXT,
    mode       TEXT NOT NULL DEFAULT 'latest',   -- latest | append
    updated_at TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (sub_id, key)
);
CREATE TABLE IF NOT EXISTS fact_history (
    id   INTEGER PRIMARY KEY AUTOINCREMENT,
    sub_id TEXT NOT NULL,
    key    TEXT NOT NULL,
    value  TEXT,
    at     TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_fact_history_sub ON fact_history(sub_id, key);

-- Preferences (themes, outfits, dynamics, pacing). Same append+latest pattern.
CREATE TABLE IF NOT EXISTS preference (
    sub_id     TEXT NOT NULL,
    key        TEXT NOT NULL,
    value      TEXT,
    updated_at TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (sub_id, key)
);
CREATE TABLE IF NOT EXISTS preference_history (
    id   INTEGER PRIMARY KEY AUTOINCREMENT,
    sub_id TEXT NOT NULL,
    key    TEXT NOT NULL,
    value  TEXT,
    at     TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_pref_history_sub ON preference_history(sub_id, key);

-- Offers sent to a subscriber. status: pending | accepted | declined | ignored.
-- session_id links the offer to the chat session it happened in.
CREATE TABLE IF NOT EXISTS offer (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    sub_id     TEXT NOT NULL,
    item_id    TEXT NOT NULL,
    kind       TEXT,                              -- image | video | custom
    price      REAL,
    status     TEXT NOT NULL DEFAULT 'pending',
    session_id TEXT,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_offer_sub ON offer(sub_id, status);
CREATE INDEX IF NOT EXISTS idx_offer_session ON offer(session_id);

-- Real payments. The money record. Never wiped.
CREATE TABLE IF NOT EXISTS purchase (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    sub_id     TEXT NOT NULL,
    item_id    TEXT NOT NULL,
    kind       TEXT,                              -- image | video | custom | tip
    amount     REAL DEFAULT 0,
    session_id TEXT,
    at         TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_purchase_sub ON purchase(sub_id);
CREATE INDEX IF NOT EXISTS idx_purchase_session ON purchase(session_id);

-- Media-sent ledger. One row per (sub, media). `reserve_media` inserts here
-- atomically; a duplicate is detected by the UNIQUE constraint, not by a
-- separate check-then-write (which could race).
CREATE TABLE IF NOT EXISTS media_sent (
    sub_id     TEXT NOT NULL,
    media_id   TEXT NOT NULL,
    session_id TEXT,
    at         TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (sub_id, media_id)
);
CREATE INDEX IF NOT EXISTS idx_media_sent_session ON media_sent(session_id);

-- Mood readings. One row per observation of the CUSTOMER's mood (never the
-- agent's). Three 1..10 scores; summaries are computed on read, never stored.
CREATE TABLE IF NOT EXISTS mood_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    sub_id     TEXT NOT NULL,
    session_id TEXT,
    happiness  INTEGER,
    engagement INTEGER,
    flirtiness INTEGER,
    at         TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_mood_time ON mood_log(sub_id, at);
CREATE INDEX IF NOT EXISTS idx_mood_session ON mood_log(sub_id, session_id);

-- Derived cache. Holds computed summaries (spending tier, 24h mood averages)
-- so reads are instant. NOT the source of truth: every value here is
-- rebuildable from purchase / mood_log via rebuild_derived(). If this table is
-- deleted or stale, call rebuild_derived() and it regenerates.
CREATE TABLE IF NOT EXISTS derived (
    sub_id           TEXT PRIMARY KEY,
    tier             TEXT,
    lifetime_spend   REAL,
    mood_happiness   REAL,
    mood_engagement  REAL,
    mood_flirtiness  REAL,
    mood_readings    INTEGER,
    computed_at      TEXT
);
"""


# ---- spending tier: computed, never stored ---------------------------------
# Tiers are thresholds on lifetime spend. Tune freely; they are code, not data.
_TIER_WHALE = 500.0
_TIER_CUSTOMER = 100.0


def compute_tier(lifetime_spend: float) -> str:
    if lifetime_spend >= _TIER_WHALE:
        return "whale"
    if lifetime_spend >= _TIER_CUSTOMER:
        return "customer"
    if lifetime_spend > 0:
        return "ppv"
    return "freeloader"


class FanStore:
    def __init__(self, path: Path | str):
        self.path = str(path)
        self._lock = threading.Lock()
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.executescript(_SCHEMA)
            self._migrate(c)

    @staticmethod
    def _migrate(c: sqlite3.Connection) -> None:
        """Add columns that older DB files predate. CREATE TABLE IF NOT EXISTS
        does not alter an existing table, so schema growth needs this."""
        def cols(table: str) -> set:
            return {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
        if "display_name" not in cols("subscriber"):
            c.execute("ALTER TABLE subscriber ADD COLUMN display_name TEXT")
        if "telegram_username" not in cols("subscriber"):
            c.execute("ALTER TABLE subscriber ADD COLUMN telegram_username TEXT")
        c.execute("CREATE INDEX IF NOT EXISTS idx_subscriber_name ON subscriber(display_name)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_subscriber_uname ON subscriber(telegram_username)")

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.path, timeout=10)
        c.row_factory = sqlite3.Row
        return c

    # ---- subscribers / facts ---------------------------------------------
    def upsert_subscriber(self, sub_id: str, **fields) -> Dict[str, Any]:
        allowed = {"display_name", "telegram_username", "nickname", "tz", "notes"}
        cols = {k: v for k, v in fields.items() if k in allowed and v is not None}
        # normalise a @handle: drop any leading @
        if "telegram_username" in cols and isinstance(cols["telegram_username"], str):
            cols["telegram_username"] = cols["telegram_username"].strip().lstrip("@") or None
            if cols["telegram_username"] is None:
                del cols["telegram_username"]
        with self._lock, self._conn() as c:
            c.execute("INSERT OR IGNORE INTO subscriber(sub_id) VALUES (?)", (sub_id,))
            if cols:
                sets = ", ".join(f"{k}=?" for k in cols)
                c.execute(
                    f"UPDATE subscriber SET {sets}, updated_at=datetime('now') WHERE sub_id=?",
                    (*cols.values(), sub_id),
                )
        return self.get_subscriber(sub_id) or {"sub_id": sub_id}

    def get_subscriber(self, sub_id: str) -> Optional[Dict[str, Any]]:
        with self._conn() as c:
            row = c.execute("SELECT * FROM subscriber WHERE sub_id=?", (sub_id,)).fetchone()
        return dict(row) if row else None

    def find_subscriber(self, name: str) -> List[Dict[str, Any]]:
        """Look a customer up by their name/label or @username. Matches
        display_name, telegram_username, nickname, or a stored
        'name'/'first_name'/'last_name' fact — case insensitive. Returns ALL
        matches (names are not unique)."""
        name = (name or "").strip().lstrip("@")
        if not name:
            return []
        like = f"%{name.lower()}%"
        with self._conn() as c:
            rows = c.execute(
                "SELECT DISTINCT s.* FROM subscriber s "
                "LEFT JOIN fact f ON f.sub_id = s.sub_id "
                "WHERE lower(COALESCE(s.display_name,''))      LIKE ? "
                "   OR lower(COALESCE(s.telegram_username,'')) LIKE ? "
                "   OR lower(COALESCE(s.nickname,''))          LIKE ? "
                "   OR (f.key IN ('name','first_name','last_name','full_name') "
                "       AND lower(COALESCE(f.value,'')) LIKE ?) "
                "ORDER BY s.updated_at DESC",
                (like, like, like, like),
            ).fetchall()
        return [dict(r) for r in rows]

    def set_fact(self, sub_id: str, key: str, value: Any, mode: str = "latest") -> Dict[str, Any]:
        """mode='latest' overwrites (timezone, name); mode='append' builds a
        growing list (likes, hobbies, milestones) — deduped. Every write is also
        logged to fact_history."""
        if mode not in {"latest", "append"}:
            raise ValueError(f"bad fact mode: {mode}")
        raw = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        with self._lock, self._conn() as c:
            if mode == "append":
                row = c.execute("SELECT value FROM fact WHERE sub_id=? AND key=?",
                                (sub_id, key)).fetchone()
                try:
                    current = json.loads(row["value"]) if row else []
                except (TypeError, ValueError):
                    current = []
                if not isinstance(current, list):
                    current = [current]
                if raw not in current:
                    current.append(raw)
                stored = json.dumps(current, ensure_ascii=False)
            else:
                stored = raw
            c.execute(
                "INSERT INTO fact(sub_id,key,value,mode,updated_at) VALUES (?,?,?,?,datetime('now')) "
                "ON CONFLICT(sub_id,key) DO UPDATE SET value=excluded.value, "
                "mode=excluded.mode, updated_at=excluded.updated_at",
                (sub_id, key, stored, mode),
            )
            c.execute(
                "INSERT INTO fact_history(sub_id,key,value) VALUES (?,?,?)",
                (sub_id, key, raw),
            )
            # Keep the human label in sync when any name part is stored.
            if key in ("name", "full_name", "first_name", "last_name"):
                c.execute("INSERT OR IGNORE INTO subscriber(sub_id) VALUES (?)", (sub_id,))
                parts = {r["key"]: r["value"] for r in c.execute(
                    "SELECT key, value FROM fact WHERE sub_id=? AND key IN "
                    "('name','full_name','first_name','last_name')", (sub_id,))}
                label = (parts.get("full_name") or parts.get("name")
                         or " ".join(x for x in (parts.get("first_name"),
                                                 parts.get("last_name")) if x)
                         or parts.get("first_name"))
                if label:
                    c.execute("UPDATE subscriber SET display_name=?, updated_at=datetime('now') "
                              "WHERE sub_id=?", (label, sub_id))
        return {"sub_id": sub_id, "key": key, "value": stored, "mode": mode}

    def facts(self, sub_id: str) -> Dict[str, Any]:
        with self._conn() as c:
            latest = {r["key"]: r["value"] for r in c.execute(
                "SELECT key, value FROM fact WHERE sub_id=?", (sub_id,))}
            hist = [dict(r) for r in c.execute(
                "SELECT key, value, at FROM fact_history WHERE sub_id=? ORDER BY at", (sub_id,))]
        # decode list values so callers see the real list, not a JSON string
        for k, v in list(latest.items()):
            try:
                latest[k] = json.loads(v)
            except (TypeError, ValueError):
                pass
        return {"latest": latest, "history": hist}

    def set_preference(self, sub_id: str, key: str, value: Any,
                       mode: str = "append") -> Dict[str, Any]:
        """mode='append' (default) adds the value to a growing list under `key`
        (deduped), so 'likes gym' then 'likes swimsuit' keeps BOTH.
        mode='latest' overwrites with a single value (for one-value prefs like
        pacing). Every write is also logged to preference_history."""
        if mode not in {"append", "latest"}:
            raise ValueError(f"bad preference mode: {mode}")
        raw = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        with self._lock, self._conn() as c:
            if mode == "append":
                row = c.execute("SELECT value FROM preference WHERE sub_id=? AND key=?",
                                (sub_id, key)).fetchone()
                try:
                    current = json.loads(row["value"]) if row else []
                except (TypeError, ValueError):
                    current = []
                if not isinstance(current, list):
                    current = [current]
                if raw not in current:
                    current.append(raw)
                stored = json.dumps(current, ensure_ascii=False)
            else:
                stored = raw
            c.execute(
                "INSERT INTO preference(sub_id,key,value,updated_at) VALUES (?,?,?,datetime('now')) "
                "ON CONFLICT(sub_id,key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (sub_id, key, stored),
            )
            c.execute("INSERT INTO preference_history(sub_id,key,value) VALUES (?,?,?)",
                      (sub_id, key, raw))
        return {"sub_id": sub_id, "key": key, "value": stored, "mode": mode}

    def preferences(self, sub_id: str) -> Dict[str, Any]:
        with self._conn() as c:
            latest = {r["key"]: r["value"] for r in c.execute(
                "SELECT key, value FROM preference WHERE sub_id=?", (sub_id,))}
            hist = [dict(r) for r in c.execute(
                "SELECT key, value, at FROM preference_history WHERE sub_id=? ORDER BY at", (sub_id,))]
        # decode list values so callers see the real list, not a JSON string
        for k, v in list(latest.items()):
            try:
                latest[k] = json.loads(v)
            except (TypeError, ValueError):
                pass
        return {"latest": latest, "history": hist}

    # ---- offers / purchases (accept & decline) ----------------------------
    def log_offer(self, sub_id: str, item_id: str, kind: Optional[str],
                  price: Optional[float], session_id: Optional[str] = None) -> Dict[str, Any]:
        with self._lock, self._conn() as c:
            cur = c.execute(
                "INSERT INTO offer(sub_id,item_id,kind,price,status,session_id) "
                "VALUES (?,?,?,?, 'pending', ?)",
                (sub_id, item_id, kind, price, session_id),
            )
            oid = cur.lastrowid
        return {"id": oid, "sub_id": sub_id, "item_id": item_id, "kind": kind,
                "price": price, "status": "pending", "session_id": session_id}

    def set_offer_status(self, offer_id: int, status: str) -> bool:
        if status not in {"pending", "accepted", "declined", "ignored"}:
            raise ValueError(f"bad offer status: {status}")
        with self._lock, self._conn() as c:
            cur = c.execute("UPDATE offer SET status=?, updated_at=datetime('now') WHERE id=?",
                            (status, offer_id))
        return cur.rowcount > 0

    def log_purchase(self, sub_id: str, item_id: str, kind: Optional[str] = None,
                     amount: float = 0.0, session_id: Optional[str] = None) -> Dict[str, Any]:
        with self._lock, self._conn() as c:
            cur = c.execute(
                "INSERT INTO purchase(sub_id,item_id,kind,amount,session_id) VALUES (?,?,?,?,?)",
                (sub_id, item_id, kind, amount, session_id),
            )
            pid = cur.lastrowid
        return {"id": pid, "sub_id": sub_id, "item_id": item_id, "kind": kind,
                "amount": amount, "session_id": session_id}

    def offers(self, sub_id: str, limit: int = 50) -> List[Dict[str, Any]]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM offer WHERE sub_id=? ORDER BY created_at DESC LIMIT ?",
                             (sub_id, limit)).fetchall()
        return [dict(r) for r in rows]

    def purchases(self, sub_id: str, limit: int = 50) -> List[Dict[str, Any]]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM purchase WHERE sub_id=? ORDER BY at DESC LIMIT ?",
                             (sub_id, limit)).fetchall()
        return [dict(r) for r in rows]

    def lifetime_spend(self, sub_id: str) -> float:
        with self._conn() as c:
            row = c.execute("SELECT COALESCE(SUM(amount),0) AS s FROM purchase WHERE sub_id=?",
                            (sub_id,)).fetchone()
        return float(row["s"] or 0)

    def session_events(self, session_id: str, sub_id: Optional[str] = None) -> Dict[str, Any]:
        """Everything offered and bought in one session — the auto-research replay."""
        def q(sql, *params):
            with self._conn() as c:
                return [dict(r) for r in c.execute(sql, params).fetchall()]
        sub_clause = " AND sub_id=?" if sub_id else ""
        args = (session_id, sub_id) if sub_id else (session_id,)
        return {
            "session_id": session_id,
            "sub_id": sub_id,
            "offers": q(f"SELECT * FROM offer WHERE session_id=?{sub_clause} ORDER BY created_at", *args),
            "purchases": q(f"SELECT * FROM purchase WHERE session_id=?{sub_clause} ORDER BY at", *args),
        }

    # ---- media dedupe -----------------------------------------------------
    def reserve_media(self, sub_id: str, media_id: str,
                      session_id: Optional[str] = None) -> Dict[str, Any]:
        """Atomic check-and-record. Returns duplicate=True (and writes nothing)
        if this media was already sent to this subscriber."""
        with self._lock, self._conn() as c:
            try:
                c.execute("INSERT INTO media_sent(sub_id,media_id,session_id) VALUES (?,?,?)",
                          (sub_id, media_id, session_id))
                duplicate = False
            except sqlite3.IntegrityError:
                duplicate = True
        return {"sub_id": sub_id, "media_id": media_id, "duplicate": duplicate}

    def media_sent(self, sub_id: str, limit: int = 200) -> List[Dict[str, Any]]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM media_sent WHERE sub_id=? ORDER BY at DESC LIMIT ?",
                             (sub_id, limit)).fetchall()
        return [dict(r) for r in rows]

    # ---- mood -------------------------------------------------------------
    def log_mood(self, sub_id: str, happiness: Optional[int] = None,
                 engagement: Optional[int] = None, flirtiness: Optional[int] = None,
                 session_id: Optional[str] = None) -> Dict[str, Any]:
        """Record one observation of the CUSTOMER's mood. Each score is 1..10.
        At least one score must be given. Summaries are computed on read."""
        scores = {"happiness": happiness, "engagement": engagement, "flirtiness": flirtiness}
        for name, v in scores.items():
            if v is not None:
                try:
                    iv = int(v)
                except (TypeError, ValueError):
                    raise ValueError(f"{name} must be an integer 1..10")
                if not (1 <= iv <= 10):
                    raise ValueError(f"{name} must be 1..10, got {iv}")
                scores[name] = iv
        if all(v is None for v in scores.values()):
            raise ValueError("at least one of happiness/engagement/flirtiness is required")
        with self._lock, self._conn() as c:
            cur = c.execute(
                "INSERT INTO mood_log(sub_id,session_id,happiness,engagement,flirtiness) "
                "VALUES (?,?,?,?,?)",
                (sub_id, session_id, scores["happiness"], scores["engagement"], scores["flirtiness"]),
            )
            mid = cur.lastrowid
        return {"id": mid, "sub_id": sub_id, "session_id": session_id, **scores}

    def _mood_summary(self, rows: List[Dict[str, Any]], **meta) -> Dict[str, Any]:
        """Plain average of each score over the given rows. The last reading is
        included so 'where he is now' survives alongside the average."""
        def avg(col):
            vals = [r[col] for r in rows if r.get(col) is not None]
            return round(sum(vals) / len(vals), 2) if vals else None
        latest = rows[-1] if rows else None
        return {
            "readings": len(rows),
            "happiness": avg("happiness"),
            "engagement": avg("engagement"),
            "flirtiness": avg("flirtiness"),
            "latest": ({k: latest[k] for k in ("happiness", "engagement", "flirtiness", "at")}
                       if latest else None),
            **meta,
        }

    def mood_average(self, sub_id: str, hours: int = 24) -> Dict[str, Any]:
        """Plain average over the last `hours` (default 24h). Computed on read."""
        with self._conn() as c:
            rows = [dict(r) for r in c.execute(
                "SELECT happiness, engagement, flirtiness, session_id, at FROM mood_log "
                "WHERE sub_id=? AND at >= datetime('now', ?) ORDER BY at",
                (sub_id, f"-{int(hours)} hours")).fetchall()]
        return self._mood_summary(rows, sub_id=sub_id, window_hours=hours)

    def session_mood(self, sub_id: str, session_id: str) -> Dict[str, Any]:
        """Plain average over one session (all of it)."""
        with self._conn() as c:
            rows = [dict(r) for r in c.execute(
                "SELECT happiness, engagement, flirtiness, at FROM mood_log "
                "WHERE sub_id=? AND session_id=? ORDER BY at",
                (sub_id, session_id)).fetchall()]
        return self._mood_summary(rows, sub_id=sub_id, session_id=session_id)

    def mood_history(self, sub_id: str, limit: int = 50) -> List[Dict[str, Any]]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM mood_log WHERE sub_id=? ORDER BY at DESC, id DESC LIMIT ?",
                             (sub_id, limit)).fetchall()
        return [dict(r) for r in rows]

    # ---- derived cache ----------------------------------------------------
    def rebuild_derived(self, sub_id: str, hours: int = 24) -> Dict[str, Any]:
        """Recompute the derived cache for this customer from the raw rows and
        store it. Safe to call anytime — the result is always reproducible from
        purchase / mood_log."""
        spend = self.lifetime_spend(sub_id)
        tier = compute_tier(spend)
        mood = self.mood_average(sub_id, hours=hours)
        with self._lock, self._conn() as c:
            c.execute(
                "INSERT INTO derived(sub_id,tier,lifetime_spend,mood_happiness,"
                "mood_engagement,mood_flirtiness,mood_readings,computed_at) "
                "VALUES (?,?,?,?,?,?,?,datetime('now')) "
                "ON CONFLICT(sub_id) DO UPDATE SET "
                "tier=excluded.tier, lifetime_spend=excluded.lifetime_spend, "
                "mood_happiness=excluded.mood_happiness, mood_engagement=excluded.mood_engagement, "
                "mood_flirtiness=excluded.mood_flirtiness, mood_readings=excluded.mood_readings, "
                "computed_at=excluded.computed_at",
                (sub_id, tier, spend, mood["happiness"], mood["engagement"],
                 mood["flirtiness"], mood["readings"]),
            )
        return self.get_derived(sub_id)

    def get_derived(self, sub_id: str) -> Dict[str, Any]:
        """Read the cached derived values. Returns None fields if never built."""
        with self._conn() as c:
            row = c.execute("SELECT * FROM derived WHERE sub_id=?", (sub_id,)).fetchone()
        return dict(row) if row else {"sub_id": sub_id}

    # ---- digest -----------------------------------------------------------
    def profile(self, sub_id: str) -> Dict[str, Any]:
        """Everything the agent needs before replying — a DIGEST, not a dump."""
        spend = self.lifetime_spend(sub_id)
        with self._conn() as c:
            offers_open = c.execute(
                "SELECT COUNT(*) AS n FROM offer WHERE sub_id=? AND status IN ('pending','ignored')",
                (sub_id,)).fetchone()["n"]
        sub = self.get_subscriber(sub_id)
        facts = self.facts(sub_id)["latest"]
        # The customer's name, if we have it — label first, else a name fact.
        display_name = (sub or {}).get("display_name") or facts.get("name") or facts.get("full_name")
        return {
            "sub_id": sub_id,
            "display_name": display_name,
            "telegram_username": (sub or {}).get("telegram_username"),
            "subscriber": sub,
            "spending": {"lifetime_spend": spend, "tier": compute_tier(spend)},
            "facts": facts,
            "preferences": self.preferences(sub_id)["latest"],
            "mood_24h": self.mood_average(sub_id, hours=24),
            "derived": self.get_derived(sub_id),
            "open_offers": offers_open,
            "recent_purchases": self.purchases(sub_id, limit=5),
        }
