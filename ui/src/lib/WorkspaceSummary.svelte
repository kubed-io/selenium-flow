<script lang="ts">
  import { mastheadNote } from './format'
  import type { Snippet } from 'svelte'
  import type { WorkspaceRow } from './types'

  /* The workspace's masthead (UI-79): its name, a divider, its session chips
     (`children`), and a note (`never expires`, `dormant`, `kept until`) when one holds. No browser mark: the
     browser is a session's, and each chip names its own. */
  let { data, children }: { data: WorkspaceRow | null; children?: Snippet } = $props()
  const s = $derived(data ?? ({ key: '' } as WorkspaceRow))
  const note = $derived(mastheadNote(s))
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
    {#if note}<span class="small muted">{note}</span>{/if}
  </div>
</div>

<style>
  .masthead { flex-wrap: wrap; gap: 12px; }
  .divider { align-self: stretch; width: 1px; background: var(--line); }
</style>
