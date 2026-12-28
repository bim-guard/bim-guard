"""DocLang archive (.dclx), XML storage, asset, bbox, and TOC helpers for DocumentService."""

from pathlib import Path

from app.logging_config import get_logger
from app.modules.document_parsing.doclang_text import doclang_to_text
from app.utils import invalidate_cache

logger = get_logger(__name__)

MAX_DOCLANG_ARCHIVE_ENTRY_BYTES = 50 * 1024 * 1024  # cap per decompressed .dclx entry, guards against zip bombs

# OPC (Open Packaging Conventions) parts required by the DocLang v0.7 spec's
# Archive Format (.dclx) section, mirroring the shape produced by the
# reference `doclang` pip package's `packaging.pack()` -- added alongside our
# own `manifest.json` part (an additive, non-normative extra part; the spec
# only mandates `document.xml` + these two OPC parts) so exports interoperate
# with the reference DocLang viewer and other spec-conformant tooling.
_DOCLANG_CONTENT_TYPES_XML = """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="png" ContentType="image/png"/>
  <Default Extension="jpg" ContentType="image/jpeg"/>
  <Default Extension="jpeg" ContentType="image/jpeg"/>
  <Default Extension="webp" ContentType="image/webp"/>
  <Override PartName="/document.xml" ContentType="application/vnd.doclang.document+xml"/>
</Types>
"""

_DOCLANG_RELS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1"
    Type="http://doclang.ai/ns/package/2026/relationships/document"
    Target="document.xml"/>
