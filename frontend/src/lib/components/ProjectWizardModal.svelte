<script lang="ts">
  import type { Project } from "../types";
  import Modal from "./Modal.svelte";
  import ProjectForm from "./ProjectForm.svelte";

  interface Props {
    isOpen?: boolean;
    onClose: () => void;
    onProjectCreated: (project: Project) => void;
  }
  let { isOpen = false, onClose, onProjectCreated }: Props = $props();
</script>

<Modal {isOpen} {onClose} title="New project" closeOnBackdrop={false}>
  <ProjectForm onCancel={onClose} onCreated={onProjectCreated} />
</Modal>
