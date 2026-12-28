"""Features waiting to be rebuilt must say so, and must not appear to work."""

import pytest

from app.errors import FeatureNotAvailable
from app.modules.pipeline_io.analysis_result_exporter import export
from app.modules.reporter.bcf_generator import generate_bcf
from app.services import pipeline_tracker
from app.services.file_upload_service import FileUploadService


@pytest.mark.parametrize("fmt", ["csv", "json", "bcf", "ids"])
def test_exports_are_unavailable(fmt):
    with pytest.raises(FeatureNotAvailable):
        export({}, fmt)


def test_bcf_writer_is_unavailable():
    with pytest.raises(FeatureNotAvailable):
        generate_bcf([])


def test_uploads_are_refused():
    service = FileUploadService()
    for response in (service.upload("a.ifc", b"x"), service.register_pre_uploaded_file("a.ifc")):
        assert not response.success
        assert "being rebuilt" in response.error


def test_progress_reporting_does_nothing():
    with pipeline_tracker.tracking(1):
        pipeline_tracker.emit(pipeline_tracker.GRAPH_ENGINE, "reading", elements=3)
        pipeline_tracker.fail(pipeline_tracker.GRAPH_ENGINE, "reason")


def test_the_api_answers_501():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.middleware import register_exception_handlers

    app = FastAPI()
    register_exception_handlers(app)
    app.add_api_route("/_placeholder", lambda: export({}, "csv"))
    response = TestClient(app).get("/_placeholder")
    assert response.status_code == 501
    assert "being rebuilt" in response.json()["detail"]
