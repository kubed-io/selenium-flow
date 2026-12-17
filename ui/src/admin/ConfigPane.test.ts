import { fireEvent, render, screen, within } from '@testing-library/svelte'
import { beforeEach, expect, test, vi } from 'vitest'
import { fakeFetch } from '../test/helpers'
import { createApi } from './api'
import { Live } from './live.svelte'
import type { Tab } from './router.svelte'
import WorkspaceDetail from './WorkspaceDetail.svelte'

const api = createApi({ base: '', token: () => 't', onUnauthorized: () => {} })
const row = { key: 'k', name: 'mine', live: false, attached: false, files_rev: 1, flows_rev: 1 }
const FILES = { workspace: row, downloads: [], screenshots: [], files: [], browser: false }
const FLOWS = { enabled: true, flows: [], rev: 1, workspace: 'k' }
const SET = {
  text: 'flows:\n  global:\n  - login, nextcloud\n  - smoke\n',
  config: { 'flows.global': { value: ['login, nextcloud', 'smoke'], source: 'workspace' } },
  error: null,
  kept: true,
  ttl: 86400,
}
const UNSET = { text: null, config: { 'flows.global': { value: null, source: 'default' } }, error: null, kept: false, ttl: 86400 }
const BROKEN = { ...UNSET, text: 'colour: blue\n', error: '`colour` is not a setting workspace.yaml holds: it holds flows.global', kept: true }

function setup(config: unknown, tab: Tab = 'config', routes = {}) {
  const net = fakeFetch({
    'GET /admin/workspaces/k/files': { body: FILES },
    'GET /admin/workspaces/k/flows': { body: FLOWS },
    'GET /admin/workspaces/k/config': { body: config },
    ...routes,
  })
  const live = new Live(api, '')
  const r = render(WorkspaceDetail, { key: 'k', tab, flow: undefined, api, live, root: '', liveScript: '' })
  return { ...r, ...net }
}
/* The element once it is there: waitFor retries only what throws. */
const found = (root: HTMLElement, selector: string) =>
  vi.waitFor(() => {
    const el = root.querySelector<HTMLElement>(selector)
    if (!el) throw new Error('no ' + selector)
    return el
  })

beforeEach(() => { history.replaceState(null, '', '/#/workspaces/k/config'); vi.stubGlobal('alert', vi.fn()) })

test('Config is the tab after History (UI-71)', () => {
  const { container } = setup(SET)
  const tabs = [...container.querySelectorAll('#workspaceTabs [role=tab]')].map((t) => t.id)
  expect(tabs.indexOf('tabConfig')).toBe(tabs.indexOf('tabHistory') + 1)
  expect(container.querySelector('#tabConfig')).toHaveAttribute('aria-selected', 'true')
})

test('a set filter reads as rows of tag chips with the workspace pill (UI-72)', async () => {
  const { container } = setup(SET)
  const setting = await found(container, '#paneConfig .setting[data-key="flows.global"]')
  const rows = [...setting.querySelectorAll('.filter-row')].map((r) => [...r.querySelectorAll('.tag')].map((t) => t.textContent))
  expect(rows).toEqual([['login', 'nextcloud'], ['smoke']])
  expect(setting).toHaveTextContent('or')
  expect(setting.querySelector('.pill.src.workspace')).toHaveTextContent('workspace')
  expect(container.querySelector('#paneConfig')).toHaveTextContent('never expires')
})

test('unset reads every global flow, from the default, and says it expires (UI-72, UI-74)', async () => {
  const { container } = setup(UNSET)
  const setting = await found(container, '#paneConfig .setting[data-key="flows.global"]')
  expect(setting).toHaveTextContent('every global flow')
  expect(setting.querySelector('.pill.src.default')).toHaveTextContent('default')
  expect(container.querySelector('#paneConfig')).toHaveTextContent('expires a day after its last use')
})

test("how long an unkept workspace lasts is the server's workspace.ttl (UI-74)", async () => {
  const { container } = setup({ ...UNSET, ttl: 3 * 3600 })
  await found(container, '#paneConfig .setting')
  expect(container.querySelector('#paneConfig')).toHaveTextContent('expires 3 hours after its last use')
})

test('an empty filter reads as no global flow (UI-72)', async () => {
  const { container } = setup({ ...SET, config: { 'flows.global': { value: [], source: 'workspace' } } })
  const setting = await found(container, '#paneConfig .setting[data-key="flows.global"]')
  expect(setting).toHaveTextContent('no global flow')
})

test('a config is removed from the tab after a confirm, and the workspace expires again (WS-65)', async () => {
  const { container, calls } = setup(SET, 'config', { 'DELETE /admin/workspaces/k/config': { body: UNSET } })
  await fireEvent.click(await screen.findByRole('button', { name: 'Remove config' }))
  const modal = await found(container, '.modal')
  expect(modal).toHaveTextContent('k/workspace.yaml')
  expect(calls.some((c) => c.method === 'DELETE')).toBe(false)
  const flowLoads = calls.filter((c) => c.path === '/admin/workspaces/k/flows').length
  await fireEvent.click(within(modal).getByRole('button', { name: 'Remove' }))
  await vi.waitFor(() => expect(container.querySelector('.modal')).toBeNull())
  expect(calls.filter((c) => c.method === 'DELETE').map((c) => c.path)).toEqual(['/admin/workspaces/k/config'])
  expect(container.querySelector('#paneConfig')).toHaveTextContent('expires a day after its last use')
  await vi.waitFor(() => expect(calls.filter((c) => c.path === '/admin/workspaces/k/flows').length).toBe(flowLoads + 1))
})

