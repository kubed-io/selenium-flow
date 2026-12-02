import { expect, test, vi } from 'vitest'
import { deferred, fakeFetch } from '../test/helpers'
import { createApi } from './api'
import { NO_FILES, WorkspaceModel } from './workspace.svelte'

const api = createApi({ base: '', token: () => 't', onUnauthorized: () => {} })
const shot = (name: string) => ({ name, size: 1, url: '/' + name, image: true })
const files = (over = {}) => ({ workspace: { key: 'k', live: true, session_id: 'b1', files_rev: 1, flows_rev: 1 }, screenshots: [shot('a.png')], files: [], ...over })
/* One session's entry in a pushed row, as the admin API lists it. */
const entry = (name: string, over = {}) => ({ name, main: name === 'sam', live: true, browser: 'chrome', last_used: 100, site_data_rev: 's1', ...over })

test('a load paints the rows and the header (F2, D1)', async () => {
  fakeFetch({ 'GET /admin/workspaces/k/files': { body: files() } })
  const m = new WorkspaceModel('k', api)
  expect(m.view).toBeNull()
  expect(m.files).toBe(NO_FILES) // nothing for the clears to act on yet
  await m.loadFiles()
  expect(m.view!.screenshots.map((f) => f.name)).toEqual(['a.png'])
  expect(m.row.session_id).toBe('b1')
  expect(m.files).not.toBe(NO_FILES)
})

test('a failed load leaves nothing actionable behind (F7)', async () => {
  fakeFetch({ 'GET /admin/workspaces/k/files': { status: 500, body: { error: 'boom' } } })
  const m = new WorkspaceModel('k', api)
  await m.loadFiles()
  expect(m.files).toBe(NO_FILES)
  expect(m.filesError).toBe('boom')
  expect(m.flowsBlanked).toBe(true)
})

test('dispose: an answer after the workspace left never paints (D4)', async () => {
  const late = deferred<{ body: unknown }>()
  fakeFetch({ 'GET /admin/workspaces/k/files': () => late.promise })
  const m = new WorkspaceModel('k', api)
  const load = m.loadFiles()
  m.dispose()
  late.resolve({ body: files() }); await load
  expect(m.view).toBeNull()
})

test('dispose is final: a load asked for afterwards goes nowhere (D4)', async () => {
  const { calls } = fakeFetch({})
  const m = new WorkspaceModel('k', api)
  m.dispose()
  await m.loadFiles()
  await m.loadFlows(() => null, () => {})
  await m.loadFlow('login')
  expect(calls).toEqual([])
  expect(m.loadingFiles).toBe(false)
})

test('filesSettled sees the newest data even when the poll overtook the caller (X3, the Keep race)', async () => {
  const keeps = deferred<{ body: unknown }>()
  const polls = deferred<{ body: unknown }>()
  let n = 0
  fakeFetch({ 'GET /admin/workspaces/k/files': () => (++n === 1 ? keeps.promise : polls.promise) })
  const m = new WorkspaceModel('k', api)
  // The lightbox's refresh after a Keep: its own reload, then the newest.
  const refreshed = (async () => { await m.loadFiles(); await m.filesSettled(); return m.files })()
  void m.loadFiles()                                   // the poll's, overtaking it
  keeps.resolve({ body: files() })                     // Keep's own load stands down unpainted
  await new Promise((r) => setTimeout(r, 0))
  polls.resolve({ body: files({ screenshots: [shot('b.png')] }) })
  expect((await refreshed).screenshots.map((f) => f.name)).toEqual(['b.png'])
})

test('a pushed row refetches files only when the stamp moves (F8)', async () => {
  const { calls } = fakeFetch({ 'GET /admin/workspaces/k/site-data': { body: { sites: [], details: {} } }, 'GET /admin/workspaces/k/history': { body: { key: 'k', sites: [] } }, 'GET /admin/workspaces/k/files': { body: files() }, 'GET /admin/workspaces/k/flows': { body: { enabled: true, flows: [], rev: 1 } } })
  const m = new WorkspaceModel('k', api)
  await m.loadFiles(); await m.loadFlows(() => null, () => {})
  const before = calls.length
  m.onPushed({ workspaces: [{ key: 'k', live: true, session_id: 'b1', files_rev: 1, flows_rev: 1 }] }, () => null, () => {}, () => {})
  expect(calls.length).toBe(before)
  m.onPushed({ workspaces: [{ key: 'k', live: true, session_id: 'b1', files_rev: 2, flows_rev: 1 }] }, () => null, () => {}, () => {})
  expect(calls.length).toBe(before + 1)
})

