/**
 * customer_profile — desktop sidebar page.
 * A full page reached from a sidebar row (placed under Schedule Jobs), listing
 * every customer; pick one to see their profile, spend tier, mood, offers,
 * purchases and media sent.
 *
 * Talks to the Python backend beside it (dashboard/plugin_api.py) through
 * ctx.rest('/customers') and ctx.rest('/customer/<id>').
 *
 * Plain ESM, loaded uncompiled — UI is jsx() calls, not JSX syntax.
 */

import {
  host, useValue, cn,
  ROUTES_AREA, SIDEBAR_NAV_AREA, SIDEBAR_NAV_PREFS_AREA
} from '@hermes/plugin-sdk'
import { jsx, jsxs } from 'react/jsx-runtime'
import { useState, useEffect, useCallback } from 'react'

const ID = 'customer_profile'
const PATH = '/customers'

// ctx is only available inside register(); stash the fetchers for the UI.
let api = null

const TIER_TONE = {
  whale: 'var(--ui-accent)',
  customer: 'var(--ui-text-secondary)',
  ppv: 'var(--ui-text-tertiary)',
  freeloader: 'var(--ui-text-quaternary)'
}

function Row({ c, selected, onClick }) {
  return jsxs('button', {
    type: 'button',
    onClick,
    className: cn(
      'w-full text-left px-2.5 py-2 rounded-md flex flex-col gap-0.5 transition-colors',
      selected ? 'bg-(--chrome-action-hover)' : 'hover:bg-(--chrome-action-hover)'
    ),
    children: [
      jsxs('div', {
        className: 'flex items-center justify-between gap-2',
        children: [
          jsx('span', {
            className: 'truncate text-(--ui-text-primary)',
            children: c.display_name || (c.telegram_username ? '@' + c.telegram_username : c.sub_id)
          }),
          jsx('span', {
            className: 'shrink-0 text-[0.6875rem] font-medium',
            style: { color: TIER_TONE[c.tier] || 'var(--ui-text-tertiary)' },
            children: c.tier || ''
          })
        ]
      }),
      jsxs('div', {
        className: 'flex items-center gap-2 text-[0.6875rem] text-(--ui-text-quaternary)',
        children: [
          c.telegram_username ? jsx('span', { children: '@' + c.telegram_username }) : null,
          jsx('span', { children: '$' + (c.lifetime_spend || 0).toFixed(0) })
        ]
      })
    ]
  })
}

function Field({ label, value }) {
  return jsxs('div', {
    className: 'flex flex-col gap-0.5',
    children: [
      jsx('div', { className: 'text-[0.6875rem] text-(--ui-text-quaternary)', children: label }),
      jsx('div', { className: 'text-(--ui-text-secondary) break-words', children: value || '—' })
    ]
  })
}

function Section({ title, items }) {
  const list = (items || []).filter(Boolean)
  return jsxs('div', {
    className: 'flex flex-col gap-1',
    children: [
      jsx('div', {
        className: 'text-[0.6875rem] font-medium uppercase tracking-wide text-(--ui-text-quaternary)',
        children: title
      }),
      list.length
        ? jsx('div', {
            className: 'flex flex-col gap-0.5 text-(--ui-text-secondary)',
            children: list.map((t, i) => jsx('div', { key: i, className: 'truncate', children: t }))
          })
        : jsx('div', { className: 'text-(--ui-text-quaternary)', children: '—' })
    ]
  })
}

function entries(obj) {
  if (!obj) return []
  return Object.keys(obj).map(k => `${k}: ${Array.isArray(obj[k]) ? obj[k].join(', ') : obj[k]}`)
}

