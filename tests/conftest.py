from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session

from tests.pilot_helpers import ROOT


@pytest.fixture(scope="session")
def postgres_engine() -> Iterator[Engine]:
    database_url = os.environ.get("TAWZEEFAI_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Set TAWZEEFAI_TEST_DATABASE_URL to enable PostgreSQL 16 + pgvector tests.")

    url = make_url(database_url)
    if not url.drivername.startswith("postgresql"):
        pytest.fail("TAWZEEFAI_TEST_DATABASE_URL must use PostgreSQL.")
    database_name = (url.database or "").lower()
    if not (database_name.startswith("test_") or database_name.endswith(("_test", "_tests"))):
        pytest.fail("Refusing to run integration tests unless the database name starts with test_ or ends with _test.")
    configured_url = os.environ.get("DATABASE_URL")
    if configured_url and make_url(configured_url) == url:
        pytest.fail("Refusing to use DATABASE_URL as the test database.")

    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            version = int(connection.scalar(text("SHOW server_version_num")))
            if version // 10000 != 16:
                pytest.skip("PostgreSQL 16 is required for integration tests.")
            has_vector = connection.scalar(
                text("SELECT EXISTS (SELECT 1 FROM pg_available_extensions WHERE name = 'vector')")
            )
            if not has_vector:
                pytest.skip("The PostgreSQL server does not provide pgvector.")

        original_database_url = os.environ.get("DATABASE_URL")
        os.environ["DATABASE_URL"] = database_url
        try:
            from alembic import command
            from alembic.config import Config

            command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
        finally:
            if original_database_url is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = original_database_url

        with engine.connect() as connection:
            extension_installed = connection.scalar(
                text("SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector')")
            )
            if not extension_installed:
                pytest.skip("Alembic did not install the pgvector extension.")
        yield engine
    finally:
        engine.dispose()


@pytest.fixture(scope="session")
def postgres_app(postgres_engine):
    original_app_env = os.environ.get("APP_ENV")
    original_database_url = os.environ.get("DATABASE_URL")
    os.environ["APP_ENV"] = "test"
    os.environ["DATABASE_URL"] = os.environ["TAWZEEFAI_TEST_DATABASE_URL"]

    from app.config import reset_settings_cache

    reset_settings_cache()
    try:
        from app.main import create_app

        app = create_app()
        yield app
        app.dependency_overrides.clear()
    finally:
        if original_app_env is None:
            os.environ.pop("APP_ENV", None)
        else:
            os.environ["APP_ENV"] = original_app_env
        if original_database_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = original_database_url
        reset_settings_cache()


@pytest.fixture
def postgres_session(postgres_engine) -> Iterator[Session]:
    from sqlalchemy.orm import Session as SQLAlchemySession

    connection = postgres_engine.connect()
    transaction = connection.begin()
    session = SQLAlchemySession(
        bind=connection,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    try:
        yield session
    finally:
        session.close()
        transaction.rollback()
        connection.close()


@pytest.fixture
def postgres_client(postgres_app, postgres_session):
    from fastapi.testclient import TestClient

    from app.db.session import get_db

    def override_get_db():
        yield postgres_session

    postgres_app.dependency_overrides[get_db] = override_get_db
    with TestClient(postgres_app) as client:
        yield client
    postgres_app.dependency_overrides.pop(get_db, None)
