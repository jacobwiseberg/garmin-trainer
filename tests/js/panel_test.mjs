// Runs desktop/plugin.js against stub `@hermes/plugin-sdk` and `react` modules (no Desktop, no DOM)
// and checks the coaching hub's rendering and helpers. Invoked by tests/test_desktop_js.py.
import assert from 'node:assert/strict'
import * as nodeModule from 'node:module'
import { pathToFileURL } from 'node:url'
import path from 'node:path'
import { readFileSync } from 'node:fs'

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

// -- onboarding wizard ------------------------------------------------------------------------
const KEY = 'garmin-test-key-0123456789abcdefABCDEF'
const sent = []
plugin.default.register({
  registerMany: () => {},
  onEvent: () => {},
  onDispose: () => {},
  os: {},
  rest: async (path, options = {}) => {
    react.events.push(['rest', path, options.body])
    sent.push({ path, options: { method: options.method, body: options.body } })
    if (path === '/onboarding/key') return { state: 'ok', saved: true, stored_as: 'GARMIN_PERSONAL_API_KEY' }
    if (path === '/onboarding/verify') return { state: 'ok', key_check: { ok: true } }
    return { state: 'ok' }
  }
})

const ob = (over = {}) => ({
  state: 'ok',
  complete: false,
  skipped: false,
  current_step: 'api_key',
  steps: [
    { id: 'api_key', title: 'Connect your Garmin Personal API key', done: false },
    { id: 'preset', title: 'Choose your coach', done: false },
    { id: 'profile', title: 'Set your goal and training week', done: false },
    { id: 'initial_sync', title: 'Sync your history and compute baselines', done: false }
  ],
  key: { configured: false, verified_at: null, expires_at: null },
  key_steps: ['Open Garmin Connect on the web.', 'Create a key.', 'Copy it into a secure field.'],
  presets: [
    { id: 'physiologist', name: 'The Physiologist', tagline: 'Data first.' },
    { id: 'injury-averse', name: 'Injury-Averse', tagline: 'Patient.' }
  ],
  preset: null,
  profile: {},
  history: {},
  ...over
})

// when the wizard shows
assert.equal(plugin.wizardVisible(undefined), false)
assert.equal(plugin.wizardVisible({ state: 'error' }), false)
assert.equal(plugin.wizardVisible(ob()), true)
assert.equal(plugin.wizardVisible(ob({ key: { configured: true }, skipped: true })), false)
assert.equal(plugin.wizardVisible(ob({ key: { configured: true }, complete: true })), false)
assert.equal(plugin.wizardVisible(ob({ key: { configured: false }, complete: true, skipped: true })), true) // key gone

// key status copy
assert.equal(plugin.keyStatusText({ configured: false }), 'No key saved yet.')
assert.match(plugin.keyStatusText({ configured: true, verified_at: '2026-11-06T06:00:00+00:00', expires_at: '2027-02-04T00:00:00+00:00', expires_in_days: 90 }), /^Connected: Garmin accepted your key\. It expires Feb 4, 2027 \(90 days\)\.$/)
assert.match(plugin.keyStatusText({ configured: true, expired: true }), /expired/)

// step 1: instructions, the write-only field, no skip before a key exists
let wiz = plugin.OnboardingWizard({ ob: ob() })
let wizText = text(wiz)
assert.match(wizText, /Set up your coach/)
assert.match(wizText, /0 of 4/)
assert.match(wizText, /Open Garmin Connect on the web\./)
assert.match(wizText, /Test connection/)
assert.match(wizText, /never sent to the chat/)
assert.doesNotMatch(wizText, /Skip for now/)
const input = find(wiz, n => n.type === 'input' && n.props.id === 'gc-key-input')[0]
assert.equal(input.props.type, 'password')
assert.equal(input.props.value, '')
assert.equal(input.props.autoComplete, 'off')

// saving: the field is cleared before the one POST, then the connection is tested
react.events.length = 0
sent.length = 0
react.setStateOverride([KEY]) // keyText
const keyStep = plugin.KeyStep({ ob: ob() })
const form = find(keyStep, n => n.type === 'form')[0]
await form.props.onSubmit({ preventDefault() {} })
const firstRest = react.events.findIndex(e => e[0] === 'rest')
assert.deepEqual(react.events[0], ['set', ''])
assert.ok(firstRest > 0)
assert.deepEqual(sent.map(s => s.path), ['/onboarding/key', '/onboarding/verify'])
assert.deepEqual(sent[0].options, { method: 'POST', body: { key: KEY } })
assert.deepEqual(sent[1].options.body, {})
// the key appears in exactly one request body and in nothing else the panel produced
assert.equal(JSON.stringify(react.events).split(KEY).length - 1, 1)
assert.equal(JSON.stringify(sdk.notifications).includes(KEY), false)

// an empty field sends nothing
react.events.length = 0
sent.length = 0
react.setStateOverride(['   '])
await find(plugin.KeyStep({ ob: ob() }), n => n.type === 'form')[0].props.onSubmit({ preventDefault() {} })
assert.equal(sent.length, 0)

