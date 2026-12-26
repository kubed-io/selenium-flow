<script lang="ts">
  import { keptText, metaLine, sessionFact, workspaceLabel, workspaceState } from './format'
  import type { WorkspaceRow } from './types'

  /* The workspace list (UI-83): each card lists its sessions in list order and
     counts their open browsers. No browser mark: a browser is a session's. */
  let { data, onpick }: { data: { workspaces?: WorkspaceRow[] } | null; onpick?: (key: string) => void } = $props()
  const workspaces = $derived(data?.workspaces ?? [])
</script>

{#if !workspaces.length}
  <div class="empty">No workspaces yet.</div>
{:else}
  {#each workspaces as s (s.key)}
    {const state = $derived(workspaceState(s))}
    {const sessions = $derived(s.sessions ?? [])}
    {const dormant = $derived(s.state === 'dormant')}
    <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions (today's card is mouse-only; changing that is new behaviour) -->
    <div class={['card', onpick && 'click']} data-state={dormant ? 'dormant' : undefined} onclick={onpick ? () => onpick(s.key) : undefined}>
      <div class="row">
        <span class="pill name">{workspaceLabel(s)}</span>
        <span class="grow"></span>
        {#if dormant}<span class="pill dormant">dormant</span>
        {:else}
          {#if state.endsWith(' open')}<span class="pill live">{state}</span>{:else}<span class="pill">{state}</span>{/if}
          {#if s.capture}{#if s.capturing || state === 'unknown'}<span class="pill capture">● capture</span>{:else}<span class="pill capture-paused">capture paused</span>{/if}{/if}
        {/if}
      </div>
      <div class="small muted" style="margin-top:6px">{[metaLine(s), keptText(s)].filter(Boolean).join(' · ')}</div>
      {#if s.url}<div class="small muted url">{s.url}</div>{/if}
      {#if sessions.length && !dormant}
        <div class="subs small">
          {#each sessions as x (x.name)}
            <span class="sub"><span class={['dot', x.live && 'live']} role="img" aria-label={x.live ? 'live' : 'not live'}></span>{x.name} <span class="muted">{sessionFact(x)}</span></span>
          {/each}
        </div>
      {/if}
    </div>
  {/each}
{/if}

<style>
  /* :global keeps the card's class attribute exactly `card` or `card click`. */
  :global(.card[data-state=dormant]) { opacity: .5; }
  .subs { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-top: 8px; }
  .sub { display: inline-flex; align-items: center; gap: 6px; padding: 2px 10px; border: 1px solid var(--line); border-radius: 999px; }
  .dot { width: 8px; height: 8px; border-radius: 50%; border: 1.5px solid var(--muted); box-sizing: border-box; }
  .dot.live { background: var(--ok); border-color: var(--ok); }
</style>