test('a pushed row refetches flows only when flows_rev moves (F8, W7)', async () => {
  const { calls } = fakeFetch({ 'GET /admin/workspaces/k/site-data': { body: { sites: [], details: {} } }, 'GET /admin/workspaces/k/history': { body: { key: 'k', sites: [] } }, 'GET /admin/workspaces/k/files': { body: files() }, 'GET /admin/workspaces/k/flows': { body: { enabled: true, flows: [], rev: 1 } } })
  const m = new WorkspaceModel('k', api)
  await m.loadFiles(); await m.loadFlows(() => null, () => {})
  const flowLoads = () => calls.filter((c) => c.path === '/admin/workspaces/k/flows').length
  const fileLoads = () => calls.filter((c) => c.path === '/admin/workspaces/k/files').length
  m.onPushed({ workspaces: [{ key: 'k', live: true, session_id: 'b1', files_rev: 1, flows_rev: 1 }] }, () => null, () => {}, () => {})
  expect(flowLoads()).toBe(1)
  m.onPushed({ workspaces: [{ key: 'k', live: true, session_id: 'b1', files_rev: 1, flows_rev: 2 }] }, () => null, () => {}, () => {})
  expect(flowLoads()).toBe(2)
  expect(fileLoads()).toBe(1) // the files stamp did not move
})

test("a session's browser coming or going drops its download overlays and reloads every session's downloads", async () => {
  const row = (live: boolean) => ({ key: 'k', live: true, session_id: 'b1', files_rev: 1, flows_rev: 1, sessions: [entry('sam'), entry('tester', { live })] })
  let tester = true
  const { calls } = fakeFetch({
    'GET /admin/workspaces/k/files': () => ({ body: files({ workspace: row(tester) }) }),
    'GET /admin/workspaces/k/flows': { body: { enabled: true, flows: [], rev: 1 } },
    'GET /admin/workspaces/k/files/downloads': { body: { key: 'k', browser: true, downloads: [shot('d.pdf')] } },
  })
  const m = new WorkspaceModel('k', api, 'sam')
  await m.loadFiles(); await m.filesSettled()
  calls.length = 0
  const changed = vi.fn()
  const push = (live: boolean) => { tester = live; m.onPushed({ workspaces: [row(live)] }, () => null, () => {}, changed) }
  const loads = (session: string) => calls.filter((c) => c.path === '/admin/workspaces/k/files/downloads' && new URLSearchParams(c.search).get('session') === session).length
  expect(m.downloads.tester.map((f) => f.name)).toEqual(['d.pdf'])
  push(true)                                       // nothing moved
  expect(changed).not.toHaveBeenCalled()
  expect([loads('sam'), loads('tester')]).toEqual([0, 0])
  push(false)                                      // tester's browser went
  expect(changed).toHaveBeenCalledOnce()
  expect(m.downloads).toEqual({})
  await m.filesSettled()
  expect([loads('sam'), loads('tester')]).toEqual([1, 1])
  // No call reads downloads without naming its session.
  expect(calls.filter((c) => c.path.endsWith('/downloads') && !new URLSearchParams(c.search).get('session'))).toEqual([])
})

test('a pushed row for another workspace, or none, changes nothing', () => {
  fakeFetch({})
  const m = new WorkspaceModel('k', api)
  m.onPushed({ workspaces: [{ key: 'other' }] }, () => null, () => {}, () => {})
  expect(m.row).toEqual({ key: 'k' })
})

test('an open flow that vanished from the listing is closed (W7)', async () => {
  fakeFetch({ 'GET /admin/workspaces/k/flows': { body: { enabled: true, flows: [{ name: 'b', step_count: 1 }], rev: 2 } } })
  const m = new WorkspaceModel('k', api)
  const vanished = vi.fn()
  await m.loadFlows(() => 'a', vanished)
  expect(vanished).toHaveBeenCalledOnce()
  expect(m.flowDoc).toBeNull()
})

test('a still-listed open flow reloads its document (W7)', async () => {
  fakeFetch({
    'GET /admin/workspaces/k/flows': { body: { enabled: true, flows: [{ name: 'a', step_count: 1 }], rev: 2 } },
    'GET /admin/workspaces/k/flows/a': { body: { name: 'a', steps: [] } },
  })
  const m = new WorkspaceModel('k', api)
  await m.loadFlows(() => 'a', () => {})
  await vi.waitFor(() => expect(m.flowDoc?.name).toBe('a'))
})

