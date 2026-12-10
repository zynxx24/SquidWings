"""Feature flags for the web UI.

``APP_ENV=development`` runs chat-only: the team canvas tab is hidden and the
team API is not mounted. Other environments, and a fresh install that sets
nothing, keep it. ``WEB_TEAMS_ENABLED`` overrides in both directions.
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from brain.config.settings import Settings
from web import server, team_api


def test_teams_follow_app_env(monkeypatch: pytest.MonkeyPatch) -> None:
    # The developer's own .env must not decide this.
    monkeypatch.delenv("WEB_TEAMS_ENABLED", raising=False)
    assert Settings(app_env="development", _env_file=None).teams_enabled is False
    assert Settings(app_env="production", _env_file=None).teams_enabled is True


def test_a_fresh_install_has_teams(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WEB_TEAMS_ENABLED", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    assert Settings(_env_file=None).teams_enabled is True


def test_explicit_flag_wins() -> None:
    assert Settings(app_env="development", web_teams_enabled=True).teams_enabled is True
    assert Settings(app_env="production", web_teams_enabled=False).teams_enabled is False


def test_config_endpoint_reports_feature(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WEB_TEAMS_ENABLED", raising=False)
    monkeypatch.setattr(server, "get_settings", lambda: Settings(app_env="development", _env_file=None))
    response = TestClient(server.app).get("/api/config")
    assert response.status_code == 200
    assert response.json()["features"]["teams"] is False


def test_team_api_degrades_when_backend_missing() -> None:
    """A missing team orchestrator answers 503, never a 500 on ``None.store``."""
    app = FastAPI()
    app.state.team_orchestrator = None
    app.include_router(team_api.router)
    response = TestClient(app).get("/api/teams")
    assert response.status_code == 503
