import { fireEvent, render, screen, within } from '@testing-library/svelte'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { fakeFetch } from '../test/helpers'
import { FakeRfb, FakeSocket, MINT } from '../test/live'
import { networkData, req, stubEventSource } from '../test/capture'
import { createApi } from './api'
import { resetFolds } from './folds.svelte'
import { Live } from './live.svelte'
import WorkspaceDetail from './WorkspaceDetail.svelte'
import { parse, type Tab } from './router.svelte'

/* Sessions as a list (UI-79 to UI-83): every session alike, the head is main,
   and every per-session call names its session. */
const api = createApi({ base: '', token: () => 't', onUnauthorized: () => {} })
beforeEach(() => { history.replaceState(null, '', '/#/workspaces/k'); vi.stubGlobal('alert', vi.fn()) })
afterEach(() => resetFolds())

const now = Date.now() / 1000
const SAM = { name: 'sam', live: true, browser: 'firefox', last_used: now - 240, site_data_rev: 's' }
const TESTER = { name: 'tester', live: true, browser: 'chrome', last_used: now - 60, site_data_rev: 't' }
const ALEX = { name: 'alex', live: false, browser: 'chrome', last_used: now - 2400, site_data_rev: 'a' }
const DEFAULT = { name: 'default', live: true, browser: 'chrome', last_used: now - 600, site_data_rev: 'd' }
const sub = (n: number) => ({ name: 's' + n, live: false, browser: 'chrome', last_used: null, site_data_rev: null })
type Entry = typeof SAM | ReturnType<typeof sub>

/* The list's entries as the admin API answers them: the first is main. */
const listed = (sessions: Entry[]) => sessions.map((s, i) => ({ ...s, main: i === 0 }))
const rowWith = (sessions: Entry[]) => ({
  key: 'k', name: 'mine', kept: true, live: true, attached: true, session_id: 'b1', files_rev: 1, flows_rev: 1,
  files_count: 3, history_count: 4, history_rev: 'h1', sessions: listed(sessions),
})
/* Each session's own row, as `GET …/session?session=<name>` answers it. */
const rowOf = (s: Entry, main: boolean) => ({
  key: 'k', session: s.name, main, live: s.live, attached: s.live, session_id: s.live ? 'g-' + s.name : null, browser: s.browser,
  capture: true, captured: { console: s.name.length, network: 9, errors: 0, failed_requests: 0 }, url: `https://${s.name}.example.test/`, last_used: s.last_used,
})
const file = (name: string) => ({ name, size: 1, url: '/d/' + name, image: false })

const HISTORY = {
  key: 'k', clears: [],
  sites: [
    { site: 'a.example.test', url: 'https://a.example.test/', at: now - 60, saved: null, secrets: [], session: 'tester' },
    { site: 'b.example.test', url: 'https://b.example.test/', at: now - 120, saved: null, secrets: [], session: 'sam' },
    { site: 'c.example.test', url: 'https://c.example.test/', at: now - 180, saved: null, secrets: [], session: 'sam' },
    { site: 'd.example.test', url: 'https://d.example.test/', at: now - 240, saved: null, secrets: [], session: 'alex' },
  ],
}

