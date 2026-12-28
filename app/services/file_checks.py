"""The checks every uploaded file goes through, however it arrived. See spec 10.

Nothing here trusts a size that a file or an archive states about itself. Limits
are enforced on the bytes actually read, and reading stops when one is passed.
"""

from __future__ import annotations

import os
import zipfile
import zlib
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import BinaryIO

from app.document_upload_validation import safe_upload_name
from app.errors import FileRejected
from app.logging_config import get_logger
from app.modules.contracts import IFCValidationReport
from app.services.ifc_validation_service import DEFAULT_IFC_VALIDATION_SERVICE, IFCValidationService

logger = get_logger(__name__)

MB = 1024 * 1024
CHUNK = MB
ARCHIVES = (".ifczip", ".zip")
_DOCUMENTS = (".pdf", ".docx")
ACCEPTED = {"ifc": (".ifc", *ARCHIVES), "document": _DOCUMENTS, "standard": _DOCUMENTS}

#: An archive may unpack to this many times the upload limit. Validating and
#: parsing a model takes several times its size in memory, so this guards the server.
UNPACKED_LIMIT_FACTOR = 5
#: IFC text packs 4 to 8 times smaller. Far beyond that, the archive is a bomb.
MAX_COMPRESSION_RATIO = 100
MAX_ENTRIES = 1000
MAX_DIRECTORY_BYTES = MB
_NESTED = (".zip", ".ifczip", ".7z", ".rar", ".tar", ".gz", ".tgz", ".bz2", ".xz")


def max_upload_bytes() -> int:
    """Return the largest size accepted. The interface reads it from ``/api/models/upload-limits``."""
    return int(os.getenv("BIM_GUARD_MAX_UPLOAD_MB", "").strip() or 50) * MB


def _too_large() -> FileRejected:
    return FileRejected(f"The file is over the {max_upload_bytes() // MB} MB upload limit.")


def check_name_and_size(filename: str | None, size: int | None, kind: str = "ifc") -> str:
    """Return the file's name without any folder, or reject it. An unknown size is allowed."""
    name = safe_upload_name(filename).strip()
    if not name:
        raise FileRejected("The file has no name.")
    if not name.lower().endswith(ACCEPTED[kind]):
        raise FileRejected(f"{name} is not a supported type. Use {', '.join(ACCEPTED[kind])}.")
    if size == 0:
        raise FileRejected(f"{name} is empty.")
    if size is not None and size > max_upload_bytes():
        raise _too_large()
    return name


def write_within_limit(
    chunks: Iterable[bytes], destination: Path, limit: int | None = None, rejection: FileRejected | None = None
) -> None:
    """Write chunks to a file, and stop as soon as they pass the limit (the upload limit by default)."""
    limit = max_upload_bytes() if limit is None else limit
    written = 0
    with destination.open("wb") as file:
        for chunk in chunks:
            written += len(chunk)
            if written > limit:
                raise rejection or _too_large()
            file.write(chunk)


def read_chunks(file: BinaryIO) -> Iterator[bytes]:
    """Read an open file one piece at a time."""
    while chunk := file.read(CHUNK):
        yield chunk


def check_file(
    path: Path, filename: str | None, kind: str = "ifc", validator: IFCValidationService | None = None
) -> tuple[str, IFCValidationReport | None]:
    """Apply every check to a file on disk.

    Returns its clean name and, for a model, the validation report. A model without
    a report is one the validation service failed on: usable, but not validated.
    """
    name = check_name_and_size(filename, path.stat().st_size, kind)
    if kind != "ifc":
        _check_document(path, name)
        return name, None
    with unpacked_model(path, name) as model:
        with model.open("rb") as file:
            start = file.read(4096).removeprefix(b"\xef\xbb\xbf").lstrip()
        if not start.startswith(b"ISO-10303-21;"):
            raise FileRejected(f"{name} is not an IFC model: it does not start with the IFC (STEP) header.")
        try:
            report = (validator or DEFAULT_IFC_VALIDATION_SERVICE).validate_file(model)
        except Exception:  # The service is broken, not the file. The caller must say so to the user.
            logger.exception("IFC validation crashed filename=%s", name)
            return name, None
    if report.fatal_errors:
        raise FileRejected(f"{name}: {report.summary_message}. {' '.join(messages(report, 'fatal'))}")
    return name, report


