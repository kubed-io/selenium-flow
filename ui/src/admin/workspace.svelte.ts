import type { Api } from './api'
import { workspacePath } from './api'
import { Latest } from './latest'
import type { ConfigPayload, FileEntry, FilesData, FilesResponse, FlowDoc, FlowsListing, HistoryPayload, SecretsPayload, SessionInfo, WorkspaceRow, SiteDataPayload, WorkspacesPayload } from '../lib/types'

/* Handed to a workspace that has not answered yet, or whose load failed: the
   clears must never act on a previous workspace's names. */
export const NO_FILES: FilesData = Object.freeze({ screenshots: [], recordings: [], files: [] }) as FilesData

/* Not a count: deleting the kept copy of a name that is also a download leaves
   the count alone while the tile changes. The browser id is in it because a
   different browser is a different file store. */
export const filesStamp = (row: WorkspaceRow) => (row.session_id || '-') + ':' + row.files_rev

/* What an empty Downloads grid says for one session. */
export const downloadsEmpty = (live: boolean) => (live ? 'No downloads.' : 'No browser — downloads go with it.')

/* Each session's liveness and browser: a change is a different download store. */
const sessionsStamp = (row: WorkspaceRow) =>
  (row.sessions ?? []).map((s) => s.name + ':' + (s.live ? 1 : 0) + ':' + (s.browser ?? '')).join(',')

/* What the picked session's own row is reloaded for, from its entry in a push:
   its browser coming or going, a call made in it, a save of its site data. */
const entryStamp = (s: SessionInfo | undefined) =>
  s ? [s.live, s.browser, s.last_used, s.site_data_rev ?? null].join(':') : ''

export interface FilesView {
  screenshots: FileEntry[]
  recordings: FileEntry[]
  files: FileEntry[]
  /* The pills, set only by a load that answers. */
  counts: { screenshots: number; recordings: number; files: number }
}

/* One workspace on screen. Created by WorkspaceDetail and disposed with it, so
   nothing it loads can land on another workspace's page. */
export class WorkspaceModel {
  // Raw state throughout: every value is replaced wholesale, and `files` is
  // compared by identity with NO_FILES — a deep proxy would never be equal.
  row = $state.raw<WorkspaceRow>({ key: '' })
  /* The header stays blank until a row arrives, from a load or a push. */
  headed = $state(false)
  /* What the actions act on: the clears' lists, the lightbox's list. */
  files = $state.raw<FilesData>(NO_FILES)
  /* What the three rows show; null while the first load is out. Separate from
     `files` because a browser change blanks only Downloads on screen. */
  view = $state.raw<FilesView | null>(null)
  filesError = $state<string | null>(null)
  loadingFiles = $state(false)
  /* The Files count blanks with a failed load, until a row arrives again. */
  filesBlanked = $state(true)
  flows = $state.raw<FlowsListing | null>(null)
  flowsError = $state<string | null>(null)
  /* The Flows count blanks with a failed files load, until flows answer again. */
  flowsBlanked = $state(false)
  siteData = $state.raw<SiteDataPayload | null>(null)
  siteDataError = $state<string | null>(null)
  history = $state.raw<HistoryPayload | null>(null)
  historyError = $state<string | null>(null)
  secrets = $state.raw<SecretsPayload | null>(null)
  secretsError = $state<string | null>(null)
  /* The workspace's config; null until its first load answers. */
  config = $state.raw<ConfigPayload | null>(null)
  configError = $state<string | null>(null)
  /* The session the session tabs show; null while there is none to show. */
  session = $state<string | null>(null)
  /* The picked session's own row (`GET …/session?session=`); null until it answers. */
  sessionRow = $state.raw<WorkspaceRow | null>(null)
  /* Each session's downloads by name, each from its own route. */
  downloads = $state.raw<Record<string, FileEntry[]>>({})
  flowDoc = $state.raw<FlowDoc | null>(null)
  flowDocError = $state<{ name: string; message: string } | null>(null)

