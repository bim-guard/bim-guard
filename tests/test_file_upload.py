"""Uploading files, one test per requirement of spec 10.

``send`` runs a test twice: once for a file sent to the API, and once for a file the
browser sent to storage and then confirmed. Only the database, the storage server
and the signed-in user are stand-ins.
"""

from __future__ import annotations

import hashlib
import io
import struct
import tracemalloc
import zipfile
from datetime import datetime
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api.dependencies import get_ifc_pipeline_service, get_models_service
from app.api.projects import get_authorized_project
from app.errors import FileRejected, UploadFailed
from app.main import app
from app.services import file_checks
from app.services.file_upload_service import FileUploadService
from app.services.ifc_pipeline_service import IFCPipelineService
from app.services.ifc_validation_service import IFCValidationService
from app.services.models_service import ModelsService
from app.services.object_storage import ObjectStorage
from tests.fakes import MemoryTable
from tests.test_ifc_validation_service import SAMPLE_VALID_IFC as MODEL

PROJECT = 7


class Bucket:
    """The storage server: objects by key."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def from_(self, _name):
        return self

    def upload(self, path, file, file_options):
        if isinstance(file, bytes):
            self.objects[path] = file
        else:
            self.objects[path] = b"".join(iter(lambda: file.read(65536), b""))

    def create_signed_upload_url(self, path):
        return {"signed_url": f"https://storage.test/{path}", "token": "t"}

    def create_signed_url(self, path, _seconds):
        return {"signedURL": f"https://storage.test/{path}"}

    def download(self, path):
        return self.objects[path]

    def remove(self, paths):
        for path in paths:
            self.objects.pop(path, None)

    def answer(self, request: httpx.Request) -> httpx.Response:
        if request.headers.get("apikey") != "server-key":
            return httpx.Response(401)  # as our gateway does, even for a signed address
        content = self.objects.get(request.url.path[1:])
        return httpx.Response(404) if content is None else httpx.Response(200, content=content)


class Site:
    """The app, with its models, its upload records and its storage."""

    def __init__(self, tmp_path) -> None:
        self.bucket = Bucket()
        self.records = MemoryTable()
        self.models = MemoryTable()
        self.validator = IFCValidationService()
        self.storage = ObjectStorage(
            client=SimpleNamespace(storage=self.bucket), bucket="b", prefix="", cache_dir=tmp_path / "cache"
        )
        self.uploads = FileUploadService(
            storage=self.storage, files_repo=self.records, validator=self.validator
        )
        self.models_service = ModelsService(
            ifc_files_repo=self.models, storage=self.storage, lineage=SimpleNamespace()
        )
        self.pipeline = IFCPipelineService(models_service=self.models_service, upload_service=self.uploads)
        self.client = TestClient(app)

    def put_in_storage(self, name: str, content: bytes) -> str:
        """What the browser does: ask for a URL, then send the bytes there."""
        answer = self.client.post(
            f"/api/projects/{PROJECT}/models/upload-url", json={"file_name": name}
        )
        assert answer.status_code == 201, answer.json()
        reference = answer.json()["storage_reference"]
        self.bucket.objects[reference.removeprefix("sb://b/")] = content
        return reference

    def error(self) -> str | None:
        """The error of the last background job, as the browser reads it."""
        job = self.client.get(f"/api/projects/{PROJECT}/models/attach-status").json()
        assert not job["processing"]
        return job["error"]

    def assert_nothing_left(self) -> None:
        assert (self.bucket.objects, self.records.rows, self.models.rows) == ({}, [], [])


@pytest.fixture
def site(tmp_path, monkeypatch):
    site = Site(tmp_path)
    server = httpx.Client(transport=httpx.MockTransport(site.bucket.answer))
    monkeypatch.setattr(httpx, "stream", lambda method, url, headers=None, **_: server.stream(method, url, headers=headers))
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "server-key")
    monkeypatch.setitem(app.dependency_overrides, get_ifc_pipeline_service, lambda: site.pipeline)
    monkeypatch.setitem(app.dependency_overrides, get_models_service, lambda: site.models_service)
    monkeypatch.setitem(app.dependency_overrides, get_authorized_project, lambda: {"id": PROJECT})
    return site


@pytest.fixture(params=["through the API", "through storage"])
def send(request, site):
    """Upload one model and return the error the user sees, or None."""

    def through_api(name: str, content: bytes) -> str | None:
        answer = site.client.post(f"/api/projects/{PROJECT}/models", files={"files": (name, content)})
        return site.error() if answer.status_code == 201 else answer.json()["detail"]

    def through_storage(name: str, content: bytes) -> str | None:
        asked = site.client.post(f"/api/projects/{PROJECT}/models/upload-url", json={"file_name": name})
        if asked.status_code != 201:
            return asked.json()["detail"]
        reference = asked.json()["storage_reference"]
        site.bucket.objects[reference.removeprefix("sb://b/")] = content
        answer = site.client.post(
            f"/api/projects/{PROJECT}/models/confirm",
            json={"storage_reference": reference, "file_name": name, "is_primary": True},
        )
        assert answer.status_code == 201
        return site.error()

    return through_api if request.param == "through the API" else through_storage


def packed(*files: tuple[str, bytes], method: int = zipfile.ZIP_DEFLATED) -> bytes:
    """A ZIP archive with these files."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", method) as archive:
        for name, content in files:
            archive.writestr(name, content)
    return buffer.getvalue()