function setup(sessions: Entry[], props: Record<string, unknown> = {}, routes: Record<string, unknown> = {}) {
  const row = rowWith(sessions)
  const own = (q: URLSearchParams) => {
    const at = sessions.findIndex((s) => s.name === q.get('session'))
    return at < 0 ? { status: 404, body: { error: 'no session of that name' } } : { body: rowOf(sessions[at], at === 0) }
  }
  const net = fakeFetch({
    'GET /admin/workspaces/k/files': { body: { workspace: row, screenshots: [file('s.png')], recordings: [], files: [] } },
    'GET /admin/workspaces/k/files/downloads': (_: RequestInit, q: URLSearchParams) => ({ body: { key: 'k', session: q.get('session'), browser: true, downloads: [file(q.get('session') + '.pdf')] } }),
    'GET /admin/workspaces/k/flows': { body: { enabled: true, flows: [], rev: 1, workspace: 'k' } },
    'GET /admin/workspaces/k/site-data': { body: { key: 'k', saved_at: 0, uri: '', sites: [], details: {} } },
    'GET /admin/workspaces/k/history': { body: HISTORY },
    'GET /admin/workspaces/k/config': { body: { text: null, config: {}, error: null, kept: true, ttl: 86400 } },
    'GET /admin/workspaces/k/session': (_: RequestInit, q: URLSearchParams) => own(q),
    'GET /admin/workspaces/k/console': { body: { capture: true, pages: [], entries: [], count: 0, total: 0, not_kept: { debug: 0 } } },
    'DELETE /admin/workspaces/k/session': { body: { success: true, key: 'k', session_id: 'g' } },
    'POST /admin/workspaces/k/end-all': { body: { success: true, key: 'k', ended: 2 } },
    ...routes,
  } as never)
  const live = new Live(api, '')
  const r = render(WorkspaceDetail, { key: 'k', tab: 'session', flow: undefined, api, live, root: '', liveScript: '', ...props })
  return { ...r, ...net, live }
}
const loaded = (c: HTMLElement) => vi.waitFor(() => expect(c.querySelector('#detailHeader')).toHaveTextContent('mine'))
const sessionOf = (c: { search: string }) => new URLSearchParams(c.search).get('session')
const chipText = (c: Element) => c.textContent!.replace(/\s+/g, ' ').trim()
/* The admin routes that act on one session (UI-18): each must name it. */
const PER_SESSION = /\/admin\/workspaces\/k\/(session|live|console|network|site-data|files\/downloads)(\/|$)/

test('the tabs: Session, Live, Console, Network, Site data, a divider, Files, Flows, Secrets, History, Config', async () => {
  const { container } = setup([SAM])
  const bar = container.querySelector('#workspaceTabs')!
  const seen = [...bar.children].map((e) => (e.matches('button') ? e.firstChild!.textContent!.trim() : '|'))
  expect(seen).toEqual(['Session', 'Live', 'Console', 'Network', 'Site data', '|', 'Files', 'Flows', 'Secrets', 'History', 'Config'])
  expect(bar.querySelector('.divider')).toHaveAttribute('aria-hidden', 'true')
})

test('the masthead: the name, a divider, the chips, and never expires; no browser mark (UI-79)', async () => {
  const { container } = setup([SAM, TESTER])
  await loaded(container)
  const head = container.querySelector('#detailHeader')!
  expect(head.querySelector('strong')).toHaveTextContent('mine')
  expect(head.querySelector('.divider')).not.toBeNull()
  expect(within(head as HTMLElement).getByRole('radiogroup', { name: 'Session' })).toBeInTheDocument()
  expect(head).toHaveTextContent(/never expires$/)
  expect(head).not.toHaveTextContent('kept · config')
  expect(container.querySelector('.bmark')).toBeNull()
  expect(container.querySelector('#sessionBar')).toBeNull()
})

test('one session still has its chip, and is main: End <name>, no End all (UI-80, UI-82)', async () => {
  const { container } = setup([SAM])
  await loaded(container)
  const chips = within(screen.getByRole('radiogroup', { name: 'Session' })).getAllByRole('radio')
  expect(chips.map(chipText)).toEqual(['sam firefox · 4 m'])
  expect(chips[0]).toHaveAttribute('aria-checked', 'true')
  await vi.waitFor(() => expect(container.querySelector('#endBrowser')).toHaveTextContent('End sam'))
  expect(screen.queryByRole('button', { name: 'End all' })).toBeNull()
  expect(screen.queryByText('End browser')).toBeNull()
  expect(container.querySelector('#workspaceCard > .label')).toHaveTextContent('session · sam main')
})

