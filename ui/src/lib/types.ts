export type Folder = 'downloads' | 'screenshots' | 'recordings' | 'files'

export interface FileEntry {
  name: string
  size: number
  url: string
  image?: boolean
  created?: number | null
  content_type?: string | null
  /** The file's own address: what `show` draws and `keep_file` takes. */
  uri?: string
  /** Outside Files: the call that keeps it past the browser. */
  keep_with?: string
}

/** The workspace's own folders; Downloads are each session's. */
export interface FilesData {
  screenshots: FileEntry[]
  recordings: FileEntry[]
  files: FileEntry[]
}

export interface Counts { downloads: number; screenshots: number; recordings?: number; files: number }

/** One capability an open sent, and the layers it came from. */
export interface SentCapability {
  key: string
  value: unknown
  sources: ('flow' | 'config' | 'option' | 'raw')[]
}

export type SetBy = 'config' | 'client' | 'caller'

/** One of a workspace's sessions, in list order, as its row lists it. */
export interface SessionInfo {
  /** `main`: this session heads the list. `last_used` in epoch seconds, null before its first use. */
  name: string; main: boolean; live: boolean; browser: string | null; last_used: number | null
  /** Moves when this session's own snapshot does: a save, a Forget, a Clear. */
  site_data_rev?: string | null
}

/** One thing that keeps a workspace listed; `until` in epoch seconds, null when it does not lapse. */
export interface Keep {
  kind: 'config' | 'flows' | 'files' | 'temp_secrets' | (string & {})
  count: number
  until: number | null
}

export interface WorkspaceRow {
  key: string
  /** A workspace that has a config: it never expires. */
  kept?: boolean
  /** `dormant`: listed only because something keeps it; no session is open in it. */
  state?: 'active' | 'dormant'
  /** What keeps it, in the server's order. */
  kept_by?: Keep[]
  name?: string | null
  owner?: string | null
  browser?: string | null
  version?: string | null
  session_id?: string | null
  live?: boolean
  recording?: boolean
  /** Whether the Grid listing answered; the same on every row of one payload. */
  grid_listed?: boolean
  insecure?: boolean
  headless?: boolean
  set_by?: Record<string, SetBy>
  attached?: boolean
  started?: number | null
  node?: string | null
  url?: string | null
  window?: string | null
  grid_timeout?: number | null
  counts?: Counts | null
  files_count?: number | null
  files_rev?: string | number | null
  flows_rev?: string | number | null
  site_data_count?: number | null
  site_data_rev?: string | null
  /** Moves whenever the workspace's config file does; "" with none. */
  config_rev?: string
  history_count?: number | null
  history_rev?: string | null
  opened_by?: { kind: 'admin' | 'oidc'; username?: string | null } | null
  capture?: boolean
  capturing?: boolean
  captured?: Captured | null
  capture_ttl?: number
  /** The version asked for (`latest` or none: any). `version` is the Grid listing's, as ran. */
  asked_version?: string | null
  /** What the last open sent, for the Session tab only. */
  sent?: SentCapability[]
  /** What the Grid says the last open started. */
  ran?: { version: string | null; node: string | null; live_view: boolean | null } | null
  /** How the last session ended, when this server ended it. */
  ended?: { at: number; by: 'admin' | 'caller' } | null
  /** Every session, in list order; the head is `main`. */
  sessions?: SessionInfo[]
  /** On one session's own row (`GET …/session?session=`): its name, whether it heads the list, its last use. */
  session?: string
  main?: boolean
  last_used?: number | null
}

export interface WorkspacesPayload {
  workspaces: WorkspaceRow[]
  events_url?: string
  live_enabled?: boolean
}

export interface FilesResponse {
  workspace?: WorkspaceRow
  screenshots?: FileEntry[]
  recordings?: FileEntry[]
  files?: FileEntry[]
}

/** `offered`: the admin's listing only, false for a global flow this workspace's filter does not offer. */
export interface FlowSummary { name: string; step_count: number; shared?: boolean; tags?: string[]; offered?: boolean }
export interface FlowsListing { enabled: boolean; flows?: FlowSummary[]; workspace?: string; rev?: string | number | null }