@pytest.mark.parametrize("name", ["a.ifc", "a.IFC", "a.ifczip", "a.zip"])
def test_u01_model_types_are_accepted(send, site, name):
    content = MODEL if name.lower().endswith(".ifc") else packed(("a.ifc", MODEL))
    assert send(name, content) is None
    assert [row["file_name"] for row in site.models.rows] == [name]


@pytest.mark.parametrize("way", ["api", "storage"])
@pytest.mark.parametrize("kind", ["document", "standard"])
@pytest.mark.parametrize(
    ("name", "good"),
    [("a.pdf", b"%PDF-1.7 x"), ("a.docx", packed(("word/document.xml", b"<w/>")))],
    ids=["pdf", "docx"],
)
def test_u01_document_types_are_accepted(site, tmp_path, way, kind, name, good):
    def store(name, content):
        if way == "api":
            path = tmp_path / "upload"
            path.write_bytes(content)
            return site.uploads.upload(name, path, project_id=PROJECT, kind=kind)
        target = site.uploads.create_upload_url(name, len(content), project_id=PROJECT, kind=kind)
        reference = target["storage_reference"]
        site.bucket.objects[reference.removeprefix("sb://b/")] = content
        return site.uploads.register_pre_uploaded_file(name, reference, project_id=PROJECT, kind=kind)

    store(name, good)
    assert [(row["kind"], row["filename"]) for row in site.records.rows] == [(kind, name)]
    for wrong_name, wrong_content in ((name, b"something else"), ("a.ifc", MODEL)):
        with pytest.raises(FileRejected):
            store(wrong_name, wrong_content)
    assert len(site.bucket.objects) == 1


@pytest.mark.parametrize(
    ("name", "content", "reason"),
    [
        ("a.ifc", b"", "is empty"),
        ("/", MODEL, "no name"),
        ("a.rvt", MODEL, "not a supported type"),
        ("a.ifc", MODEL + b" " * file_checks.MB, "over the 1 MB upload limit"),
    ],
    ids=["empty", "no name", "wrong type", "too large"],
)
def test_u02_unusable_files_are_rejected(send, site, monkeypatch, name, content, reason):
    monkeypatch.setenv("BIM_GUARD_MAX_UPLOAD_MB", "1")
    assert reason in send(name, content)
    site.assert_nothing_left()