  #shownFiles: string | null = null
  #shownFlows: string | number | null = null
  // undefined until a row is seen, so the first row always loads.
  #shownSiteData: string | null | undefined = undefined
  #shownHistory: string | null | undefined = undefined
  #siteLoads = new Latest()
  #historyLoads = new Latest()
  #secretLoads = new Latest()
  #fileLoads = new Latest()
  #flowLoads = new Latest()
  #docLoads = new Latest()
  #configLoads = new Latest()
  #sessionLoads = new Latest()
  #downloadLoads = new Latest()
  /* The sessions' liveness and browsers as last loaded for: a change reloads
     Downloads, since each session's are its browser's. */
  #shownSessions: string | null = null
  /* The picked session's entry as its row was last loaded for. */
  #shownEntry: string | null = null
  // undefined until a row is seen.
  #shownConfig: string | undefined = undefined
  // undefined until a row is seen; null when the last secrets load failed.
  #shownSecrets: string | null | undefined = undefined
  /* Why opening this dormant workspace was refused; null until it is. */
  wakeError = $state<string | null>(null)
  #woken = false
  #disposed = false
  readonly key: string
  #api: Api

  constructor(key: string, api: Api, session: string | null = null) {
    this.key = key
    this.#api = api
    this.row = { key }
    this.session = session
  }

  /* The session tabs follow the chips: Site data and the Session row load for
     the one picked, by name. Files, Flows, History and Config never do. */
  pick(name: string | null) {
    if (name === this.session) return
    this.session = name
    this.sessionRow = null
    this.siteData = null
    this.siteDataError = null
    void this.loadSiteData()
    void this.loadSession()
  }

