import type { Keep, WorkspaceRow } from './types'

const GLYPH: Record<string, string> = {
  pdf: '📄', png: '🖼️', jpg: '🖼️', jpeg: '🖼️', gif: '🖼️', webp: '🖼️', svg: '🖼️',
  html: '🌐', htm: '🌐', csv: '📊', json: '📊', xml: '📊',
  zip: '🗜️', gz: '🗜️', mp4: '🎬', webm: '🎬', mov: '🎬', txt: '📝', md: '📝',
}

/* Keyed on the capability the Grid reports — the browser actually running,
   not the one asked for. */
const BROWSER: Record<string, string> = { chrome: '🟢', firefox: '🦊', msedge: '🌊', edge: '🌊', safari: '🧭' }

const has = (map: Record<string, string>, key: string) => Object.hasOwn(map, key)

export function browserMark(name?: string | null): string {
  const key = String(name ?? '').toLowerCase()
  return has(BROWSER, key) ? BROWSER[key] : '🌐'
}

export function glyphFor(name: string): string {
  const ext = (name.split('.').pop() || '').toLowerCase()
  return has(GLYPH, ext) ? GLYPH[ext] : '📁'
}

/* Escaping makes a URL safe to display, not safe to click: `javascript:` is a
   URL too. */
export const safeHref = (u: unknown): string => (/^https?:\/\//i.test(String(u ?? '')) ? String(u) : '')

export function bytes(n: number): string {
  if (!Number.isFinite(n)) return ''
  if (n < 1024) return n + ' B'
  if (n < 1048576) return (n / 1024).toFixed(1) + ' KB'
  return (n / 1048576).toFixed(1) + ' MB'
}

export function ago(ms?: number | null, now = Date.now()): string {
  if (!ms) return ''
  const s = Math.max(0, (now - ms) / 1000)
  if (s < 60) return Math.round(s) + 's ago'
  if (s < 3600) return Math.round(s / 60) + 'm ago'
  return Math.round(s / 3600) + 'h ago'
}

/* How long the Grid lets a session sit idle, in seconds, and where that came
   from, as the boards `summary / live` and `summary / idle` draw it; nothing
   when the Grid did not say. */
export function idle(seconds?: number | null, live?: boolean): string {
  if (!seconds || seconds <= 0) return ''
  return `${seconds} s · ${live ? 'read from the Grid node' : 'no session is open'}`
}

/* Each folder gets its own word — any one can be zero without the others
   being. Older rows carry only files_count. */
export function countsText(s: WorkspaceRow): string {
  const c = s.counts
  if (c) {
    return ([[c.downloads, ' download'], [c.screenshots, ' screenshot'], [c.recordings ?? 0, ' recording'], [c.files, ' file']] as const)
      .filter(([n]) => n)
      .map(([n, word]) => n + word + (n === 1 ? '' : 's'))
      .join(' · ')
  }
  return s.files_count === undefined || s.files_count === null
    ? '' : s.files_count + ' file' + (s.files_count === 1 ? '' : 's')
}

/* Who opened a workspace's browser: the OIDC username, or the token. */
export const openerText = (o: NonNullable<WorkspaceRow['opened_by']>): string =>
  o.kind === 'admin' ? 'token' : o.username || 'OIDC'

export function metaLine(s: WorkspaceRow, now = Date.now()): string {
  const meta = countsText(s)
  return [s.browser, s.version].filter(Boolean).join(' ')
    + (meta ? ' · ' + meta : '')
    + (s.started ? ' · ' + ago(s.started * 1000, now) : '')
    + (s.node ? ' · ' + s.node : '')
    + (s.opened_by ? ' · by ' + openerText(s.opened_by) : '')
}

/* The headline is the workspace, not the browser: a workspace outlives its browsers. */
export const workspaceLabel = (s: WorkspaceRow): string => s.name || s.owner || 'workspace'

/* One line for a step: the first string argument (a selector, url or text),
   a selector object read as its xpath or css. */
export function stepSummary(args: unknown, max = 60): string {
  if (!args || typeof args !== 'object') return ''
  for (const v of Object.values(args as Record<string, unknown>)) {
    let s: unknown = v
    if (v && typeof v === 'object' && !Array.isArray(v)) {
      const o = v as Record<string, unknown>
      s = o.css ?? o.xpath
    }
    if (typeof s === 'string' && s) return s.length > max ? s.slice(0, max - 1) + '…' : s
  }
  return ''
}

export const plural = (n: number, word: string): string =>
  `${n} ${n === 1 ? word : /[^aeiou]y$/.test(word) ? word.slice(0, -1) + 'ies' : word + 's'}`

export const isRecord = (v: unknown): v is Record<string, unknown> =>
  typeof v === 'object' && v !== null && !Array.isArray(v)

/* A flow's `parameters`, read as the server's `Shape` reads it: a flow is YAML a
   person may have written by hand, so nothing about its shape is guaranteed. */
export function flowParams(p: unknown): { properties: Record<string, unknown>; required: string[] } {
  const r = isRecord(p) ? p.required : undefined
  return {
    properties: isRecord(p) && isRecord(p.properties) ? p.properties : {},
    required: Array.isArray(r) ? r.filter((s): s is string => typeof s === 'string') : [],
  }
}

/* A URI with its escapes undone: for showing a person, never for calling. */
export function readable(uri: string): string {
  try {
    return decodeURIComponent(uri)
  } catch {
    return uri
  }
}

/* A URI's last segment, as a person reads it. */
export const leaf = (uri: string): string => readable(uri.split('/').pop() || uri)

/* Time left until an expiry in epoch seconds: "45 m", "5 h", "3 d", "1 y". */
export function until(expiry: number, now = Date.now()): string {
  const s = Math.max(0, expiry - now / 1000)
  if (s < 3600) return Math.max(1, Math.round(s / 60)) + ' m'
  if (s < 86400) return Math.round(s / 3600) + ' h'
  if (s < 365 * 86400) return Math.round(s / 86400) + ' d'
  return Math.round(s / (365 * 86400)) + ' y'
}

/* How long ago a moment in epoch seconds was, as a chip says it: "4 m", "3 h", "2 d". */
export function age(at: number, now = Date.now()): string {
  const s = Math.max(0, now / 1000 - at)
  if (s < 3600) return Math.max(1, Math.round(s / 60)) + ' m'
  if (s < 86400) return Math.round(s / 3600) + ' h'
  return Math.round(s / 86400) + ' d'
}

/* A session as its chip and its list card line say it: its browser while
   live, else idle, and its age when it has been used ("firefox · 4 m"). */
export function sessionFact(s: { live: boolean; browser: string | null; last_used: number | null }, now = Date.now()): string {
  return [s.live ? s.browser || 'browser' : 'idle', s.last_used ? age(s.last_used, now) : ''].filter(Boolean).join(' · ')
}

/* A length of time in its largest whole unit: "a day", "36 hours", "90 minutes". */
export function span(seconds: number): string {
  const units: [number, string][] = [[86400, 'day'], [3600, 'hour'], [60, 'minute']]
  const [size, word] = units.find(([n]) => seconds >= n && seconds % n === 0) ?? [1, 'second']
  const n = seconds / size
  return n === 1 ? (word === 'hour' ? 'an hour' : 'a ' + word) : plural(n, word)
}

/* A moment as a clock time when it is today, else as a date. */
export function clock(ms: number, now = Date.now()): string {
  const d = new Date(ms)
  return d.toDateString() === new Date(now).toDateString()
    ? d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
    : d.toLocaleDateString()
}

/* A media length in seconds as m:ss; nothing while it is unknown. */
export function duration(seconds: number): string {
  if (!Number.isFinite(seconds)) return ''
  const s = Math.round(seconds)
  return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0')
}

/* The summary's CAPTURE fact; null for a server that predates the field. */
export function captureFact(s: WorkspaceRow): string | null {
  if (s.capture === undefined) return null
  if (!s.capture) return 'off'
  if (s.capturing) return `on · receiving · ${s.captured?.network ?? 0} requests · ${s.captured?.console ?? 0} console entries`
  if (s.live) return 'on · paused · resumes on the next call'
  const t = s.capture_ttl ?? 0
  return `on · kept ${t % 3600 === 0 ? t / 3600 + ' h' : Math.round(t / 60) + ' min'} after the last entry · resumes when the browser reopens`
}

/* A window as a person reads it: 1400×1000, not the 1400x1000 the server keeps. */
export const windowSize = (w?: string | null): string | null => (w ? w.replace('x', '×') : null)

/* What the Session tab's pills say about one browser: a browser the Grid's
   listing could not confirm is neither open nor idle. */
export function browserState(row: WorkspaceRow): 'open' | 'idle' | 'unknown' {
  if (row.live) return 'open'
  return row.attached && row.grid_listed === false ? 'unknown' : 'idle'
}

/* A workspace card's state pill (UI-83): how many of its sessions' browsers
   are open, `idle` with none, `no sessions` with an empty list, and `unknown`
   when the Grid could not be listed. */
export function workspaceState(row: WorkspaceRow): string {
  const sessions = row.sessions ?? []
  if (!sessions.length) return 'no sessions'
  if (row.grid_listed === false) return 'unknown'
  const open = sessions.filter((s) => s.live).length
  return open ? `${open} open` : 'idle'
}

const KEEP_WORDS: Record<string, string> = { flows: 'flow', files: 'kept file', temp_secrets: 'temp secret' }

const keepText = (k: Keep): string => {
  if (k.kind === 'config' || !has(KEEP_WORDS, k.kind)) return k.kind
  return k.count ? plural(k.count, KEEP_WORDS[k.kind]) : KEEP_WORDS[k.kind] + 's'
}

/* What keeps a workspace, as its list card ends its meta line: "kept by
   config, 3 flows", and when every keep lapses, when the last one does. */
export function keptText(row: WorkspaceRow, now = Date.now()): string {
  const keeps = row.kept_by ?? []
  if (!keeps.length) return ''
  const text = 'kept by ' + keeps.map(keepText).join(', ')
  const ends = keeps.map((k) => k.until)
  return ends.every((u) => u !== null)
    ? `${text} · expires in ${until(Math.max(...(ends as number[])), now)}`
    : text
}

/* The masthead's closing note (UI-79): never expires, dormant, or when the
   temp secrets that keep it lapse; nothing otherwise. */
export function mastheadNote(row: WorkspaceRow, now = Date.now()): string | null {
  if (row.kept) return 'never expires'
  if (row.state === 'dormant') return 'dormant'
  const keeps = row.kept_by ?? []
  if (keeps.length && keeps.every((k) => k.kind === 'temp_secrets' && k.until !== null)) {
    return 'kept until ' + clock(Math.max(...keeps.map((k) => k.until as number)) * 1000, now)
  }
  return null
}