test('chips in list order, each alike: the name, a live dot, browser · age or idle · age (UI-80)', async () => {
  const { container } = setup([SAM, TESTER, ALEX])
  await loaded(container)
  const group = screen.getByRole('radiogroup', { name: 'Session' })
  const chips = within(group).getAllByRole('radio')
  expect(chips.map(chipText)).toEqual(['sam firefox · 4 m', 'tester chrome · 1 m', 'alex idle · 40 m'])
  // The head is picked when the address names none.
  expect(chips.map((c) => c.getAttribute('aria-checked'))).toEqual(['true', 'false', 'false'])
  expect(within(chips[1]).getByRole('img', { name: 'live' })).toBeInTheDocument()
  expect(within(chips[2]).getByRole('img', { name: 'not live' })).toBeInTheDocument()
  // No divider, no label, no accent edge: only the pick stands out.
  expect(new Set(chips.map((c) => c.getAttribute('class')))).toHaveProperty('size', 1)
  expect(group.querySelector('.divider')).toBeNull()
  expect(screen.queryByText('Sub-sessions')).toBeNull()
  expect(container.querySelector('#sessionArea')!.getAttribute('class') ?? '').not.toMatch(/\bsub\b/)
})

test('a session never used reads idle with no age', async () => {
  const { container } = setup([SAM, sub(1)])
  await loaded(container)
  expect(screen.getAllByRole('radio').map(chipText)[1]).toBe('s1 idle')
})

test('past five the rest go in a +N menu, and the picked chip is never hidden in it', async () => {
  const all = [SAM, sub(1), sub(2), sub(3), sub(4), sub(5), sub(6)]
  const { container } = setup(all)
  await loaded(container)
  const group = screen.getByRole('radiogroup', { name: 'Session' })
  expect(within(group).getAllByRole('radio')).toHaveLength(5)
  const more = screen.getByRole('button', { name: '+2' })
  expect(more).toHaveAttribute('aria-expanded', 'false')
  await fireEvent.click(more)
  const items = screen.getAllByRole('menuitem')
  expect(items.map((i) => i.textContent!.trim())).toEqual(['s5', 's6'])
  await fireEvent.click(items[1])
  expect(location.hash).toBe('#/workspaces/k?session=s6')
  const picked = setup(all, { session: 's6' })
  await loaded(picked.container)
  const shown = within(picked.container.querySelector('[role=radiogroup]') as HTMLElement).getAllByRole('radio')
  expect(shown.map((c) => c.querySelector('.name')!.textContent)).toEqual(['sam', 's1', 's2', 's3', 's6'])
})

test('exactly five sessions need no menu', async () => {
  const { container } = setup([SAM, sub(1), sub(2), sub(3), sub(4)])
  await loaded(container)
  expect(screen.queryByRole('button', { name: /^\+/ })).toBeNull()
})

test('chips are a radio group with arrow keys', async () => {
  const { container } = setup([SAM, TESTER, ALEX])
  await loaded(container)
  const [s, t] = screen.getAllByRole('radio')
  expect(s).toHaveAttribute('tabindex', '0')
  expect(t).toHaveAttribute('tabindex', '-1')
  await fireEvent.keyDown(s, { key: 'ArrowRight' })
  expect(location.hash).toBe('#/workspaces/k?session=tester')
})

test('picking the head puts it in the address too: every pick is named alike', async () => {
  history.replaceState(null, '', '/#/workspaces/k/console?session=tester')
  const { container } = setup([SAM, TESTER], { tab: 'console', session: 'tester' })
  await loaded(container)
  await fireEvent.click(screen.getByRole('radio', { name: /sam/ }))
  expect(location.hash).toBe('#/workspaces/k/console?session=sam')
})

test('the picked session is in the address: a reload or a shared link keeps it', () => {
  expect(parse('#/workspaces/k?session=tester')).toMatchObject({ key: 'k', tab: 'session', session: 'tester' })
  expect(parse('#/workspaces/k/console?session=a%20b')).toMatchObject({ tab: 'console', session: 'a b' })
  expect(parse('#/workspaces/k/flows/f1?session=tester')).toMatchObject({ tab: 'flows', flow: 'f1', session: 'tester' })
  expect(parse('#/workspaces/k?session=default')).toMatchObject({ session: 'default' })
  expect((parse('#/workspaces/k/console') as { session?: string }).session).toBeUndefined()
})

