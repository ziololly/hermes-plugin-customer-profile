"""Tool schema + handler for the customer_profile plugin.

ONE tool (`customer_profile`), many actions — the model picks the action.

STORAGE: physically separate per customer. Each customer's data lives in its
own SQLite file under the plugin data dir:

    plugin-data/customer_profile/customers/<safe_sub_id>.db

A per-customer action opens ONLY that customer's file. A few actions are
inherently cross-customer (find by name, due_promises, session-wide replay);
those scan the customer files.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List

from .store import FanStore, compute_tier

SCHEMA: Dict[str, Any] = {
    "name": "customer_profile",
    "description": (
        "Exact per-customer memory for a fan/subscription bot. Use this instead "
        "of trying to remember: money, assets, promises and facts must never be "
        "guessed. Each customer profile is stored in its OWN file, keyed by "
        "sub_id and LABELED by their name once you learn it. "
        "action='profile' returns a DIGEST of everything known about a customer "
        "(name, spend, tier, facts, preferences, open offers, promises, recent "
        "purchases) — call it before replying. "
        "action='find' looks a customer up BY NAME or @username (display name, "
        "telegram_username, nickname, or a name fact) and returns their sub_id — "
        "use it when you know the name but not the id. "
        "action='set' updates the display name / Telegram username / nickname / "
        "timezone / notes. IMPORTANT: on your FIRST reply to a customer, store "
        "their identity from the chat header — call set with display_name (their "
        "Telegram display name) and telegram_username (their @handle, without @, "
        "if shown). Use the display name as their name until they tell you their "
        "real name; store the real name later as a fact. "
        "action='set_fact' records a personal fact (mode='latest' overwrites, "
        "mode='append' keeps history). For a person's name use keys 'first_name' "
        "and 'last_name' (or 'name'), mode='latest' — storing it also sets the "
        "profile's display name. "
        "action='set_preference' records what the customer LIKES (content themes, "
        "outfits, roleplay, pacing). Use mode='append' (default) for things they "
        "like more of — 'likes gym' then 'likes swimsuit' keeps BOTH in a list; "
        "mode='latest' for a single value (e.g. pacing). Things they LIKE go here; "
        "true facts ABOUT them (name, job, city) go in set_fact. "
        "action='log_offer' records an offer you just sent (image/video/custom, "
        "with price). "
        "action='offer_status' marks an offer accepted/declined/ignored. "
        "action='log_purchase' records a real payment. "
        "action='reserve_media' ATOMICALLY checks-and-records a media send: call "
        "it BEFORE sending, and if it returns duplicate=true do NOT send — pick "
        "another. "
        "action='log_mood' records the CUSTOMER's mood as three 1..10 scores "
        "(happiness, engagement, flirtiness) — NEVER the agent's own mood, and "
        "only when there is real evidence; if the message is neutral or the "
        "signal is unclear, SKIP it rather than inventing a reading. Do not treat "
        "engagement or spending as proof of happiness or affection. "
        "action='mood_average' returns the plain 24h average + the latest reading "
        "(use it to sense how the customer feels right now). "
        "action='session_mood' returns the average over one session. "
        "action='add_promise' records a promise you made; 'resolve_promise' closes "
        "it. "
        "action='session_events' replays everything offered and bought in one "
        "session (auto-research). "
        "action='due_promises' lists promises whose due time has passed, across "
        "ALL customers."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "profile", "find", "set", "set_fact", "set_preference",
                    "log_offer", "offer_status", "log_purchase", "reserve_media",
                    "log_mood", "mood_average", "session_mood",
                    "add_promise", "resolve_promise",
                    "session_events", "due_promises",
                ],
                "description": "Which operation to perform.",
            },
            "sub_id": {"type": "string", "description": "Customer id (platform user id). Required for everything except 'find', 'session_events' and 'due_promises'."},
            "name": {"type": "string", "description": "Customer name to look up (for action='find')."},
            "display_name": {"type": "string", "description": "The customer's name/label (for action='set')."},
            "telegram_username": {"type": "string", "description": "The customer's Telegram @handle without the @ (for action='set')."},
            "nickname": {"type": "string"},
            "tz": {"type": "string", "description": "Customer timezone."},
            "notes": {"type": "string"},
            "key": {"type": "string", "description": "Fact/preference name, e.g. 'first_name', 'likes', 'city'."},
            "value": {"description": "Fact/preference value (string or list/object)."},
            "mode": {
                "type": "string",
                "enum": ["latest", "append"],
                "description": "For set_fact and set_preference. 'append' keeps a "
                "growing list (things they like more of: likes, hobbies, themes); "
                "'latest' overwrites with a single value (name, timezone, pacing).",
            },
            "item_id": {"type": "string", "description": "Media/item id being offered or bought."},
            "kind": {"type": "string", "enum": ["image", "video", "custom", "tip"]},
            "price": {"type": "number", "description": "Offer price."},
            "amount": {"type": "number", "description": "Amount actually paid."},
            "offer_id": {"type": "integer"},
            "status": {"type": "string", "enum": ["pending", "accepted", "declined", "ignored"]},
            "media_id": {"type": "string", "description": "Media id to reserve before sending."},
            "happiness": {"type": "integer", "description": "Customer's happiness, 1-10 (for action='log_mood')."},
            "engagement": {"type": "integer", "description": "Customer's engagement, 1-10 (for action='log_mood')."},
            "flirtiness": {"type": "integer", "description": "Customer's flirtiness, 1-10 (for action='log_mood')."},
            "hours": {"type": "integer", "description": "Window for mood_average in hours (default 24)."},
            "text": {"type": "string", "description": "The promise you made."},
            "due_at": {"type": "string", "description": "ISO timestamp or free text."},
            "promise_id": {"type": "integer"},
            "session_id": {
                "type": "string",
                "description": "Chat session id. Usually omitted — the plugin fills "
                "it from the current conversation.",
            },
        },
        "required": ["action"],
    },
}

# These actions don't need a sub_id; every other action requires one.
_NO_SUB_REQUIRED = {"find", "session_events", "due_promises"}


# ---- per-customer file resolution -----------------------------------------

_SAFE = re.compile(r"[^A-Za-z0-9_.-]")


def _base_dir() -> Path:
    """Plugin data dir (resolved via Hermes' profile-scoped storage)."""
    from plugins.plugin_storage import plugin_db  # Hermes-provided, profile-scoped

    conn = plugin_db("customer_profile")
    main = next(
        (row[2] for row in conn.execute("PRAGMA database_list").fetchall() if row[1] == "main"),
        None,
    )
    if not main:
        raise RuntimeError("could not resolve plugin db path")
    return Path(main).parent


def _customers_dir() -> Path:
    d = _base_dir() / "customers"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _safe(sub_id: str) -> str:
    return _SAFE.sub("_", sub_id.strip())


def _store_for(sub_id: str) -> FanStore:
    """Open ONLY this customer's own file."""
    return FanStore(_customers_dir() / f"{_safe(sub_id)}.db")


def _all_stores() -> List[FanStore]:
    """Open every customer's file (for cross-customer actions)."""
    return [FanStore(p) for p in sorted(_customers_dir().glob("*.db"))]


def _ok(**kw) -> str:
    return json.dumps({"ok": True, **kw}, ensure_ascii=False, default=str)


def _err(msg: str) -> str:
    return json.dumps({"ok": False, "error": msg}, ensure_ascii=False)


def customer_profile(args: dict, **kwargs) -> str:
    try:
        action = (args.get("action") or "").strip()
        sub_id = (args.get("sub_id") or "").strip()
        if not action:
            return _err("action is required")
        if not sub_id and action not in _NO_SUB_REQUIRED:
            return _err("sub_id is required")

        # Session id: explicit arg wins, else the live conversation id.
        session_id = (args.get("session_id")
                      or kwargs.get("conversation_id")
                      or kwargs.get("session_id"))

        # ---- cross-customer actions (scan every customer file) ----
        if action == "find":
            name = args.get("name") or args.get("display_name")
            matches: List[Dict[str, Any]] = []
            for st in _all_stores():
                matches.extend(st.find_subscriber(name))
            return _ok(matches=matches,
                       note=(f"{len(matches)} match(es) for {name!r}"
                             if matches else f"no customer found for {name!r}"))

        if action == "due_promises":
            due: List[Dict[str, Any]] = []
            for st in _all_stores():
                due.extend(st.due_promises(args.get("due_at")))
            due.sort(key=lambda p: p.get("due_at") or "")
            return _ok(due=due)

        if action == "session_events":
            sid = args.get("session_id") or session_id
            if not sid:
                return _err("session_id is required (or pass it explicitly)")
            if sub_id:  # narrowed to one customer → one file
                return _ok(events=_store_for(sub_id).session_events(sid, sub_id))
            merged = {"session_id": sid, "sub_id": None, "offers": [], "purchases": []}
            for st in _all_stores():
                ev = st.session_events(sid)
                merged["offers"].extend(ev["offers"])
                merged["purchases"].extend(ev["purchases"])
            return _ok(events=merged)

        # ---- per-customer actions (this customer's file only) ----
        store = _store_for(sub_id)

        if action == "profile":
            return _ok(profile=store.profile(sub_id))

        if action == "set":
            return _ok(subscriber=store.upsert_subscriber(
                sub_id,
                display_name=args.get("display_name"),
                telegram_username=args.get("telegram_username"),
                nickname=args.get("nickname"),
                tz=args.get("tz"),
                notes=args.get("notes"),
            ))

        if action == "set_fact":
            return _ok(fact=store.set_fact(
                sub_id, args["key"], args.get("value"),
                args.get("mode") or "latest"))

        if action == "set_preference":
            return _ok(preference=store.set_preference(
                sub_id, args["key"], args.get("value"),
                args.get("mode") or "append"))

        if action == "log_offer":
            return _ok(offer=store.log_offer(
                sub_id, args["item_id"], args.get("kind"), args.get("price"),
                session_id=session_id))

        if action == "offer_status":
            ok = store.set_offer_status(int(args["offer_id"]), args["status"])
            return _ok(updated=ok) if ok else _err("offer_id not found")

        if action == "log_purchase":
            return _ok(purchase=store.log_purchase(
                sub_id, args["item_id"], args.get("kind"),
                float(args.get("amount") or 0), session_id=session_id))

        if action == "reserve_media":
            res = store.reserve_media(sub_id, args["media_id"], session_id)
            res["note"] = ("DUPLICATE — already sent to this customer; do NOT "
                           "send it, pick another." if res["duplicate"]
                           else "recorded, safe to send")
            return _ok(**res)

        if action == "log_mood":
            mood = store.log_mood(
                sub_id,
                happiness=args.get("happiness"),
                engagement=args.get("engagement"),
                flirtiness=args.get("flirtiness"),
                session_id=session_id,
            )
            return _ok(mood=mood)

        if action == "mood_average":
            hours = int(args.get("hours") or 24)
            return _ok(mood=store.mood_average(sub_id, hours=hours))

        if action == "session_mood":
            sid = args.get("session_id") or session_id
            if not sid:
                return _err("session_id is required (or pass it explicitly)")
            return _ok(mood=store.session_mood(sub_id, sid))

        if action == "add_promise":
            return _ok(promise=store.add_promise(sub_id, args["text"], args.get("due_at")))

        if action == "resolve_promise":
            ok = store.resolve_promise(int(args["promise_id"]))
            return _ok(resolved=ok) if ok else _err("promise_id not found")

        return _err(f"unknown action: {action}")

    except KeyError as e:
        return _err(f"missing required field: {e}")
    except Exception as e:  # never raise — always return JSON
        return _err(f"{type(e).__name__}: {e}")
