// Runs desktop/plugin.js against stub `@hermes/plugin-sdk` and `react` modules (no Desktop, no DOM)
// and checks the coaching hub's rendering and helpers. Invoked by tests/test_desktop_js.py.
import assert from 'node:assert/strict'
import * as nodeModule from 'node:module'
import { pathToFileURL } from 'node:url'
import path from 'node:path'

const here = path.dirname(new URL(import.meta.url).pathname)
const stubs = {
  '@hermes/plugin-sdk': pathToFileURL(path.join(here, 'stub-sdk.mjs')).href,
  react: pathToFileURL(path.join(here, 'stub-react.mjs')).href,
  'react/jsx-runtime': pathToFileURL(path.join(here, 'stub-react.mjs')).href
}
if (nodeModule.registerHooks) {
  // Node 22.15+: synchronous in-thread hooks
  nodeModule.registerHooks({
    resolve: (specifier, context, next) =>
      stubs[specifier] ? { url: stubs[specifier], shortCircuit: true } : next(specifier, context)
  })
} else {
  nodeModule.register(
    'data:text/javascript,' +
      encodeURIComponent(
        `const stubs = ${JSON.stringify(stubs)};
         export async function resolve(specifier, context, next) {
           return stubs[specifier] ? { url: stubs[specifier], shortCircuit: true } : next(specifier, context)
         }`
      )
  )
}

const sdk = await import('@hermes/plugin-sdk')
const react = await import('react')
const plugin = await import(pathToFileURL(path.join(here, '..', '..', 'desktop', 'plugin.js')).href)

// Flatten a rendered tree to its text.
function text(node) {
  if (node == null || node === false || node === true) return ''
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(text).join(' ')
  if (typeof node.type === 'function') return text(node.type(node.props || {}))
  return text(node.props?.children)
}

function find(node, predicate, out = []) {
  if (node == null || typeof node !== 'object') return out
  if (Array.isArray(node)) {
    node.forEach(n => find(n, predicate, out))
    return out
  }
  if (typeof node.type === 'function') return find(node.type(node.props || {}), predicate, out)
  if (predicate(node)) out.push(node)
  find(node.props?.children, predicate, out)
  return out
}

const week = (sessions = []) => ({
  state: 'ok',
  today: '2026-11-06',
  active: { id: 'injury-averse', name: 'Injury-Averse' },
  presets: [
    { id: 'physiologist', name: 'The Physiologist' },
    { id: 'injury-averse', name: 'Injury-Averse' }
  ],
  week: { week_start: '2026-11-02', sessions }
})

// helpers
assert.equal(
  plugin.sessionMeta({ duration_min: 45, zone_low: 1, zone_high: 2, hr_low_bpm: 120, hr_high_bpm: 140, start_time: '06:30' }),
  '45 min · zones 1-2 · 120-140 bpm · 06:30'
)
assert.equal(plugin.sessionMeta({ zone_low: 3, zone_high: 3 }), 'zone 3')
assert.equal(
  plugin.inputsText({ hrv_vs_baseline_pct: -18.2, resting_hr_vs_baseline_bpm: 8, sleep_hours: 6.25, body_battery_wake: 35, hrv_status: 'UNBALANCED' }),
  'HRV −18% vs baseline · resting HR +8 bpm · sleep 6.3 h · Body Battery 35 at wake · HRV status unbalanced'
)
assert.match(plugin.PLAN_PROMPT, /coach_generate_plan/)

// empty week: the plan prompt, a preset picker with the active preset selected
sdk.setQuery(week())
let tree = plugin.CoachSection()
let rendered = text(tree)
assert.match(rendered, /No plan for this week yet/)
assert.match(rendered, /Ask Hermes to plan my week/)
assert.match(rendered, /Check today’s workout/)
assert.doesNotMatch(rendered, /Export calendar/) // nothing to export yet
const select = find(tree, n => n.type === 'select')[0]
assert.equal(select.props.value, 'injury-averse')
assert.deepEqual(find(select, n => n.type === 'option').map(o => o.props.value), ['physiologist', 'injury-averse'])

// a week with a scaled session today
sdk.setQuery(
  week([
    { id: 1, day: '2026-11-04', title: 'Easy run', duration_min: 40, zone_low: 1, zone_high: 2, status: 'planned' },
    {
      id: 2, day: '2026-11-06', title: 'Hard run (capped at moderate)', duration_min: 45, zone_low: 3, zone_high: 3,
      status: 'scaled', adaptation: { action: 'scaled', why: 'HRV slightly below baseline' }
    }
  ])
)
tree = plugin.CoachSection()
rendered = text(tree)
assert.match(rendered, /Easy run/)
assert.match(rendered, /Hard run \(capped at moderate\)/)
assert.match(rendered, /Scaled/)
assert.match(rendered, /Export calendar \(\.ics\)/)
const today = find(tree, n => n.type === 'li' && n.props['data-today'] === 'true')
assert.equal(today.length, 1)
assert.equal(today[0].props.title, 'HRV slightly below baseline')

// the backend reporting an error: a message, never a crash
sdk.setQuery({ state: 'error', message: 'Local storage needs Hermes' })
assert.match(text(plugin.CoachSection()), /Local storage needs Hermes/)

// the check-in verdict card
const CheckInResult = find(
  (() => {
    sdk.setQuery(week())
    react.setStateOverride([
      undefined, // checking
      { state: 'ok', verdict: 'amber', why: 'Lower HRV with higher resting HR.', inputs: { hrv_vs_baseline_pct: -18 },
        sessions: [{ session_id: 2, action: 'swapped', after: { title: 'Easy running', duration_min: 45, zone_low: 1, zone_high: 2 } }] }
    ])
    return plugin.CoachSection()
  })(),
  n => n.props?.role === 'status'
)
assert.equal(CheckInResult.length, 1)
assert.equal(CheckInResult[0].props['data-tone'], 'warn')
const verdictText = text(CheckInResult[0])
assert.match(verdictText, /Adjust/)
assert.match(verdictText, /Swapped: Easy running · 45 min · zones 1-2/)
assert.match(verdictText, /HRV −18% vs baseline/)

console.log('desktop panel checks passed')
