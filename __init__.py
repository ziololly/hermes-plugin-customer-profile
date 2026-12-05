"""customer_profile — exact per-customer memory plugin.

Registers one tool (`customer_profile`) backed by **one SQLite file per
customer** (physically separate). Each customer's file is keyed by sub_id and
labeled by their name once known.
Fuzzy user-modelling is Honcho's job; this plugin holds the facts that must
never be wrong: purchases, declines, media-sent dedupe, facts,
preferences, promises, and the computed spending tier.
"""

from __future__ import annotations

import logging

from . import tools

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
