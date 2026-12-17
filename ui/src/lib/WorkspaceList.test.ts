import { fireEvent, render, screen } from '@testing-library/svelte'
import { expect, test, vi } from 'vitest'
import WorkspaceList from './WorkspaceList.svelte'

const now = Date.now() / 1000
const entry = (name: string, live: boolean, browser: string | null, ago: number | null) =>
  ({ name, main: false, live, browser, last_used: ago === null ? null : now - ago, site_data_rev: null })
const row = { key: 'k1', name: 'claudecode', browser: 'chrome', version: '140', session_id: 'abc', live: true, counts: { downloads: 0, screenshots: 2, files: 1 }, url: 'https://x.y/', sessions: [entry('sam', true, 'chrome', 180)] }

test('No workspaces yet.', () => {
  render(WorkspaceList, { data: { workspaces: [] } })
  expect(screen.getByText('No workspaces yet.')).toBeInTheDocument()
})

test('a card: name pill, no browser mark, open count, meta, url (L3, UI-83, frozen selector)', () => {
  const { container } = render(WorkspaceList, { data: { workspaces: [row, { key: 'k2', owner: 'stdio', sessions: [entry('t', false, 'chrome', 60)] }] } })
  const [card, idle] = container.querySelectorAll('.card')
  expect(container.querySelector('.bmark')).toBeNull()
  expect(card.querySelector('span.pill.name')).toHaveTextContent('claudecode')
  expect(card.querySelector('.pill.live')).toHaveTextContent('1 open')
  expect(card).toHaveTextContent('chrome 140 · 2 screenshots · 1 file')
  expect(card.querySelector('.url')).toHaveTextContent('https://x.y/')
  expect(idle.querySelector('.pill.live')).toBeNull()
  expect(idle).toHaveTextContent('idle')
  expect(idle.querySelector('.pill.name')).toHaveTextContent('stdio')
})

test('the state pill counts open browsers, and reads no sessions for an empty list (UI-83)', () => {
  const two = { key: 'a', sessions: [entry('sam', true, 'chrome', 60), entry('tester', true, 'firefox', 60), entry('alex', false, null, 600)] }
  const { container } = render(WorkspaceList, { data: { workspaces: [two, { key: 'b', sessions: [] }, { key: 'c' }] } })
  const [a, b, c] = container.querySelectorAll('.card')
  expect(a.querySelector('.pill.live')).toHaveTextContent('2 open')
  expect(b.querySelector('.pill:not(.name)')).toHaveTextContent('no sessions')
  expect(c.querySelector('.pill:not(.name)')).toHaveTextContent('no sessions')
  expect(b.querySelector('.subs')).toBeNull()
})

test('a row the Grid did not list reads unknown', () => {
  const { container } = render(WorkspaceList, { data: { workspaces: [{ key: 'k', attached: true, grid_listed: false, live: false, sessions: [entry('sam', false, 'chrome', 60)] }] } })
  expect(container.querySelector('.card .pill:not(.name)')).toHaveTextContent('unknown')
  expect(container.querySelector('.pill.live')).toBeNull()
})

test('picking is optional; without it the cards are plain (L3)', async () => {
  const onpick = vi.fn()
  const r1 = render(WorkspaceList, { data: { workspaces: [row] }, onpick })
  expect(r1.container.querySelector('.card')).toHaveClass('click')
  await fireEvent.click(r1.container.querySelector('.card')!)
  expect(onpick).toHaveBeenCalledWith('k1')
  r1.unmount()

  const { container } = render(WorkspaceList, { data: { workspaces: [row] } })
  const card = container.querySelector('.card')!
  expect(card).not.toHaveClass('click')
  await expect(fireEvent.click(card)).resolves.not.toThrow()
  expect(onpick).toHaveBeenCalledTimes(1)
})

test('the card class attribute is exactly "card", or "card click" when pickable (frozen selector)', () => {
  const r1 = render(WorkspaceList, { data: { workspaces: [row] }, onpick: () => {} })
  expect(r1.container.querySelector('.card')!.getAttribute('class')).toBe('card click')
  r1.unmount()
  const { container } = render(WorkspaceList, { data: { workspaces: [row] } })
  expect(container.querySelector('.card')!.getAttribute('class')).toBe('card')
})