// step 2: preset cards
wiz = plugin.OnboardingWizard({
  ob: ob({ current_step: 'preset', key: { configured: true, verified_at: 'x' }, steps: ob().steps.map((s, i) => ({ ...s, done: i === 0 })) })
})
wizText = text(wiz)
assert.match(wizText, /1 of 4/)
assert.match(wizText, /Skip for now/)
const cards = find(wiz, n => n.props?.className === 'gc-preset-card')
assert.deepEqual(cards.map(c => text(c)), ['The Physiologist Data first.', 'Injury-Averse Patient.'])
sent.length = 0
cards[1].props.onClick()
await new Promise(r => setTimeout(r, 0))
assert.deepEqual(sent[0], { path: '/onboarding/preset', options: { method: 'POST', body: { preset_id: 'injury-averse' } } })

// step 3: goal, days per week and week start
const profileStep = plugin.ProfileStep({ ob: ob({ profile: {} }) })
const radios = find(profileStep, n => n.type === 'input' && n.props.type === 'radio').map(r => r.props.value)
assert.deepEqual(radios, ['sunday', 'monday', 'saturday'])
assert.deepEqual(find(profileStep, n => n.type === 'option').map(o => o.props.value), [1, 2, 3, 4, 5, 6, 7])
sent.length = 0
react.setStateOverride(['Run a 10k', '4', 'sunday'])
await find(plugin.ProfileStep({ ob: ob() }), n => n.type === 'form')[0].props.onSubmit({ preventDefault() {} })
assert.deepEqual(sent[0].options.body, { goal: 'Run a 10k', days_per_week: 4, week_starts_on: 'sunday' })

// step 4: one button that syncs and builds the first week
const syncStep = plugin.SyncStep()
assert.match(text(syncStep), /Sync & build my first week/)
sent.length = 0
await find(syncStep, n => n.type === 'button')[0].props.onClick()
assert.deepEqual(sent[0], { path: '/onboarding/sync', options: { method: 'POST', body: { build_plan: true } } })

// the panel: no key -> the wizard instead of the static steps; ok data + unfinished setup -> wizard on top
sdk.setQueryFor('overview', { state: 'not_configured', message: 'No key' })
sdk.setQueryFor('onboarding', ob())
let panel = plugin.GarminPanel()
assert.match(text(panel), /Set up your coach/)
sdk.setQueryFor('onboarding', null)
sdk.setQuery(undefined)
sdk.setQueryFor('overview', { state: 'not_configured', message: 'No key' })
panel = plugin.GarminPanel()
assert.match(text(panel), /Connect your Garmin account/) // the onboarding route unavailable: the old guidance
sdk.setQueryFor('overview', null)

// -- mobile: responsive and touch CSS ----------------------------------------------------------
const source = readFileSync(path.join(here, '..', '..', 'desktop', 'plugin.js'), 'utf8')
const cssStart = source.indexOf('const CSS = `') + 'const CSS = `'.length
const css = source.slice(cssStart, source.indexOf('`', cssStart))

// The body of the first block opened by `opener` (brace-matched).
function block(opener) {
  const start = css.indexOf(opener)
  assert.ok(start >= 0, `missing CSS block ${opener}`)
  let depth = 0
  for (let i = css.indexOf('{', start); i < css.length; i++) {
    if (css[i] === '{') depth++
    else if (css[i] === '}' && --depth === 0) return css.slice(css.indexOf('{', start) + 1, i)
  }
  throw new Error(opener)
}
// The declarations a block gives `selector` (a selector list containing it).
function rule(body, selector) {
  const found = [...body.matchAll(/([^{}]+)\{([^{}]*)\}/g)].filter(m => m[1].split(',').map(x => x.trim()).includes(selector))
  return found.map(m => m[2]).join(';')
}

// the panel never scrolls sideways; it is a size container so the layout follows its own width
const root = rule(css, '.gc-root')
assert.match(root, /overflow-x:hidden/)
assert.match(root, /container-type:inline-size/)
assert.match(root, /text-size-adjust:100%/)

// phone width (< 480px of panel): single column everywhere, full-width actions, unindented wizard
const phone = block('@container (max-width:479.98px)')
assert.match(rule(phone, '.gc-columns'), /grid-template-columns:minmax\(0,1fr\)/)
assert.match(rule(phone, '.gc-preset-cards'), /grid-template-columns:minmax\(0,1fr\)/)
assert.match(rule(phone, '.gc-actions>.gc-button'), /flex:1 1 100%/)
assert.match(rule(phone, '.gc-coach-head .gc-select'), /width:100%/)
assert.match(rule(phone, '.gc-wizard-step'), /padding:2px 10px 12px(;|$)/)
assert.match(rule(phone, '.gc-wizard-summary'), /flex-basis:100%/)
assert.match(rule(phone, '.gc-stats'), /repeat\(2,minmax\(0,1fr\)\)/)
assert.match(rule(phone, '.gc-input'), /font-size:16px/)
assert.match(rule(block('@container (max-width:299.98px)'), '.gc-cards'), /grid-template-columns:minmax\(0,1fr\)/)
// the two-column layout only starts at a desktop width
assert.match(rule(block('@container (min-width:900px)'), '.gc-columns'), /1\.2fr/)
assert.doesNotMatch(css.slice(0, css.indexOf('@container (min-width:900px)')), /\.gc-columns\{[^}]*1\.2fr/)

