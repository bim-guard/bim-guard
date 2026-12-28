"""Validate BCF archives against the official BCF 2.1 schemas."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

from lxml import etree

SCHEMAS = Path(__file__).parent / "schemas" / "bcf21"


class _MarkupSchemaResolver(etree.Resolver):
    """Give an archive's extensions.xsd the official markup.xsd that it redefines."""

    def resolve(self, url, _public_id, context):
        if url.endswith("markup.xsd"):
            return self.resolve_filename(str(SCHEMAS / "markup.xsd"), context)
        return None


def open_valid_archive(content: bytes) -> dict[str, bytes]:
    """Return the files of an archive after validating every XML file in it."""
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        assert archive.testzip() is None
        files = {name: archive.read(name) for name in archive.namelist()}

    parser = etree.XMLParser()
    parser.resolvers.add(_MarkupSchemaResolver())
    extensions = etree.XMLSchema(etree.fromstring(files["extensions.xsd"], parser))

    schemas = {
        name: etree.XMLSchema(etree.parse(SCHEMAS / f"{name}.xsd"))
        for name in ("version", "project", "markup", "visinfo")
    }
    by_suffix = {
        "bcf.version": [schemas["version"]],
        "project.bcfp": [schemas["project"]],
        "markup.bcf": [schemas["markup"], extensions],
        ".bcfv": [schemas["visinfo"]],
        "extensions.xsd": [],
        ".png": [],
        ".json": [],
    }
    for name, data in files.items():
        (suffix,) = [suffix for suffix in by_suffix if name.endswith(suffix)]
        for schema in by_suffix[suffix]:
            schema.assertValid(etree.fromstring(data))
    return files


def markups(files: dict[str, bytes]) -> list[etree._Element]:
    """Return the parsed markup of every topic, in the order of the archive."""
    return [etree.fromstring(data) for name, data in files.items() if name.endswith("markup.bcf")]


def viewpoints(files: dict[str, bytes]) -> list[etree._Element]:
    """Return the parsed viewpoint of every topic, in the order of the archive."""
    return [etree.fromstring(data) for name, data in files.items() if name.endswith(".bcfv")]
