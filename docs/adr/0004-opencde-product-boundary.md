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
4. **License Verification Gate:** Verify `osama-ata/OpenCDE` / `Dangl.OpenCDE` upstream license terms before setting commercial or dual-license packaging for standalone distribution.

## Rationale

- Isolates `.NET + Angular` build/security maintenance from `bim-guard`.
- Creates an independent openCDE adoption wedge while compounding brand, docs, and enterprise sales under `bim-guard.xyz` for a two-person team.