test('the main pill is on the head only; the heading always names the session (UI-81)', async () => {
  const { container } = setup([SAM, TESTER], { session: 'tester' })
  await loaded(container)
  await vi.waitFor(() => expect(container.querySelector('#workspaceCard > .label')).toHaveTextContent(/^session · tester$/))
  expect(container.querySelector('#workspaceCard .pill')).toBeNull()
  const head = setup([SAM, TESTER])
  await loaded(head.container)
  await vi.waitFor(() => expect(head.container.querySelector('#workspaceCard > .label')).toHaveTextContent('session · sam main'))
  expect(head.container.querySelectorAll('.pill.main')).toHaveLength(1)
})

test('after a head move, picking default sends ?session=default and shows its own row', async () => {
  // tester took the head from a stale `default` (WS-86): default is a session like any other.
  const { container, calls } = setup([TESTER, DEFAULT], { session: 'default' })
  await loaded(container)
  await vi.waitFor(() => expect(container.querySelector('#workspaceCard')).toHaveTextContent('https://default.example.test/'))
  expect(container.querySelector('#workspaceCard > .label')).toHaveTextContent(/^session · default$/)
  expect(screen.getAllByRole('radio').map((c) => c.querySelector('.name')!.textContent)).toEqual(['tester', 'default'])
  expect(screen.getByRole('radio', { name: /default/ })).toHaveAttribute('aria-checked', 'true')
  const mine = calls.filter((c) => PER_SESSION.test(c.path) && !c.path.endsWith('/downloads'))
  expect(mine.length).toBeGreaterThan(0)
  for (const c of mine) expect(sessionOf(c), c.path).toBe('default')
  vi.stubGlobal('confirm', vi.fn(() => true))
  await fireEvent.click(screen.getByRole('button', { name: 'End default' }))
  await vi.waitFor(() => expect(calls.some((c) => c.method === 'DELETE')).toBe(true))
  expect(calls.find((c) => c.method === 'DELETE')!.search).toBe('?session=default')
})

test('a stale name in the address falls back to the head', async () => {
  const { container } = setup([SAM, TESTER], { session: 'gone' })
  await loaded(container)
  await vi.waitFor(() => expect(container.querySelector('#workspaceCard > .label')).toHaveTextContent('session · sam main'))
  expect(screen.getByRole('radio', { name: /sam/ })).toHaveAttribute('aria-checked', 'true')
})

test('every per-session call names its session, on every session tab', async () => {
  stubEventSource()
  FakeSocket.all = []
  vi.stubGlobal('WebSocket', FakeSocket)
  const viewable = (q: URLSearchParams) => ({ body: { ...rowOf(q.get('session') === 'sam' ? SAM : TESTER, q.get('session') === 'sam'), ran: { version: '4', node: 'n', live_view: true } } })
  const r = setup([SAM, TESTER], {}, {
    'GET /admin/workspaces/k/network': { body: networkData }, 'GET /admin/workspaces/k/live': { body: { ...MINT } },
    'GET /admin/workspaces/k/session': (_: RequestInit, q: URLSearchParams) => viewable(q),
  })
  await loaded(r.container)
  for (const tab of ['console', 'network', 'site-data', 'live', 'files', 'session'] as Tab[]) {
    await r.rerender({ tab, viewer: async () => ({ RFB: FakeRfb as never }) })
    if (tab === 'live') await vi.waitFor(() => expect(FakeSocket.all).toHaveLength(1))
    await new Promise((done) => setTimeout(done, 0))
  }
  await vi.waitFor(() => expect(r.calls.some((c) => c.path === '/admin/workspaces/k/console')).toBe(true))
  const per = r.calls.filter((c) => PER_SESSION.test(c.path))
  expect(new Set(per.map((c) => c.path.replace('/admin/workspaces/k/', '')))).toEqual(new Set(['session', 'console', 'network', 'site-data', 'live', 'files/downloads']))
  for (const c of per) expect(sessionOf(c), c.path).not.toBeNull()
})

