"""Test fixtures: the real Flask app with a fake Neo4j session.

The fake session runs the app's own transaction functions against a fake
transaction that records every query string and its parameters, so the tests
check exactly what would be sent to Neo4j, without a database.
"""
import os
import sys

import pytest

SERVER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SERVER)

# Dummy settings: creating the driver does not connect.
os.environ.setdefault('NEO4J_URI', 'neo4j://127.0.0.1:1')
os.environ.setdefault('NEO4J_USER', 'test')
os.environ.setdefault('NEO4J_PASSWORD', 'test')

import application  # noqa: E402
import database  # noqa: E402


class FakeResult:
    def __init__(self, rows):
        self.rows = rows

    def __iter__(self):
        return iter(self.rows)

    def single(self):
        return self.rows[0] if self.rows else None


class FakeTx:
    def __init__(self, recorder):
        self.recorder = recorder

    def run(self, query, **params):
        self.recorder.queries.append((query, params))
        return FakeResult(self.recorder.respond(query, params))


class Recorder:
    """Collects queries; respond() decides what each query returns."""

    def __init__(self):
        self.queries = []
        self.edge_types = []
        self.predictions = None

    def respond(self, query, params):
        if 'RETURN DISTINCT type(e1)' in query:
            return [{'EdgeType1': a, 'EdgeType2': b} for a, b in self.edge_types]
        if 'RETURN node.predictions' in query and self.predictions is not None:
            return [{'node.predictions': self.predictions}]
        return []


class FakeSession:
    def __init__(self, recorder):
        self.recorder = recorder

    def execute_read(self, fn, *args, **kwargs):
        return fn(FakeTx(self.recorder), *args, **kwargs)

    execute_write = execute_read

    def close(self):
        pass


@pytest.fixture
def recorder(monkeypatch):
    rec = Recorder()

    def create_session(self):
        self.session = FakeSession(rec)

    monkeypatch.setattr(database.Neo4jApp, 'create_session', create_session)
    return rec


@pytest.fixture
def client(recorder):
    application.application.config['TESTING'] = False
    return application.application.test_client()
