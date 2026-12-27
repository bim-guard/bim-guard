# ADR 0002: Hybrid TypeScript Control Plane + Python Compute/AI

- **Status:** Accepted (2026-12-27)
- **Owners:** Osama Ata, Malak Yaseen

## Context

BIM-Guard's Svelte 5 + Web-IFC frontend and companion AECO platforms (`contracts-os`, `project-controls-platform`, `awesome-aeco-mcp`) are TypeScript-first, while OpenBIM geometry (`ifcopenshell`), IDS validation (`ifctester`), PDF layout parsing (`docling`), graph/SHACL (`networkx`, `pyshacl`), and ML/Hugging Face tooling are Python-native.

## Decision

Adopt a **hybrid runtime split** rather than rewriting everything in TypeScript or introducing Next.js:
1. **Frontend + 3D Viewer (TypeScript):** Keep **Svelte 5 + Vite + Web-IFC** (`frontend/`). Rewriting to Next.js/React adds SSR complexity with no gain for an authenticated WebGL/WASM 3D BIM workspace.
2. **Control Plane / API / CDE / BCF / MCP / SDK (TypeScript):** Gradually migrate the stateless API gateway, ISO 19650 CDE state machine, BCF REST API, MCP server, and `@bim-guard/sdk` + `aeco-tool-schema` npm packages to TypeScript (Hono / Workers).
3. **Compliance Engines, IFC, Docling & AI (Python):** Keep `ifcopenshell` (`>=0.9.0` for 2.5–3.4x faster opens, streaming mode, `reporter.Sqlite`, and `manifold` backend), `ifctester`, `NetworkX`, `pySHACL`, `Docling`, and ML/Hugging Face models in stateless Python workers (`ARQ` + Redis) and `bimguard-core` (PyPI).
4. **IFCX (IFC5)-Ready Intermediate Cache:** Design the Phase 2 intermediate IFC cache (Parquet/DuckDB) around an entity-component / layered JSON model rather than STEP line numbers, preparing for buildingSMART's IFCX Core & Modularisation standard.