function Detail({ p }) {
  if (p.error) return jsx('div', { className: 'p-4 text-(--ui-text-quaternary)', children: p.error })
  const mood = p.mood_24h || {}
  const moodTxt = mood.readings
    ? `happy ${mood.happiness?.toFixed(1)} · engage ${mood.engagement?.toFixed(1)} · flirty ${mood.flirtiness?.toFixed(1)} (${mood.readings})`
    : 'no readings in 24h'
  return jsxs('div', {
    className: 'flex flex-col gap-3 p-4 text-sm overflow-auto h-full',
    children: [
      jsxs('div', {
        className: 'flex items-center gap-2',
        children: [
          jsx('div', { className: 'text-base font-medium', children: p.display_name || p.sub_id }),
          jsx('span', {
            className: 'text-[0.6875rem] px-1.5 py-0.5 rounded',
            style: { color: TIER_TONE[p.tier], border: '1px solid var(--ui-stroke-secondary)' },
            children: p.tier
          })
        ]
      }),
      jsxs('div', {
        className: 'grid grid-cols-2 gap-3',
        children: [
          jsx(Field, { label: 'Telegram', value: p.telegram_username ? '@' + p.telegram_username : '' }),
          jsx(Field, { label: 'Spend', value: '$' + (p.lifetime_spend || 0).toFixed(2) }),
          jsx(Field, { label: 'Mood (24h)', value: moodTxt }),
          jsx(Field, { label: 'Timezone', value: p.tz })
        ]
      }),
      jsx(Section, { title: 'Facts', items: entries(p.facts) }),
      jsx(Section, { title: 'Preferences', items: entries(p.preferences) }),
      jsx(Section, { title: 'Offers', items: (p.offers || []).map(o => `${o.item_id} · $${o.price ?? '—'} · ${o.status}`) }),
      jsx(Section, { title: 'Purchases', items: (p.purchases || []).map(x => `${x.item_id} · $${x.amount} · ${String(x.at).slice(0, 16)}`) }),
      jsx(Section, { title: 'Media sent', items: p.media_sent })
    ]
  })
}

function Page() {
  useValue(host.state.profile) // re-render on profile switch
  const [customers, setCustomers] = useState([])
  const [loading, setLoading] = useState(true)
  const [selected, setSelected] = useState(null)
  const [detail, setDetail] = useState(null)

  const loadList = useCallback(async () => {
    if (!api) return
    const r = await api.list()
    setCustomers((r && r.customers) || [])
    setLoading(false)
  }, [])

  useEffect(() => {
    let alive = true
    loadList()
    const t = setInterval(() => { if (alive) loadList() }, 5000)
    return () => { alive = false; clearInterval(t) }
  }, [loadList])

  const pick = useCallback(async (sub_id) => {
    setSelected(sub_id)
    setDetail(null)
    if (!api) return
    setDetail(await api.one(sub_id))
  }, [])

  return jsx('div', {
    className: 'flex h-full min-h-0 w-full text-sm',
    children: [
      jsx('div', {
        className: 'w-[260px] shrink-0 border-r overflow-auto',
        style: { borderColor: 'var(--ui-stroke-secondary)' },
        children: loading
          ? jsx('div', { className: 'p-3 text-(--ui-text-quaternary)', children: 'loading…' })
          : customers.length === 0
            ? jsx('div', { className: 'p-3 text-(--ui-text-quaternary)', children: 'no customers yet' })
            : jsx('div', {
                className: 'flex flex-col gap-0.5 p-1.5',
                children: customers.map(c =>
                  jsx(Row, { c, selected: selected === c.sub_id, onClick: () => pick(c.sub_id) }, c.sub_id))
              })
      }),
      jsx('div', {
        className: 'flex-1 min-w-0',
        children: detail
          ? jsx(Detail, { p: detail })
          : jsx('div', { className: 'p-4 text-(--ui-text-quaternary)', children: selected ? 'loading…' : 'select a customer' })
      })
    ]
  })
}

export default {
  id: ID,
  name: 'Customers',
  register(ctx) {
    api = {
      list: () => ctx.rest('/customers', { method: 'GET' }),
      one: (sub_id) => ctx.rest('/customer/' + encodeURIComponent(sub_id), { method: 'GET' })
    }

    ctx.registerMany([
      // full page in the workspace
      { id: 'page', area: ROUTES_AREA, data: { path: PATH }, render: () => jsx(Page, {}) },
      // sidebar row
      { id: 'nav', area: SIDEBAR_NAV_AREA,
        data: { path: PATH, label: 'Customers', codicon: 'person' } },
      // place that row right AFTER the Schedule Jobs ('cron') row
      { id: 'nav-order', area: SIDEBAR_NAV_PREFS_AREA,
        data: { order: ['cron', ID + ':nav'] } }
    ])
  }
}
