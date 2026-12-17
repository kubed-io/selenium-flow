<script lang="ts">
  import { onMount } from 'svelte'
  import SecretCard from '../lib/SecretCard.svelte'
  import { scopeOf, secretKey, unexpired } from '../lib/secrets'
  import type { Secret, SecretsPayload } from '../lib/types'
  import { ApiError, type Api } from './api'
  import { Shown, type ModalSpec } from './modal'
  import { actionsFor, addPath, DEFAULT_TTL, MAX_WAIT, PLAINTEXT, secretPath, SITES_HINT, TTLS } from './secrets'

  let { data, error, workspace, reload, api, ask, refuseIfGone, isGone, onedit }: {
    data: SecretsPayload | null; error: string | null; workspace: string | null; reload: () => Promise<void>
    api: Api; ask: <T>(spec: ModalSpec<T>) => void
    // A workspace's tab passes both: a confirm clicked as the workspace goes says so.
    refuseIfGone?: () => void; isGone?: () => boolean
    // A workspace's mapping is edited in its Config: the tab switches there.
    onedit?: (name: string) => void
  } = $props()

  // `now` ticks every 30 s so each `expires in` is redrawn; the one timer below
  // fires at the soonest expiry still ahead and reloads the listing.
  let now = $state(Date.now())
  let picked = $state<string | null>(null)
  const listed = $derived(data?.secrets ?? [])
  const live = $derived(listed.filter((s) => unexpired(s, now)))
  // Only the next expiry not yet passed sets a timer: an entry the server still
  // lists after its expiry (a clock ahead of the server's) sets none, so the
  // reload cannot loop.
  const next = $derived(Math.min(...live.filter((s) => s.temp && s.expires_at).map((s) => s.expires_at! * 1000)))
  // The chips come from the cards drawn, so a chip never leads to an empty list.
  const scopes = $derived([...new Set(live.map(scopeOf).filter((w) => w !== 'global'))].sort())
  const hasGlobal = $derived(live.some((s) => scopeOf(s) === 'global'))
  // A picked workspace no longer drawn falls back to all, and is forgotten, so
  // one that comes back is not silently picked again.
  const pick = $derived(picked !== null && ((picked === 'global' && hasGlobal) || scopes.includes(picked)) ? picked : null)
  const shown = $derived(pick === null ? live : live.filter((s) => scopeOf(s) === pick))

  onMount(() => {
    const tick = setInterval(() => { now = Date.now() }, 30_000)
    return () => {
      clearInterval(tick)
      draft = blank()
    }
  })
  $effect(() => {
    if (picked !== null && pick === null) picked = null
  })
  // Bumped by each fire, so the timer is armed again whether or not `next` moved:
  // a clamped or early fire leaves the expiry ahead, and only a passed one reloads.
  let fires = $state(0)
  $effect(() => {
    void fires
    const due = next
    if (!Number.isFinite(due)) return
    const timer = setTimeout(() => {
      now = Date.now()
      fires++
      if (due <= now) void reload()
    }, Math.min(MAX_WAIT, Math.max(0, due - Date.now())))
    return () => clearTimeout(timer)
  })

  // The add dialog's draft. The typed values live here and nowhere else: they
  // are cleared on success, on cancel or replacement, and when the board goes.
  const blank = () => ({ name: '', description: '', keys: [{ key: '', value: '' }], sites: '', ttl: DEFAULT_TTL })
  let draft = $state(blank())
  let refusal = $state<string | null>(null)

  function openAdd() {
    refusal = null
    ask({
      title: 'Add temp secret', body: addBody, data: null, confirm: 'Add',
      onconfirm: add,
      oncancel: () => { draft = blank() },
    })
  }

  async function add() {
    refusal = null
    const name = draft.name.trim()
    const rows = draft.keys.filter((r) => r.key.trim() || r.value).map((r) => ({ key: r.key.trim(), value: r.value }))
    const sites = draft.sites.split('\n').map((l) => l.trim()).filter(Boolean)
    if (!name || !rows.length || rows.some((r) => !r.key || !r.value) || !sites.length) {
      return refuse('Fill in a name, at least one key with its value, and at least one allowed site.')
    }
    const twice = rows.find((r, i) => rows.findIndex((o) => o.key === r.key) !== i)
    if (twice) return refuse(`Two keys are named \`${twice.key}\`.`)
    refuseIfGone?.()
    try {
      await api(addPath(workspace), 'POST', {
        name, description: draft.description.trim(), keys: Object.fromEntries(rows.map((r) => [r.key, r.value])),
        allowed_urls: sites, ttl: draft.ttl,
      })
    } catch (err) {
      // The server's sentence stays under what was typed; anything else is the modal's alert.
      if (!(err instanceof ApiError) || (err.status !== 400 && err.status !== 409)) throw err
      return refuse(err.message)
    }
    draft = blank()
    if (!isGone?.()) await reload()
  }

  function refuse(said: string): never {
    refusal = said
    throw new Shown(said)
  }

  const where = (s: Secret) => scopeOf(s) + ' / ' + s.name

  function move(s: Secret) {
    ask({
      title: 'Move to global', body: moveBody, data: where(s), confirm: 'Move',
      onconfirm: async () => {
        refuseIfGone?.()
        await api(secretPath(s) + '/move', 'POST', { to: 'global' })
        if (!isGone?.()) await reload()
      },
    })
  }

  function drop(s: Secret) {
    ask({
      title: 'Delete this temp secret?', body: dropBody, data: where(s), confirm: 'Delete', danger: true,
      onconfirm: async () => {
        refuseIfGone?.()
        await api(secretPath(s), 'DELETE')
        if (!isGone?.()) await reload()
      },
    })
  }
