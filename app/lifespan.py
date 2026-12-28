"""FastAPI lifespan hooks, persisted log-level initialization, and rule library seeding."""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Thread

from fastapi import FastAPI

from app.logging_config import get_logger

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX platforms
    fcntl = None

logger = get_logger(__name__)


def _apply_persisted_log_level() -> None:
    """Let the DB-backed log level win when no env override is present."""
    if (
        os.environ.get("BIM_GUARD_LOG_LEVEL")
        or os.environ.get("LOG_LEVEL")
        or os.environ.get("BIM_GUARD_VERBOSITY")
    ):
        return
    try:
        from app.bootstrap import get_container
        from app.logging_config import set_log_level

        level = get_container().settings_service.get("BIM_GUARD_LOG_LEVEL", "")
        if level:
            set_log_level(level)
    except Exception:
        logger.debug("Could not load persisted log level", exc_info=True)


def _backfill_code_metadata(svc) -> None:
    """Add mechanism/ruleset metadata to legacy seed rules that predate meta columns."""
    for rule in svc.list_rules():
        if rule.get("extraction_method") == "seed" and not rule.get("ruleset_id"):
            svc._rules.update(
                updates={
                    "mechanism": "CODE",
                    "ruleset_id": "BUILDING-CODE-PART9",
                    "rule_category": "property_check",
                },
                pk_values=rule["id"],
            )


def _seed_library() -> None:
    """Populate the rule library with engine rulesets and building-code rulesets."""
    try:
        from app.bootstrap import get_container
        from app.services.ruleset_seeder import (
            seed_default_code_rulesets,
            seed_engine_rulesets,
        )

        svc = get_container().rules_service
        _backfill_code_metadata(svc)
        seed_engine_rulesets(svc)
        seed_default_code_rulesets(svc)
    except Exception:
        logger.warning("Rule library seeding failed; continuing startup", exc_info=True)


def _seed_library_once_per_host() -> None:
    """Run startup seeding in only one process when multiple workers boot."""
    lock_path = Path("data") / ".seed_library.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)

    try:
        with lock_path.open("a+") as lock_file:
            if fcntl is not None:
                try:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    return
            _seed_library()
    except Exception:
        logger.warning("Could not acquire seeding lock; skipping seed", exc_info=True)


def _schedule_seed_library_once_per_host() -> None:
    """Kick off library seeding in the background so startup can return quickly."""
    Thread(target=_seed_library_once_per_host, daemon=True).start()


@asynccontextmanager
async def lifespan(app: FastAPI):
    _apply_persisted_log_level()
    _schedule_seed_library_once_per_host()
    yield
    from app.services.compute_pool import shutdown_compute_pool

    shutdown_compute_pool()
