"""Automatic mood scoring via the pre_llm_call hook.

The MAIN agent does not score mood. Instead, every inbound customer message
fires `pre_llm_call`; this module hands the message text to a small, cheap,
dedicated model (a "System 1" call) and stores the three 1..10 scores as one
row. The main agent's turn is untouched.

Rules baked in:
- Score the CUSTOMER's mood only (never the agent's own message).
- Only messages with real emotional signal are logged; neutral/ambiguous →
  the model returns skip=true and nothing is stored.
- Engagement is its own dimension — never read as proof of happiness/affection.
- Summaries stay computed-on-read (this module only WRITES raw readings).

The model call goes through ctx.llm (host-owned credentials — the plugin never
sees a key) and routes to the `mood_scorer` auxiliary task, which the operator
can pin to any provider/model in config.yaml.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from .store import FanStore

logger = logging.getLogger("customer_profile")

# The scoring rubric. Anchors make the model score consistently across runs.
_RUBRIC = (
    "You score the emotional state of a paying fan in a private 1:1 companion chat, "
    "based ONLY on the customer's latest message. Judge the CUSTOMER, never the agent. "
    "Return three integers from 1 to 10:\n"
    "- happiness: 1 = angry/hostile/sad, 5 = flat/neutral, 10 = delighted, warm, affectionate.\n"
    "- engagement: 1 = one-word/checked out, 5 = normal back-and-forth, "
    "10 = long, curious, deeply invested.\n"
    "- flirtiness: 1 = cold/platonic, 5 = playful, 10 = explicit sexual reciprocation.\n\n"
    "IMPORTANT: if the message carries no real emotional signal (a bare 'ok', 'lol', "
    "'k', 'yes', a logistics-only line, or an emoji with no context), set skip=true and "
    "omit the scores. Do NOT invent a reading. Do NOT treat the customer's spending or "
    "engagement as proof of happiness or affection."
)

_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "skip": {"type": "boolean", "description": "true if there is no real emotional signal"},
        "happiness": {"type": "integer", "minimum": 1, "maximum": 10},
        "engagement": {"type": "integer", "minimum": 1, "maximum": 10},
        "flirtiness": {"type": "integer", "minimum": 1, "maximum": 10},
        "reason": {"type": "string", "description": "short justification (<= 15 words)"},
    },
    "required": ["skip"],
}


def _score_and_store(ctx: Any, *, sub_id: str, message: str, session_id: Optional[str]) -> Optional[dict]:
    """One System-1 call → one mood_log row. Returns the stored reading or None."""
    if not message or not message.strip():
        return None
    result = ctx.llm.complete_structured(
        instructions=_RUBRIC,
        input=[{"type": "text", "text": message}],
        json_schema=_SCHEMA,
        schema_name="mood.reading",
        temperature=0.0,
        max_tokens=128,
        purpose="customer_profile.mood",
        task="mood_scorer",
    )
    data = result.parsed
    if not isinstance(data, dict) or data.get("skip"):
        return None  # neutral / no signal → store nothing
    # keep only valid 1..10 ints; at least one required
    scores = {}
    for k in ("happiness", "engagement", "flirtiness"):
        v = data.get(k)
        if isinstance(v, (int, float)) and 1 <= int(v) <= 10:
            scores[k] = int(v)
    if not scores:
        return None
    store = _store_for(sub_id)
    row = store.log_mood(sub_id, session_id=session_id, **scores)
    logger.debug("customer_profile.mood: scored %s -> %s", sub_id, scores)
    return row


def _store_for(sub_id: str) -> FanStore:
    # reuse the plugin's per-customer file resolution
    from . import tools
    return tools._store_for(sub_id)


def make_hook(ctx: Any):
    """Build the pre_llm_call callback bound to this plugin's ctx."""
    def on_pre_llm_call(
        user_message: Any = None,
        sender_id: Optional[str] = None,
        session_id: Optional[str] = None,
        platform: Optional[str] = None,
        **_: Any,
    ):
        # Observer hook: never return context, never block. Never raise.
        try:
            # Only score real end-users (a platform sender id present).
            if not sender_id:
                return None
            # user_message can be a plain string or a multimodal list; take text.
            text = user_message
            if isinstance(text, list):
                text = " ".join(
                    part.get("text", "") for part in text
                    if isinstance(part, dict) and part.get("type") == "text"
                )
            if not isinstance(text, str) or not text.strip():
                return None
            _score_and_store(ctx, sub_id=str(sender_id), message=text,
                             session_id=(str(session_id) if session_id else None))
        except Exception as exc:  # a scoring failure must never affect the turn
            logger.warning("customer_profile.mood hook failed: %s", exc)
        return None

    return on_pre_llm_call
