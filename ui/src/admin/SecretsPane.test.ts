import { fireEvent, render, screen, within } from '@testing-library/svelte'
import { afterEach, expect, test, vi } from 'vitest'
import { fakeFetch } from '../test/helpers'
import { createApi } from './api'
import SecretsPane from './SecretsPane.svelte'

const api = createApi({ base: '', token: () => 't', onUnauthorized: () => {} })

test('Loading…, then a card per secret with keys, allowed and source (S1)', async () => {
  fakeFetch({ 'GET /admin/secrets': { body: {
    enabled: true,
    secrets: [
      { name: 'admin', description: 'The token.', keys: ['token'], restricted: true, allowed_urls: ['https://a'],
        origins: [{ source: 'filesystem', location: '/s/admin' }] },
      { name: 'open', keys: ['k'], restricted: false, refused: 'no allowed sites are declared, so it cannot be used: add an `_allowed_urls` file.' },
      { name: 'bad', keys: ['k'], allowed_urls_rejected: ['ftp://x'] },
    ],
  } } })
  const { container } = render(SecretsPane, { api })
  expect(screen.getByText('Loading…')).toBeInTheDocument()
  await vi.waitFor(() => expect(screen.getByRole('heading', { name: 'Secrets' })).toBeInTheDocument())
  const [admin, open, bad] = container.querySelectorAll('.card.secret')
  expect(admin).toHaveTextContent('🔑admin')
  expect(admin).toHaveTextContent('allowedhttps://a')
  expect(admin).toHaveTextContent('fromfilesystem · /s/admin')
  expect(open.querySelector('.pill.warn')).toHaveTextContent('unusable until fixed')
  expect(open).toHaveTextContent('no allowed sites are declared, so it cannot be used')
  expect(open).toHaveTextContent('allowed—')
  expect(open).not.toHaveTextContent('any site')
  expect(bad.querySelector('.pill.warn')).toHaveTextContent('unusable until fixed')
  expect(bad).toHaveTextContent('allowed_urls: ftp://x')
})

test('config secrets: key sources, every origin, and the two new warnings', async () => {
  fakeFetch({ 'GET /admin/secrets': { body: {
    enabled: true,
    secrets: [
      { name: 'grafana', keys: ['password'], restricted: true, allowed_urls: ['https://g'],
        origins: [{ source: 'filesystem', location: '/secrets' }, { source: 'config', location: '/etc/c.yaml' }],
        key_sources: { password: { from: 'filesystem' } } },
      { name: 'admin', keys: ['token'], restricted: true, allowed_urls: ['https://s'],
        origins: [{ source: 'config', location: '/etc/c.yaml' }], key_sources: { token: { from: 'env', name: 'AUTH_TOKEN' } } },
      { name: 'demo', keys: ['password'], restricted: true, allowed_urls: ['http://l'], inline_keys: ['password'],
        origins: [{ source: 'config', location: '/etc/c.yaml' }], key_sources: { password: { from: 'value' } } },
      { name: 'github', keys: ['token'], restricted: true, allowed_urls: ['https://github.com'],
        keys_unresolved: [{ key: 'token', reason: 'env GITHUB_TOKEN is not set' }],
        origins: [{ source: 'config', location: '/etc/c.yaml' }], key_sources: { token: { from: 'env', name: 'GITHUB_TOKEN' } } },
    ],
  } } })
  const { container } = render(SecretsPane, { api })
  await vi.waitFor(() => expect(screen.getByRole('heading', { name: 'Secrets' })).toBeInTheDocument())
  const [grafana, admin, demo, github] = container.querySelectorAll('.card.secret')
  expect(grafana).toHaveTextContent('fromfilesystem · /secrets + config · /etc/c.yaml')
  expect(grafana).toHaveTextContent('keyspassword')  // a directory key stays bare
  expect(admin).toHaveTextContent('token · env AUTH_TOKEN')
  expect(demo.querySelector('.pill.warn')).toHaveTextContent('inline value')
  expect(demo).toHaveTextContent('password · value')
  expect(github.querySelector('.pill.warn')).toHaveTextContent('key unresolved')
  expect(github).toHaveTextContent('token: env GITHUB_TOKEN is not set')
})