def test_u02_the_interface_reads_the_same_limit(site, monkeypatch):
    def shown():
        return site.client.get("/api/models/upload-limits").json()["max_upload_bytes"]

    monkeypatch.delenv("BIM_GUARD_MAX_UPLOAD_MB", raising=False)
    assert shown() == file_checks.max_upload_bytes() == 50 * 1024 * 1024
    monkeypatch.setenv("BIM_GUARD_MAX_UPLOAD_MB", "80")
    assert shown() == file_checks.max_upload_bytes() == 80 * 1024 * 1024
    asked = site.client.post(
        f"/api/projects/{PROJECT}/models/upload-url",
        json={"file_name": "a.ifc", "size_bytes": 80 * 1024 * 1024 + 1},
    )
    assert asked.status_code == 400


def test_u03_the_content_must_match_the_name(send, site):
    assert send("bom.ifc", b"\xef\xbb\xbf \r\n" + MODEL) is None
    assert "does not start with the IFC" in send("a.ifc", b"%PDF-1.7")
    assert "does not start with the IFC" in send("a.ifc", packed(("a.ifc", MODEL)))
    assert "does not start with the IFC" in send("a.ifczip", packed(("a.ifc", b"hello")))
    assert "not a ZIP archive" in send("a.ifczip", MODEL)
    assert len(site.bucket.objects) == 1


@pytest.mark.parametrize("name", ["../../etc/a.ifc", r"C:\Users\me\a.ifc", "/a.ifc"])
def test_u04_folders_are_removed_from_the_name(send, site, name):
    assert send(name, MODEL) is None
    assert site.records.rows[0]["filename"] == site.models.rows[0]["file_name"] == "a.ifc"
    (key,) = site.bucket.objects
    assert key.startswith(f"uploads/ifc/{PROJECT}/") and key.count("/") == 3


def test_u05_both_ways_use_one_function(send, monkeypatch):
    def refuse(path, filename, kind, validator):
        raise FileRejected(f"checked {filename}")

    monkeypatch.setattr("app.services.file_upload_service.check_file", refuse)
    assert send("a.ifc", MODEL) == "checked a.ifc"


def test_u05_replacing_a_model_is_checked_too(site):
    with_model = site.client.post(f"/api/projects/{PROJECT}/models", files={"files": ("old.ifc", MODEL)})
    assert with_model.status_code == 201
    (old_key,) = site.bucket.objects
    model_id = site.models.rows[0]["id"]

    def through_api(name, content):
        return site.client.post(
            f"/api/models/{model_id}/replace?project_id={PROJECT}", files={"file": (name, content)}
        )

    def through_storage(name, content, model_id=model_id):
        return site.client.post(
            f"/api/models/{model_id}/replace-confirm?project_id={PROJECT}",
            json={"storage_reference": site.put_in_storage(name, content), "file_name": name},
        )

    for replace in (through_api, through_storage):
        assert replace("bad.ifc", b"hello").status_code == 400
        assert len(site.bucket.objects) == 1
        answer = replace("new.ifc", MODEL)
        assert answer.status_code == 200
        assert (answer.json()["id"], answer.json()["file_name"]) == (model_id, "new.ifc")
        assert answer.json()["validation_status"] == "validated"
        assert old_key not in site.bucket.objects and len(site.bucket.objects) == 1
        assert site.models.rows[0]["file_path"] == f"sb://b/{next(iter(site.bucket.objects))}"

    assert through_storage("new.ifc", MODEL, model_id=999).status_code == 404
    assert len(site.bucket.objects) == 1


@pytest.mark.parametrize(
    "reference",
    [
        "/etc/passwd",
        "https://example.com/a.ifc",
        "sb://b/uploads/ifc/8/0123456789abcdef0123456789abcdef_a.ifc",
        "sb://other/uploads/ifc/7/0123456789abcdef0123456789abcdef_a.ifc",
        "sb://b/uploads/ifc/7/../8/0123456789abcdef0123456789abcdef_a.ifc",
    ],
    ids=["local path", "URL", "other project", "other bucket", "way around"],
)
def test_u05_a_reference_to_another_file_is_refused_and_not_deleted(site, reference):
    key = reference.removeprefix("sb://b/")
    site.bucket.objects[key] = MODEL
    site.client.post(
        f"/api/projects/{PROJECT}/models/confirm",
        json={"storage_reference": reference, "file_name": "a.ifc"},
    )
    assert "does not belong" in site.error()
    assert list(site.bucket.objects) == [key] and not site.records.rows


