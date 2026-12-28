<script lang="ts">

  import { onMount, onDestroy } from "svelte";
  import { Loader2, AlertCircle, RefreshCw, ClipboardList, LayoutGrid, ListTree, Copy } from "lucide-svelte";
  import { projectsApi, modelsApi, analyzeApi } from "../api";
  import { authHeaders, authReady } from "../authToken";
  import { buildIssueLog, copyToClipboard, toErrorLogEntry, type ErrorLogEntry } from "../utils/errorLog";
  import { resolvedTheme } from "../theme";
  import type { Model } from "../types";
  import CollapsiblePanel from "./CollapsiblePanel.svelte";
  import ViewerRibbon from "./viewer/ViewerRibbon.svelte";
  import LayersPanel from "./viewer/LayersPanel.svelte";
  import SpatialTreePanel from "./viewer/SpatialTreePanel.svelte";
  import PropertiesSection from "./viewer/PropertiesSection.svelte";
  import { AccordionRoot } from "./ui";

  interface Props {
    projectId?: number | null;
    elementGuid?: string | null;
    bcfArtifactId?: number | null;
    /** The attached model to show. The primary model is shown if this is null. */
    fileId?: number | null;
    /** Display name for the model on screen, shown by the ribbon when there's only one to pick from. */
    fileName?: string;
    /** The project's attached models, forwarded to the ribbon's model switcher when there's more than one. */
    ifcFiles?: Model[];
    /** Called with the id the user picked from the ribbon's model switcher. */
    onSelectFile?: (id: number) => void;
    /** A message for the page to show when a linked element cannot be highlighted. */
    notFoundMessage?: string | null;
  }

  let {
    projectId = null,
    elementGuid = null,
    bcfArtifactId = null,
    fileId = null,
    fileName = "",
    ifcFiles = [],
    onSelectFile,
    notFoundMessage = $bindable(null),
  }: Props = $props();

  let viewportHost: HTMLDivElement = $state();
  let detailsHost: HTMLDivElement = $state();

  const RIGHT_DOCK_SECTIONS_KEY = "bimguard-collapsible-panel:viewer-right-dock:open-sections";
  function loadOpenRightSections(): string[] {
    try {
      const raw = localStorage.getItem(RIGHT_DOCK_SECTIONS_KEY);
      return raw ? JSON.parse(raw) : ["bcf-topics"];
    } catch {
      return ["bcf-topics"];
    }
  }
  let openRightSections: string[] = $state(loadOpenRightSections());
  $effect(() => {
    try {
      localStorage.setItem(RIGHT_DOCK_SECTIONS_KEY, JSON.stringify(openRightSections));
    } catch {
      // Best-effort only (private browsing, storage disabled, etc.)
    }
  });

  const RIGHT_DOCK_SECTION_ICONS = [
    { id: "bcf-topics", label: "BCF Topics", icon: ClipboardList },
    { id: "spatial-tree", label: "Spatial Hierarchy", icon: ListTree },
    { id: "layers", label: "Layers", icon: LayoutGrid },
  ];

  // Historically BCF Topics lived in its own always-open left panel; default
  // the merged dock to open (with just BCF Topics expanded) so that visibility
  // carries over for anyone without a stored preference yet.
  let rightDockCollapsed = $state(false);
  function openRightSection(id: string) {
    rightDockCollapsed = false;
    if (!openRightSections.includes(id)) {
      openRightSections = [...openRightSections, id];
    }
  }
  let viewerAPI: any = $state(null);
  let loading = $state(false);
  let loadingMessage = $state("Initializing OpenBIM 3D Viewport...");
  let error: string | null = $state(null);
  let errorLog: ErrorLogEntry[] = $state([]);
  let errorLogCopied = $state(false);
  let loadedProjectId: number | null = $state(null);
  let loadedFileId: number | null = $state(null);
  let loadedBcfArtifactId: number | null = $state(null);
  let isInitialized = false;

  // Placeholder: highlighting a linked element needs the BCF export (spec 09).
  const FOCUS_UNAVAILABLE = "Showing the whole model. Jumping to an element is being rebuilt.";

  async function init() {
    if (!viewportHost || isInitialized) return;
    try {
      loading = true;
      loadingMessage = "Loading 3D graphics engine...";
      error = null;

      // Dynamic runtime import from static assets without bundling through Vite
      const viewerModuleUrl = "/static/js/viewer/ifc-viewer.js?v=viewer-bcf-resilience-1";
      const mod = await import(/* @vite-ignore */ viewerModuleUrl);

      // The viewer takes its host element, with the panels attached as properties.
      const mounts = Object.assign(viewportHost, {
        viewport: viewportHost,
        details: detailsHost,
        drawings: null,
      });

      viewerAPI = await mod.initViewer(mounts);
      if (!viewerAPI) {
        throw new Error("The 3D viewer could not start. Reload the page to try again.");
      }
      isInitialized = true;

      if (projectId) {
        await loadProjectModel(projectId, fileId);
      }
    } catch (err: any) {
      console.error("Failed to initialize 3D viewer:", err);
      error = err?.message || "Failed to initialize 3D viewer engine";
      errorLog = [toErrorLogEntry(err, "viewer init")];
    } finally {
      loading = false;
    }
  }

  async function loadProjectModel(id: number, modelId: number | null) {
    if (!viewerAPI) return;
    try {
      loading = true;
      loadingMessage = `Loading ${fileName || "the model"}...`;
      error = null;
      errorLog = [];

      // This module's own fetch (in the static viewer bundle) doesn't go
      // through api.ts's apiFetch, so it doesn't get that choke point's wait
      // for the initial Supabase session lookup for free. A direct deep link
      // into the viewer can reach here before that lookup settles; wait for
      // it explicitly so the first request carries a real token instead of
      // racing into a "missing bearer token" 401.
      await authReady;

      // Keep the view when switching between models of the same project.
      const camera = id === loadedProjectId ? (viewerAPI.getCameraState?.() ?? null) : null;

      const ifcUrl = modelId ? modelsApi.downloadUrl(id, modelId) : projectsApi.getIfcUrl(id);
      await viewerAPI.loadIfc(ifcUrl, authHeaders);
      loadedProjectId = id;
      loadedFileId = modelId;

      if (camera) await viewerAPI.setCameraState?.(camera);

      if (bcfArtifactId) {
        loadingMessage = "Loading BCF viewpoints...";
        try {
          const sources = [
            { label: `artifact:${bcfArtifactId}`, url: analyzeApi.getBcfArtifactUrl(bcfArtifactId) },
            { label: "latest", url: analyzeApi.getLatestBcfUrl(id) },
          ];
          await viewerAPI.loadBcf(sources, elementGuid, authHeaders);
        } catch (bcfErr: any) {
          console.warn("[bimguard-3d] Failed to load BCF viewpoints:", bcfErr);
          if (elementGuid) {
            notFoundMessage = FOCUS_UNAVAILABLE;
          } else {
            notFoundMessage = `BCF viewpoints could not be loaded for artifact #${bcfArtifactId}. Showing 3D model without viewpoints.`;
          }
        } finally {
          loadedBcfArtifactId = bcfArtifactId;
        }
      } else if (elementGuid) {
        notFoundMessage = FOCUS_UNAVAILABLE;
      }
    } catch (err: any) {
      console.error("Failed to load project IFC:", err);
      error = err?.message || "Failed to load IFC geometry for this project";
      errorLog = [toErrorLogEntry(err, `project #${id}`)];
    } finally {
      loading = false;
    }
  }

  async function loadLocalFile(file: File) {
    if (!viewerAPI) return;
    try {
      loading = true;
      loadingMessage = `Parsing ${file.name}...`;
      error = null;
      errorLog = [];
      await viewerAPI.loadIfc(file);
      loadedProjectId = null;
      loadedFileId = null;
    } catch (err: any) {
      console.error("Failed to parse local IFC file:", err);
      error = err?.message || "Failed to parse local IFC model";
      errorLog = [toErrorLogEntry(err, file.name)];
    } finally {
      loading = false;
    }
  }

  onMount(() => {
    init();

    // ThatOpen's <bim-button> keeps its text in a `label` attribute and
    // renders it inside a shadow root, so from the page it is an unnamed
    // role="button". Mirror the label into aria-label as controls appear.
    const nameBimButtons = () => {
      for (const el of document.querySelectorAll<HTMLElement>("bim-button[label]:not([aria-label])")) {
        el.setAttribute("aria-label", el.getAttribute("label") ?? "");
      }
    };
    nameBimButtons();
    const observer = new MutationObserver(nameBimButtons);
    observer.observe(document.body, { childList: true, subtree: true });
    return () => observer.disconnect();
  });

  onDestroy(() => {
    if (viewerAPI && viewerAPI.dispose) {
      viewerAPI.dispose();
      viewerAPI = null;
    }
    isInitialized = false;
  });

  $effect(() => {
    if (viewerAPI && projectId && (projectId !== loadedProjectId || fileId !== loadedFileId)) {
      loadProjectModel(projectId, fileId);
    }
  });

  $effect(() => {
    if (viewerAPI && bcfArtifactId && bcfArtifactId !== loadedBcfArtifactId && loadedProjectId) {
      const targetBcfId = bcfArtifactId;
      loadedBcfArtifactId = targetBcfId;
      const sources = [
        { label: `artifact:${targetBcfId}`, url: analyzeApi.getBcfArtifactUrl(targetBcfId) },
        { label: "latest", url: analyzeApi.getLatestBcfUrl(loadedProjectId) },
      ];
      viewerAPI.loadBcf(sources, elementGuid, authHeaders).catch((bcfErr: any) => {
        console.warn("[bimguard-3d] Failed to load BCF viewpoints overlay:", bcfErr);
        if (elementGuid) {
          notFoundMessage = FOCUS_UNAVAILABLE;
        } else {
          notFoundMessage = `BCF viewpoints could not be loaded for artifact #${targetBcfId}. Showing 3D model without viewpoints.`;
        }
      });
    }
  });

  $effect(() => {
    if (!elementGuid) notFoundMessage = null;
  });

  $effect(() => {
    if (viewerAPI && viewerAPI.setTheme && $resolvedTheme) {
      viewerAPI.setTheme($resolvedTheme);
    }
  });