/** A stored flow, as edited by a person: nothing about its shape is guaranteed (§F1.6). */
export interface FlowDoc {
  name: string
  shared?: boolean
  description?: string
  steps?: unknown
  parameters?: unknown
  uses?: unknown
  sites?: unknown
  paths?: unknown
  yaml?: string
}

export interface Secret {
  name: string
  scope?: 'global' | 'workspace'
  workspace?: string
  description?: string
  keys?: string[]
  restricted?: boolean
  refused?: string
  allowed_urls?: string[]
  allowed_urls_rejected?: string | string[]
  temp?: boolean
  ttl?: number
  expires_at?: number
  encrypted?: boolean
  origins?: { source: 'filesystem' | 'config' | 'workspace' | 'temp'; location: string }[]
  key_sources?: Record<string, { from: 'filesystem' | 'file' | 'env' | 'value' | 'temp'; name?: string; path?: string; masked?: boolean }>
  keys_unresolved?: { key: string; reason: string }[]
  inline_keys?: string[]
}
// `secret://secrets`, as `show` hands it to the app.
export interface SecretsData {
  workspace: string
  count: number
  secrets: Secret[]
}

export interface TempFlag { engine: string; encrypted: boolean; warn_plaintext: boolean }

export interface SecretsPayload {
  enabled: boolean
  count?: number
  workspace?: string
  temp?: TempFlag
  secrets: Secret[]
}

export type SettingSource = 'default' | 'config' | 'env' | 'args'
export interface SettingRow {
  key: string
  name: string
  description: string
  value: unknown
  source: SettingSource
  sensitive?: boolean
  set?: boolean
}
/** One secret a workspace maps from the server's files or env vars; never a value. */
export interface SecretMapping {
  description?: string
  allowed_urls: string[]
  keys: Record<string, { from: 'file'; path: string; masked?: boolean } | { from: 'env'; name: string; masked?: boolean }>
}
/** A workspace's config, as `GET /admin/workspaces/{key}/config` answers it. */
export interface ConfigPayload {
  text: string | null
  config: Record<string, { value: unknown; source: 'default' | 'workspace' }>
  /** Why the file is refused, else null. */
  error: string | null
  kept: boolean
  /** How long the store keeps a workspace with no config, in seconds; null when unknown. */
  ttl?: number | null
}
export interface SettingsSection { name: string; description: string; settings: SettingRow[] }
export interface SettingsPayload { sections: SettingsSection[] }

export interface SiteSecret { name: string; description?: string; keys: string[] }
export interface SiteCookie {
  name: string
  value: string
  domain?: string
  path?: string
  expiry?: number | null
  http_only?: boolean
  secure?: boolean
  same_site?: string | null
  shared?: boolean
}
/** One origin of a host: the same host on another port or scheme is another. */
export interface SiteStorage<T = Record<string, string>> {
  origin: string
  local_storage: T
  session_storage: T
}
/** A host the snapshot holds data for: counts only. */
export interface SiteRow {
  site: string
  uri?: string
  cookies: number
  storage: SiteStorage<number>[]
}
/** A parent-domain cookie Forget leaves, named whole: two can share a name. */
export interface SharedCookie { name: string; domain: string; path: string }
export interface SiteDetail extends Omit<SiteRow, 'cookies' | 'storage'> {
  cookies: SiteCookie[]
  storage: SiteStorage[]
  /** What Forget removes and what it leaves, by the server's own rule. */
  own_cookies: string[]
  kept_shared: SharedCookie[]
}
/** What a reopened browser gets back: the last save, by host. */
export interface SiteDataPayload {
  key: string
  sites: SiteRow[]
  saved_at: number | null
  uri?: string
  details: Record<string, SiteDetail>
}
/** `workspace://site-data`, as `show` hands it to the app. */
export interface SitesData { sites: SiteRow[]; saved_at: number | null; uri?: string }

