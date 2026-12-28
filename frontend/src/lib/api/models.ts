import type {
  AttachRepoModelsPayload,
  GitHubRepo,
  GitHubRepoCreatePayload,
  GitHubRepoStructure,
  GitHubRepoUpdatePayload,
  Model,
  ModelAttachStatusResponse,
  ModelListResponse,
  ModelUploadResponse,
  UploadLimitsResponse,
  UploadUrlResponse,
} from "../types";
import { withAuthToken } from "../authToken";
import { API_BASE, apiFetch, apiFetchSurvivingRestart, handleResponse, storageUploadTarget } from "./client";

/** Send a model straight to storage (resumable), and return the reference to confirm it with. */
async function sendToStorage(
  projectId: number,
  file: File,
  signal?: AbortSignal,
  onSent?: (bytes: number) => void,
): Promise<string> {
  const contentType = file.type || "application/octet-stream";
  const res = await apiFetch(`${API_BASE}/projects/${projectId}/models/upload-url`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ file_name: file.name, size_bytes: file.size, content_type: contentType }),
    signal,
  });
  const { storage_reference, token } = await handleResponse<UploadUrlResponse>(res);
  const tus = await import("tus-js-client");

  await new Promise<void>((resolve, reject) => {
    const upload = new tus.Upload(file, {
      endpoint: `${import.meta.env.VITE_SUPABASE_URL}/storage/v1/upload/resumable/sign`,
      retryDelays: [0, 3000, 5000, 10000, 20000],
      headers: { apikey: import.meta.env.VITE_SUPABASE_ANON_KEY, "x-signature": token ?? "" },
      uploadDataDuringCreation: true,
      removeFingerprintOnSuccess: true,
      metadata: { ...storageUploadTarget(storage_reference), contentType },
      chunkSize: 6 * 1024 * 1024, // 6MB
      onError: (err) => reject(new Error(`Storage upload failed: ${err.message}`)),
      onProgress: (sent) => onSent?.(sent),
      onSuccess: () => resolve(),
    });
    signal?.addEventListener("abort", () => {
      upload.abort(true);
      reject(new DOMException("Aborted", "AbortError"));
    });
    upload.start();
  });
  return storage_reference;
}

export const modelsApi = {
  async list(projectId: number): Promise<Model[]> {
    const res = await apiFetch(`${API_BASE}/models?project_id=${projectId}`);
    const body = await handleResponse<ModelListResponse>(res);
    return body.models;
  },

  downloadUrl(projectId: number, modelId: number): string {
    return withAuthToken(`${API_BASE}/models/${modelId}/download?project_id=${projectId}`);
  },

  /** Promote one attached model to primary. Any previous primary is demoted. */
  async setPrimary(projectId: number, modelId: number): Promise<Model> {
    const res = await apiFetch(`${API_BASE}/models/${modelId}/primary?project_id=${projectId}`, {
      method: "POST",
    });
    return handleResponse<Model>(res);
  },

  /**
   * Detach and delete one attached model. Deleting the primary promotes the
   * next remaining model; deleting a project's last model leaves it with none.
   */
  async delete(projectId: number, modelId: number): Promise<void> {
    const res = await apiFetch(`${API_BASE}/models/${modelId}?project_id=${projectId}`, {
      method: "DELETE",
    });
    await handleResponse<void>(res);
  },

  /** Re-read schema/authoring-app/storey/element/discipline metadata for an attached model. */
  async refreshMetadata(projectId: number, modelId: number): Promise<Model> {
    const res = await apiFetch(
      `${API_BASE}/models/${modelId}/refresh-metadata?project_id=${projectId}`,
      { method: "POST" },
    );
    return handleResponse<Model>(res);
  },

  /** Edit an attached model's display name, role, or ISO 19650 fields. */
  async update(
    projectId: number,
    modelId: number,
    updates: Partial<
      Pick<
        Model,
        | "file_name"
        | "role"
        | "project_code"
        | "originator"
        | "volume_system"
        | "level"
        | "type"
        | "number"
        | "suitability_code"
        | "revision_code"
      >
    >,
  ): Promise<Model> {
    const res = await apiFetch(`${API_BASE}/models/${modelId}?project_id=${projectId}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(updates),
    });
    return handleResponse<Model>(res);
  },

  /** The largest model file the server accepts. Never hardcode it: it is a server setting. */
  async maxUploadBytes(): Promise<number> {
    const res = await apiFetch(`${API_BASE}/models/upload-limits`);
    return (await handleResponse<UploadLimitsResponse>(res)).max_upload_bytes;
  },

  /** Replace an attached model's stored IFC file with a new direct-to-cloud upload, in place. */
  async replace(projectId: number, modelId: number, file: File, signal?: AbortSignal, onProgress?: (percent: number) => void): Promise<Model> {
    const storage_reference = await sendToStorage(projectId, file, signal, (sent) =>
      onProgress?.(Math.round((sent / file.size) * 100)),
    );
    const res = await apiFetchSurvivingRestart(`${API_BASE}/models/${modelId}/replace-confirm?project_id=${projectId}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ storage_reference, file_name: file.name }),
      signal,
    });
    return handleResponse<Model>(res);
  },

  /** Poll the background attach job started by a confirmed upload. */
  async attachStatus(projectId: number): Promise<ModelAttachStatusResponse> {
    const res = await apiFetch(`${API_BASE}/projects/${projectId}/models/attach-status`);
    return handleResponse<ModelAttachStatusResponse>(res);
  },

  /**
   * Upload and attach IFC models one at a time, and return the server's warnings.
   *
   * Each model's job is waited for before the next upload starts: the server keeps
   * one job per project, so a second one would hide why the first was rejected.
   */
  async uploadAndWait(
    projectId: number,
    files: File[],
    primaryIndex: number,
    roles: string[],
    options?: {
      onProgress?: (attached: number, total: number) => void;
      pollMs?: number;
      signal?: AbortSignal;
    },
  ): Promise<string[]> {
    const warnings: string[] = [];
    for (const [index, file] of files.entries()) {
      const storage_reference = await sendToStorage(projectId, file, options?.signal);
      const res = await apiFetchSurvivingRestart(`${API_BASE}/projects/${projectId}/models/confirm`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          storage_reference,
          file_name: file.name,
          is_primary: index === primaryIndex,
          role: roles[index] || "",
        }),
        signal: options?.signal,
      });
      await handleResponse<ModelUploadResponse>(res);

      let job: ModelAttachStatusResponse;
      do {
        await new Promise((resolve) => setTimeout(resolve, options?.pollMs ?? 1500));
        if (options?.signal?.aborted) return warnings;
        job = await modelsApi.attachStatus(projectId);
      } while (job.processing);
      if (job.error) {
        const count = index ? ` ${index} of ${files.length} models were attached.` : "";
        throw new Error(job.error + count);
      }
      if (job.warning) warnings.push(job.warning);
      options?.onProgress?.(index + 1, files.length);
    }
    return warnings;
  },
};

