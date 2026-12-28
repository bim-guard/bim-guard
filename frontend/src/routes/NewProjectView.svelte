<script lang="ts">
  import PageHeader from "../lib/components/PageHeader.svelte";
  import ProjectForm from "../lib/components/ProjectForm.svelte";
  import type { Project } from "../lib/types";

  interface Props {
    onCancel: () => void;
    onProjectCreated: (project: Project) => void;
  }
  let { onCancel, onProjectCreated }: Props = $props();
</script>

<div class="mx-auto max-w-xl space-y-6">
  <PageHeader category="Overview" title="New project" />
  <ProjectForm {onCancel} onCreated={onProjectCreated} />
</div>
