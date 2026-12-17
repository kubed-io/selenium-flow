<script lang="ts">
  import { onMount } from 'svelte'
  import type { SecretsPayload } from '../lib/types'
  import type { Api } from './api'
  import { Latest } from './latest'
  import SecretsBoard from './SecretsBoard.svelte'

  let { api }: { api: Api } = $props()
  // Raw: an API response, replaced wholesale, never mutated.
  let data = $state.raw<SecretsPayload | null>(null)
  let error = $state<string | null>(null)
  const loads = new Latest()

  const load = () => loads.run((signal) => api<SecretsPayload>('/admin/secrets', 'GET', undefined, signal),
    (d) => { data = d; error = null }, (e) => { error = e.message })
  onMount(() => {
    void load()
    return () => loads.abort()
  })
</script>

<section id="paneSecrets">
  <div id="secrets">
    <SecretsBoard {data} {error} workspace={null} reload={load} />
  </div>
</section>
