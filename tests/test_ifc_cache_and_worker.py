"""Unit tests for the IFCX-ready intermediate DuckDB cache and ARQ worker tasks."""

import asyncio

from app.services.ifc_cache import CachedEntity, IntermediateIFCCache
from app.workers.arq_worker import warm_ifc_cache_job


def test_intermediate_ifc_cache_roundtrip_and_filtering():
    cache = IntermediateIFCCache(db_path=":memory:")
    try:
        entities = [
            CachedEntity(
                guid="g-door-1",
                ifc_class="IfcDoor",
                name="Exit Door 01",
                storey="Level 1",
                components={"properties": {"ClearWidth": 900}, "ifc_schema": "IFC4"},
            ),
            CachedEntity(
                guid="g-win-1",
                ifc_class="IfcWindow",
                name="Window 01",
                storey="Level 1",
                components={"properties": {"Area": 2.4}},
            ),
        ]
        written = cache.put_model("sha-abc", "IFC4", entities)
        assert written == 2
        assert cache.has_model("sha-abc")

        doors = cache.query_entities("sha-abc", ifc_class="IfcDoor")
        assert len(doors) == 1
        assert doors[0].components["properties"]["ClearWidth"] == 900

        cache.invalidate("sha-abc")
        assert not cache.has_model("sha-abc")
    finally:
        cache.close()


def test_warm_ifc_cache_job(tmp_path, monkeypatch):
    monkeypatch.setenv("BIM_GUARD_IFC_CACHE_DB", str(tmp_path / "cache.duckdb"))
    res = asyncio.run(
        warm_ifc_cache_job(
            {},
            model_sha256="sha-123",
            schema_version="IFCX",
            entities=[
                {
                    "guid": "node-1",
                    "ifc_class": "IfcSpace",
                    "name": "Lobby",
                    "storey": "GF",
                    "components": {"bsi::ifc::prop::Area": 42.5},
                }
            ],
        )
    )
    assert res == {"model_sha256": "sha-123", "cached_entities": 1}