def test_u05_an_upload_is_confirmed_once(site):
    reference = site.put_in_storage("a.ifc", MODEL)
    site.uploads.register_pre_uploaded_file("a.ifc", reference, project_id=PROJECT)
    with pytest.raises(FileRejected, match="already confirmed"):
        site.uploads.register_pre_uploaded_file("a.ifc", reference, project_id=PROJECT)
    assert len(site.bucket.objects) == len(site.records.rows) == 1


def test_u06_a_small_bomb_is_rejected_without_using_much_memory(send, site):
    bomb = packed(("a.ifc", MODEL + b" " * (300 * file_checks.MB)))
    assert len(bomb) < file_checks.MB
    tracemalloc.start()
    try:
        error = send("a.zip", bomb)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert "compressed far more" in error
    assert peak < 20 * file_checks.MB
    site.assert_nothing_left()


def test_u06_the_unpacked_size_is_limited(send, site, monkeypatch):
    monkeypatch.setattr(file_checks, "UNPACKED_LIMIT_FACTOR", 1)
    monkeypatch.setattr(file_checks, "MAX_COMPRESSION_RATIO", 10**6)
    monkeypatch.setenv("BIM_GUARD_MAX_UPLOAD_MB", "1")
    assert "unpacks to more than 1 MB" in send("a.zip", packed(("a.ifc", MODEL + b" " * file_checks.MB)))
    site.assert_nothing_left()


def test_u06_a_false_size_does_not_help(send, site):
    content = MODEL + b" " * (30 * file_checks.MB)
    lying = packed(("a.ifc", content)).replace(struct.pack("<I", len(content)), struct.pack("<I", len(MODEL)))
    assert "damaged" in send("a.zip", lying)
    site.assert_nothing_left()


def test_u06_the_number_of_entries_is_limited(send, site):
    others = [(f"{n}.txt", b"") for n in range(file_checks.MAX_ENTRIES)]
    assert "too many files" in send("a.zip", packed(("a.ifc", MODEL), *others))
    # A list this long is refused before it is read.
    others = [(f"{n:0200}.txt", b"") for n in range(5000)]
    assert "too many files" in send("a.zip", packed(("a.ifc", MODEL), *others))
    site.assert_nothing_left()


def test_u06_only_methods_that_unpack_in_pieces_are_read(send, site):
    assert "unusual compression" in send("a.zip", packed(("a.ifc", MODEL), method=zipfile.ZIP_LZMA))
    site.assert_nothing_left()


def test_u07_the_archive_must_hold_one_model(send, site):
    system_files = [("__MACOSX/._a.ifc", b"x"), ("sub/._a.ifc", b"x"), (".DS_Store", b"x"), ("readme.txt", b"x")]
    assert send("a.zip", packed(("sub/a.ifc", MODEL), *system_files)) is None
    assert "contains 2 IFC files" in send("a.zip", packed(("a.ifc", MODEL), ("b.ifc", MODEL)))
    assert "does not contain an .ifc file" in send("a.zip", packed(*system_files))
    # ifcopenshell would open the hidden file, so this would fail later, in the analysis.
    assert "Upload the .ifc file itself" in send("a.zip", packed(*system_files, ("a.ifc", MODEL)))
    assert len(site.bucket.objects) == 1


def test_u08_encrypted_and_nested_archives_are_rejected(send, site):
    encrypted = bytearray(packed(("a.ifc", MODEL)))
    encrypted[6] |= 1  # the flag in the file's own header, and in the archive's list
    encrypted[encrypted.index(b"PK\x01\x02") + 8] |= 1
    assert "is encrypted" in send("a.zip", bytes(encrypted))
    nested = packed(("a.ifc", MODEL), ("more.zip", packed(("b.ifc", MODEL))))
    assert "contains another archive" in send("a.zip", nested)
    site.assert_nothing_left()


