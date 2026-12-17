import { workspacePath } from './api'
import type { Secret } from '../lib/types'

// The admin's copy for secrets, in one place: the dialog and both tabs read it.
export const PLAINTEXT = 'Temp secret values are stored unencrypted on this server.'
export const SITES_HINT = 'Required. One origin per line: scheme, host and port, no path.'

export const TTLS: [number, string][] = [
  [3600, '1 hour'], [86400, '24 hours'], [604800, '7 days'], [2592000, '30 days'], [7776000, '90 days'],
]
export const DEFAULT_TTL = 86400

// The longest a setTimeout can wait; a longer one fires at once.
export const MAX_WAIT = 2 ** 31 - 1

// An entry's own DELETE path: its workspace's when it has one, else the global.
export const secretPath = (s: Secret): string =>
  s.scope === 'workspace' && s.workspace
    ? workspacePath(s.workspace, '/secrets/' + encodeURIComponent(s.name))
    : '/admin/secrets/' + encodeURIComponent(s.name)

// Where a new temp secret is POSTed: a workspace's, or the global.
export const addPath = (workspace: string | null): string =>
  workspace === null ? '/admin/secrets' : workspacePath(workspace, '/secrets')

export type SecretAction = 'move' | 'delete' | 'edit'

// What a card offers: a temp secret in a workspace can move to global or go; a
// global one goes only from the top-level tab (a workspace's tab does not own
// it); a workspace's own mapping is edited in its Config, on that tab only.
export function actionsFor(s: Secret, workspace: string | null): SecretAction[] {
  if (s.temp) {
    if (s.scope === 'workspace') return ['move', 'delete']
    return s.scope === 'global' && workspace === null ? ['delete'] : []
  }
  return s.scope === 'workspace' && workspace !== null ? ['edit'] : []
}