test('an empty list: No sessions yet. on the session tabs, the workspace tabs as ever, no End (UI-80, UI-82)', async () => {
  const { container, calls } = setup([], { tab: 'session' })
  await loaded(container)
  expect(container.querySelector('#noSessions')).toHaveTextContent('No sessions yet.')
  expect(container.querySelector('#noSessions')).not.toHaveAttribute('hidden')
  expect(screen.queryByRole('radiogroup')).toBeNull()
  expect(container.querySelector('#endBrowser')).toBeNull()
  expect(container.querySelector('#endAll')).toBeNull()
  expect(container.querySelector('#detailHeader .divider')).toBeNull()
  // The workspace tabs work as ever.
  await vi.waitFor(() => expect(container.querySelector('#screenshotsCount')).toHaveTextContent('1'))
  await vi.waitFor(() => expect(container.querySelectorAll('#paneHistory section.section')).toHaveLength(4))
  expect(calls.filter((c) => PER_SESSION.test(c.path))).toEqual([])
})

test('End <name> names the picked session and ends only it', async () => {
  vi.stubGlobal('confirm', vi.fn(() => true))
  const { container, calls } = setup([SAM, TESTER], { session: 'tester' })
  await loaded(container)
  await vi.waitFor(() => expect(container.querySelector('#endBrowser')).not.toBeDisabled())
  const end = screen.getByRole('button', { name: 'End tester' })
  // In the toolbar, opposite ← Workspaces.
  expect(end.parentElement).toBe(container.querySelector('#back')!.parentElement)
  await fireEvent.click(end)
  expect(confirm).toHaveBeenCalledWith('End the tester browser? Its session is kept — whatever the browser was holding is lost.')
  await vi.waitFor(() => expect(calls.some((c) => c.method === 'DELETE')).toBe(true))
  const del = calls.find((c) => c.method === 'DELETE')!
  expect(del.path + del.search).toBe('/admin/workspaces/k/session?session=tester')
})

test('End all lists each session by name, then ends them all', async () => {
  const { container, calls } = setup([SAM, TESTER, ALEX])
  await loaded(container)
  await fireEvent.click(screen.getByRole('button', { name: 'End all' }))
  const sheet = document.querySelector('.modal') as HTMLElement
  expect(sheet).toHaveTextContent('End every session’s browser')
  expect([...sheet.querySelectorAll('.names li')].map((li) => li.textContent)).toEqual(['sam · firefox', 'tester · chrome', 'alex · idle, no browser'])
  await fireEvent.click(within(sheet).getByRole('button', { name: 'End 2 browsers' }))
  await vi.waitFor(() => expect(calls.some((c) => c.method === 'POST' && c.path === '/admin/workspaces/k/end-all')).toBe(true))
  expect(calls.find((c) => c.path === '/admin/workspaces/k/end-all')!.search).toBe('')
})

test('History filters by its own session control, all by default', async () => {
  const { container } = setup([SAM, TESTER, ALEX], { tab: 'history', session: 'tester' })
  await loaded(container)
  const sites = () => [...container.querySelectorAll('#paneHistory section.section')]
  await vi.waitFor(() => expect(sites()).toHaveLength(4))
  const filter = screen.getByRole('combobox', { name: 'Session' }) as HTMLSelectElement
  // The chips do not drive it.
  expect(filter.value).toBe('')
  expect(within(filter).getAllByRole('option').map((o) => o.textContent)).toEqual(['All sessions', 'sam', 'tester', 'alex'])
  await fireEvent.change(filter, { target: { value: 'tester' } })
  expect(sites()).toHaveLength(1)
  expect(sites()[0]).toHaveTextContent('a.example.test')
  expect(container.querySelector('#paneHistory')).toHaveTextContent('1 of 4')
})