@pytest.mark.parametrize("name", ["a.ifc", "a.ifczip"])
def test_u09_fatal_errors_are_rejected_with_the_summary(send, site, name):
    broken = MODEL.replace(b"DATA;", b"")
    error = send(name, broken if name == "a.ifc" else packed(("a.ifc", broken)))
    assert "Validation FAILED (1 fatal errors" in error
    assert "Missing 'DATA;' section" in error
    site.assert_nothing_left()


def test_u09_other_errors_are_accepted_and_shown(send, site):
    assert send("a.ifc", MODEL.replace(b"'IFC4'", b"'IFC9'")) is None
    job = site.client.get(f"/api/projects/{PROJECT}/models/attach-status").json()
    assert "a.ifc was attached, but it has errors" in job["warning"] and "'IFC9'" in job["warning"]


def test_u10_a_crashed_validation_is_stored_and_shown(send, site, monkeypatch):
    def crash(_path):
        raise RuntimeError("the validation service is broken")

    assert send("good.ifc", MODEL) is None
    monkeypatch.setattr(site.validator, "validate_file", crash)
    assert send("a.ifc", MODEL) is None
    job = site.client.get(f"/api/projects/{PROJECT}/models/attach-status").json()
    assert job["warning"] == "a.ifc was attached, but it could not be validated."
    listed = site.client.get(f"/api/models?project_id={PROJECT}").json()["models"]
    assert {model["file_name"]: model["validation_status"] for model in listed} == {
        "good.ifc": "validated",
        "a.ifc": "not_validated",
    }


def test_u11_the_upload_is_recorded(send, site):
    assert send("a.ifc", MODEL) is None
    (row,), (key,) = site.records.rows, site.bucket.objects
    assert datetime.fromisoformat(row.pop("created_at")).tzinfo is not None
    assert row == {
        "id": 1,
        "project_id": PROJECT,
        "kind": "ifc",
        "filename": "a.ifc",
        "storage_ref": f"sb://b/{key}",
        "file_hash_sha256": hashlib.sha256(MODEL).hexdigest(),
        "size_bytes": len(MODEL),
    }
    assert site.bucket.objects[key] == MODEL


@pytest.mark.parametrize("table", ["records", "models"])
def test_u12_a_failed_record_leaves_no_file(send, site, monkeypatch, table):
    def fail(_values):
        raise RuntimeError("database is down")

    monkeypatch.setattr(getattr(site, table), "insert", fail)
    error = send("a.ifc", MODEL)
    assert "could not be" in error and "database is down" not in error
    site.assert_nothing_left()


def test_u12_a_file_in_use_is_kept(site, tmp_path, monkeypatch):
    """The model was attached, and a later step failed: its file must stay."""

    def fail(*_args):
        raise RuntimeError("late failure")

    path = tmp_path / "upload"
    path.write_bytes(MODEL)
    stored = site.uploads.upload("a.ifc", path, project_id=PROJECT)
    monkeypatch.setattr(site.models_service, "_mirror_attach", fail)
    with pytest.raises(RuntimeError):
        site.pipeline.attach(PROJECT, stored, is_primary=True)
    assert len(site.bucket.objects) == len(site.records.rows) == len(site.models.rows) == 1


def test_u12_a_storage_failure_is_reported(site, tmp_path, monkeypatch):
    def fail(**_options):
        raise RuntimeError("timeout")

    path = tmp_path / "upload"
    path.write_bytes(MODEL)
    monkeypatch.setattr(site.bucket, "upload", fail)
    with pytest.raises(UploadFailed, match="Could not reach the storage service"):
        site.uploads.upload("a.ifc", path, project_id=PROJECT)
    site.assert_nothing_left()