test('a key set masked: false says so on its pill', async () => {
  fakeFetch({ 'GET /admin/secrets': { body: {
    enabled: true,
    secrets: [
      { name: 'ldap', keys: ['password', 'username'], restricted: true, allowed_urls: ['https://l'],
        origins: [{ source: 'filesystem', location: '/secrets' }, { source: 'config', location: '/etc/c.yaml' }],
        key_sources: { password: { from: 'filesystem' }, username: { from: 'filesystem', masked: false } } },
    ],
  } } })
  const { container } = render(SecretsPane, { api })
  await vi.waitFor(() => expect(screen.getByRole('heading', { name: 'Secrets' })).toBeInTheDocument())
  const pills = [...container.querySelectorAll('.card.secret .pill')].map((p) => p.textContent)
  expect(pills).toContain('password')
  expect(pills).toContain('username · unmasked')
})

test('an unleashed secret with an inline key shows both its warnings, not just one', async () => {
  fakeFetch({ 'GET /admin/secrets': { body: {
    enabled: true,
    secrets: [
      { name: 'wide-open', keys: ['k'], restricted: false, refused: 'no allowed sites are declared, so it cannot be used: add `allowed_urls`.', inline_keys: ['k'],
        key_sources: { k: { from: 'value' } } },
    ],
  } } })
  const { container } = render(SecretsPane, { api })
  await vi.waitFor(() => expect(screen.getByRole('heading', { name: 'Secrets' })).toBeInTheDocument())
  const [card] = container.querySelectorAll('.card.secret')
  const pills = Array.from(card.querySelectorAll('.pill.warn')).map((p) => p.textContent)
  expect(pills).toContain('inline value')
  expect(pills).toContain('unusable until fixed')
  expect(pills).not.toContain('any site')
})

test('a broken leash and unresolved keys both show, not just the leash', async () => {
  fakeFetch({ 'GET /admin/secrets': { body: {
    enabled: true,
    secrets: [
      { name: 'both', keys: ['token'], restricted: true, allowed_urls_rejected: ['ftp://x'],
        keys_unresolved: [{ key: 'token', reason: 'env GITHUB_TOKEN is not set' }] },
    ],
  } } })
  const { container } = render(SecretsPane, { api })
  await vi.waitFor(() => expect(screen.getByRole('heading', { name: 'Secrets' })).toBeInTheDocument())
  const [both] = container.querySelectorAll('.card.secret')
  expect(both).toHaveTextContent('allowed_urls: ftp://x')
  expect(both).toHaveTextContent('token: env GITHUB_TOKEN is not set')
})

