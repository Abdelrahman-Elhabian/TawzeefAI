from __future__ import annotations

import uuid
from types import SimpleNamespace

from app.db.models.applications import Application, CandidateProfile
from app.worker import runner


def test_manual_profile_screening_does_not_require_vault(monkeypatch):
    application_id = uuid.uuid4()
    application = SimpleNamespace(cv_vault_ref=None, version=1, status="parsed", deleted_at=None)
    profile = SimpleNamespace(parse_status="parsed", masked_json={"skills": ["SQL"]})
    context = object()
    outcome = object()

    class SessionStub:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def get(self, model, _key):
            if model is Application:
                return application
            if model is CandidateProfile:
                return profile
            raise AssertionError(f"Unexpected model lookup: {model}")

    def reject_vault_access():
        raise AssertionError("manual screening must not initialize the vault")

    monkeypatch.setattr(runner, "SessionLocal", SessionStub)
    monkeypatch.setattr(runner, "get_vault", reject_vault_access)
    monkeypatch.setattr(runner, "load_screening_context", lambda *_args, **_kwargs: context)
    monkeypatch.setattr(runner, "execute_agents_no_db", lambda value: outcome if value is context else None)
    published = []
    monkeypatch.setattr(runner, "publish_screening_outcome", lambda _db, ctx, result: published.append((ctx, result)))

    runner._handle_screen_cv(SimpleNamespace(payload={"application_id": str(application_id)}))

    assert published == [(context, outcome)]
    application.status = "withdrawn"
    runner._handle_screen_cv(SimpleNamespace(payload={"application_id": str(application_id)}))
    assert published == [(context, outcome)]
