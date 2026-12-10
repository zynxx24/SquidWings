"""Bad request bodies are the caller's error (4xx), never a crash of the server."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client() -> TestClient:
    from web.server import app

    return TestClient(app, client=("127.0.0.1", 5000), raise_server_exceptions=False)


@pytest.mark.parametrize("body", ["[" * 5000 + "]" * 5000, '{"title": NaN}', "[1]", '"x"', "{"])
def test_a_body_that_does_not_fit_is_refused_without_being_echoed(client: TestClient, body: str) -> None:
    response = client.post("/api/session/sess-000000000000/title", content=body,
                           headers={"Content-Type": "application/json"})
    assert response.status_code in (400, 422)
    assert len(response.text) < 2000


@pytest.mark.parametrize("body", ["[]", "{", '{"port": "abc"}', "[" * 5000 + "]" * 5000])
def test_preview_open_needs_a_port_number(client: TestClient, body: str) -> None:
    response = client.post("/api/preview/open", content=body, headers={"Content-Type": "application/json"})
    assert response.status_code == 400


def test_fields_of_the_wrong_type_are_refused_or_ignored(client: TestClient) -> None:
    assert client.post("/api/session/sess-000000000000/title", json={"title": 123}).status_code == 400
    assert client.post("/api/session/sess-000000000000/stack", json={"self": 1, "unknown": "x"}).status_code == 200