// touch input: 44px targets for every control, 16px fields (no iOS focus zoom), no double-tap delay
const touch = block('@media (hover:none),(pointer:coarse)')
for (const sel of ['.gc-button', '.gc-ask', '.gc-select', '.gc-input', '.gc-preset-card', '.gc-wizard-head', '.gc-link', '.gc-terminal summary', '.gc-week-start label'])
  assert.match(rule(touch, sel), /min-height:44px/, sel)
assert.match(rule(touch, '.gc-icon-button'), /width:44px;height:44px/)
assert.match(rule(touch, '.gc-input'), /font-size:16px/)
assert.match(rule(touch, '.gc-select'), /font-size:16px/)
assert.match(touch, /touch-action:manipulation/)

// no fixed width that could push past a 360px screen, and nothing sized to its content without a cap
for (const m of css.matchAll(/(?<![-\w(])(?:min-)?width:(\d+)px/g)) assert.ok(Number(m[1]) < 300, m[0])
assert.doesNotMatch(css, /width:max-content/)
assert.match(rule(css, '.gc-path-code'), /overflow-x:auto/) // a long host path scrolls inside its own box

// the key field on a phone keyboard: masked, no autofill, autocorrect, capitalisation or spellcheck
react.setStateOverride([''])
const keyInput = find(plugin.KeyStep({ ob: ob() }), n => n.type === 'input' && n.props.id === 'gc-key-input')[0].props
assert.equal(keyInput.type, 'password')
assert.equal(keyInput.inputMode, 'text')
assert.equal(keyInput.autoComplete, 'off')
assert.equal(keyInput.autoCapitalize, 'off')
assert.equal(keyInput.autoCorrect, 'off')
assert.equal(keyInput.spellCheck, false)
assert.equal(keyInput.enterKeyHint, 'done')
assert.equal(keyInput.value, '')

// -- mobile: calendar export fallbacks ------------------------------------------------------------
const ICS = 'BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n'
const HOST_PATH = '/home/u/.hermes/plugin-data/garmin-trainer/calendar/garmin-trainer.ics'
function useOs(os) {
  plugin.default.register({
    registerMany: () => {},
    onEvent: () => {},
    onDispose: () => {},
    os,
    rest: async () => ({ state: 'ok', path: HOST_PATH, events: 5, range: 'x', cancelled: 0, ics: ICS })
  })
}
const clicks = []
function fakeDom() {
  globalThis.document = {
    body: { appendChild: () => {} },
    createElement: tag => {
      const el = { tag, style: {}, click() { clicks.push({ href: this.href, download: this.download }) }, remove() {} }
      return el
    }
  }
  const blobs = []
  globalThis.URL.createObjectURL = blob => (blobs.push(blob), 'blob:gc-1')
  globalThis.URL.revokeObjectURL = () => {}
  return blobs
}
const realCreate = globalThis.URL.createObjectURL

// Desktop: revealed on the host
useOs({ revealPath: async () => true, writeClipboard: async () => true })
let out = await plugin.exportCalendar()
assert.equal(out.how, 'revealed')

// phone / browser: no reveal -> a local download of the .ics, no host path shown
const blobs = fakeDom()
const realTimeout = globalThis.setTimeout
const revokeTimers = []
globalThis.setTimeout = (fn, ms) => (revokeTimers.push(ms), 0) // the blob URL's later revoke; not awaited here
useOs({ revealPath: async () => false, writeClipboard: async () => true })
out = await plugin.exportCalendar()
globalThis.setTimeout = realTimeout
assert.deepEqual(revokeTimers, [60000])
assert.equal(out.how, 'downloaded')
assert.match(out.message, /^Downloaded 5 sessions as garmin-trainer\.ics\./)
assert.equal(out.path, null)
assert.deepEqual(clicks.at(-1), { href: 'blob:gc-1', download: 'garmin-trainer.ics' })
assert.equal(blobs[0].type, 'text/calendar;charset=utf-8')
assert.equal(await blobs[0].text(), ICS)

// no download possible (no DOM) -> copy the path; a host without the bridge at all -> show it
delete globalThis.document
useOs({ revealPath: async () => false, writeClipboard: async () => true })
out = await plugin.exportCalendar()
assert.equal(out.how, 'copied')
assert.equal(out.path, HOST_PATH)
useOs({})
out = await plugin.exportCalendar()
assert.equal(out.how, 'shown')
// a throwing bridge is a fallback, not a crash
useOs({ revealPath: async () => { throw new Error('no bridge') }, writeClipboard: async () => { throw new Error('denied') } })
out = await plugin.exportCalendar()
assert.equal(out.how, 'shown')
globalThis.URL.createObjectURL = realCreate
assert.equal(plugin.downloadCalendar(''), false)

console.log('desktop panel checks passed')