test('with no config there is nothing to remove', async () => {
  const { container } = setup(UNSET)
  await found(container, '#paneConfig .setting')
  expect(screen.queryByRole('button', { name: 'Remove config' })).toBeNull()
})

test('a save writes the YAML and shows what it now is (UI-71)', async () => {
  const { container, calls } = setup(UNSET, 'config', { 'PUT /admin/workspaces/k/config': { body: SET } })
  await fireEvent.click(await screen.findByRole('button', { name: 'Edit YAML' }))
  const editor = (await found(container, '.modal textarea.yaml') as HTMLTextAreaElement)
  await fireEvent.input(editor, { target: { value: SET.text } })
  await fireEvent.click(within(container.querySelector('.modal')!).getByRole('button', { name: 'Save' }))
  await vi.waitFor(() => expect(container.querySelector('.modal')).toBeNull())
  expect(calls.find((c) => c.method === 'PUT')!.body).toEqual({ text: SET.text })
  expect(container.querySelectorAll('#paneConfig .tag')).toHaveLength(3)
})

test('a refused save keeps the editor open with the reason under it (UI-71)', async () => {
  const { container } = setup(UNSET, 'config', {
    'PUT /admin/workspaces/k/config': { status: 400, body: { error: '`colour` is not a setting' } },
  })
  await fireEvent.click(await screen.findByRole('button', { name: 'Edit YAML' }))
  const editor = (await found(container, '.modal textarea.yaml') as HTMLTextAreaElement)
  await fireEvent.input(editor, { target: { value: 'colour: blue\n' } })
  await fireEvent.click(within(container.querySelector('.modal')!).getByRole('button', { name: 'Save' }))
  await vi.waitFor(() => expect(container.querySelector('.modal .refusal')).toHaveTextContent('`colour` is not a setting'))
  expect((await found(container, '.modal textarea.yaml') as HTMLTextAreaElement).value).toBe('colour: blue\n')
  expect(alert).not.toHaveBeenCalled()
})

test('a refused config shows its reason on every tab, with a way into the editor (UI-73)', async () => {
  for (const tab of ['session', 'files', 'flows', 'config'] as Tab[]) {
    const { container, unmount } = setup(BROKEN, tab)
    const banner = await found(container, '#configInvalid')
    expect(banner).toHaveTextContent("This workspace's config is invalid: `colour` is not a setting")
    await fireEvent.click(within(banner).getByRole('button', { name: 'Edit YAML' }))
    expect((await found(container, '.modal textarea.yaml') as HTMLTextAreaElement).value).toBe('colour: blue\n')
    unmount()
  }
})

test('a valid config shows no banner', async () => {
  const { container } = setup(SET, 'files')
  await vi.waitFor(() => expect(container.querySelector('#tabConfig')).toBeInTheDocument())
  await new Promise((r) => setTimeout(r, 0))
  expect(container.querySelector('#configInvalid')).toBeNull()
})

const MAPPED = { ...SET, config: { ...SET.config, 'secrets.entries': { source: 'workspace', value: {
  app: { description: "The app's admin", allowed_urls: ['https://app.example.com'],
    keys: { password: { from: 'file', path: '/mnt/app/password' }, token: { from: 'env', name: 'APP_TOKEN', masked: false } } },
  bare: { allowed_urls: [], keys: { k: { from: 'env', name: 'K' } } },
} } } }

test('unset secrets read no workspace secrets, from the default (UI-72)', async () => {
  const { container } = setup({ ...UNSET, config: { ...UNSET.config, 'secrets.entries': { value: null, source: 'default' } } })
  const setting = await found(container, '#paneConfig .setting[data-key="secrets.entries"]')
  expect(setting).toHaveTextContent('no workspace secrets')
  expect(setting.querySelector('.pill.src.default')).toHaveTextContent('default')
})

test('each mapping by name: its keys by file or env, unmasked, and its sites; never a value (UI-72)', async () => {
  const { container } = setup(MAPPED)
  const setting = await found(container, '#paneConfig .setting[data-key="secrets.entries"]')
  const blocks = [...setting.querySelectorAll('.mapping')]
  expect(blocks.map((b) => b.querySelector('strong')!.textContent)).toEqual(['app', 'bare'])
  expect([...blocks[0].querySelectorAll('.pill')].map((p) => p.textContent)).toEqual(['password · file /mnt/app/password', 'token · env APP_TOKEN · unmasked'])
  expect(blocks[0]).toHaveTextContent("The app's admin")
  expect(blocks[0]).toHaveTextContent('allowed https://app.example.com')
  expect([...blocks[1].querySelectorAll('.pill')].map((p) => p.textContent)).toEqual(['k · env K'])
  expect(blocks[1]).toHaveTextContent('allowed —')
  expect(setting.querySelector('.pill.src.workspace')).toHaveTextContent('workspace')
  expect(setting).not.toHaveTextContent('[object Object]')
})

test('with a config, the top line says it is kept: dormant when unused, never gone (UI-74)', async () => {
  const { container } = setup(MAPPED)
  await found(container, '#paneConfig .setting')
  expect(container.querySelector('#paneConfig')).toHaveTextContent('This workspace has a config, so it never expires: dormant when unused, never gone.')
})
