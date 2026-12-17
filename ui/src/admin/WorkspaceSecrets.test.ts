import { fireEvent, render, screen, within } from '@testing-library/svelte'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import type { WorkspaceRow } from '../lib/types'
import { fakeFetch } from '../test/helpers'
import { createApi } from './api'
import { resetFolds } from './folds.svelte'
import { Live } from './live.svelte'
import WorkspaceDetail from './WorkspaceDetail.svelte'

const SAM = { name: 'sam', main: true, live: true, browser: 'chrome', last_used: 100, site_data_rev: 's1' }
const row = { key: 'k', name: 'mine', live: true, attached: true, session_id: 'b1', files_rev: 1, flows_rev: 1, files_count: 0, sessions: [SAM], config_rev: 'a' }
const temp = (name: string, scope: 'global' | 'workspace') => ({
  name, scope, ...(scope === 'workspace' && { workspace: 'k' }), temp: true, ttl: 86400, expires_at: 4102444800, encrypted: false,
  keys: ['token'], allowed_urls: ['https://example.com'], origins: [{ source: 'temp', location: scope }], key_sources: { token: { from: 'temp' } },
})
const mapping = { name: 'map', scope: 'workspace', workspace: 'k', keys: ['KEY'], allowed_urls: ['https://example.com'], origins: [{ source: 'workspace', location: 'k' }] }
/* Its own temp secret, its own mapping, then a global temp secret: the server's order. */
const LISTING = { enabled: true, count: 3, workspace: 'k', secrets: [temp('mine-tmp', 'workspace'), mapping, temp('shared-tmp', 'global')], temp: { engine: 'file', encrypted: false, warn_plaintext: false } }
const EMPTY = { ...LISTING, count: 0, secrets: [] }
const CONFIG = { config: { 'secrets.entries': { value: null, source: 'default' } }, kept: true, ttl: 0, text: '' }
const api = createApi({ base: '', token: () => 't', onUnauthorized: () => {} })
const SECRETS = '/admin/workspaces/k/secrets'

function setup(routes = {}) {
  const net = fakeFetch({
    'GET /admin/workspaces/k/files': { body: { workspace: row, screenshots: [], files: [] } },
    'GET /admin/workspaces/k/flows': { body: { enabled: true, flows: [], rev: 1, workspace: 'k' } },
    'GET /admin/workspaces/k/session': { body: { ...row, session: 'sam', main: true } },
    'GET /admin/workspaces/k/config': { body: CONFIG },
    ['GET ' + SECRETS]: { body: LISTING },
    ...routes,
  })
  const live = new Live(api, '')
  const r = render(WorkspaceDetail, { key: 'k', tab: 'secrets', flow: undefined, api, live, root: '', liveScript: '' })
  const pane = () => r.container.querySelector<HTMLElement>('#paneWorkspaceSecrets')!
  const cards = () => [...pane().querySelectorAll('.card strong')].map((s) => s.textContent)
  const loads = () => net.calls.filter((c) => c.method === 'GET' && c.path === SECRETS).length
  return { ...r, ...net, live, pane, cards, loads, listed: () => vi.waitFor(() => expect(cards()).not.toEqual([])) }
}
const scrolled = vi.fn()
beforeEach(() => {
  history.replaceState(null, '', '/#/workspaces/k/secrets')
  vi.stubGlobal('alert', vi.fn())
  Element.prototype.scrollIntoView = scrolled as unknown as Element['scrollIntoView']
})
afterEach(() => { resetFolds(); scrolled.mockClear(); delete (Element.prototype as Partial<Element>).scrollIntoView })

const card = (pane: HTMLElement, name: string) => [...pane.querySelectorAll<HTMLElement>('.card.secret')].find((c) => c.querySelector('strong')?.textContent === name)!
const confirm = (name: string) => fireEvent.click(within(document.querySelector('.modal') as HTMLElement).getByRole('button', { name }))

test('Secrets is the tab between Flows and History, with the listing\'s count (UI-28)', async () => {
  const { container, listed } = setup()
  expect(container.querySelector('#secretsTotal')).toHaveTextContent('')
  await listed()
  const tabs = [...container.querySelectorAll('#workspaceTabs [role=tab]')].map((t) => t.id)
  expect(tabs).toEqual(['tabSession', 'tabLive', 'tabConsole', 'tabNetwork', 'tabSiteData', 'tabFiles', 'tabFlows', 'tabWorkspaceSecrets', 'tabHistory', 'tabConfig'])
  expect(container.querySelector('#secretsTotal')).toHaveTextContent('3')
  expect(container.querySelector('#tabSecrets')).toBeNull()
})

test('its own secrets, then the global ones, with the workspace scope line (UI-88)', async () => {
  const { pane, cards, calls, listed } = setup({ ['POST ' + SECRETS]: { status: 201, body: { added: 'x' } } })
  await listed()
  expect(cards()).toEqual(['mine-tmp', 'map', 'shared-tmp'])
  expect(pane().querySelector('.tags')).toBeNull()
  await fireEvent.click(within(pane()).getByRole('button', { name: 'Add temp secret' }))
  expect(screen.getByText('Only k can use it.')).toBeInTheDocument()
  for (const [label, value] of [['Name', 'x'], ['Key name', 'token'], ['Value', 'v'], ['Allowed sites', 'https://example.com']]) {
    await fireEvent.input(screen.getByLabelText(label), { target: { value } })
  }
  await confirm('Add')
  await vi.waitFor(() => expect(calls.filter((c) => c.method === 'POST').map((c) => c.path)).toEqual([SECRETS]))
})

