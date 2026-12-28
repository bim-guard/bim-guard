"""Features waiting to be rebuilt must say so, and must not appear to work."""

from app.errors import FeatureNotAvailable
from app.services import pipeline_tracker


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
    
    def placeholder():
        raise FeatureNotAvailable("Model upload", spec="10")

    app.add_api_route("/_placeholder", placeholder)
    response = TestClient(app).get("/_placeholder")
    assert response.status_code == 501
    assert "being rebuilt" in response.json()["detail"]
