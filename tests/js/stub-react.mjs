// Minimal stand-in for React and its JSX runtime: elements are plain objects, hooks are inert.
export const jsx = (type, props) => ({ type, props: props || {} })
export const jsxs = jsx

let overrides = []
// Values for the next useState calls, in call order (undefined keeps the initial value).
export function setStateOverride(values) {
  overrides = [...values]
}
// Every setter call, in order, shared with the test's own event log.
export const events = []
export function useState(initial) {
  const next = overrides.length ? overrides.shift() : undefined
  return [next === undefined ? initial : next, value => events.push(['set', value])]
}
export const useRef = value => ({ current: value })
export const useCallback = fn => fn
