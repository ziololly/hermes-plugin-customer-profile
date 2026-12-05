"""customer_profile — exact per-customer memory plugin.

Registers one tool (`customer_profile`) backed by **one SQLite file per
customer** (physically separate). Each customer's file is keyed by sub_id and
labeled by their name once known.

Also registers an automatic mood scorer: a `pre_llm_call` hook that scores the
CUSTOMER's mood on each inbound message with a small, dedicated model, and
stores one reading. Fuzzy user-modelling is Honcho's job; this plugin holds the
facts that must never be wrong: purchases, declines, media-sent dedupe, facts,
preferences, promises, mood readings, and the computed spending tier.
"""

from __future__ import annotations

import logging

from . import mood, tools

logger = logging.getLogger("customer_profile")

TOOLSET = "customer_profile"


def register(ctx):
    ctx.register_tool(
        name="customer_profile",
        toolset=TOOLSET,
        schema=tools.SCHEMA,
        handler=tools.customer_profile,
    )
    logger.debug("customer_profile: registered customer_profile tool")

    # System-1 mood scorer: its own cheap model, separate from the chat model.
    ctx.register_auxiliary_task(
        "mood_scorer",
        display_name="Mood scorer",
        description="Scores a fan's mood (happiness/engagement/flirtiness 1-10) per message.",
        defaults={"provider": "openrouter", "model": "typesafe/jev-router"},
    )
    ctx.register_hook("pre_llm_call", mood.make_hook(ctx))
    logger.debug("customer_profile: registered mood_scorer task + pre_llm_call hook")
