<script lang="ts">
  import { onMount } from 'svelte'
  import SecretCard from '../lib/SecretCard.svelte'
  import { scopeOf, secretKey, unexpired } from '../lib/secrets'
  import type { SecretsPayload } from '../lib/types'
  import { MAX_WAIT, PLAINTEXT } from './secrets'

  let { data, error, workspace, reload }: {
    data: SecretsPayload | null; error: string | null; workspace: string | null; reload: () => Promise<void>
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
  // A picked workspace no longer drawn falls back to all, and is forgotten, so
  // one that comes back is not silently picked again.
  const pick = $derived(picked !== null && (picked === 'global' || scopes.includes(picked)) ? picked : null)
  const shown = $derived(pick === null ? live : live.filter((s) => scopeOf(s) === pick))

  onMount(() => {
    const tick = setInterval(() => { now = Date.now() }, 30_000)
    return () => clearInterval(tick)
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
</script>

{#if error}
  <div class="empty error">{error}</div>
{:else if !data}
  <div class="empty">Loading…</div>
{:else}
  {#if workspace === null}
    <div class="row"><h2 class="grow">Secrets</h2>
      <button type="button">Add temp secret</button>
      {#if data.temp?.warn_plaintext}<span class="small plaintext">{PLAINTEXT}</span>{/if}</div>
    <p class="small muted">What flows can type without anyone seeing it: names, keys and where each may be used, never a value.</p>
  {/if}
  {#if workspace === null && live.length}
    <div class="tags">
      {#each [null, 'global', ...scopes] as w (w ?? '\0all')}
        <button type="button" class={['tag', pick === w && 'on']} aria-pressed={pick === w} onclick={() => (picked = w)}>{w ?? 'all'}</button>
      {/each}
    </div>
  {/if}
  {#if !live.length}
    <div class="empty">{workspace === null ? 'No secrets yet.' : 'No secrets for this workspace yet.'}</div>
  {:else}
    {#each shown as s (secretKey(s))}<SecretCard secret={s} {now} />{/each}
  {/if}
{/if}