test('its own temp secret moves and deletes; a global temp secret offers nothing; a mapping offers Edit in Config (UI-88)', async () => {
  const { pane, calls, listed } = setup({
    'POST /admin/workspaces/k/secrets/mine-tmp/move': { body: { moved: 'mine-tmp' } },
    'DELETE /admin/workspaces/k/secrets/mine-tmp': { body: {} },
  })
  await listed()
  expect(card(pane(), 'shared-tmp').querySelector('.acts')).toBeNull()
  expect(card(pane(), 'map').querySelectorAll('.acts button')).toHaveLength(1)
  expect(card(pane(), 'map').querySelector('[data-edit-config]')).toHaveTextContent('Edit in Config')
  await fireEvent.click(card(pane(), 'mine-tmp').querySelector('[data-move]')!)
  await confirm('Move')
  await vi.waitFor(() => expect(calls.filter((c) => c.method === 'POST').map((c) => [c.path, c.body])).toEqual([['/admin/workspaces/k/secrets/mine-tmp/move', { to: 'global' }]]))
  await vi.waitFor(() => expect(document.querySelector('.modal')).toBeNull())
  await fireEvent.click(card(pane(), 'mine-tmp').querySelector('[data-drop]')!)
  await confirm('Delete')
  await vi.waitFor(() => expect(calls.filter((c) => c.method === 'DELETE').map((c) => c.path)).toEqual(['/admin/workspaces/k/secrets/mine-tmp']))
})

test('empty: No secrets for this workspace yet., with the button, whatever enabled says (UI-88)', async () => {
  const { pane } = setup({ ['GET ' + SECRETS]: { body: { ...EMPTY, enabled: false } } })
  await vi.waitFor(() => expect(pane()).toHaveTextContent('No secrets for this workspace yet.'))
  expect(within(pane()).getByRole('button', { name: 'Add temp secret' })).toBeInTheDocument()
  expect(pane().querySelector('.card')).toBeNull()
})

test('the warning line reads this listing\'s own flag (UI-87)', async () => {
  const { pane, calls } = setup({ ['GET ' + SECRETS]: { body: { ...LISTING, temp: { engine: 'file', encrypted: false, warn_plaintext: true } } } })
  await vi.waitFor(() => expect(pane().querySelector('.plaintext')).toHaveTextContent('Temp secret values are stored unencrypted on this server.'))
  expect(calls.some((c) => c.path === '/admin/secrets')).toBe(false)
})

test('a push that moves config_rev or the temp keep reloads the listing; one that moves neither does not (UI-37)', async () => {
  // Files answers with the workspace's current row, as the server does.
  let current: WorkspaceRow = row
  const { live, loads, listed } = setup({ 'GET /admin/workspaces/k/files': () => ({ body: { workspace: current, screenshots: [], files: [] } }) })
  await listed()
  const push = (r: WorkspaceRow) => { current = r; live.data = { workspaces: [r] } }
  push(row)
  await new Promise((r) => setTimeout(r, 0))
  expect(loads()).toBe(1)
  push({ ...row, config_rev: 'b' })
  await vi.waitFor(() => expect(loads()).toBe(2))
  push({ ...row, config_rev: 'b', kept_by: [{ kind: 'temp_secrets', count: 1, until: 4102444800 }] })
  await vi.waitFor(() => expect(loads()).toBe(3))
  push({ ...row, config_rev: 'b', files_rev: 9, kept_by: [{ kind: 'temp_secrets', count: 1, until: 4102444800 }] })
  await new Promise((r) => setTimeout(r, 20))
  expect(loads()).toBe(3)
})

test('Edit in Config switches to Config at the secrets row, editor closed (UI-89)', async () => {
  const hiddenAt: (Element | null)[] = []
  Element.prototype.scrollIntoView = vi.fn(function (this: Element) { hiddenAt.push(this.closest('[hidden]')) }) as unknown as Element['scrollIntoView']
  const { container, pane, listed, rerender } = setup()
  await listed()
  await vi.waitFor(() => expect(container.querySelector('#paneConfig [data-key="secrets.entries"]')).not.toBeNull())
  await fireEvent.click(pane().querySelector('[data-edit-config]')!)
  expect(location.hash.endsWith('/config')).toBe(true)
  expect(document.querySelector('.modal')).toBeNull()
  // The route has not moved yet: Config is still hidden, so nothing scrolls.
  await new Promise((r) => setTimeout(r, 20))
  expect(hiddenAt).toEqual([])
  // Admin re-renders with the new tab after the hashchange.
  await rerender({ tab: 'config' })
  await vi.waitFor(() => expect(hiddenAt).toEqual([null]))
  expect(container.querySelector('#paneConfig')).not.toHaveAttribute('hidden')
  expect(document.querySelector('.modal')).toBeNull()
})
