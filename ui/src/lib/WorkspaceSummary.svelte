<script lang="ts">
  import type { Snippet } from 'svelte'
  import type { WorkspaceRow } from './types'

  /* The workspace's masthead (UI-79): its name, a divider, its session chips
     (`children`), and `never expires` when it is kept. No browser mark: the
     browser is a session's, and each chip names its own. */
  let { data, children }: { data: WorkspaceRow | null; children?: Snippet } = $props()
  const s = $derived(data ?? ({ key: '' } as WorkspaceRow))
</script>

<div class="card">
  <div class="row masthead">
    <strong>{s.name || s.owner || 'Workspace'}</strong>
    {#if children}
      <span class="divider" aria-hidden="true"></span>
      <div class="grow">{@render children()}</div>
    {:else}
      <span class="grow"></span>
    {/if}
    {#if s.kept}<span class="small muted">never expires</span>{/if}
  </div>
</div>

<style>
  .masthead { flex-wrap: wrap; gap: 12px; }
  .divider { align-self: stretch; width: 1px; background: var(--line); }
</style>
