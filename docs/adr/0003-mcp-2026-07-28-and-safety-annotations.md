# ADR 0003: MCP 2026-07-28 Compliance & Safety Annotations

- **Status:** Accepted (2026-12-27)
- **Owners:** Osama Ata, Malak Yaseen

## Context

Under the MCP 2026-07-28 specification, `ToolAnnotations` default conservatively when omitted (`readOnlyHint=false`, `destructiveHint=true`, `idempotentHint=false`, `openWorldHint=true`), causing MCP clients to prompt users unnecessarily on read-only queries or misclassify internal project mutations. Additionally, the Official MCP Registry (`server.json`, schema `2025-12-11`) separates discovery metadata from runtime tool schemas.

## Decision

1. **Explicit `ToolAnnotations` on every tool in `app/mcp_server.py`:** All read-only tools declare `readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False`; idempotent compute tools (`run_architecture_analysis`, `ingest_project_graph`) declare `readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False`.
2. **Registry Manifest (`server.json`):** Publish root `server.json` (`io.github.bim-guard/bim-guard`) referencing `streamable-http` transport, `/.well-known/mcp/server-card.json`, and RFC 9728 OAuth metadata (`/.well-known/oauth-protected-resource`), with AECO metadata under `_meta['io.modelcontextprotocol.registry/publisher-provided']`.
3. **Stateless Explicit Handles:** All MCP tools remain stateless over streamable HTTP and require explicit `project_id` arguments (aligned with MCP 2026-07-28 SEP-2567).
4. **Phase 3 Hardening:** Add `outputSchema` + `structuredContent`, caching hints, a dedicated `--read-only` endpoint, and `dry_run` previews for mutating CDE/BCF operations.