test('an entry with no session is default’s, keyed and filtered like any other', async () => {
  const saved = { cookies: 1, local: 0, session: 0 }
  const old = {
    key: 'k', clears: [],
    sites: [
      { site: 'b.example.test', url: 'https://b.example.test/t', at: now - 60, saved, secrets: [], session: 'tester' },
      { site: 'b.example.test', url: 'https://b.example.test/d', at: now - 120, saved, secrets: [] },
    ],
  }
  const { container } = setup([TESTER, DEFAULT], { tab: 'history' }, { 'GET /admin/workspaces/k/history': { body: old } })
  await loaded(container)
  const sites = () => [...container.querySelectorAll('#paneHistory section.section')]
  await vi.waitFor(() => expect(sites()).toHaveLength(2))
  expect(sites().map((s) => s.id)).toEqual(['visit-k:b.example.test@testerSection', 'visit-k:b.example.test@defaultSection'])
  await fireEvent.change(screen.getByRole('combobox', { name: 'Session' }), { target: { value: 'default' } })
  expect(sites()).toHaveLength(1)
  expect(sites()[0]).toHaveTextContent('https://b.example.test/d')
  // Its pill opens default's Site data, named like any other session.
  await fireEvent.click(within(sites()[0] as HTMLElement).getByRole('button', { name: /in Site data/ }))
  expect(location.hash).toBe('#/workspaces/k/site-data/b.example.test?session=default')
})

test('with only one session History has no session filter', async () => {
  const { container } = setup([SAM], { tab: 'history' })
  await vi.waitFor(() => expect(container.querySelectorAll('#paneHistory section.section')).toHaveLength(4))
  expect(screen.queryByRole('combobox', { name: 'Session' })).toBeNull()
})

test('Files lists every session’s downloads alike, each through its own route', async () => {
  const { container, calls } = setup([SAM, TESTER], { tab: 'files' })
  await loaded(container)
  const groups = () => [...container.querySelectorAll('#downloads .group')]
  await vi.waitFor(() => expect(groups()).toHaveLength(2))
  expect(groups().map((g) => g.getAttribute('data-session'))).toEqual(['sam', 'tester'])
  expect(groups()[0]).toHaveTextContent('sam.pdf')
  expect(groups()[1]).toHaveTextContent('tester.pdf')
  const reads = calls.filter((c) => c.path === '/admin/workspaces/k/files/downloads').map(sessionOf)
  expect(new Set(reads)).toEqual(new Set(['sam', 'tester']))
  expect(container.querySelector('#downloadsCount')).toHaveTextContent('2')
  // The workspace's own files name no session.
  for (const c of calls.filter((x) => x.path === '/admin/workspaces/k/files')) expect(c.search).toBe('')
})

test('Files with one session has no group labels, and its downloads are still its own route’s', async () => {
  const { container, calls } = setup([SAM], { tab: 'files' })
  await vi.waitFor(() => expect(container.querySelector('#downloadsCount')).toHaveTextContent('1'))
  expect(container.querySelector('#downloads .group')).toBeNull()
  expect(container.querySelector('#downloads')).toHaveTextContent('sam.pdf')
  expect(calls.filter((c) => c.path === '/admin/workspaces/k/files/downloads').map(sessionOf)).toEqual(['sam'])
})

const SITE = {
  key: 'k', saved_at: 1, uri: '',
  sites: [{ site: 't.example.test', uri: '', cookies: 1, storage: [] }],
  details: { 't.example.test': { site: 't.example.test', uri: '', cookies: [], storage: [], own_cookies: ['x'], kept_shared: [] } },
}
const WORKSPACE_ONLY = ['/admin/workspaces/k/flows', '/admin/workspaces/k/history', '/admin/workspaces/k/config', '/admin/workspaces/k/files']