test('off, and an error (S1)', async () => {
  fakeFetch({ 'GET /admin/secrets': { body: { enabled: false, secrets: [] } } })
  const r = render(SecretsPane, { api })
  await vi.waitFor(() => expect(screen.getByText('No secrets yet.')).toBeInTheDocument())
  expect(screen.getByRole('heading', { name: 'Secrets' })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Add temp secret' })).toBeInTheDocument()
  r.unmount()
  fakeFetch({ 'GET /admin/secrets': { status: 500, body: { error: 'nope' } } })
  render(SecretsPane, { api })
  await vi.waitFor(() => expect(screen.getByText('nope')).toHaveClass('error'))
})

test('two entries sharing a name both render, one global and one from a workspace', async () => {
  fakeFetch({ 'GET /admin/secrets': { body: {
    enabled: true,
    secrets: [
      { name: 'login', keys: ['k'], restricted: true, allowed_urls: ['https://a'], scope: 'global' },
      { name: 'login', keys: ['k'], scope: 'workspace', workspace: 'a', refused: 'a global secret has this name.' },
    ],
  } } })
  const { container } = render(SecretsPane, { api })
  await vi.waitFor(() => expect(screen.getByRole('heading', { name: 'Secrets' })).toBeInTheDocument())
  expect(container.querySelectorAll('.card.secret')).toHaveLength(2)
})

test('a data-dir server with no secret anywhere says No secrets yet.', async () => {
  fakeFetch({ 'GET /admin/secrets': { body: { enabled: true, secrets: [] } } })
  render(SecretsPane, { api })
  await vi.waitFor(() => expect(screen.getByText('No secrets yet.')).toBeInTheDocument())
  expect(screen.getByRole('heading', { name: 'Secrets' })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Add temp secret' })).toBeInTheDocument()
})

afterEach(() => { vi.useRealTimers() })

const now = () => Math.floor(Date.now() / 1000)
const temp = (name: string, over = {}) => ({ name, keys: ['k'], restricted: true, allowed_urls: ['https://app.example.com'],
  origins: [{ source: 'temp', location: 'global' }], key_sources: { k: { from: 'temp' } },
  temp: true, ttl: 86400, expires_at: now() + 18 * 3600, encrypted: false, scope: 'global', ...over })
const mounted = (name: string, over = {}) => ({ name, keys: ['k'], restricted: true, allowed_urls: ['https://a.example.com'],
  origins: [{ source: 'filesystem', location: '/s/' + name }], scope: 'global', ...over })
const ready = () => vi.waitFor(() => expect(screen.getByRole('heading', { name: 'Secrets' })).toBeInTheDocument())
const names = (c: HTMLElement) => [...c.querySelectorAll('.card.secret strong')].map((e) => e.textContent)

test('cards wear their scope, and a temp one its pill and countdown (UI-85)', async () => {
  fakeFetch({ 'GET /admin/secrets': { body: { enabled: true, count: 3, secrets: [
    mounted('m'), temp('g'), temp('w', { scope: 'workspace', workspace: 'desk' }),
  ] } } })
  const { container } = render(SecretsPane, { api })
  await ready()
  const [m, g, w] = container.querySelectorAll('.card.secret')
  expect(m.querySelector('.pill.scope')).toHaveTextContent('global')
  expect(m.querySelector('.pill.temp')).toBeNull()
  expect(m.querySelector('.expires')).toBeNull()
  expect(g.querySelector('.pill.scope')).toHaveTextContent('global')
  expect(g.querySelector('.pill.temp')).toHaveTextContent('temp')
  expect(g.querySelector('.expires')).toHaveTextContent('expires in 18 h')
  expect([...g.querySelectorAll('.fact .pill')].map((p) => p.textContent)).toEqual(['k'])
  expect(w.querySelector('.pill.src.workspace')).toHaveTextContent('desk')
})

test('the scope filter: all, global, then each workspace, sorted (UI-85)', async () => {
  fakeFetch({ 'GET /admin/secrets': { body: { enabled: true, count: 3, secrets: [
    mounted('a-global'), mounted('d-card', { scope: 'workspace', workspace: 'desk' }), mounted('p-card', { scope: 'workspace', workspace: 'app' }),
  ] } } })
  const { container } = render(SecretsPane, { api })
  await ready()
  expect([...container.querySelectorAll('.tags .tag')].map((b) => b.textContent)).toEqual(['all', 'global', 'app', 'desk'])
  expect(screen.getByRole('button', { name: 'all' })).toHaveAttribute('aria-pressed', 'true')
  await fireEvent.click(screen.getByRole('button', { name: 'desk' }))
  expect(names(container)).toEqual(['d-card'])
  expect(screen.getByRole('button', { name: 'desk' })).toHaveAttribute('aria-pressed', 'true')
  expect(screen.getByRole('button', { name: 'all' })).toHaveAttribute('aria-pressed', 'false')
  await fireEvent.click(screen.getByRole('button', { name: 'global' }))
  expect(names(container)).toEqual(['a-global'])
  await fireEvent.click(screen.getByRole('button', { name: 'all' }))
  expect(names(container)).toEqual(['a-global', 'd-card', 'p-card'])
})

test('a picked workspace gone from the listing falls back to all', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'setInterval', 'Date'] })
  let listing: unknown[] = [mounted('a-global'), mounted('d-card', { scope: 'workspace', workspace: 'desk' }),
    temp('soon', { expires_at: now() + 60 })]
  fakeFetch({ 'GET /admin/secrets': () => ({ body: { enabled: true, count: listing.length, secrets: listing } }) })
  const { container } = render(SecretsPane, { api })
  await vi.advanceTimersByTimeAsync(0)
  await fireEvent.click(screen.getByRole('button', { name: 'desk' }))
  expect(names(container)).toEqual(['d-card'])
  listing = [mounted('a-global')]
  await vi.advanceTimersByTimeAsync(61_000)
  expect(screen.queryByRole('button', { name: 'desk' })).toBeNull()
  expect(screen.getByRole('button', { name: 'all' })).toHaveAttribute('aria-pressed', 'true')
  expect(names(container)).toEqual(['a-global'])
})

