"""An error nothing caught answers a JSON 500 without taking the connection with it."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from web.unhandled import UnhandledErrors


def app() -> FastAPI:
    api = FastAPI()
    api.add_middleware(UnhandledErrors)

    @api.get("/boom")
    async def boom() -> dict[str, str]:
        raise KeyError("x")

    return api


def test_an_uncaught_error_is_a_json_500_not_a_closed_connection() -> None:
    with TestClient(app(), raise_server_exceptions=True) as client:
        answer = client.get("/boom")   # would raise here if the error still reached the server
    assert answer.status_code == 500 and "log" in answer.json()["detail"]


def test_the_server_uses_it() -> None:
    from web import server

    assert any(m.cls is UnhandledErrors for m in server.app.user_middleware)


@pytest.mark.parametrize("schedule", [
    {"mode": "interval", "task": "x", "minutes": [1]},
    {"mode": "interval", "task": "x", "minutes": float("inf")},
    {"mode": "daily", "task": "x", "time": "07:00", "days": 5},
    {"mode": "telegram", "history": float("inf")},
])
def test_a_schedule_with_the_wrong_type_is_a_message(schedule: dict[str, object]) -> None:
    from brain.agent.team_flow import normalize_schedule

    with pytest.raises(ValueError):
        normalize_schedule(schedule)


@pytest.mark.parametrize(("kind", "config"), [
    ("delay", {"seconds": float("inf")}),
    ("gate", {"conditions": True}),
    ("switch", {"rules": "x"}),
    ("telegram", {"buttons": 3}),
    ("datatable", {"source": "toko", "operation": "get", "values": True}),
    ("set", ["x"]),
])
def test_a_node_setting_with_the_wrong_type_is_a_message(kind: str, config: object) -> None:
    from brain.agent.team_flow import normalize_node_config

    with pytest.raises(ValueError):
        normalize_node_config(kind, config, ())  # type: ignore[arg-type]