test('picking a chip changes the session tabs and not Files', async () => {
  history.replaceState(null, '', '/#/workspaces/k/console')
  const r = setup([SAM, TESTER], { tab: 'console' })
  await loaded(r.container)
  await vi.waitFor(() => expect(r.calls.some((c) => c.path === '/admin/workspaces/k/console')).toBe(true))
  expect(sessionOf(r.calls.find((c) => c.path === '/admin/workspaces/k/console')!)).toBe('sam')
  const mark = r.calls.length
  await fireEvent.click(screen.getByRole('radio', { name: /tester/ }))
  expect(location.hash).toBe('#/workspaces/k/console?session=tester')
  await r.rerender({ session: 'tester' })
  await vi.waitFor(() => expect(r.calls.slice(mark).some((c) => c.path === '/admin/workspaces/k/console')).toBe(true))
  const fresh = r.calls.slice(mark)
  for (const p of ['console', 'site-data', 'session']) {
    const c = fresh.find((x) => x.path === '/admin/workspaces/k/' + p)
    expect(c, p).toBeDefined()
    expect(sessionOf(c!), p).toBe('tester')
  }
  for (const c of fresh.filter((x) => WORKSPACE_ONLY.includes(x.path))) expect(c.search).not.toContain('session')
  await vi.waitFor(() => expect(r.container.querySelector('#consoleTotal')).toHaveTextContent('6'))
  // A tab click keeps the pick in the address.
  await fireEvent.click(screen.getByRole('tab', { name: /Network/ }))
  expect(location.hash).toBe('#/workspaces/k/network?session=tester')
})

test('a request detail and its body are the picked session’s', async () => {
  stubEventSource()
  const detail = { ...req({ id: '1.1', status: 200 }), uri: 'session://tester/network/1.1', request_headers: [], response_headers: [] }
  const body = { id: '1.1', uri: 'session://tester/network/1.1', mime: 'text/plain', size: 2, binary: false, text: 'hi', truncated: false }
  const { calls } = setup([SAM, TESTER], { tab: 'network', session: 'tester', request: '1.1' }, {
    'GET /admin/workspaces/k/network/1.1': { body: detail },
    'POST /admin/workspaces/k/network/1.1/body': { body },
  })
  await fireEvent.click(await screen.findByRole('button', { name: 'Fetch body' }))
  await vi.waitFor(() => expect(calls.some((c) => c.method === 'POST')).toBe(true))
  const get = calls.find((c) => c.path === '/admin/workspaces/k/network/1.1')!
  const post = calls.find((c) => c.method === 'POST' && c.path.endsWith('/body'))!
  expect([sessionOf(get), sessionOf(post)]).toEqual(['tester', 'tester'])
  expect(screen.getByText('session://tester/network/1.1')).toBeInTheDocument()
})

test('the live view mints for the picked session', async () => {
  FakeSocket.all = []
  vi.stubGlobal('WebSocket', FakeSocket)
  const { calls } = setup([SAM, TESTER], { tab: 'live', session: 'tester', viewer: async () => ({ RFB: FakeRfb as never }) }, {
    'GET /admin/workspaces/k/session': { body: { ...rowOf(TESTER, false), ran: { version: '4', node: 'n', live_view: true } } },
    'GET /admin/workspaces/k/live': { body: { ...MINT } },
  })
  await vi.waitFor(() => expect(FakeSocket.all).toHaveLength(1))
  expect(sessionOf(calls.find((c) => c.path === '/admin/workspaces/k/live')!)).toBe('tester')
})

test('Site data forgets and clears in the picked session', async () => {
  const { container, calls } = setup([SAM, TESTER], { tab: 'site-data', session: 'tester' }, {
    'GET /admin/workspaces/k/site-data': { body: SITE },
    'DELETE /admin/workspaces/k/site-data/t.example.test': { body: { forgotten: {} } },
    'DELETE /admin/workspaces/k/site-data': { body: { cleared: [] } },
  })
  await vi.waitFor(() => expect(container.querySelector('#paneSiteData section')).not.toBeNull())
  expect(sessionOf(calls.find((c) => c.method === 'GET' && c.path === '/admin/workspaces/k/site-data')!)).toBe('tester')
  const modal = () => document.querySelector('.modal') as HTMLElement
  await fireEvent.click(within(container.querySelector('#paneSiteData section') as HTMLElement).getByRole('button', { name: 'Forget' }))
  await fireEvent.click(within(modal()).getByRole('button', { name: 'Forget' }))
  await vi.waitFor(() => expect(calls.some((c) => c.method === 'DELETE' && c.path.endsWith('/t.example.test'))).toBe(true))
  await fireEvent.click(within(container.querySelector('#paneSiteData .bar') as HTMLElement).getByRole('button', { name: 'Clear' }))
  await fireEvent.click(within(modal()).getByRole('button', { name: 'Clear' }))
  await vi.waitFor(() => expect(calls.some((c) => c.method === 'DELETE' && c.path === '/admin/workspaces/k/site-data')).toBe(true))
  for (const c of calls.filter((x) => x.method === 'DELETE')) expect(sessionOf(c)).toBe('tester')
})