test('the plaintext warning shows only when the flag is true, beside an enabled button (UI-87)', async () => {
  const body = (t?: unknown) => ({ enabled: true, count: 1, secrets: [mounted('m')], ...(t ? { temp: t } : {}) })
  fakeFetch({ 'GET /admin/secrets': { body: body({ engine: 'redis', encrypted: false, warn_plaintext: true }) } })
  const a = render(SecretsPane, { api })
  await ready()
  expect(a.container.querySelector('.plaintext')).toHaveTextContent('Temp secret values are stored unencrypted on this server.')
  expect(screen.getByRole('button', { name: 'Add temp secret' })).toBeEnabled()
  a.unmount()
  fakeFetch({ 'GET /admin/secrets': { body: body({ engine: 'redis', encrypted: true, warn_plaintext: false }) } })
  const b = render(SecretsPane, { api })
  await ready()
  expect(b.container.querySelector('.plaintext')).toBeNull()
  b.unmount()
  fakeFetch({ 'GET /admin/secrets': { body: body() } })
  const c = render(SecretsPane, { api })
  await ready()
  expect(c.container.querySelector('.plaintext')).toBeNull()
})

test('the pane says what it holds, and never a value', async () => {
  fakeFetch({ 'GET /admin/secrets': { body: { enabled: true, count: 1, secrets: [mounted('m')] } } })
  render(SecretsPane, { api })
  await ready()
  expect(screen.getByText('What flows can type without anyone seeing it: names, keys and where each may be used, never a value.')).toBeInTheDocument()
})

test('a shadowed temp secret and the secret that holds its name both render', async () => {
  fakeFetch({ 'GET /admin/secrets': { body: { enabled: true, count: 2, secrets: [
    mounted('login'),
    temp('login', { refused: 'a mounted or configured secret is named `login`: rename one.' }),
  ] } } })
  const { container } = render(SecretsPane, { api })
  await ready()
  expect(container.querySelectorAll('.card.secret')).toHaveLength(2)
  expect(screen.getByText(/a mounted or configured secret is named `login`/)).toBeInTheDocument()
})

test('a temp secret reaching zero drops its card and reloads the listing', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'setInterval', 'Date'] })
  let listing: unknown[] = [mounted('m'), temp('soon', { expires_at: now() + 60 })]
  const { calls } = fakeFetch({ 'GET /admin/secrets': () => ({ body: { enabled: true, count: listing.length, secrets: listing } }) })
  const { container } = render(SecretsPane, { api })
  await vi.advanceTimersByTimeAsync(0)
  expect(names(container)).toEqual(['m', 'soon'])
  listing = [mounted('m')]
  await vi.advanceTimersByTimeAsync(61_000)
  expect(names(container)).toEqual(['m'])
  expect(calls.filter((c) => c.method === 'GET' && c.path === '/admin/secrets')).toHaveLength(2)
})

test('a temp secret the server still lists after its expiry stays hidden and reloads once', async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'setInterval', 'Date'] })
  const listing = [mounted('m'), temp('soon', { expires_at: now() + 60 })]
  const { calls } = fakeFetch({ 'GET /admin/secrets': { body: { enabled: true, count: 2, secrets: listing } } })
  const { container } = render(SecretsPane, { api })
  await vi.advanceTimersByTimeAsync(0)
  await vi.advanceTimersByTimeAsync(61_000)
  expect(names(container)).toEqual(['m'])
  await vi.advanceTimersByTimeAsync(10 * 60_000)
  expect(names(container)).toEqual(['m'])
  expect(calls.filter((c) => c.path === '/admin/secrets')).toHaveLength(2)
})

test('a countdown months away does not reload at once', async () => {
  // setInterval stays real: the 30 s redraw would fire 259,200 times in 90 days.
  vi.useFakeTimers({ toFake: ['setTimeout', 'Date'] })
  const { calls } = fakeFetch({ 'GET /admin/secrets': { body: { enabled: true, count: 1, secrets: [
    temp('long', { expires_at: now() + 90 * 86400 }),
  ] } } })
  render(SecretsPane, { api })
  await vi.advanceTimersByTimeAsync(0)
  await vi.advanceTimersByTimeAsync(1000)
  expect(calls.filter((c) => c.path === '/admin/secrets')).toHaveLength(1)
  await vi.advanceTimersByTimeAsync(2 ** 31 - 1)
  expect(calls.filter((c) => c.path === '/admin/secrets')).toHaveLength(1)
  await vi.advanceTimersByTimeAsync(90 * 86400 * 1000 - 2 ** 31 + 5000)
  expect(calls.filter((c) => c.path === '/admin/secrets')).toHaveLength(2)
})