test('a pushed row refetches the history only when history_rev moves', async () => {
  const { calls } = fakeFetch({
    'GET /admin/workspaces/k/history': { body: { key: 'k', sites: [] } },
    'GET /admin/workspaces/k/files': { body: files() },
    'GET /admin/workspaces/k/flows': { body: { enabled: true, flows: [], rev: 1 } },
  })
  const m = new WorkspaceModel('k', api)
  const loads = () => calls.filter((c) => c.path === '/admin/workspaces/k/history').length
  const push = (rev: string) => m.onPushed({ workspaces: [{ key: 'k', live: true, session_id: 'b1', files_rev: 1, flows_rev: 1, history_rev: rev }] }, () => null, () => {}, () => {})
  push('h1')
  expect(loads()).toBe(1)
  push('h1')
  expect(loads()).toBe(1)
  push('h2')
  expect(loads()).toBe(2)
})

test('a pushed save loads the history once too: its saved pills are snapshot data', async () => {
  const { calls } = fakeFetch({
    'GET /admin/workspaces/k/site-data': { body: { sites: [], details: {} } },
    'GET /admin/workspaces/k/history': { body: { key: 'k', sites: [] } },
    'GET /admin/workspaces/k/files': { body: files() },
    'GET /admin/workspaces/k/flows': { body: { enabled: true, flows: [], rev: 1 } },
  })
  const m = new WorkspaceModel('k', api, 'sam')
  const loads = (tab: string) => calls.filter((c) => c.path === '/admin/workspaces/k/' + tab).length
  const push = (site_data_rev: string) => m.onPushed({ workspaces: [{ key: 'k', live: true, session_id: 'b1', files_rev: 1, flows_rev: 1, history_rev: 'h1', sessions: [entry('sam', { site_data_rev })] }] }, () => null, () => {}, () => {})
  push('s1')
  expect([loads('site-data'), loads('history')]).toEqual([1, 1])
  push('s2')                                       // a save on the current page: no new origin, no new top URL
  expect([loads('site-data'), loads('history')]).toEqual([2, 2])
  push('s2')
  expect([loads('site-data'), loads('history')]).toEqual([2, 2])
})

test('a pushed navigation reloads Site data too: its rows are in history order', async () => {
  const { calls } = fakeFetch({
    'GET /admin/workspaces/k/site-data': { body: { sites: [], details: {} } },
    'GET /admin/workspaces/k/history': { body: { key: 'k', sites: [] } },
    'GET /admin/workspaces/k/files': { body: files() },
    'GET /admin/workspaces/k/flows': { body: { enabled: true, flows: [], rev: 1 } },
  })
  const m = new WorkspaceModel('k', api, 'sam')
  const loads = (tab: string) => calls.filter((c) => c.path === '/admin/workspaces/k/' + tab).length
  const push = (history_rev: string) => m.onPushed({ workspaces: [{ key: 'k', live: true, session_id: 'b1', files_rev: 1, flows_rev: 1, history_rev, sessions: [entry('sam')] }] }, () => null, () => {}, () => {})
  push('h1')
  push('h2')                                       // another site on top: no save, no Forget
  expect([loads('site-data'), loads('history')]).toEqual([2, 2])
})

test('both revs moving in one push is still one history load', async () => {
  const { calls } = fakeFetch({
    'GET /admin/workspaces/k/site-data': { body: { sites: [], details: {} } },
    'GET /admin/workspaces/k/history': { body: { key: 'k', sites: [] } },
    'GET /admin/workspaces/k/files': { body: files() },
    'GET /admin/workspaces/k/flows': { body: { enabled: true, flows: [], rev: 1 } },
  })
  const m = new WorkspaceModel('k', api, 'sam')
  const loads = (tab: string) => calls.filter((c) => c.path === '/admin/workspaces/k/' + tab).length
  const push = (rev: string) => m.onPushed({ workspaces: [{ key: 'k', live: true, session_id: 'b1', files_rev: 1, flows_rev: 1, history_rev: rev, sessions: [entry('sam', { site_data_rev: rev })] }] }, () => null, () => {}, () => {})
  push('1')
  push('2')
  expect([loads('site-data'), loads('history')]).toEqual([2, 2])
})


test("a save in the picked session reloads its Site data, and History's pills", async () => {
  const { calls } = fakeFetch({
    'GET /admin/workspaces/k/site-data': { body: { sites: [], details: {} } },
    'GET /admin/workspaces/k/history': { body: { key: 'k', sites: [] } },
    'GET /admin/workspaces/k/files': { body: files() },
    'GET /admin/workspaces/k/files/downloads': { body: { key: 'k', session: 'tester', browser: true, downloads: [] } },
    'GET /admin/workspaces/k/flows': { body: { enabled: true, flows: [], rev: 1 } },
    'GET /admin/workspaces/k/session': { body: { key: 'k', session: 'tester' } },
  })
  const m = new WorkspaceModel('k', api, 'tester')
  const loads = (tab: string, session: string | null) =>
    calls.filter((c) => c.path === '/admin/workspaces/k/' + tab && new URLSearchParams(c.search).get('session') === session).length
  const push = (tester: string) => m.onPushed({ workspaces: [{ key: 'k', live: true, session_id: 'b1', files_rev: 1, flows_rev: 1, history_rev: 'h1', sessions: [entry('default'), entry('tester', { site_data_rev: tester })] }] }, () => null, () => {}, () => {})
  push('t1')
  expect([loads('site-data', 'tester'), loads('history', null)]).toEqual([1, 1])
  push('t2')                                       // tester saved: default's rev stands
  expect([loads('site-data', 'tester'), loads('history', null)]).toEqual([2, 2])
  push('t2')
  expect([loads('site-data', 'tester'), loads('history', null)]).toEqual([2, 2])
})

