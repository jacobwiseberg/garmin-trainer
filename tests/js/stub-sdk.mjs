// Minimal stand-in for the Desktop plugin SDK, for tests/js/panel_test.mjs.
export const PALETTE_AREA = 'palette'
export const PANES_AREA = 'panes'
export const ROUTES_AREA = 'routes'
export const SIDEBAR_NAV_AREA = 'sidebar-nav'

export const notifications = []
export const host = {
  state: { profile: 'default' },
  notify: message => notifications.push(message),
  navigate: () => {},
  composer: null
}
export const queryClient = { invalidateQueries: () => {}, removeQueries: () => {} }

let current = { data: undefined, error: null }
export function setQuery(data, error = null) {
  current = { data, error }
}
export const useQuery = () => ({ ...current, isLoading: false, isFetching: false, refetch: () => {} })
export const useValue = value => value
