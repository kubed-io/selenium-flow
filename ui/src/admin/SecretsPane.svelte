<script lang="ts">
  import { onMount } from 'svelte'
  import type { SecretsPayload } from '../lib/types'
  import type { Api } from './api'
  import { Latest } from './latest'
  import Modal from './Modal.svelte'
  import type { ModalSpec } from './modal'
  import SecretsBoard from './SecretsBoard.svelte'

  let { api }: { api: Api } = $props()
  // Raw: an API response, replaced wholesale, never mutated.
  let data = $state.raw<SecretsPayload | null>(null)
  let error = $state<string | null>(null)
  const loads = new Latest()

  // Stored erased: each spec's body snippet is typed to its own data, and only
  // that pairing matters, which `ask` checks at the call site.
  let modal = $state.raw<ModalSpec<never> | null>(null)
  /* One modal at a time. Each closes itself by identity: a box dropped while
     its confirm was in flight must not, when that confirm lands, close
     whichever box replaced it. */
  function ask<T>(spec: ModalSpec<T>) {
    modal?.oncancel?.()
    const mine: ModalSpec<T> = {
      ...spec,
      onconfirm: async () => {
        await spec.onconfirm()
        if ((modal as unknown) === mine) modal = null
      },
      oncancel: () => {
        spec.oncancel?.()
        if ((modal as unknown) === mine) modal = null
      },
    }
    modal = mine as unknown as ModalSpec<never>
  }

  const load = () => loads.run((signal) => api<SecretsPayload>('/admin/secrets', 'GET', undefined, signal),
    (d) => { data = d; error = null }, (e) => { error = e.message })
  onMount(() => {
    void load()
    return () => {
      loads.abort()
      // The open box's cancel clears what its dialog was holding.
      modal?.oncancel?.()
    }
  })
</script>

<section id="paneSecrets">
  <div id="secrets">
    <SecretsBoard {data} {error} workspace={null} reload={load} {api} {ask} />
  </div>
</section>
{#if modal}
  <!-- Keyed: a box that replaces another starts fresh, not busy. It closes
       itself by identity (see `ask`), so its own close report is not needed. -->
  {#key modal}
    <Modal spec={modal} onclosed={() => {}} />
  {/key}
{/if}