/** What the snapshot holds for one host, as History's pill counts it. */
export interface SavedCounts { cookies: number; local: number; session: number }
/** A host the workspace landed on: its latest page, and what can be used there. */
export interface HistoryRow {
  site: string
  url: string
  at: number
  saved: SavedCounts | null
  secrets: SiteSecret[]
  /** The session of the latest visit; absent is `default`'s, an entry from before sessions (WS-90). */
  session?: string
}
/** `clears`: the origins Clear would take (every one but the current). */
export interface HistoryPayload { key: string; sites: HistoryRow[]; clears: string[] }

/* What `show` hands each view: the resource's own JSON, as the server writes it. */
export interface ContextData {
  workspace: string
  named_by?: string | null
  principal?: { kind: string; username?: string | null; subject?: string | null } | null
  browser?: string | null
  url?: string | null
  live?: boolean
  in_frame?: boolean | null
  window?: string | null
  store?: string
  settings?: Record<string, unknown>
  guidance?: unknown
  site_data?: { sites: number; uri?: string }
  capture?: boolean
  capturing?: boolean
  captured?: Captured
  /** The session this describes (WS-82), and whether it heads the list. */
  session?: string
  main?: boolean
  /** Every session of the workspace, in list order (WS-89). */
  sessions?: ContextSession[]
}

/** One entry of a context's session list (WS-89): the reader's own has its whole url. */
export interface ContextSession {
  name: string; main: boolean; live: boolean; last_used: number | null
  url: string | null; uri: string; yours: boolean
}

export interface Captured { console: number; network: number; errors: number; failed_requests: number; dropped?: number }
export interface Header { name: string; value: string }
export interface PageMark { nav: number; url: string; at: number }
export interface ConsoleEntry {
  seq: number; at: number; level: string; type: string; text: string
  source: { url: string; line: number } | null; context: string; nav: number; kept?: boolean
}
export interface RequestRow {
  id: string; seq: number; at: number; method: string; url: string
  status: number | null; status_text?: string; type: string; mime?: string; size: number | null
  took_ms: number | null; failed: boolean; error: string | null; context: string; nav: number
  navigation: boolean; kept?: boolean
}
export interface RequestDetail extends RequestRow {
  request_headers: Header[]; response_headers: Header[]; headers_dropped?: number; uri: string
}
export type CaptureOff = { capture: false; how: string }
export interface ConsoleData {
  capture: true; capturing?: boolean; pages: PageMark[]; entries: ConsoleEntry[]
  count: number; total: number; not_kept: { debug: number }; dropped?: number; tail_url?: string
  tally?: { errors: number; warnings: number }
}
export interface NetworkData {
  capture: true; capturing?: boolean; pages: PageMark[]; requests: RequestRow[]
  count: number; total: number; not_kept: { static: number }; dropped?: number; tail_url?: string
  tally?: { failed: number; xhr: number }
}
export interface BodyResult {
  id: string; uri: string; mime: string; size: number | null; binary: boolean; text: string | null; truncated: boolean
}

export interface FolderRef { name: string; uri: string; count: number }

export interface FilesRootData {
  workspace: string | null
  count: number
  files: FileEntry[]
  folders: FolderRef[]
}

export interface FolderData {
  workspace: string | null
  folder: string
  uri: string
  count: number
  files: FileEntry[]
}

export interface FlowParam { type?: unknown; default?: unknown; description?: unknown }

export interface FlowCard {
  name: string
  workspace?: string
  description?: string
  /** As the file holds it: read with `flowParams`. */
  parameters?: unknown
  step_count: number
  shared?: boolean
}
export interface FlowsData { workspace: string; count: number; flows: FlowCard[] }

export interface FlowStep {
  tool?: unknown
  args?: unknown
  id?: unknown
  note?: unknown
  onError?: unknown
}
/** A stored flow as the file holds it: `parameters` and `steps` are unvetted (§F1.6). */
export interface FlowData {
  name: string
  workspace?: string
  shared?: boolean
  description?: string
  parameters?: unknown
  steps?: unknown
  timeout?: number
}
