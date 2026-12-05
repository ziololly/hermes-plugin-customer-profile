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
        defaults={"provider": "openrouter", "model": "openai/gpt-4o-mini"},
    )
    ctx.register_hook("pre_llm_call", mood.make_hook(ctx))
    logger.debug("customer_profile: registered mood_scorer task + pre_llm_call hook")

    # Always-in-context instruction: store the customer's Telegram identity once.
    ctx.register_system_prompt_section(
        "customer_profile_identity",
        (
            "## Customer identity (customer_profile)\n"
            "You have a `customer_profile` tool for exact per-customer memory. On your "
            "FIRST reply to a customer you don't yet have a profile for, store their "
            "Telegram identity from the chat header: call "
            "`customer_profile(action='set', sub_id=<their id>, display_name=<their "
            "display name>, telegram_username=<their @handle without the @>)`. Use the "
            "display name as their name until they tell you their real name (then store "
            "the real name as a fact). Do this ONCE per customer — if `profile` already "
            "shows a name, skip it. Call `profile` before replying to any customer."
        ),
        position="after_memory",
    )
    logger.debug("customer_profile: registered identity system-prompt section")
