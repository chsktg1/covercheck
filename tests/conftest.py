"""Integration fixtures: a real PostgreSQL 16 test database, dropped and
recreated per session so reruns start clean. No mocks, no SQLite."""
import psycopg
import pytest
from fastapi.testclient import TestClient

from covercheck import config, store
from covercheck.api import app

ADMIN_DSN = "host=/var/run/postgresql dbname=postgres user=root"
TEST_DSN = "host=/var/run/postgresql dbname=covercheck_test user=root"


@pytest.fixture(scope="session", autouse=True)
def test_database():
    admin = psycopg.connect(ADMIN_DSN, autocommit=True)
    admin.execute("DROP DATABASE IF EXISTS covercheck_test")
    admin.execute("CREATE DATABASE covercheck_test")
    admin.close()
    store.init_schema(TEST_DSN)
    config.DSN = TEST_DSN
    yield


@pytest.fixture()
def client():
    return TestClient(app)