def test_u13_files_are_handled_in_pieces(site, tmp_path, monkeypatch):
    """Storing, fetching and hashing a 30 MB file must never hold it whole."""
    size = 30 * file_checks.MB
    path = tmp_path / "upload"
    with path.open("wb") as file:
        file.write(b"%PDF-")
        file.truncate(size)

    def upload(path, file, file_options):
        while file.read(65536):
            pass

    def pieces():
        yield b"%PDF-"
        for _ in range(30):
            yield bytes(file_checks.MB)

    monkeypatch.setattr(site.bucket, "upload", upload)
    server = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, content=pieces())))
    monkeypatch.setattr(httpx, "stream", lambda method, url, **_: server.stream(method, url))
    target = site.uploads.create_upload_url("a.pdf", size, project_id=PROJECT, kind="document")
    tracemalloc.start()
    try:
        site.uploads.upload("a.pdf", path, project_id=PROJECT, kind="document")
        site.uploads.register_pre_uploaded_file(
            "a.pdf", target["storage_reference"], project_id=PROJECT, kind="document"
        )
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert len(site.records.rows) == 2
    assert peak < 6 * file_checks.MB


def test_u13_an_oversized_download_stops_early(site, monkeypatch):
    monkeypatch.setenv("BIM_GUARD_MAX_UPLOAD_MB", "2")
    sent = []

    def pieces():
        for _ in range(50):
            sent.append(1)
            yield bytes(file_checks.MB)

    server = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, content=pieces())))
    monkeypatch.setattr(httpx, "stream", lambda method, url, **_: server.stream(method, url))
    reference = site.put_in_storage("a.ifc", MODEL)
    with pytest.raises(FileRejected, match="over the 2 MB"):
        site.uploads.register_pre_uploaded_file("a.ifc", reference, project_id=PROJECT)
    assert len(sent) <= 4
    site.assert_nothing_left()


@pytest.mark.parametrize("suffix", [".ifc", ".ifczip"])
def test_u14_the_cli_describes_a_model(tmp_path, capsys, suffix):
    from app.agent.cli import run_pipeline_cli
    from tests.ifc_factory import Building

    building = Building()
    for kind in ("IfcWall", "IfcWall", "IfcDoor", "IfcFurniture", "IfcPipeSegment"):
        building.element(kind, kind)
    content = building.model.to_string().encode()
    guid = building.storey.GlobalId.encode()
    content = content.replace(b"ENDSEC;\nEND-ISO", b"#9999=IFCWALL('" + guid + b"',$,$,$,$,$,$,$,$);\nENDSEC;\nEND-ISO")
    path = tmp_path / f"model{suffix}"
    path.write_bytes(content if suffix == ".ifc" else packed(("model.ifc", content)))

    run_pipeline_cli(str(path))

    output = capsys.readouterr().out
    assert "IFC4" in output
    for count, ifc_class in ((3, "IfcWall"), (1, "IfcDoor"), (1, "IfcFurniture"), (1, "IfcPipeSegment")):
        assert f"{count:>7}  {ifc_class}\n" in output
    assert "Warning: Found 1 duplicate IFC GUIDs" in output


def test_several_models_are_reported_together(site):
    answer = site.client.post(
        f"/api/projects/{PROJECT}/models",
        files=[("files", ("a.ifc", MODEL)), ("files", ("b.ifc", b"hello")), ("files", ("c.ifc", MODEL))],
    )
    assert answer.status_code == 201
    assert "b.ifc is not an IFC model" in site.error() and "1 of 3 models were attached" in site.error()
    assert [row["file_name"] for row in site.models.rows] == ["a.ifc"]


def test_the_analysis_page_upload_attaches_the_primary_model(site):
    def upload(content):
        return site.client.post(
            "/api/analyze/upload", data={"project_id": PROJECT}, files={"ifc_file": ("a.ifc", content)}
        )

    answer = upload(MODEL)
    assert answer.status_code == 200
    assert answer.json()["sha256"] == hashlib.sha256(MODEL).hexdigest()
    assert site.models.rows[0]["is_primary"]
    assert upload(b"hello").status_code == 400
