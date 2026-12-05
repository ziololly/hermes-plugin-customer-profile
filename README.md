# customer_profile — exact per-customer memory for Hermes

A Hermes Agent plugin giving a fan/subscription bot a **per-customer memory of
the facts that must never be wrong**: purchases and declines, media-sent dedupe,
personal facts, preferences, promises, and the spending tier.

Each customer profile is **keyed by `sub_id`** (the immutable platform id) and
**labeled by the customer's name** once you learn it — so you can look a profile
up by name, but a name change never loses data.

The model must never *guess* whether someone already paid, already received a
photo, or is sitting on an ignored offer. This plugin keeps those in SQLite and
hands them back on demand.

Fuzzy modelling — "what's this person's vibe", rapport, tone — is deliberately
**not** here. Pair it with Honcho (or similar) for that half.

## Install

```bash
hermes plugins install ziololly/hermes-plugin-customer-profile --ref <40-char-sha>
hermes plugins enable customer_profile
```

Or manually: copy this directory to `~/.hermes/plugins/customer_profile/` and enable.

## The `customer_profile` tool

One tool, many actions — the model picks the action.

### Identity

| Action | Purpose | When / trigger |
|---|---|---|
| `find` | Look a customer up **by name or @username** (display name, telegram_username, nickname, or a name fact). Returns their `sub_id`. | When you know the name but not the id. |
| `set` | Update display name / Telegram username / nickname / timezone / notes. | **On first contact** — store the customer's Telegram display name + @handle. |
| `profile` | **Digest** of everything known — name, username, spend, computed tier, facts, preferences, mood, open offers, promises, recent purchases. | Before replying. |

### Identity from Telegram

The agent sees the customer's Telegram name in its chat context. On the **first
reply** it stores it via `set`:

- `display_name` — the Telegram display name (e.g. "Banana Split") → used as
  the customer's name **until they tell you their real name**.
- `telegram_username` — the `@handle` without the `@` (e.g. `bananasds`), if they have one.

When the customer later gives their real name, store it as a `set_fact`
(`first_name`/`name`) — it overrides the display name in `profile`, while the
Telegram username is kept for lookup.

**Why not name the file after the username?** A user can change their @handle
any time, which would orphan the file. The file is named by the **numeric
`sub_id`** (stable forever); the username + display name live *inside* it and are
searchable via `find`.

### 1. Interaction Memory

| Action | Purpose | When / trigger |
|---|---|---|
| `log_offer` | Record an offer you just sent (item, kind, price). Stamps `session_id`. | Right after you pitch media/PPV. |
| `offer_status` | Mark an offer `accepted` / `declined` / `ignored`. | Subscriber replies — or goes silent (→ `ignored`). |
| `log_purchase` | Record a real payment (image/video/custom/tip + amount). | The moment a payment succeeds. |
| `reserve_media` | **Atomic** check-and-record: call BEFORE sending. Returns `duplicate=true` if already sent to this customer — then do NOT send, pick another. | Every time you send media. |

### 2. Relationship Memory

| Action | Purpose | When / trigger |
|---|---|---|
| `set_fact` | Record a personal fact. `mode='latest'` overwrites (name, city); `mode='append'` keeps history (likes, hobbies). Storing a `first_name`/`last_name`/`name` also sets the profile's display name. | Subscriber shares something about themselves. |
| `set_preference` | Record a content/roleplay preference (themes, outfits, dynamics, pacing). | You learn what they like. |
| `add_promise` | Store a promise you made, optional `due_at`. | The moment you commit. |
| `resolve_promise` | Close a promise. | When you deliver. |
| `due_promises` | List open promises whose due time has passed. | The reminder job / before replying. |
| `log_mood` | Record the **customer's** mood as three 1–10 scores (happiness, engagement, flirtiness). | Only when there's real emotional evidence — skip neutral/unclear messages. |
| `mood_average` | Plain 24h average of each score + the latest reading. | To sense how the customer feels now. |
| `session_mood` | Plain average over one session. | Session debrief. |

### 1c. Mood (customer's, not the agent's)

Mood is scored **automatically** by a small dedicated model — the main agent
does not score it. Every inbound customer message fires a `pre_llm_call` hook;
the plugin hands the message to a cheap System-1 model and stores one reading.

Three 1–10 scores:

- **happiness** 1–10 — is he in a good mood?
- **engagement** 1–10 — is he invested in the conversation?
- **flirtiness** 1–10 — how hot is the tone?

**Storage:** raw readings only, in the customer's own file — **one row per
message**. Summaries are computed on read, never stored.

**How it runs:**

```
customer message
  → pre_llm_call hook fires (user_message + sender_id + session_id)
  → ctx.llm.complete_structured(...)   ← cheap model, temperature 0
  → model scores: happiness / engagement / flirtiness  (or skip=true)
  → one row written to mood_log
  → the agent's turn is untouched
```