  /* Opens a dormant workspace, at most once for this model. The answer is its row. */
  async wake(): Promise<void> {
    if (this.#disposed || this.#woken) return
    this.#woken = true
    try {
      const row = await this.#api<WorkspaceRow>(workspacePath(this.key, '/open'), 'POST')
      if (this.#disposed) return
      this.#showRow(row)
    } catch (e) {
      if (this.#disposed) return
      this.wakeError = e instanceof Error ? e.message : String(e)
    }
  }

  loadSession(): Promise<void> {
    if (this.#disposed) return Promise.resolve()
    const named = this.session
    if (!named) {
      this.#sessionLoads.abort()
      this.sessionRow = null
      return Promise.resolve()
    }
    this.#shownEntry = entryStamp(this.row.sessions?.find((s) => s.name === named))
    return this.#sessionLoads.run(
      (signal) => this.#api<WorkspaceRow>(workspacePath(this.key, '/session', named), 'GET', undefined, signal),
      (data) => { this.sessionRow = data },
      () => { this.sessionRow = null },
    )
  }

  /* Every session's downloads, each through its own route: a download is its
     browser's (WS-52). */
  loadDownloads(): Promise<void> {
    if (this.#disposed) return Promise.resolve()
    const names = (this.row.sessions ?? []).map((s) => s.name)
    this.#shownSessions = sessionsStamp(this.row)
    if (!names.length) {
      this.#downloadLoads.abort()
      this.downloads = {}
      return Promise.resolve()
    }
    return this.#downloadLoads.run(
      async (signal) => {
        const out: Record<string, FileEntry[]> = {}
        await Promise.all(names.map(async (n) => {
          try {
            const d = await this.#api<{ downloads?: FileEntry[] }>(workspacePath(this.key, '/files/downloads', n), 'GET', undefined, signal)
            out[n] = d.downloads || []
          } catch (e) {
            if (signal.aborted) throw e
            out[n] = []
          }
        }))
        return out
      },
      (v) => { this.downloads = v },
    )
  }

  loadFiles(): Promise<void> {
    if (this.#disposed) return Promise.resolve()
    // Both clears are off for the life of the request, not only once it fails.
    this.loadingFiles = true
    return this.#fileLoads.run(
      (signal) => this.#api<FilesResponse>(workspacePath(this.key, '/files'), 'GET', undefined, signal),
      (data) => {
        const row = data.workspace || { key: this.key }
        this.#showRow(row)
        this.#shownFiles = filesStamp(row)
        const files = {
          screenshots: data.screenshots || [],
          recordings: data.recordings || [],
          files: data.files || [],
        }
        this.files = files
        this.view = {
          ...files,
          counts: { screenshots: files.screenshots.length, recordings: files.recordings.length, files: files.files.length },
        }
        this.filesError = null
        this.loadingFiles = false
        void this.loadDownloads()
      },
      (e) => {
        this.files = NO_FILES
        this.filesError = e.message
        this.filesBlanked = true
        this.flowsBlanked = true
        this.loadingFiles = false
        // Site data and History read the workspace store, not the Grid: a
        // Files failure must not leave them on Loading… (Copilot, #51).
        if (this.siteData === null && this.siteDataError === null) void this.loadSiteData()
        if (this.history === null && this.historyError === null) void this.loadHistory()
      },
    )
  }

  async filesSettled(): Promise<void> {
    await this.#fileLoads.settled()
    await this.#downloadLoads.settled()
  }

  flowsSettled(): Promise<void> {
    return this.#flowLoads.settled()
  }

  loadFlows(currentFlow: () => string | null, vanished: () => void): Promise<void> {
    if (this.#disposed) return Promise.resolve()
    return this.#flowLoads.run(
      (signal) => this.#api<FlowsListing>(workspacePath(this.key, '/flows'), 'GET', undefined, signal),
      (data) => {
        this.flows = data
        this.flowsError = null
        // Today's listing repainted the panel from the document it had, so a
        // failed load's error went, and the reload below says anew.
        this.flowDocError = null
        this.flowsBlanked = false
        this.#shownFlows = data.rev || null
        // The open flow is part of the library this listing replaced, and the
        // one most likely to be out of date.
        const name = currentFlow()
        if (name && !(data.flows || []).some((f) => f.name === name)) {
          this.flowDoc = null
          vanished()
        } else if (name) {
          void this.loadFlow(name)
        }
      },
      (e) => { this.flowsError = e.message },
    )
  }

  loadSiteData(): Promise<void> {
    if (this.#disposed) return Promise.resolve()
    const named = this.session
    // No session, nothing to read: the tab says so without asking.
    if (!named) {
      this.#siteLoads.abort()
      this.siteData = null
      return Promise.resolve()
    }
    return this.#siteLoads.run(
      (signal) => this.#api<SiteDataPayload>(workspacePath(this.key, '/site-data', named), 'GET', undefined, signal),
      (data) => { this.siteData = data; this.siteDataError = null },
      (e) => {
        this.siteDataError = e.message
        // Unshown again, so the next push at the same rev tries once more.
        this.#shownSiteData = undefined
      },
    )
  }

  loadSecrets(): Promise<void> {
    if (this.#disposed) return Promise.resolve()
    return this.#secretLoads.run(
      (signal) => this.#api<SecretsPayload>(workspacePath(this.key, '/secrets'), 'GET', undefined, signal),
      (data) => { this.secrets = data; this.secretsError = null },
      (e) => {
        this.secretsError = e.message
        // null, not undefined: the next push at any rev reloads, retrying the failed load.
        this.#shownSecrets = null
      },
    )
  }

  loadHistory(): Promise<void> {
    if (this.#disposed) return Promise.resolve()
    return this.#historyLoads.run(
      (signal) => this.#api<HistoryPayload>(workspacePath(this.key, '/history'), 'GET', undefined, signal),
      (data) => { this.history = data; this.historyError = null },
      (e) => {
        this.historyError = e.message
        // Unshown again, so the next push at the same rev tries once more.
        this.#shownHistory = undefined
      },
    )
  }

  loadConfig(): Promise<void> {
    if (this.#disposed) return Promise.resolve()
    return this.#configLoads.run(
      (signal) => this.#api<ConfigPayload>(workspacePath(this.key, '/config'), 'GET', undefined, signal),
      (data) => this.showConfig(data),
      (e) => { this.configError = e.message },
    )
  }

  /* What a load or a save answered. */
  showConfig(data: ConfigPayload) {
    this.config = data
    this.configError = null
  }

  loadFlow(name: string): Promise<void> {
    if (this.#disposed) return Promise.resolve()
    return this.#docLoads.run(
      (signal) => this.#api<FlowDoc>(workspacePath(this.key, '/flows/' + encodeURIComponent(name)), 'GET', undefined, signal),
      (doc) => { this.flowDoc = doc; this.flowDocError = null },
      (e) => { this.flowDocError = { name, message: e.message } },
    )
  }

  /* A pushed workspace list, applied to this workspace. */
  onPushed(data: WorkspacesPayload, currentFlow: () => string | null, vanished: () => void, browserChanged: () => void) {
    const row = (data.workspaces || []).find((s) => s.key === this.key)
    // Gone from the store means expired: what is on screen is still a true record.
    if (!row) return
    this.#showRow(row)
    // A session's browser came or went: a different download store, and the
    // Grid deletes the old one with it. `live` is in the stamp because a reap
    // can leave the browser named the same.
    if (sessionsStamp(row) !== this.#shownSessions) {
      browserChanged()
      this.downloads = {}
      void this.loadDownloads()
    }
    // The picked session's own row, when its entry moved.
    const picked = this.session
    if (picked && entryStamp(row.sessions?.find((s) => s.name === picked)) !== this.#shownEntry) void this.loadSession()
    if (filesStamp(row) !== this.#shownFiles) void this.loadFiles()
    if ((row.flows_rev ?? null) !== this.#shownFlows) void this.loadFlows(currentFlow, vanished)
  }

  /* Every session's site-data rev: a save in the picked one moves its own,
     and History's pills count each session's. */
  #siteStamp = (row: WorkspaceRow) =>
    (row.sessions ?? []).map((s) => [s.name, s.site_data_rev ?? null])

  #showRow(row: WorkspaceRow) {
    this.row = row
    if (row.state !== 'dormant') this.wakeError = null
    this.headed = true
    const siteRev = JSON.stringify(this.#siteStamp(row))
    const siteMoved = siteRev !== this.#shownSiteData
    const historyMoved = (row.history_rev ?? null) !== this.#shownHistory
    this.#shownSiteData = siteRev
    this.#shownHistory = row.history_rev ?? null
    // Each tab shows some of the other: History's saved pills are site data,
    // and Site data's rows are in history order (Copilot, #51).
    if (siteMoved || historyMoved) {
      void this.loadSiteData()
      void this.loadHistory()
    }
    this.filesBlanked = false
    // A save, a remove or a hand edit moves it, from this tab or another: the
    // Config tab and its banner reload. Mount loads the first.
    const configMoved = this.#shownConfig !== undefined && row.config_rev !== this.#shownConfig
    this.#shownConfig = row.config_rev
    if (configMoved) void this.loadConfig()
    // The listing follows the config's mappings and the temp keep: an add, a
    // delete or an expiry elsewhere moves the keep.
    const secretsRev = JSON.stringify([row.config_rev ?? '', row.kept_by?.find((k) => k.kind === 'temp_secrets') ?? null])
    const secretsMoved = this.#shownSecrets !== undefined && secretsRev !== this.#shownSecrets
    this.#shownSecrets = secretsRev
    if (secretsMoved) void this.loadSecrets()
  }

  /* Final: a caller still holding the model after its workspace left loads nothing. */
  dispose() {
    this.#disposed = true
    this.#fileLoads.abort()
    this.#flowLoads.abort()
    this.#siteLoads.abort()
    this.#historyLoads.abort()
    this.#secretLoads.abort()
    this.#docLoads.abort()
    this.#configLoads.abort()
    this.#sessionLoads.abort()
    this.#downloadLoads.abort()
  }
}