test('Keep on a session’s download names that session', async () => {
  const { container, calls } = setup([SAM, TESTER], { tab: 'files' }, {
    'POST /admin/workspaces/k/files/downloads/tester.pdf/keep': { body: {} },
  })
  await vi.waitFor(() => expect(container.querySelector('#downloads [data-session=tester]')).toHaveTextContent('tester.pdf'))
  await fireEvent.click(within(container.querySelector('#downloads [data-session=tester]') as HTMLElement).getByRole('button', { name: /Keep/ }))
  await vi.waitFor(() => expect(calls.some((c) => c.method === 'POST')).toBe(true))
  expect(sessionOf(calls.find((c) => c.method === 'POST')!)).toBe('tester')
})

test('each session’s downloads have their own Clear, live only, naming the session', async () => {
  const { container, calls } = setup([SAM, TESTER, ALEX], { tab: 'files' }, {
    'DELETE /admin/workspaces/k/files/downloads': { status: 500, body: { error: 'grid said no' } },
  })
  await vi.waitFor(() => expect(container.querySelector('#downloads [data-session=tester]')).toHaveTextContent('tester.pdf'))
  expect(container.querySelector('#clearDownloads')).toBeNull()
  expect(container.querySelector('#clearDownloads-sam')).not.toBeDisabled()
  expect(container.querySelector('#clearDownloads-tester')).not.toBeDisabled()
  expect(container.querySelector('#clearDownloads-alex')).toBeDisabled()
  await fireEvent.click(container.querySelector('#clearDownloads-tester')!)
  const sheet = document.querySelector('.modal') as HTMLElement
  expect(sheet).toHaveTextContent('Clear tester downloads')
  expect(sheet).toHaveTextContent('the tester session’s browser')
  expect(sheet.querySelectorAll('li')).toHaveLength(1)
  await fireEvent.click(within(sheet).getByRole('button', { name: /Clear 1 file/ }))
  await vi.waitFor(() => expect(alert).toHaveBeenCalledWith('grid said no'))
  expect(calls.filter((c) => c.method === 'DELETE').map((c) => c.path + c.search)).toEqual(['/admin/workspaces/k/files/downloads?session=tester'])
})

test('the Session tab shows the picked session’s last page, a link only for http(s)', async () => {
  const { container } = setup([SAM, TESTER])
  await vi.waitFor(() => expect(container.querySelector('#workspaceCard')).toHaveTextContent('https://sam.example.test/'))
  expect(within(container.querySelector('#workspaceCard') as HTMLElement).getByRole('link', { name: 'https://sam.example.test/' })).toHaveAttribute('rel', 'noopener noreferrer')
  const r = setup([SAM, TESTER], { tab: 'session', session: 'tester' }, {
    'GET /admin/workspaces/k/session': { body: { ...rowOf(TESTER, false), url: 'javascript:x' } },
  })
  await vi.waitFor(() => expect(r.container.querySelector('#workspaceCard')).toHaveTextContent('javascript:x'))
  expect(within(r.container.querySelector('#workspaceCard') as HTMLElement).queryByRole('link')).toBeNull()
})

test('a head move shows only as the new order: no banner', async () => {
  const { container, live } = setup([SAM, TESTER])
  await loaded(container)
  live.data = { workspaces: [rowWith([TESTER, SAM])] }
  await vi.waitFor(() => expect(screen.getAllByRole('radio').map((c) => c.querySelector('.name')!.textContent)).toEqual(['tester', 'sam']))
  // The address named none, so the page shows the new head.
  await vi.waitFor(() => expect(container.querySelector('#workspaceCard > .label')).toHaveTextContent('session · tester main'))
  expect(container.querySelector('#detailView')).not.toHaveTextContent(/moved|took|now main|head/i)
})
