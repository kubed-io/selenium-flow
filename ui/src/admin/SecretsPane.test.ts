import { fireEvent, render, screen } from '@testing-library/svelte'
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
  vi.useFakeTimers({ toFake: ['setTimeout', 'setInterval', 'Date'] })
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
