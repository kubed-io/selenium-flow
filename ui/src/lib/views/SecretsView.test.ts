import { fireEvent, render, screen } from '@testing-library/svelte'
import { expect, test } from 'vitest'
import SecretsView from './SecretsView.svelte'

const data = {
  workspace: 's', count: 2,
  secrets: [
    {
      name: 'admin', description: 'The admin login', keys: ['username', 'password'],
      restricted: true, allowed_urls: ['https://example.test/'],
      key_sources: { password: { from: 'env' as const, name: 'ADMIN_PW' } },
      origins: [{ source: 'config' as const, location: '/etc/c.yaml' }],
    },
    { name: 'open', keys: ['token'], restricted: false, refused: 'no allowed sites are declared, so it cannot be used: add one.' },
  ],
}

test('one card per secret in a list scroller', () => {
  render(SecretsView, { props: { data } })
  expect(screen.getByRole('list')).toBeInTheDocument()
  expect(screen.getAllByRole('listitem')).toHaveLength(2)
  expect(screen.getByText('The admin login')).toBeInTheDocument()
  expect(screen.getByText('2 keys · 1 site')).toBeInTheDocument()
  expect(screen.getByText('1 key · 0 sites')).toBeInTheDocument()
})

test('a card warns as the admin pane does', () => {
  render(SecretsView, { props: { data } })
  const open = screen.getByRole('button', { name: 'open' })
  expect(open.querySelector('.pill.warn')).toHaveTextContent('unusable until fixed')
  expect(screen.getByRole('button', { name: 'admin' }).querySelector('.pill.warn')).toBeNull()
})

test('a card opens that one secret in place, and back returns to the list', async () => {
  const { container } = render(SecretsView, { props: { data } })
  await fireEvent.click(screen.getByRole('button', { name: 'admin' }))
  expect(screen.queryByRole('list')).toBeNull()
  const card = container.querySelector('.card.secret')!
  expect(card).toHaveTextContent('admin')
  expect(card).toHaveTextContent('password · env ADMIN_PW')
  expect(card).toHaveTextContent('allowedhttps://example.test/')
  expect(card).toHaveTextContent('fromconfig · /etc/c.yaml')
  await fireEvent.click(screen.getByRole('button', { name: '← All secrets' }))
  expect(screen.getAllByRole('listitem')).toHaveLength(2)
})

test('the cards open without a server call: they work with no onshow', async () => {
  const { container } = render(SecretsView, { props: { data } })
  await fireEvent.click(screen.getByRole('button', { name: 'open' }))
  expect(container.querySelector('.card.secret')).toHaveTextContent('open')
})

test('no secrets: one line, no scroller', () => {
  render(SecretsView, { props: { data: { workspace: 's', count: 0, secrets: [] } } })
  expect(screen.getByText('No secrets are configured.')).toBeInTheDocument()
  expect(screen.queryByRole('list')).toBeNull()
})

test('a clashing pair renders both cards and opens the workspace one', async () => {
  const clash = {
    workspace: 's', count: 2,
    secrets: [
      { name: 'login', keys: ['k'], restricted: true, allowed_urls: ['https://a'], scope: 'global' as const },
      { name: 'login', keys: ['k'], scope: 'workspace' as const, workspace: 's', refused: 'a global secret has this name.' },
    ],
  }
  render(SecretsView, { props: { data: clash } })
  const cards = screen.getAllByRole('button', { name: 'login' })
  expect(cards).toHaveLength(2)
  await fireEvent.click(cards[1])
  expect(screen.getByText(/a global secret has this name\./)).toBeInTheDocument()
})

test('the app card shows the scope and temp pills, and no action (UI-60)', async () => {
  const held = {
    workspace: 's', count: 1,
    secrets: [{
      name: 'tmp', keys: ['k'], restricted: true, allowed_urls: ['https://a'], scope: 'workspace' as const, workspace: 'desk',
      temp: true, ttl: 86400, expires_at: Math.floor(Date.now() / 1000) + 3 * 3600, encrypted: false,
      origins: [{ source: 'temp' as const, location: 'desk' }], key_sources: { k: { from: 'temp' as const } },
    }],
  }
  const { container } = render(SecretsView, { props: { data: held } })
  await fireEvent.click(screen.getByRole('button', { name: 'tmp' }))
  const card = container.querySelector('.card.secret')!
  expect(card.querySelector('.pill.src.workspace')).toHaveTextContent('desk')
  expect(card.querySelector('.pill.temp')).toHaveTextContent('temp')
  expect(card.querySelector('button')).toBeNull()
})
