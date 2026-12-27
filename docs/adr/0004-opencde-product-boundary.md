# ADR 0004: Standalone OpenCDE Companion Product Boundary

- **Status:** Accepted (2026-12-28)
- **Owners:** Osama Ata, Malak Yaseen

## Context

In `docker-compose.yml`, the `opencde` service (`./docker/opencde`, built from `osama-ata/OpenCDE`, a modernized fork of `Dangl.OpenCDE`) runs as an independent ASP.NET Core + Angular + SQLite container that only shares Supabase JWKS bearer-token verification with `bim-guard`.

## Decision

Treat **OpenCDE** as a **standalone companion product/module** (`BIM-Guard OpenCDE`) rather than tightly coupling its `.NET + Angular` runtime into `bim-guard`:
1. **Separate Repository & Release Lifecycle:** Maintain OpenCDE outside `bim-guard`'s Python/TypeScript monorepo CI and SBOM, consuming it via `docker-compose.yml` or external openCDE REST endpoints.
2. **Keep `app/api/cde_integration.py` in `bim-guard`:** `bim-guard` retains its internal ISO 19650 state machine (`WIP` → `SHARED` → `PUBLISHED` → `ARCHIVED`) and openCDE client so it interoperates seamlessly with both `BIM-Guard OpenCDE` and third-party CDEs (ACC, Trimble).
3. **Cross-Platform Reuse:** Position standalone OpenCDE as shared ISO 19650 document infrastructure across `bim-guard`, `contracts-os`, and `project-controls-platform`.
4. **Upstream License & Competitive Positioning (Verified 2026-12-28):**
   - `osama-ata/OpenCDE` and upstream `Dangl-IT/Dangl.OpenCDE` are **MIT** (`Copyright (c) 2021 Dangl IT GmbH`).
   - Full self-hosted ISO 19650 CDEs already exist under AGPL-3.0 (e.g., `sitekeephq/sitekeep`, `OpenConstructionERP`). Rather than competing head-on as a generic DMS, keep OpenCDE as a **lightweight MIT reference microservice** (buildingSMART Foundation + Documents API with Supabase JWKS auth) and focus `bim-guard` on **Automated Code Compliance Checking (ACCC)**, deterministic OpenBIM verification, and empirical benchmarking.
5. **Future Porting Path:** Since OpenCDE is a pure HTTP/JSON OpenAPI specification backed by metadata + object storage, it can be ported to **TypeScript (Hono / Cloudflare Workers + R2 + D1)** in Phase 2–3 to eliminate the `.NET + Angular` container if desired, while keeping `bim-guard-opencde` running as-is in Phase 1.

## Rationale

- Isolates `.NET + Angular` build/security maintenance from `bim-guard`.
- Creates an independent openCDE adoption wedge while compounding brand, docs, and enterprise sales under `bim-guard.xyz` for a two-person team.