</script>

<div
  class="bimguard-viewer-root bimguard-viewer-container relative flex flex-col overflow-hidden bg-surface-canvas"
>
  <!-- Loading indicator: a slim strip, present only while actually loading so
       the viewport otherwise fills the whole card right up to the ribbon. -->
  {#if loading}
    <div
      class="z-20 flex shrink-0 items-center gap-2 border-b border-accent/40 bg-accent/15 px-4 py-1.5 text-xs text-accent"
    >
      <Loader2 class="h-3.5 w-3.5 animate-spin text-accent" />
      <span class="font-medium">{loadingMessage}</span>
    </div>
  {/if}

  <!-- Error Alert Banner -->
  {#if error}
    <div
      class="z-20 flex shrink-0 items-center justify-between border-b border-critical-border bg-critical-bg p-3.5 text-xs text-critical"
    >
      <div class="flex items-center gap-2">
        <AlertCircle class="h-4 w-4 shrink-0 text-critical" />
        <span>{error}</span>
      </div>
      <div class="flex items-center gap-2">
        {#if errorLog.length > 0}
          <button
            type="button"
            onclick={async () => {
              const ok = await copyToClipboard(
                buildIssueLog("Viewer Error Log", { "Project ID": projectId ?? undefined }, errorLog),
              );
              if (ok) {
                errorLogCopied = true;
                setTimeout(() => (errorLogCopied = false), 2000);
              }
            }}
            class="flex items-center gap-1 rounded-lg border border-critical-border px-2.5 py-1 text-caption font-medium text-critical transition-opacity hover:opacity-80"
          >
            <Copy class="h-3 w-3" />
            <span>{errorLogCopied ? "Copied!" : "Copy issue log"}</span>
          </button>
        {/if}
        {#if projectId}
          <button
            type="button"
            onclick={() => loadProjectModel(projectId, fileId)}
            class="flex items-center gap-1 rounded-lg border border-critical-border bg-critical-bg px-2.5 py-1 text-caption font-medium text-critical transition-opacity hover:opacity-90"
          >
            <RefreshCw class="h-3 w-3" />
            <span>Retry</span>
          </button>
        {/if}
      </div>
    </div>
  {/if}

  <!-- Revit-style ribbon: tabs of grouped buttons driving the engine bridge -->
  {#if viewerAPI}
    <ViewerRibbon
      {viewerAPI}
      {fileName}
      {ifcFiles}
      selectedFileId={fileId}
      {onSelectFile}
      onLocalFile={loadLocalFile}
    />
  {/if}

  <!-- Docked workspace: one collapsible Properties dock (BCF/Spatial/Layers) around the 3D viewport -->
  <div class="flex min-h-0 flex-1">
    <div
      bind:this={viewportHost}
      role="region"
      aria-label="3D model viewport"
      class="min-h-0 min-w-0 flex-1 bg-surface-canvas"
    ></div>

    <CollapsiblePanel
      title="Properties"
      icon={ClipboardList}
      side="right"
      id="viewer-right-dock"
      bind:collapsed={rightDockCollapsed}
      resizable
      initialSize={340}
      maxSize={720}
    >
      {#snippet collapsedRail()}
        {#each RIGHT_DOCK_SECTION_ICONS as section (section.id)}
          <button
            type="button"
            onclick={() => openRightSection(section.id)}
            class="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg focus-visible:outline-hidden focus-visible:ring-1 focus-visible:ring-accent {openRightSections.includes(
              section.id,
            )
              ? 'bg-surface-selected text-accent'
              : 'text-fg-muted hover:bg-surface-hover hover:text-fg-primary'}"
            aria-label={section.label}
            title={section.label}
          >
            <section.icon class="h-4 w-4" />
          </button>
        {/each}
      {/snippet}

      <AccordionRoot
        type="multiple"
        bind:value={openRightSections}
        class="w-full rounded-none border-0 divide-y divide-border-subtle bg-transparent"
      >
        <PropertiesSection value="bcf-topics" title="BCF Topics" icon={ClipboardList}>
          <div bind:this={detailsHost} class="min-h-0"></div>
        </PropertiesSection>
        <PropertiesSection value="spatial-tree" title="Spatial Hierarchy" icon={ListTree}>
          <SpatialTreePanel {projectId} />
        </PropertiesSection>
        <PropertiesSection value="layers" title="Layers" icon={LayoutGrid}>
          <LayersPanel {viewerAPI} />
        </PropertiesSection>
      </AccordionRoot>
    </CollapsiblePanel>
  </div>
</div>