// Task 4: adding, moving and deleting on the top-level tab.
const modalEl = () => document.querySelector('.modal') as HTMLElement
const inModal = () => within(modalEl())
const typeInto = (el: HTMLElement, value: string) => fireEvent.input(el, { target: { value } })
const addBody = { enabled: true, count: 1, secrets: [mounted('m')], temp: { engine: 'redis', encrypted: false, warn_plaintext: true } }
const openAdd = async () => { await fireEvent.click(screen.getByRole('button', { name: 'Add temp secret' })) }
const fill = async (sites = 'https://app.example.com', rows: [string, string][] = [['password', 'hunter2 ']]) => {
  await typeInto(inModal().getByLabelText('Name'), ' app ')
  for (let i = 0; i < rows.length; i++) {
    if (i >= inModal().getAllByLabelText('Key name').length) await fireEvent.click(inModal().getByRole('button', { name: '+ key' }))
    await typeInto(inModal().getAllByLabelText('Key name')[i], rows[i][0])
    await typeInto(inModal().getAllByLabelText('Value')[i], rows[i][1])
  }
  await typeInto(inModal().getByLabelText('Allowed sites'), sites)
}
const confirmAdd = () => fireEvent.click(inModal().getByRole('button', { name: 'Add' }))
const alerts = () => vi.spyOn(window, 'alert').mockImplementation(() => {})
const posts = (calls: { method: string; path: string; body?: unknown }[]) => calls.filter((c) => c.method === 'POST')

afterEach(() => { vi.restoreAllMocks() })

test('the add dialog: password values, empty sites with the hint, 24 hours, the global scope line (UI-86)', async () => {
  fakeFetch({ 'GET /admin/secrets': { body: addBody } })
  render(SecretsPane, { api })
  await ready()
  await openAdd()
  const m = inModal()
  expect(modalEl().querySelector('.head')).toHaveTextContent('Add temp secret')
  const value = m.getByLabelText('Value')
  expect(value).toHaveAttribute('type', 'password')
  expect(value).toHaveAttribute('autocomplete', 'new-password')
  const sites = m.getByLabelText('Allowed sites')
  expect(sites).toHaveValue('')
  expect(sites).toHaveAttribute('placeholder', 'https://app.example.com')
  expect(m.getByText('Required. One origin per line: scheme, host and port, no path.')).toBeInTheDocument()
  const ttl = m.getByLabelText('Expires after unused for')
  expect(ttl).toHaveValue('86400')
  expect([...ttl.querySelectorAll('option')].map((o) => o.textContent)).toEqual(['1 hour', '24 hours', '7 days', '30 days', '90 days'])
  expect(m.getByText('Global: every workspace can use it.')).toBeInTheDocument()
  expect(m.queryByRole('button', { name: 'Remove key' })).toBeNull()
  await fireEvent.click(m.getByRole('button', { name: '+ key' }))
  expect(m.getAllByLabelText('Key name')).toHaveLength(2)
  expect(m.getAllByRole('button', { name: 'Remove key' })).toHaveLength(2)
  expect(m.getAllByLabelText('Value').every((v) => v.getAttribute('type') === 'password')).toBe(true)
})