**Rules baked in:**

- Scores the **customer's** mood — never the agent's own message.
- Neutral / ambiguous messages → the model returns `skip=true`, **nothing is stored**.
- Engagement is its own dimension — never read as proof of happiness or affection.
- Never uses emotional vulnerability to pressure a purchase.

**Model:** pinned to the `mood_scorer` auxiliary task (default
`openrouter` / `openai/gpt-4o-mini`, temperature 0). Override it in
`config.yaml`:

```yaml
auxiliary:
  mood_scorer:
    provider: openrouter
    model: openai/gpt-4o-mini
```

The call uses **host-owned credentials** — the plugin never sees an API key.

Manual actions (`log_mood`, `mood_average`, `session_mood`) still exist if you
want to score or read by hand.

### Read / research

| Action | Purpose |
|---|---|
| `session_events` | Replay everything offered and bought in one session (auto-research). |

## Names: key vs. label

- **`sub_id` is the key** — never changes, never collides.
- **`display_name` is the label** — the customer's name, set automatically when
  you store a `name` / `first_name` / `last_name` fact.

So: store `first_name` / `last_name` (or `name`) with `mode='latest'`, and the
profile becomes findable by that name via `action='find'`. Names are **not**
unique, so `find` returns **all** matches — pick the right one from the list.

```
set_fact(sub_id="tg_555", key="first_name", value="Banana", mode="latest")
set_fact(sub_id="tg_555", key="last_name",  value="Split",  mode="latest")
→ display_name becomes "Banana Split"

find(name="banana")  → [{sub_id: "tg_555", display_name: "Banana Split"}]
```

## Triggers — what fires what

`customer_profile` is a **tool**: the agent calls it. The one exception is the
**promise reminder**, which needs a scheduler:

```
# remind on open promises whose due_at passed (cron / scheduled job)
hermes cron add --schedule "0 * * * *" \
  --prompt "Call customer_profile action=due_promises and message the customers whose promises are due."
```

**Note:** `log_purchase` does **not** auto-close the matching offer. If a
purchase closes an offer, also call `offer_status` with `accepted`.

## Spending tier — computed, never stored

Derived from lifetime spend on every `profile` read, so it can never drift:

```
freeloader   $0
ppv          > $0
customer     >= $100
whale        >= $500
```

Thresholds live in `store.py` (`_TIER_WHALE`, `_TIER_CUSTOMER`) — code, not data.

## Data model

**One SQLite file per customer** at
`~/.hermes/plugin-data/customer_profile/customers/<sub_id>.db`:

```
customers/
    tg_42.db      ← all of customer tg_42's data, nothing else
    tg_77.db
    tg_99.db
```

Each file has the same tables:

| Table | Holds |
|---|---|
| `subscriber` | sub_id (key), display_name, telegram_username, nickname, tz, notes |
| `fact` / `fact_history` | personal facts; latest value + full history |
| `preference` / `preference_history` | content preferences; latest + history |
| `offer` | offers sent — item, kind, price, status, session_id |
| `purchase` | every payment — item, kind, amount, session_id |
| `media_sent` | already-sent ledger (PK `sub_id+media_id`) |
| `promise` | promises made — text, due_at, resolved |
| `mood_log` | customer mood readings — happiness/engagement/flirtiness (1–10) + session_id + at |

### Per-customer vs cross-customer

Most actions open **only that customer's file** — fast and fully isolated:

`profile`, `set`, `set_fact`, `set_preference`, `log_offer`, `offer_status`,
`log_purchase`, `reserve_media`, `add_promise`, `resolve_promise`.

Three actions are inherently **cross-customer** and scan every customer file:

| Action | Why it must scan |
|---|---|
| `find` | you have a name, not an id — it checks each file |
| `due_promises` | the reminder job wants **everyone's** overdue promises |
| `session_events` (no sub_id) | replay a whole session across customers |

To delete/export/archive one customer, you just work with their single file.

## Design rules

- **One plugin, one tool, one file per customer.** Every action shares the same
  key (`sub_id`) and the same schema; each customer gets their own file so data
  is physically isolated and one customer's file can be exported or deleted whole.
- **sub_id is the key; the name is only a label.** Names aren't unique and can
  change — keying on them would break lookups and merge profiles.
- **One file owns the truth.** Anything derived (the tier) is computed on read.
- **Digest, not dump.** `profile` returns a summary to keep token cost flat.

## Companion

- **Honcho** — the fuzzy half: persistent profile, vibe, rapport.
- External stores for organizational memory (scripts, objections, drop-off) and
  product memory (vault in R2, catalogue, upsell ladders, service menu).

## Licence

MIT.
