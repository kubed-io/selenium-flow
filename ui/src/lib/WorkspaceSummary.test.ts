import { render, screen } from '@testing-library/svelte'
import { expect, test } from 'vitest'
import WorkspaceSummary from './WorkspaceSummary.svelte'

test('the masthead: the name, and never expires when kept; no browser mark (UI-79)', () => {
  const { container } = render(WorkspaceSummary, { data: { key: 'k', name: 'mine', kept: true, browser: 'firefox', live: true, recording: true, capture: true, capturing: true, url: 'https://a.b/' } })
  expect(container.querySelector('strong')).toHaveTextContent('mine')
  expect(screen.getByText('never expires')).toBeInTheDocument()
  expect(screen.queryByText('kept · config')).toBeNull()
  expect(container.querySelector('.bmark')).toBeNull()
  // Without chips there is no divider for them.
  expect(container.querySelector('.divider')).toBeNull()
})

test('the workspace card carries no session state', () => {
  const { container } = render(WorkspaceSummary, { data: { key: 'k', name: 'mine', owner: 'named', browser: 'firefox', session_id: 'id1', version: '130', live: true, recording: true, capture: true, capturing: true, url: 'https://a.b/' } })
  for (const text of ['open', 'idle', '● REC', '● capture', 'capture paused', 'last page', 'https://a.b/', 'id1']) expect(screen.queryByText(text)).toBeNull()
  expect(screen.queryByRole('link')).toBeNull()
  expect(container.querySelector('.pill')).toBeNull()
})

test('unnamed shows who holds it', () => {
  const r = render(WorkspaceSummary, { data: { key: 'stdio', owner: 'stdio' } })
  expect(r.container.querySelector('strong')).toHaveTextContent('stdio')
  r.unmount()
  render(WorkspaceSummary, { data: { key: 'x' } })
  expect(screen.getByText('Workspace')).toBeInTheDocument()
  expect(screen.queryByText('never expires')).toBeNull()
})

test('the masthead says dormant, or kept until, as text (UI-79)', () => {
  const at = Date.now() / 1000 + 3600
  const r = render(WorkspaceSummary, { data: { key: 'k', state: 'dormant', kept_by: [{ kind: 'flows', count: 2, until: null }] } })
  expect(screen.getByText('dormant')).not.toHaveClass('pill')
  r.unmount()
  const t = render(WorkspaceSummary, { data: { key: 'k', state: 'active', kept_by: [{ kind: 'temp_secrets', count: 1, until: at }] } })
  expect(screen.getByText(/^kept until /)).toBeInTheDocument()
  t.unmount()
  render(WorkspaceSummary, { data: { key: 'k', kept: true, state: 'dormant', kept_by: [{ kind: 'config', count: 1, until: null }] } })
  expect(screen.getByText('never expires')).toBeInTheDocument()
  expect(screen.queryByText('dormant')).toBeNull()
})
test('active and kept by flows alone: no note', () => {
  render(WorkspaceSummary, { data: { key: 'k', state: 'active', kept_by: [{ kind: 'flows', count: 2, until: null }] } })
  expect(screen.queryByText(/never expires|dormant|kept until/)).toBeNull()
})
