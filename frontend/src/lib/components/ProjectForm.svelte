<script lang="ts">
  import { projectsApi } from "../api";
  import { authState } from "../auth.svelte";
  import type { Project } from "../types";
  import Alert from "./Alert.svelte";
  import { Button, FormField, Input } from "./ui";

  interface Props {
    onCancel: () => void;
    onCreated: (project: Project) => void;
  }
  let { onCancel, onCreated }: Props = $props();

  const textFields = [
    { key: "client_name", label: "Client", minlength: 1, maxlength: 200, hint: "" },
    { key: "name", label: "Project name", minlength: 1, maxlength: 200, hint: "" },
    { key: "short_name", label: "Short name", minlength: 2, maxlength: 24, hint: "Shown in the header" },
    { key: "project_code", label: "Project code", minlength: 2, maxlength: 6, hint: "Letters and digits" },
  ] as const;

  let form = $state({
    client_name: "",
    name: "",
    short_name: "",
    project_code: "",
  });
  let saving = $state(false);
  let problem = $state("");

  async function save(event: SubmitEvent) {
    event.preventDefault();
    saving = true;
    problem = "";
    try {
      const project = await projectsApi.create({
        ...form,
        project_code: form.project_code.toUpperCase(),
        analysis_type: "Arch",
        organization_id: authState.activeOrganizationId ?? null,
      });
      onCreated(project);
    } catch (error) {
      problem = error instanceof Error ? error.message : "The project could not be saved.";
    } finally {
      saving = false;
    }
  }
</script>

<form class="space-y-4" onsubmit={save}>
  {#if problem}
    <Alert type="error" message={problem} />
  {/if}

  {#each textFields as { key, label, hint, ...limits } (key)}
    <FormField {label} {hint} htmlFor="project-{key}" required>
      <Input
        id="project-{key}"
        bind:value={form[key]}
        pattern={key === "project_code" ? "[A-Za-z0-9]+" : undefined}
        required
        {...limits}
      />
    </FormField>
  {/each}

  <p class="text-caption text-fg-muted">Add models from the Models page after saving.</p>

  <div class="flex justify-end gap-2">
    <Button onclick={onCancel}>Cancel</Button>
    <Button type="submit" variant="primary" loading={saving} disabled={saving}>Create project</Button>
  </div>
</form>