test('a card wears the capture pills after live and idle', () => {
  render(WorkspaceList, { data: { workspaces: [
    { key: 'a', live: true, capture: true, capturing: true },
    { key: 'b', live: false, capture: true, capturing: false },
    { key: 'c', live: false, capture: false },
  ] } })
  expect(screen.getByText('● capture')).toHaveClass('pill', 'capture')
  expect(screen.getByText('capture paused')).toHaveClass('pill', 'capture-paused')
  expect(screen.getAllByText(/capture/)).toHaveLength(2)
})

test('an unlisted row shows capture as on (ruling 5)', () => {
  render(WorkspaceList, { data: { workspaces: [{ key: 'k', attached: true, grid_listed: false, live: false, capture: true, capturing: false, sessions: [entry('sam', false, 'chrome', 60)] }] } })
  expect(screen.getByText('● capture')).toBeInTheDocument()
  expect(screen.queryByText('capture paused')).toBeNull()
})

const H = 3600, NOW = Date.now() / 1000
test('a dormant row is dimmed, pilled dormant, with no state pill, capture pill or chips (UI-83)', () => {
  const { container } = render(WorkspaceList, { data: { workspaces: [
    { key: 'd', state: 'dormant', capture: true, capturing: true, sessions: [entry('sam', false, 'chrome', 60)] },
  ] }, onpick: () => {} })
  const card = container.querySelector('.card')!
  expect(card).toHaveAttribute('data-state', 'dormant')
  expect(card.getAttribute('class')).toBe('card click')
  expect(card.querySelector('.pill.dormant')).toHaveTextContent('dormant')
  expect(card).not.toHaveTextContent('idle')
  expect(card.querySelector('.pill.capture')).toBeNull()
  expect(card.querySelector('.subs')).toBeNull()
})
test('a kept workspace says what keeps it in its meta line (UI-74)', () => {
  const { container } = render(WorkspaceList, { data: { workspaces: [
    { key: 'a', kept: true, kept_by: [{ kind: 'config', count: 1, until: null }, { kind: 'flows', count: 3, until: null }] },
    { key: 'b', kept_by: [{ kind: 'temp_secrets', count: 1, until: NOW + 18 * H }] },
    { key: 'c', kept_by: [{ kind: 'files', count: 1, until: null }, { kind: 'temp_secrets', count: 2, until: NOW + H }] },
    { key: 'e' },
  ] } })
  const [a, b, c, e] = container.querySelectorAll('.card')
  expect(a).toHaveTextContent('kept by config, 3 flows')
  expect(a).not.toHaveTextContent('expires')
  expect(b).toHaveTextContent('kept by 1 temp secret · expires in 18 h')
  expect(c).toHaveTextContent('kept by 1 kept file, 2 temp secrets')
  expect(c).not.toHaveTextContent('expires')
  expect(e).not.toHaveTextContent('kept')
  expect(container.querySelector('.pill.kept')).toBeNull()
})
test('a keep with no count reads its bare words', () => {
  const { container } = render(WorkspaceList, { data: { workspaces: [{ key: 'a', kept_by: [{ kind: 'flows', count: 0, until: null }] }] } })
  expect(container.querySelector('.card')).toHaveTextContent('kept by flows')
  expect(container.querySelector('.card')).not.toHaveTextContent('0 flows')
})

test('a card lists every session in list order: a dot, the name, its browser and age (UI-83)', () => {
  const sessions = [entry('sam', true, 'firefox', 240), entry('tester', true, 'chrome', 60), entry('alex', false, 'chrome', 2400)]
  const { container } = render(WorkspaceList, { data: { workspaces: [{ ...row, sessions }, { key: 'k2', owner: 'stdio', sessions: [sessions[0]] }] } })
  const [card, alone] = container.querySelectorAll('.card')
  const listed = (c: Element) => [...c.querySelectorAll('.subs .sub')].map((x) => x.textContent!.replace(/\s+/g, ' ').trim())
  expect(listed(card)).toEqual(['sam firefox · 4 m', 'tester chrome · 1 m', 'alex idle · 40 m'])
  expect(card.querySelectorAll('.subs [role=img][aria-label=live]')).toHaveLength(2)
  expect(listed(alone)).toEqual(['sam firefox · 4 m'])
  expect(card).not.toHaveTextContent('Sub-sessions')
})