def messages(report: IFCValidationReport, *severities: str) -> list[str]:
    """Return what a validation report says at these severities."""
    stages = (report.syntax_stage, report.schema_stage, report.rules_stage)
    return [issue.message for stage in stages for issue in stage.details if issue.severity in severities]


def _check_document(path: Path, name: str) -> None:
    if name.lower().endswith(".docx"):
        with _open_archive(path, name) as archive:
            if "word/document.xml" not in archive.namelist():
                raise FileRejected(f"{name} is not a Word document.")
        return
    with path.open("rb") as file:
        if file.read(5) != b"%PDF-":
            raise FileRejected(f"{name} is not a PDF document.")


@contextmanager
def unpacked_model(path: Path, name: str) -> Iterator[Path]:
    """Give the path of the IFC file itself, unpacked for as long as it is needed."""
    if not name.lower().endswith(ARCHIVES):
        yield path
        return
    with TemporaryDirectory(prefix="bim-guard-unpack-") as folder:
        model = Path(folder) / "model.ifc"
        with _open_archive(path, name) as archive:
            _unpack(archive, _find_model(archive, name), name, path.stat().st_size, model)
        yield model


@contextmanager
def _open_archive(path: Path, name: str) -> Iterator[zipfile.ZipFile]:
    """Open an archive after limiting its list of entries, and turn damage into a rejection."""
    try:
        with path.open("rb") as file:
            # ZipFile builds an object for every entry before we can count them, so a
            # 50 MB list of empty entries would fill the memory. This is the same
            # record ZipFile reads, and it reads no more of the list than it says.
            end = zipfile._EndRecData(file)
        if end and end[zipfile._ECD_SIZE] > MAX_DIRECTORY_BYTES:
            raise FileRejected(f"{name} contains too many files.")
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_ENTRIES:
                raise FileRejected(f"{name} contains too many files. The limit is {MAX_ENTRIES}.")
            if any(entry.flag_bits & 0x1 for entry in entries):
                raise FileRejected(f"{name} is encrypted. Upload it without a password.")
            yield archive
    except (zipfile.BadZipFile, zlib.error, EOFError, ValueError, NotImplementedError) as error:
        logger.warning("Unreadable archive filename=%s error=%s", name, error)
        raise FileRejected(f"{name} is damaged or is not a ZIP archive.") from error


def _find_model(archive: zipfile.ZipFile, name: str) -> zipfile.ZipInfo:
    """Return the archive's only model. Hidden files and the ones macOS adds do not count."""
    entries = [
        entry
        for entry in archive.infolist()
        if not entry.is_dir()
        and not entry.filename.startswith("__MACOSX/")
        and not safe_upload_name(entry.filename).startswith(".")
    ]
    if any(entry.filename.lower().endswith(_NESTED) for entry in entries):
        raise FileRejected(f"{name} contains another archive. Put the .ifc file directly in it.")
    # IFC-XML counts too: ifcopenshell would open it instead of the .ifc next to it.
    models = [entry for entry in entries if entry.filename.lower().endswith((".ifc", ".ifcxml"))]
    if not models:
        raise FileRejected(f"{name} does not contain an .ifc file.")
    if len(models) > 1:
        raise FileRejected(f"{name} contains {len(models)} IFC files. Upload one model per archive.")
    # ifcopenshell opens the first entry with this ending, hidden or not.
    if next(e for e in archive.infolist() if e.filename.lower().endswith((".ifc", ".ifcxml"))) is not models[0]:
        raise FileRejected(f"{name} lists a hidden file before the model. Upload the .ifc file itself.")
    # Python limits how much it unpacks at a time for these two methods only.
    if models[0].compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        raise FileRejected(f"{name} uses an unusual compression method. Create it as a standard ZIP.")
    return models[0]


def _unpack(
    archive: zipfile.ZipFile, entry: zipfile.ZipInfo, name: str, archive_size: int, destination: Path
) -> None:
    size_limit = max_upload_bytes() * UNPACKED_LIMIT_FACTOR
    ratio_limit = archive_size * MAX_COMPRESSION_RATIO
    if ratio_limit < size_limit:
        rejection = FileRejected(f"{name} is compressed far more than a real model can be.")
    else:
        rejection = FileRejected(f"{name} unpacks to more than {size_limit // MB} MB.")
    with archive.open(entry) as packed:
        write_within_limit(read_chunks(packed), destination, min(size_limit, ratio_limit), rejection)
