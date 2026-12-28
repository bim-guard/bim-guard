"""Used by check_fresh_database.sh: start the app on an empty database and probe it."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import httpx
import jwt

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
URL, SECRET = os.environ["FRESH_URL"], os.environ["FRESH_SECRET"]


def token(role: str) -> str:
    return jwt.encode({"role": role, "exp": int(time.time()) + 3600}, SECRET, algorithm="HS256")


def expect(ok: bool, what: str) -> None:
    print(("ok      " if ok else "FAILED  ") + what)
    if not ok:
        sys.exit(1)


def call(role: str, method: str, path: str, **options) -> httpx.Response:
    headers = {"apikey": token(role), "Authorization": f"Bearer {token(role)}"}
    return httpx.request(method, f"{URL}/rest/v1/{path}", headers=headers, timeout=10, **options)


for _ in range(60):
    try:
        if call("service_role", "GET", "projects?limit=1").status_code == 200:
            break
    except httpx.HTTPError:
        pass
    time.sleep(1)

os.environ |= {
    "SUPABASE_URL": URL,
    "SUPABASE_KEY": token("service_role"),
    "SUPABASE_SERVICE_ROLE_KEY": token("service_role"),
    "BIM_GUARD_STORAGE_BACKEND": "supabase",
}
from app.bootstrap import get_container  # noqa: E402
from app.lifespan import _seed_library  # noqa: E402
from app.services import db_adapters  # noqa: E402

services = get_container()
services.settings_service.list_settings()
_seed_library()

project = services.projects_service.create_project(name="First project", analysis_type="Arch")
expect(project["organization_id"] == 1, "a project belongs to the default organization")
rows = call("service_role", "GET", "rules?select=id,check_category_id").json()
if os.environ.get("BIM_GUARD_RULE_PACKS"):
    expect(len(rows) > 0, f"rule packs loaded {len(rows)} rules")
    expect(any(row["check_category_id"] for row in rows), "rules are sorted into check categories")
expect(len(call("service_role", "GET", "role_permissions").json()) >= 6, "role permissions are present")
expect(not db_adapters._USE_MEMORY_FALLBACK_TABLES, f"no table is missing {db_adapters._USE_MEMORY_FALLBACK_TABLES or ''}")

move = {
    "p_entity_type": "project",
    "p_entity_id": project["id"],
    "p_expected_state": "WIP",
    "p_target_state": "SHARED",
    "p_actor_id": "check",
}
expect(call("anon", "POST", "rpc/transition_cde_state", json=move).status_code == 409, "a visitor cannot approve a project")
expect(call("service_role", "POST", "rpc/transition_cde_state", json=move).status_code == 200, "the backend can")
expect(call("service_role", "POST", "rpc/transition_cde_state", json=move).status_code == 409, "doing it twice is a conflict")
expect(len(call("service_role", "GET", "audit_log?actor_id=eq.check").json()) == 1, "it is audited once")

spec = call("service_role", "GET", "").json()
tables = [path[1:] for path in spec["paths"] if path != "/" and not path.startswith("/rpc/")]
readable = [t for t in tables if (r := call("anon", "GET", f"{t}?limit=1")).status_code == 200 and r.json()]
expect(not readable, f"a visitor reads none of the {len(tables)} tables {readable or ''}")
for path in (p for p in spec["paths"] if p.startswith("/rpc/")):
    fields = next(p for p in spec["paths"][path]["post"]["parameters"] if p["in"] == "body")["schema"].get("properties", {})
    body = {name: 1 if field.get("format") in ("bigint", "integer") else {} if field.get("format") == "jsonb" else "x" for name, field in fields.items()}
    status = call("anon", "POST", path[1:], json=body).status_code
    expect(status < 500, f"a visitor calling {path[5:]} gets a plain answer ({status})")