</script>

{#snippet addBody()}
  <label class="field">Name <input type="text" bind:value={draft.name} /></label>
  <label class="field">Description <input type="text" bind:value={draft.description} /></label>
  {#each draft.keys as row, i (i)}
    <div class="row">
      <input type="text" class="grow" aria-label="Key name" placeholder="key" bind:value={row.key} />
      <input type="password" class="grow" aria-label="Value" placeholder="value" autocomplete="new-password" bind:value={row.value} />
      {#if draft.keys.length > 1}
        <button type="button" aria-label="Remove key" onclick={() => { draft.keys = draft.keys.filter((_, j) => j !== i) }}>×</button>
      {/if}
    </div>
  {/each}
  <button type="button" onclick={() => { draft.keys = [...draft.keys, { key: '', value: '' }] }}>+ key</button>
  <label class="field">Allowed sites <textarea rows="3" placeholder="https://app.example.com" bind:value={draft.sites}></textarea></label>
  <p class="small muted">{SITES_HINT}</p>
  <label class="field">Expires after unused for
    <select bind:value={draft.ttl}>{#each TTLS as [secs, label] (secs)}<option value={secs}>{label}</option>{/each}</select></label>
  <p class="small muted">{workspace === null ? 'Global: every workspace can use it.' : `Only ${workspace} can use it.`}</p>
  {#if refusal}<p class="small error refusal">{refusal}</p>{/if}
{/snippet}
{#snippet moveBody(label: string)}<p>It moves into the global scope, where every workspace's agent can use it. It keeps its sites and its time left.</p><ul class="names"><li>{label}</li></ul>{/snippet}
{#snippet dropBody(label: string)}<p>It is removed from the store for good. There is no undo.</p><ul class="names"><li>{label}</li></ul>{/snippet}
{#snippet acts(s: Secret)}
  {#each actionsFor(s, workspace) as a (a)}
    {#if a === 'move'}
      <button type="button" data-move title="Move to global" aria-label="Move to global" onclick={() => move(s)}>🌐</button>
    {:else if a === 'delete'}
      <button type="button" class="danger" data-drop title="Delete this secret" aria-label="Delete this secret" onclick={() => drop(s)}>🗑️</button>
    {:else if a === 'edit'}
      <button type="button" data-edit-config onclick={() => onedit?.(s.name)}>Edit in Config</button>
    {/if}
  {/each}
{/snippet}

{#snippet addAndWarn(d: SecretsPayload)}
  <button type="button" onclick={openAdd}>Add temp secret</button>
  {#if d.temp?.warn_plaintext}<span class="small plaintext">{PLAINTEXT}</span>{/if}
{/snippet}

{#if error}
  <div class="empty error">{error}</div>
{:else if !data}
  <div class="empty">Loading…</div>
{:else}
  {#if workspace === null}
    <div class="row"><h2 class="grow">Secrets</h2>{@render addAndWarn(data)}</div>
    <p class="small muted">What flows can type without anyone seeing it: names, keys and where each may be used, never a value.</p>
  {:else}
    <div class="row">{@render addAndWarn(data)}</div>
    <p class="small muted">What this workspace's agent can type: its own secrets, then the global ones. Never a value.</p>
  {/if}
  {#if workspace === null && live.length}
    <div class="tags">
      {#each [null, ...(hasGlobal ? ['global'] : []), ...scopes] as w (w ?? '\0all')}
        <button type="button" class={['tag', pick === w && 'on']} aria-pressed={pick === w} onclick={() => (picked = w)}>{w ?? 'all'}</button>
      {/each}
    </div>
  {/if}
  {#if !live.length}
    <div class="empty">{workspace === null ? 'No secrets yet.' : 'No secrets for this workspace yet.'}</div>
  {:else}
    {#each shown as s (secretKey(s))}
      {#snippet cardActs()}{@render acts(s)}{/snippet}
      <SecretCard secret={s} {now} actions={actionsFor(s, workspace).length ? cardActs : undefined} />
    {/each}
  {/if}
{/if}

<style>
  .field { display: flex; flex-direction: column; gap: 4px; margin: 0 0 8px; }
</style>
