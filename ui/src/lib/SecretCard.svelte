<script lang="ts">
  import type { Snippet } from 'svelte'
  import { until } from './format'
  import { fromOf, keyLabel, reasonOf, scopeOf, warnsOf } from './secrets'
  import type { Secret } from './types'

  let { secret: s, now = Date.now(), actions }: { secret: Secret; now?: number; actions?: Snippet } = $props()
  const warns = $derived(warnsOf(s))
  const reason = $derived(reasonOf(s))
  const scope = $derived(scopeOf(s))
</script>

<div class="card secret">
  <div class="row"><span>🔑</span><strong class="grow">{s.name}</strong>
    {#if scope !== 'global'}<span class="pill src workspace">{scope}</span>{:else}<span class="pill scope">{scope}</span>{/if}
    {#if s.temp}<span class="pill temp">temp</span>{#if s.expires_at}<span class="small muted expires">expires in {until(s.expires_at, now)}</span>{/if}{/if}
    {#each warns as warn (warn)}<span class="pill warn">{warn}</span>{/each}
    {#if actions}<div class="acts">{@render actions()}</div>{/if}</div>
  {#if s.description}<div>{s.description}</div>{/if}
  {#if reason}<div class="small error">{reason}</div>{/if}
  {#if s.keys}
    <div class="fact"><span class="k">keys</span>{#each s.keys as k (k)}<span class="pill">{keyLabel(s, k)}</span>{/each}</div>
    <div class="fact"><span class="k">allowed</span>{(s.allowed_urls || []).join(', ') || '—'}</div>
  {/if}
  {#if s.origins?.length}<div class="fact"><span class="k">from</span><span class="small muted">{fromOf(s)}</span></div>{/if}
</div>