</Relationships>
"""


class DocumentDocLangCollaborator:
    """Explicit collaborator for DocLang XML/archive packaging, asset, bbox, and TOC operations."""

    def __init__(
        self,
        *,
        documents_repo,
        storage,
        materialize_local_path,
        get_document,
    ) -> None:
        self._documents = documents_repo
        self._storage = storage
        self._materialize_local_path = materialize_local_path
        self._get_document = get_document

    def store_doclang_file(self, document_id: int, xml_content: str) -> str:
        """Persist canonical DocLang XML into Supabase Storage and return the storage reference."""
        data = xml_content.encode("utf-8")
        filename = f"doclang_{document_id}.xml"
        storage_ref = self._storage.save_upload(filename, data, "doclang")
        logger.info("DocLang XML stored document_id=%d bytes=%d ref=%s", document_id, len(data), storage_ref)
        return storage_ref

    @staticmethod
    def build_doclang_archive(
        doc: dict,
        xml_content: str,
        assets: list[dict] | None = None,
    ) -> bytes:
        """Package DocLang XML and metadata into a spec-conformant .dclx (OPC) bundle.

        Produces a real OPC package -- `[Content_Types].xml` + `_rels/.rels`
        alongside `document.xml`, per the DocLang v0.7 spec's Archive Format
        section -- so exports interoperate with the reference DocLang viewer
        and other spec-conformant tooling. `manifest.json` is kept as an
        additive BIM-Guard-specific part carrying ISO 19650 metadata and the
        `entrypoint` (the spec has no native slot for either); its presence
        doesn't violate OPC conformance since unrecognized parts are ignored
        by conformant readers.
        """
        import io
        import json
        import zipfile

        filename = doc.get("filename") or f"document_{doc.get('id', 'doc')}"
        manifest = {
            "format": "doclang-archive",
            "version": "1.0",
            "document_name": filename,
            "entrypoint": "document.xml",
            "created_by": "BIM-Guard DocLang Engine",
            "metadata": {
                "project_code": doc.get("project_code", ""),
                "originator": doc.get("originator", ""),
                "cde_state": doc.get("cde_state", ""),
                "suitability_code": doc.get("suitability_code", ""),
                "revision_code": doc.get("revision_code", ""),
            },
        }

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("[Content_Types].xml", _DOCLANG_CONTENT_TYPES_XML.encode("utf-8"))
            zf.writestr("_rels/.rels", _DOCLANG_RELS_XML.encode("utf-8"))
            zf.writestr("document.xml", xml_content.encode("utf-8"))
            zf.writestr("manifest.json", json.dumps(manifest, indent=2).encode("utf-8"))
            if assets:
                for asset in assets:
                    asset_fname = asset.get("filename")
                    asset_content = asset.get("asset_bytes")
                    if asset_fname and asset_content:
                        zf.writestr(f"assets/{asset_fname}", asset_content)
        return buf.getvalue()

    @staticmethod
    def _safe_zip_read(zf, name: str) -> bytes:
        """Read a zip entry, refusing anything past `MAX_DOCLANG_ARCHIVE_ENTRY_BYTES` decompressed."""
        info = zf.getinfo(name)
        if info.file_size > MAX_DOCLANG_ARCHIVE_ENTRY_BYTES:
            raise ValueError(
                f"Archive entry '{name}' is too large ({info.file_size} bytes > "
                f"{MAX_DOCLANG_ARCHIVE_ENTRY_BYTES} byte limit)."
            )
        return zf.read(name)

    @staticmethod
    def extract_doclang_archive(content: bytes) -> tuple[str, list[dict]]:
        """Unpack a `.dclx` archive's DocLang XML entrypoint and any bundled `assets/` files.

        Shared by upload ingestion and on-demand regeneration. Guards against
        zip bombs (per-entry decompressed size cap, see `_safe_zip_read`) and
        path traversal (entrypoint/asset names are resolved relative to the
        archive root only, `..` segments rejected).

        Returns:
            doclang_xml: the archive's entrypoint XML content.
            assets: `[{"filename": ..., "asset_bytes": ...}, ...]` for any
                files found under an `assets/` directory in the archive, so
                a re-exported archive doesn't silently drop them.

        Raises:
            ValueError: if the archive is not a valid zip, is oversized, or
                its entrypoint is missing/unsafe.
        """
        import io
        import json
        import zipfile

        try:
            zf = zipfile.ZipFile(io.BytesIO(content))
        except zipfile.BadZipFile as exc:
            raise ValueError(f"Not a valid .dclx (zip) archive: {exc}") from exc

        with zf:
            entrypoint = "document.xml"
            if "manifest.json" in zf.namelist():
                try:
                    manifest = json.loads(DocumentDocLangCollaborator._safe_zip_read(zf, "manifest.json").decode("utf-8"))
                    entrypoint = manifest.get("entrypoint") or "document.xml"
                except ValueError:
                    raise
                except Exception as exc:
                    logger.warning("Failed reading .dclx manifest.json, defaulting to document.xml: %s", exc)

            entrypoint = entrypoint.lstrip("/")
            if ".." in Path(entrypoint).parts:
                raise ValueError(f"Unsafe archive entrypoint path: {entrypoint!r}")
            if entrypoint not in zf.namelist():
                raise ValueError(f"Archive entrypoint {entrypoint!r} not found in .dclx archive.")

            try:
                doclang_xml = DocumentDocLangCollaborator._safe_zip_read(zf, entrypoint).decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ValueError(f"Archive entrypoint {entrypoint!r} is not valid UTF-8 text: {exc}") from exc

            assets: list[dict] = []
            for info in zf.infolist():
                if info.is_dir() or not info.filename.startswith("assets/"):
                    continue
                asset_name = info.filename[len("assets/") :]
                if not asset_name or ".." in Path(asset_name).parts:
                    logger.warning("Skipped unsafe asset path in .dclx archive: %r", info.filename)
                    continue
                try:
                    assets.append(
                        {
                            "filename": asset_name,
                            "asset_bytes": DocumentDocLangCollaborator._safe_zip_read(zf, info.filename),
                        }
                    )
                except ValueError:
                    logger.warning("Skipped oversized asset %r in .dclx archive", info.filename)

        return doclang_xml, assets

    @staticmethod
    def _warn_if_invalid_doclang(doclang_xml: str, filename: str) -> None:
        """Log (non-fatal) when user-supplied DocLang XML fails XSD schema validation.

        Only applied to `.dclg`/`.dclx` uploads, which carry DocLang XML authored
        outside BIM-Guard's own Docling pipeline and so aren't guaranteed to be
        schema-conformant. Doesn't block ingestion -- the chunker/renderer
        degrade gracefully on malformed content -- but surfaces it in logs.
        """
        try:
            from app.modules.document_parsing.docling_extractor import DoclingExtractor

            if doclang_xml.strip() and not DoclingExtractor.validate_doclang(doclang_xml, xsd_only=True):
                logger.warning("Uploaded DocLang XML for %s failed XSD schema validation", filename)
        except Exception:
            logger.debug("DocLang XSD validation unavailable, skipping check for %s", filename, exc_info=True)

    def store_doclang_archive(self, document_id: int, archive_bytes: bytes) -> str:
        """Persist a pre-generated .dclx archive into Supabase Storage."""
        filename = f"archive_{document_id}.dclx"
        storage_ref = self._storage.save_upload(filename, archive_bytes, "doclang")
        logger.info(
            "DocLang archive stored document_id=%d bytes=%d ref=%s",
            document_id,
            len(archive_bytes),
            storage_ref,
        )
        return storage_ref

    def get_doclang_archive_signed_url(self, doc: dict, expires_in: int = 3600) -> str | None:
        """Return a pre-signed direct download URL for the document's .dclx archive."""
        storage_ref = doc.get("doclang_archive_path")
        if storage_ref and hasattr(self._storage, "create_signed_url"):
            return self._storage.create_signed_url(storage_ref, expires_in=expires_in)
        return None

    def get_doclang_archive_bytes(self, doc: dict) -> bytes | None:
        """Return .dclx archive bytes, reading from persistent storage cache or generating dynamically."""
        storage_ref = doc.get("doclang_archive_path")
        if storage_ref:
            path = self._materialize_local_path(storage_ref)
            if path and path.is_file():
                try:
                    return path.read_bytes()
                except Exception:
                    logger.warning("Failed reading cached .dclx archive from %s", path, exc_info=True)

        xml = self.get_doclang_content(doc)
        if not xml.strip():
            return None

        archive_bytes = self.build_doclang_archive(doc, xml)

        doc_id = doc.get("id")
        if doc_id and not storage_ref:
            try:
                new_ref = self.store_doclang_archive(doc_id, archive_bytes)
                self._documents.update(updates={"doclang_archive_path": new_ref}, pk_values=doc_id)
                invalidate_cache(f"bimguard:documents:item:document_id={doc_id}")
                invalidate_cache("bimguard:documents:list")
            except Exception:
                logger.warning("Failed persisting generated .dclx archive for document %s", doc_id, exc_info=True)

        return archive_bytes

    def get_doclang_content(self, doc: dict) -> str:
        """Return canonical DocLang XML from inline column or materialized from storage."""
        xml = doc.get("doclang_xml") or ""
        if xml.strip():
            return xml
        storage_ref = doc.get("doclang_storage_path")
        if storage_ref:
            path = self._materialize_local_path(storage_ref)
            if path and path.is_file():
                try:
                    return path.read_text(encoding="utf-8")
                except Exception:
                    logger.exception("Failed reading materialized DocLang XML from %s", path)
        return ""

    def get_document_text(self, doc: dict) -> str:
        """Return the document's full plain text, derived on demand from its DocLang XML."""
        return doclang_to_text(self.get_doclang_content(doc))

    def get_asset_bytes(self, doc: dict, filename: str) -> bytes | None:
        """Return a multimodal asset's bytes (e.g. an embedded picture), from the .dclx archive.

        Assets are only ever packaged inside `assets/{filename}` in the
        document's .dclx archive (see `DocLangAssetManager.extract_and_offload_assets`
        and `build_doclang_archive`) -- there's no separate per-asset storage
        path, so this reuses the same archive-bytes + hardened zip-read helpers
        already used by the export-doclang route.
        """
        clean_name = Path(filename).name
        if not clean_name or clean_name != filename or ".." in filename:
            return None

        archive_bytes = self.get_doclang_archive_bytes(doc)
        if not archive_bytes:
            return None

        import io
        import zipfile

        try:
            with zipfile.ZipFile(io.BytesIO(archive_bytes)) as zf:
                entry_name = f"assets/{clean_name}"
                if entry_name not in zf.namelist():
                    return None
                return self._safe_zip_read(zf, entry_name)
        except (zipfile.BadZipFile, ValueError):
            logger.warning("Failed reading asset %s from document %s archive", clean_name, doc.get("id"), exc_info=True)
            return None

    def get_element_bboxes(self, doc: dict) -> list[dict]:
        """Return this document's per-element bbox records, keyed by DocLang-injected ids.

        Filters out any record missing `element_id` -- documents parsed by a
        pre-Docling engine never got ids
        injected into their DocLang XML, so their raw bbox records (if any)
        can't be matched to a rendered element client-side and are dropped
        rather than surfaced with a dangling/absent id.
        """
        records = doc.get("element_bboxes") or []
        return [r for r in records if isinstance(r, dict) and r.get("element_id")]

    def get_toc_tree(self, doc_or_id: int | dict) -> dict | None:
        """Retrieve the persisted Smart Table of Contents (TOC) JSON from the database."""
        if isinstance(doc_or_id, int):
            doc = self._get_document(doc_or_id)
        else:
            doc = doc_or_id
        if not doc:
            return None
        toc = doc.get("toc_tree")
        if isinstance(toc, dict) and toc.get("tree"):
            return toc
        return None

    def save_toc_tree(self, document_id: int, toc_data: dict) -> None:
        """Persist or replace the Smart Table of Contents (TOC) JSON in the database."""
        self._documents.update(
            updates={"toc_tree": toc_data},
            pk_values=document_id,
        )
        invalidate_cache(f"bimguard:documents:item:document_id={document_id}")
        logger.info("Persisted TOC tree for document_id=%d in DB", document_id)