test('Add sends the body to POST /admin/secrets, clears the values and reloads', async () => {
  const said = alerts()
  const { calls } = fakeFetch({
    'GET /admin/secrets': { body: addBody },
    'POST /admin/secrets': { status: 201, body: { added: 'app', scope: 'global', entry: {} } },
  })
  render(SecretsPane, { api })
  await ready()
  await openAdd()
  await fill()
  await fireEvent.change(inModal().getByLabelText('Expires after unused for'), { target: { value: '604800' } })
  await confirmAdd()
  await vi.waitFor(() => expect(modalEl()).toBeNull())
  expect(posts(calls).map((c) => [c.path, c.body])).toEqual([['/admin/secrets', {
    name: 'app', description: '', keys: { password: 'hunter2 ' }, allowed_urls: ['https://app.example.com'], ttl: 604800,
  }]])
  await vi.waitFor(() => expect(calls.filter((c) => c.method === 'GET' && c.path === '/admin/secrets')).toHaveLength(2))
  await openAdd()
  expect(inModal().getByLabelText('Value')).toHaveValue('')
  expect(inModal().getByLabelText('Name')).toHaveValue('')
  expect(document.body.textContent).not.toContain('hunter2')
  expect([...document.querySelectorAll('input, textarea')].map((e) => (e as HTMLInputElement).value)).not.toContain('hunter2 ')
  expect(location.href).not.toContain('hunter2')
  expect(JSON.stringify(said.mock.calls)).not.toContain('hunter2')
})

test('missing fields are refused before anything is sent', async () => {
  const { calls } = fakeFetch({ 'GET /admin/secrets': { body: addBody } })
  render(SecretsPane, { api })
  await ready()
  await openAdd()
  await fill('')
  await confirmAdd()
  await vi.waitFor(() => expect(document.querySelector('.modal .refusal'))
    .toHaveTextContent('Fill in a name, at least one key with its value, and at least one allowed site.'))
  expect(posts(calls)).toHaveLength(0)
})

test('two keys of one name are refused before anything is sent', async () => {
  const { calls } = fakeFetch({ 'GET /admin/secrets': { body: addBody } })
  render(SecretsPane, { api })
  await ready()
  await openAdd()
  await fill('https://app.example.com', [['k', 'a'], [' k', 'b']])
  await confirmAdd()
  await vi.waitFor(() => expect(document.querySelector('.modal .refusal')).toHaveTextContent('Two keys are named `k`.'))
  expect(posts(calls)).toHaveLength(0)
})

test('a refused add keeps the dialog open with what was typed (UI-86)', async () => {
  const said = alerts()
  let status = 400
  const { calls } = fakeFetch({
    'GET /admin/secrets': { body: addBody },
    'POST /admin/secrets': () => ({ status, body: { error: status === 400 ? '`allowed_urls` names no site: x' : 'a secret named `app` already exists' } }),
  })
  render(SecretsPane, { api })
  await ready()
  await openAdd()
  await fill()
  await confirmAdd()
  await vi.waitFor(() => expect(document.querySelector('.modal .refusal')).toHaveTextContent('`allowed_urls` names no site: x'))
  expect(inModal().getByLabelText('Name')).toHaveValue(' app ')
  expect(inModal().getByLabelText('Value')).toHaveValue('hunter2 ')
  status = 409
  await confirmAdd()
  await vi.waitFor(() => expect(document.querySelector('.modal .refusal')).toHaveTextContent('a secret named `app` already exists'))
  expect(inModal().getByLabelText('Name')).toHaveValue(' app ')
  expect(said).not.toHaveBeenCalled()
  expect(posts(calls)).toHaveLength(2)
})

test('cancel clears the values', async () => {
  fakeFetch({ 'GET /admin/secrets': { body: addBody } })
  render(SecretsPane, { api })
  await ready()
  await openAdd()
  await typeInto(inModal().getByLabelText('Value'), 'hunter2')
  await fireEvent.click(inModal().getByRole('button', { name: 'Cancel' }))
  expect(modalEl()).toBeNull()
  await openAdd()
  expect(inModal().getByLabelText('Value')).toHaveValue('')
})

const actionBody = { enabled: true, count: 3, secrets: [
  mounted('m'), temp('g'), temp('w', { scope: 'workspace', workspace: 'desk' }),
] }
const acts = (c: HTMLElement) => [...c.querySelectorAll('.card.secret')].map((card) =>
  [...card.querySelectorAll('.acts button')].map((b) => b.hasAttribute('data-move') ? 'move' : b.hasAttribute('data-drop') ? 'drop' : '?'))