let _cachedReposList: GitHubRepo[] | null = null;
const _cachedStructureMap: Record<number, GitHubRepoStructure> = {};

export const githubReposApi = {
  async list(forceRefresh = false): Promise<GitHubRepo[]> {
    if (_cachedReposList && !forceRefresh) {
      apiFetch(`${API_BASE}/repositories`)
        .then((res) => handleResponse<GitHubRepo[]>(res))
        .then((data) => {
          _cachedReposList = data;
        })
        .catch(() => {});
      return _cachedReposList;
    }
    const res = await apiFetch(`${API_BASE}/repositories`);
    const data = await handleResponse<GitHubRepo[]>(res);
    _cachedReposList = data;
    return data;
  },

  async get(id: number): Promise<GitHubRepo> {
    const res = await apiFetch(`${API_BASE}/repositories/${id}`);
    return handleResponse<GitHubRepo>(res);
  },

  async create(payload: GitHubRepoCreatePayload): Promise<GitHubRepo> {
    const res = await apiFetch(`${API_BASE}/repositories`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const created = await handleResponse<GitHubRepo>(res);
    _cachedReposList = null;
    return created;
  },

  async update(id: number, payload: GitHubRepoUpdatePayload): Promise<GitHubRepo> {
    const res = await apiFetch(`${API_BASE}/repositories/${id}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const updated = await handleResponse<GitHubRepo>(res);
    _cachedReposList = null;
    return updated;
  },

  async delete(id: number): Promise<void> {
    const res = await apiFetch(`${API_BASE}/repositories/${id}`, {
      method: "DELETE",
    });
    await handleResponse<void>(res);
    _cachedReposList = null;
    delete _cachedStructureMap[id];
  },

  async getStructure(id: number, forceRefresh = false): Promise<GitHubRepoStructure> {
    if (_cachedStructureMap[id] && !forceRefresh) {
      apiFetch(`${API_BASE}/repositories/${id}/structure`)
        .then((res) => handleResponse<GitHubRepoStructure>(res))
        .then((data) => {
          _cachedStructureMap[id] = data;
        })
        .catch(() => {});
      return _cachedStructureMap[id];
    }
    const res = await apiFetch(`${API_BASE}/repositories/${id}/structure`);
    const data = await handleResponse<GitHubRepoStructure>(res);
    _cachedStructureMap[id] = data;
    return data;
  },

  /**
   * Attach one or more IFC models from this repository to an existing
   * project. No bytes pass through this request -- each model is recorded
   * pointing at the repository's raw-content URL, fetched on demand.
   */
  async attachModelsToProject(
    projectId: number,
    payload: AttachRepoModelsPayload,
  ): Promise<ModelUploadResponse> {
    const res = await apiFetch(`${API_BASE}/projects/${projectId}/models/from-repo`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    return handleResponse<ModelUploadResponse>(res);
  },
};