test('a Files failure still loads Site data and History: they read the store, not the Grid', async () => {
  const { calls } = fakeFetch({
    'GET /admin/workspaces/k/files': { status: 503, body: { error: 'the Grid is unreachable' } },
    'GET /admin/workspaces/k/site-data': { body: { sites: [], details: {} } },
    'GET /admin/workspaces/k/history': { body: { key: 'k', sites: [], clears: [] } },
  })
  const m = new WorkspaceModel('k', api, 'sam')
  await m.loadFiles()
  await vi.waitFor(() => expect(m.history).not.toBeNull())
  expect(m.siteData).not.toBeNull()
  const loads = (tab: string) => calls.filter((c) => c.path === '/admin/workspaces/k/' + tab).length
  expect([loads('site-data'), loads('history')]).toEqual([1, 1])
})

test('a pushed row reloads the config only when config_rev moves: a hand edit reaches the tab and its banner', async () => {
  const { calls } = fakeFetch({
    'GET /admin/workspaces/k/files': { body: files() },
    'GET /admin/workspaces/k/flows': { body: { enabled: true, flows: [], rev: 1 } },
    'GET /admin/workspaces/k/config': { body: { text: null, config: {}, error: null, kept: false, ttl: 86400 } },
  })
  const m = new WorkspaceModel('k', api)
  await m.loadConfig()
  const loads = () => calls.filter((c) => c.path === '/admin/workspaces/k/config').length
  const push = (rev: string) => m.onPushed({ workspaces: [{ key: 'k', live: true, session_id: 'b1', files_rev: 1, flows_rev: 1, config_rev: rev }] }, () => null, () => {}, () => {})
  push('')
  expect(loads()).toBe(1)
  push('')
  expect(loads()).toBe(1)
  push('1-20-5')
  expect(loads()).toBe(2)
  push('1-20-5')
  expect(loads()).toBe(2)
})

test("the picked session's row reloads only when its own entry moves", async () => {
  const { calls } = fakeFetch({
    'GET /admin/workspaces/k/session': { body: { key: 'k', session: 'tester' } },
    'GET /admin/workspaces/k/site-data': { body: { sites: [], details: {} } },
    'GET /admin/workspaces/k/history': { body: { key: 'k', sites: [] } },
    'GET /admin/workspaces/k/files/downloads': { body: { key: 'k', downloads: [] } },
  })
  const m = new WorkspaceModel('k', api, 'tester')
  const loads = () => calls.filter((c) => c.path === '/admin/workspaces/k/session').map((c) => new URLSearchParams(c.search).get('session'))
  const push = (sam: object, tester: object) => m.onPushed({ workspaces: [{ key: 'k', history_rev: 'h1', sessions: [entry('sam', sam), entry('tester', tester)] }] }, () => null, () => {}, () => {})
  push({}, {})
  expect(loads()).toEqual(['tester'])
  push({ last_used: 200 }, {})                     // another session's call
  expect(loads()).toEqual(['tester'])
  push({ last_used: 200 }, { last_used: 300 })     // a call in tester
  push({ last_used: 200 }, { last_used: 300, live: false })
  expect(loads()).toEqual(['tester', 'tester', 'tester'])
})

test('with no session nothing per session is asked for', async () => {
  const { calls } = fakeFetch({ 'GET /admin/workspaces/k/history': { body: { key: 'k', sites: [] } } })
  const m = new WorkspaceModel('k', api)
  m.onPushed({ workspaces: [{ key: 'k', history_rev: 'h1', sessions: [] }] }, () => null, () => {}, () => {})
  await m.loadSession(); await m.loadSiteData(); await m.loadDownloads()
  const perSession = ['/session', '/site-data', '/files/downloads', '/live', '/console', '/network']
  expect(calls.filter((c) => perSession.some((p) => c.path.endsWith(p)))).toEqual([])
  expect(m.sessionRow).toBeNull()
  expect(m.siteData).toBeNull()
})