test('a global temp secret offers Delete; a workspace one Move and Delete; a mapped one nothing (UI-85)', async () => {
  fakeFetch({ 'GET /admin/secrets': { body: { ...actionBody, secrets: [...actionBody.secrets,
    mounted('map', { scope: 'workspace', workspace: 'desk' })] } } })
  const { container } = render(SecretsPane, { api })
  await ready()
  expect(acts(container)).toEqual([[], ['drop'], ['move', 'drop'], []])
  const [, g, w] = container.querySelectorAll('.card.secret')
  expect(g.querySelector('[data-drop]')).toHaveAttribute('aria-label', 'Delete this secret')
  expect(g.querySelector('[data-drop]')).toHaveClass('danger')
  expect(w.querySelector('[data-move]')).toHaveAttribute('aria-label', 'Move to global')
})

test('Delete asks, then sends the scope\'s DELETE and reloads (UI-44)', async () => {
  const { calls } = fakeFetch({
    'GET /admin/secrets': { body: actionBody },
    'DELETE /admin/secrets/g': { body: { deleted: 'g' } },
    'DELETE /admin/workspaces/desk/secrets/w': { body: { deleted: 'w' } },
  })
  const { container } = render(SecretsPane, { api })
  await ready()
  const del = () => calls.filter((c) => c.method === 'DELETE').map((c) => c.path)
  const [, g, w] = container.querySelectorAll('.card.secret')
  await fireEvent.click(g.querySelector('[data-drop]')!)
  expect(modalEl().querySelector('.head')).toHaveTextContent('Delete this temp secret?')
  expect(modalEl()).toHaveTextContent('It is removed from the store for good. There is no undo.')
  expect(modalEl().querySelector('.names li')).toHaveTextContent('global / g')
  expect(del()).toEqual([])
  await fireEvent.click(inModal().getByRole('button', { name: 'Delete' }))
  await vi.waitFor(() => expect(modalEl()).toBeNull())
  expect(del()).toEqual(['/admin/secrets/g'])
  await vi.waitFor(() => expect(calls.filter((c) => c.method === 'GET')).toHaveLength(2))
  await fireEvent.click(w.querySelector('[data-drop]')!)
  expect(modalEl().querySelector('.names li')).toHaveTextContent('desk / w')
  await fireEvent.click(inModal().getByRole('button', { name: 'Delete' }))
  await vi.waitFor(() => expect(del()).toEqual(['/admin/secrets/g', '/admin/workspaces/desk/secrets/w']))
  await vi.waitFor(() => expect(calls.filter((c) => c.method === 'GET')).toHaveLength(3))
})

test('Move to global asks, then posts {to: global} and reloads (UI-44)', async () => {
  const { calls } = fakeFetch({
    'GET /admin/secrets': { body: actionBody },
    'POST /admin/workspaces/desk/secrets/w/move': { body: { moved: 'w', from: 'workspace', workspace: 'desk', name: 'w' } },
  })
  const { container } = render(SecretsPane, { api })
  await ready()
  await fireEvent.click(container.querySelector('[data-move]')!)
  expect(modalEl().querySelector('.head')).toHaveTextContent('Move to global')
  expect(modalEl()).toHaveTextContent('It moves into the global scope, where every workspace\'s agent can use it. It keeps its sites and its time left.')
  expect(modalEl().querySelector('.names li')).toHaveTextContent('desk / w')
  expect(posts(calls)).toHaveLength(0)
  await fireEvent.click(inModal().getByRole('button', { name: 'Move' }))
  await vi.waitFor(() => expect(modalEl()).toBeNull())
  expect(posts(calls).map((c) => [c.path, c.body])).toEqual([['/admin/workspaces/desk/secrets/w/move', { to: 'global' }]])
  await vi.waitFor(() => expect(calls.filter((c) => c.method === 'GET')).toHaveLength(2))
})

test('a refused move alerts the server\'s words and leaves the box open (UI-43)', async () => {
  const said = alerts()
  const { calls } = fakeFetch({
    'GET /admin/secrets': { body: actionBody },
    'POST /admin/workspaces/desk/secrets/w/move': { status: 409, body: { error: 'a global secret is named `w`' } },
  })
  const { container } = render(SecretsPane, { api })
  await ready()
  await fireEvent.click(container.querySelector('[data-move]')!)
  await fireEvent.click(inModal().getByRole('button', { name: 'Move' }))
  await vi.waitFor(() => expect(said).toHaveBeenCalledWith('a global secret is named `w`'))
  expect(modalEl()).not.toBeNull()
  expect(calls.filter((c) => c.method === 'GET')).toHaveLength(1)
})
