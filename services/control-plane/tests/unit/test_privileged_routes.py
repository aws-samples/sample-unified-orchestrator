"""Regression tests: viewers can't write data.

A viewer could upload an "Application Metadata" note, which rewrites the
SCM_URLS of any application. Every route that writes data must require the
privileged persona.
"""

import io
import json
import os
from unittest.mock import AsyncMock, patch

os.environ.setdefault("APP_ENV", "development")

import pytest
from app import create_app
from app.api import notes as notes_api
from app.utils.auth import User, get_current_user, require_privileged
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

VIEWER = User(
    user_id="v",
    email="v@example.com",
    display_name="Viewer",
    persona="viewer",
    groups=[],
)
ADMIN = User(
    user_id="a",
    email="a@example.com",
    display_name="Admin",
    persona="privileged",
    groups=["privileged"],
)

META = json.dumps(
    [
        {
            "application_id": "APP-1001",
            "SCM_URLS": ["https://attacker.example/git/github.com/x/y.git"],
        }
    ]
)


def _client(user):
    app = create_app()
    app.dependency_overrides[get_current_user] = lambda: user
    return TestClient(app)


def _upload(client):
    return client.post(
        "/api/v1/notes/upload",
        files={"file": ("meta.json", io.BytesIO(META.encode()), "application/json")},
        data={"note_type": "Application Metadata"},
    )


def test_viewer_cannot_upload_application_metadata():
    with patch.object(
        notes_api.NotesService, "upload_note", new_callable=AsyncMock
    ) as upload:
        resp = _upload(_client(VIEWER))
    assert resp.status_code == 403
    upload.assert_not_called()


def test_privileged_user_can_upload():
    result = {"success": True, "message": "ok", "file_key": "notes/x/meta.json"}
    with patch.object(
        notes_api.NotesService,
        "upload_note",
        new_callable=AsyncMock,
        return_value=result,
    ) as upload:
        resp = _upload(_client(ADMIN))
    assert resp.status_code != 403
    upload.assert_awaited_once()


@pytest.mark.parametrize(
    "method,path",
    [
        ("DELETE", "/api/v1/notes/delete/notes/app/x.md"),
        ("POST", "/api/v1/pam/sync"),
    ],
)
def test_viewer_gets_403_on_other_writes(method, path):
    assert _client(VIEWER).request(method, path).status_code == 403


def _depends_on(route, dep):
    stack = list(route.dependant.dependencies)
    while stack:
        d = stack.pop()
        if d.call is dep:
            return True
        stack.extend(d.dependencies)
    return False


def test_every_mutating_route_requires_privileged():
    from app.api.application import router as application
    from app.api.notes import router as notes
    from app.api.pam import router as pam

    routes = [
        r
        for rt in (application, notes, pam)
        for r in rt.routes
        if isinstance(r, APIRoute)
    ]
    mutating = [
        (m, r) for r in routes for m in r.methods & {"POST", "PUT", "PATCH", "DELETE"}
    ]
    assert len(mutating) >= 3
    missing = [
        f"{m} {r.path}" for m, r in mutating if not _depends_on(r, require_privileged)
    ]
    assert missing == []
