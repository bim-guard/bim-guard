<script lang="ts">
  import { projectsApi } from "../api";
  import { authState } from "../auth.svelte";
  import type { Project } from "../types";
  import Alert from "./Alert.svelte";
  import { Button, FormField, Input, Select } from "./ui";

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
    country: "",
    project_type: "",
    building_code: "",
  });
  let saving = $state(false);
  let problem = $state("");

  const loadingChoices = projectsApi.options();
  const asOptions = (values: string[]) => values.map((value) => ({ value, label: value }));

  async function save(event: SubmitEvent) {
    event.preventDefault();
    if (!form.country || !form.project_type) {
      problem = "Choose a jurisdiction and a building type.";
      return;
    }
    saving = true;
    problem = "";
    try {
      const project = await projectsApi.create({
        ...form,
        project_code: form.project_code.toUpperCase(),
        building_code: form.building_code || null,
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

  {#await loadingChoices then choices}
    <FormField label="Jurisdiction" required>
      <Select
        ariaLabel="Jurisdiction"
        options={asOptions(choices.countries)}
        bind:value={form.country}
        onValueChange={() => (form.building_code = "")}
      />
    </FormField>
    <FormField label="Building type" required>
      <Select
        ariaLabel="Building type"
        options={asOptions(choices.project_types)}
        bind:value={form.project_type}
      />
    </FormField>
    <FormField label="Building code" hint="Optional">
      <Select
        ariaLabel="Building code"
        options={choices.building_codes
          .filter(({ jurisdictions = [] }) => !jurisdictions.length || jurisdictions.includes(form.country))
          .map(({ id, name }) => ({ value: id, label: name }))}
        bind:value={form.building_code}
      />
    </FormField>
  {:catch}
    <Alert type="error" message="The lists of jurisdictions and building types could not be loaded." />
  {/await}

  <p class="text-caption text-fg-muted">Add models from the Models page after saving.</p>

  <div class="flex justify-end gap-2">
    <Button onclick={onCancel}>Cancel</Button>
    <Button type="submit" variant="primary" loading={saving} disabled={saving}>Create project</Button>
  </div>
</form>
