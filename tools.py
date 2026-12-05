"""Tool schema + handler for the customer_profile plugin.

ONE tool (`customer_profile`), many actions — the model picks the action.
A customer's profile is keyed by sub_id (the immutable platform id) and
LABELED by their name once known, so you can find it by name.

Fewer tools means a smaller schema carried every turn and less chance of
picking the wrong one. The database behind it is one file, one table per
concern.
"""

from __future__ import annotations

import json
from typing import Any, Dict

from .store import FanStore, compute_tier

SCHEMA: Dict[str, Any] = {
    "name": "customer_profile",
    "description": (
        "Exact per-customer memory for a fan/subscription bot. Use this instead "
        "of trying to remember: money, assets, promises and facts must never be "
        "guessed. Each customer profile is keyed by sub_id and LABELED by their "
        "name once you learn it. "
        "action='profile' returns a DIGEST of everything known about a customer "
        "(name, spend, tier, facts, preferences, mood, open offers, promises, "
        "recent purchases) — call it before replying. "
        "action='find' looks a customer up BY NAME (display name, nickname, or a "
        "name fact) and returns their sub_id — use it when you know the name but "
        "not the id. "
        "action='set' updates the display name / nickname / timezone / notes. "
        "action='set_fact' records a personal fact (mode='latest' overwrites, "
        "mode='append' keeps history). For a person's name use keys 'first_name' "
        "and 'last_name' (or 'name'), mode='latest' — storing it also sets the "
        "profile's display name. "
        "action='set_preference' records a content/roleplay preference. "
        "action='log_offer' records an offer you just sent (image/video/custom, "
        "with price). "
        "action='offer_status' marks an offer accepted/declined/ignored. "
        "action='log_purchase' records a real payment. "
        "action='reserve_media' ATOMICALLY checks-and-records a media send: call "
        "it BEFORE sending, and if it returns duplicate=true do NOT send — pick "
        "another. "
        "action='add_promise' records a promise you made; 'resolve_promise' closes "
        "it. "
        "action='session_events' replays everything offered and bought in one "
        "session (auto-research). "
        "action='due_promises' lists promises whose due time has passed."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "profile", "find", "set", "set_fact", "set_preference",
                    "log_offer", "offer_status", "log_purchase", "reserve_media",
                    "add_promise", "resolve_promise",
                    "session_events", "due_promises",
                ],
                "description": "Which operation to perform.",
            },
            "sub_id": {"type": "string", "description": "Customer id (platform user id). Required for everything except 'find', 'session_events' and 'due_promises'."},
            "name": {"type": "string", "description": "Customer name to look up (for action='find')."},
            "display_name": {"type": "string", "description": "The customer's name/label (for action='set')."},
            "nickname": {"type": "string"},
            "tz": {"type": "string", "description": "Customer timezone."},
            "notes": {"type": "string"},
            "key": {"type": "string", "description": "Fact/preference name, e.g. 'first_name', 'likes', 'city'."},
            "value": {"description": "Fact/preference value (string or list/object)."},
            "mode": {
                "type": "string",
                "enum": ["latest", "append"],
                "description": "Fact storage: 'latest' overwrites (name, timezone); "
                "'append' keeps history (likes, hobbies).",
            },
            "item_id": {"type": "string", "description": "Media/item id being offered or bought."},
            "kind": {"type": "string", "enum": ["image", "video", "custom", "tip"]},
            "price": {"type": "number", "description": "Offer price."},
            "amount": {"type": "number", "description": "Amount actually paid."},
            "offer_id": {"type": "integer"},
            "status": {"type": "string", "enum": ["pending", "accepted", "declined", "ignored"]},
            "media_id": {"type": "string", "description": "Media id to reserve before sending."},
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


def _store() -> FanStore:
    """Resolve a profile-scoped DB file via Hermes' plugin storage and open it."""
    from plugins.plugin_storage import plugin_db  # Hermes-provided, profile-scoped

    conn = plugin_db("customer_profile")  # WAL-mode sqlite3.Connection
    path = next(
        (row[2] for row in conn.execute("PRAGMA database_list").fetchall() if row[1] == "main"),
        None,
    )
    if not path:
        raise RuntimeError("could not resolve plugin db path")
    return FanStore(path)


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

        store = _store()
        # Session id: explicit arg wins, else the live conversation id.
        session_id = (args.get("session_id")
                      or kwargs.get("conversation_id")
                      or kwargs.get("session_id"))

        if action == "profile":
            return _ok(profile=store.profile(sub_id))

        if action == "find":
            name = args.get("name") or args.get("display_name")
            matches = store.find_subscriber(name)
            return _ok(matches=matches,
                       note=(f"{len(matches)} match(es) for {name!r}"
                             if matches else f"no customer found for {name!r}"))

        if action == "set":
            return _ok(subscriber=store.upsert_subscriber(
                sub_id,
                display_name=args.get("display_name"),
                nickname=args.get("nickname"),
                tz=args.get("tz"),
                notes=args.get("notes"),
            ))

        if action == "set_fact":
            return _ok(fact=store.set_fact(
                sub_id, args["key"], args.get("value"),
                args.get("mode") or "latest"))

        if action == "set_preference":
            return _ok(preference=store.set_preference(sub_id, args["key"], args.get("value")))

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

        if action == "add_promise":
            return _ok(promise=store.add_promise(sub_id, args["text"], args.get("due_at")))

        if action == "resolve_promise":
            ok = store.resolve_promise(int(args["promise_id"]))
            return _ok(resolved=ok) if ok else _err("promise_id not found")

        if action == "session_events":
            sid = args.get("session_id") or session_id
            if not sid:
                return _err("session_id is required (or pass it explicitly)")
            return _ok(events=store.session_events(sid, args.get("sub_id") or None))

        if action == "due_promises":
            return _ok(due=store.due_promises(args.get("due_at")))

        return _err(f"unknown action: {action}")

    except KeyError as e:
        return _err(f"missing required field: {e}")
    except Exception as e:  # never raise — always return JSON
        return _err(f"{type(e).__name__}: {e}")
