"""Security tests: Cypher injection, path traversal, errors, headers, debug.

Run from apps/txgnn/server:  python -m pytest tests
"""
import os
import subprocess
import sys

import pytest

import database

SERVER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

HOSTILE = [
    "1.0' OR 1=1 //",
    '1.0"}) MATCH (n) DETACH DELETE n //',
    '1.0 }) RETURN 1 //',
    '}',
    '1.0 // comment',
    "x' CALL apoc.meta.graph() YIELD nodes RETURN nodes //",
    'apoc.load.json("http://example.invalid/")',
    "1.0' UNION MATCH (n) RETURN n.id //",
    '1.0 UNION ALL MATCH (n) RETURN n',
    'x` ]->() DETACH DELETE n //',
    "LOAD CSV FROM 'file:///etc/passwd' AS l RETURN l",
    '../../etc/passwd',
    '1.0\n',
    '1.0\x00',
    '1\uff10',  # full-width digit
    ' ',
    'a' * 601,
    '1' * 10000,
]

ROUTES = [
    ('/api/drug_predictions', {'disease_id': '1687.0'}),
    ('/api/attention_pair', {'disease': '1687.0', 'drug': 'DB01438'}),
    ('/api/attention', {'disease': '1687.0', 'drug': 'DB01438'}),
]


def _routes_with_each_param_replaced(value):
    for path, params in ROUTES:
        for name in params:
            yield path, dict(params, **{name: value})


@pytest.mark.parametrize('value', HOSTILE)
def test_hostile_ids_are_rejected_before_any_query(client, recorder, value):
    for path, params in _routes_with_each_param_replaced(value):
        recorder.queries.clear()
        r = client.get(path, query_string=params)
        assert r.status_code == 400, (path, params, r.status_code)
        assert r.get_json() == {'error': 'invalid parameter: ' + [
            k for k in params if params[k] == value][0]}
        assert recorder.queries == []


def test_long_drug_id_is_rejected(client, recorder):
    r = client.get('/api/attention_pair', query_string={'disease': '1.0', 'drug': 'D' * 65})
    assert r.status_code == 400 and recorder.queries == []


@pytest.mark.parametrize('path,params', ROUTES)
def test_missing_ids_are_rejected(client, recorder, path, params):
    for name in params:
        r = client.get(path, query_string={k: v for k, v in params.items() if k != name})
        assert r.status_code == 400
        assert r.get_json() == {'error': 'missing parameter: ' + name}
    assert recorder.queries == []


def test_longest_real_disease_id_is_accepted(client, recorder):
    disease_id = '_'.join(['12345'] * 87)  # 521 characters, like the grouped IDs
    recorder.predictions = '[]'
    assert client.get('/api/drug_predictions', query_string={'disease_id': disease_id}).status_code == 200


@pytest.mark.parametrize('path,params', ROUTES)
def test_ids_go_only_into_parameters(client, recorder, path, params):
    # Looks like a procedure name but passes the ID pattern: it must still
    # never appear in a query string.
    params = {k: 'apoc.meta.graph' for k in params}
    recorder.edge_types = [('rev_indication', 'disease_protein')]
    recorder.predictions = '[["DB01438", 0.9]]'
    r = client.get(path, query_string=params)
    assert r.status_code == 200
    assert recorder.queries
    for query, query_params in recorder.queries:
        assert 'apoc' not in query
        assert any('apoc.meta.graph' in repr(v) for v in query_params.values())


def test_attention_query_quotes_allowlisted_types(client, recorder):
    recorder.edge_types = [('off-label use', 'rev_disease_protein')]
    r = client.get('/api/attention_pair', query_string={'disease': '1.0', 'drug': 'DB01438'})
    assert r.status_code == 200
    attention = [q for q, _ in recorder.queries if 'UNWIND $nodes' in q]
    assert attention
    assert all('[rel:`off-label use`]' in q and '[rel2:`rev_disease_protein`]' in q for q in attention)
    assert all('$k1' in q and '$k2' in q for q in attention)


@pytest.mark.parametrize('bad_type', [
    'indication]->() DETACH DELETE n //',
    'indication`]->(x) CALL apoc.meta.graph() //',
    'UNION',
    'x' * 10000,
])
def test_unknown_relationship_types_from_the_database_are_never_used(client, recorder, bad_type):
    recorder.edge_types = [(bad_type, 'indication'), ('indication', bad_type)]
    r = client.get('/api/attention_pair', query_string={'disease': '1.0', 'drug': 'DB01438'})
    assert r.status_code == 200
    assert all(bad_type not in q for q, _ in recorder.queries)
    assert not [q for q, _ in recorder.queries if 'UNWIND $nodes' in q]


@pytest.mark.parametrize('name', ['', 'disease`) DETACH DELETE n //', 'Disease', 'disease ', 'apoc.x'])
def test_label_allowlist(name):
    with pytest.raises(ValueError):
        database.cypher_label(name)


@pytest.mark.parametrize('name', ['', 'indication`', 'INDICATION', 'rev_', 'x UNION y'])
def test_relationship_type_allowlist(name):
    with pytest.raises(ValueError):
        database.cypher_rel_type(name)


def test_allowlists_hold_the_known_types():
    assert database.cypher_label('gene/protein') == '`gene/protein`'
    assert database.cypher_rel_type('rev_off-label use') == '`rev_off-label use`'
    assert {'indication', 'rev_indication', 'disease_phenotype_negative'} <= database.REL_TYPES


# Every relationship type and label in the production dump (Neo4j 5.26),
# from CALL db.relationshipTypes() and CALL db.labels().
PRODUCTION_REL_TYPES = {
    'anatomy_anatomy', 'anatomy_protein_present', 'bioprocess_bioprocess',
    'bioprocess_protein', 'cellcomp_cellcomp', 'cellcomp_protein',
    'disease_phenotype_positive', 'disease_protein', 'drug_effect',
    'drug_protein', 'exposure_bioprocess', 'exposure_cellcomp',
    'exposure_disease', 'exposure_exposure', 'exposure_molfunc',
    'exposure_protein', 'indication', 'molfunc_molfunc', 'molfunc_protein',
    'pathway_pathway', 'pathway_protein', 'phenotype_phenotype',
    'phenotype_protein', 'protein_protein', 'rev_anatomy_protein_present',
    'rev_bioprocess_protein', 'rev_cellcomp_protein',
    'rev_disease_phenotype_positive', 'rev_disease_protein',
    'rev_drug_effect', 'rev_drug_protein', 'rev_exposure_bioprocess',
    'rev_exposure_cellcomp', 'rev_exposure_disease', 'rev_exposure_molfunc',
    'rev_exposure_protein', 'rev_indication', 'rev_molfunc_protein',
    'rev_pathway_protein', 'rev_phenotype_protein',
}
PRODUCTION_LABELS = {
    'anatomy', 'biological_process', 'cellular_component', 'disease', 'drug',
    'effect/phenotype', 'exposure', 'gene/protein', 'molecular_function',
    'pathway',
}


def test_allowlists_cover_the_production_graph():
    assert len(PRODUCTION_REL_TYPES) == 40
    assert PRODUCTION_REL_TYPES <= database.REL_TYPES
    assert PRODUCTION_LABELS == database.NODE_LABELS


def test_unknown_disease_is_404(client, recorder):
    r = client.get('/api/drug_predictions', query_string={'disease_id': '999999.0'})
    assert r.status_code == 404 and r.get_json() == {'error': 'unknown disease'}


@pytest.mark.parametrize('path', [
    '/..%2f..%2f..%2fetc%2fpasswd',
    '/%2e%2e%2fapplication.py',
    '/..%2fapplication.py',
    '/application.py',
    '/static/js/..%2f..%2f..%2fapplication.py',
    '/static/js/../../../application.py',
    '/static/css/%2e%2e/%2e%2e/%2e%2e/config.py',
    '/static/media/..%5c..%5capplication.py',
    '/txgnn_data_v2/..%2fapplication.py',
    '/txgnn_data_v2/../database.py',
    '/txgnn_data_v2/%2fetc%2fpasswd',
    '/txgnn_data_v2//etc/passwd',
    '/static/js/%00main.252c7bca.chunk.js',
])
def test_static_routes_do_not_escape_their_folders(client, path):
    # Werkzeug answers '//' with a redirect to the merged path; follow it.
    r = client.get(path, follow_redirects=True)
    assert r.status_code in (400, 404), (path, r.status_code)
    body = r.get_data()
    assert b'root:' not in body and b'import' not in body


def test_static_routes_still_serve_their_files(client):
    assert client.get('/').status_code == 200
    assert client.get('/static/js/main.252c7bca.chunk.js').status_code == 200
    assert client.get('/txgnn_data_v2/node_types.json').status_code == 200


def test_errors_do_not_leak_internals(client, monkeypatch):
    def boom(self):
        raise RuntimeError('secret detail neo4j://user:pass@host')
    monkeypatch.setattr(database.Neo4jApp, 'query_diseases', boom)
    r = client.get('/api/diseases')
    assert r.status_code == 500
    assert r.get_json() == {'error': 'Internal Server Error'}
    assert b'secret' not in r.get_data() and b'Traceback' not in r.get_data()


def test_database_down_is_a_generic_503(client, monkeypatch):
    from neo4j.exceptions import ServiceUnavailable

    def down(self):
        raise ServiceUnavailable('Unable to connect to neo4j://somehost:7687')
    monkeypatch.setattr(database.Neo4jApp, 'query_diseases', down)
    r = client.get('/api/diseases')
    assert r.status_code == 503 and r.get_json() == {'error': 'Service Unavailable'}
    assert b'somehost' not in r.get_data()


def test_debug_is_off_and_cannot_be_reached(client):
    import application
    assert application.application.debug is False
    assert application.application.config['DEBUG'] is False
    for path in ('/config', '/console', '/?__debugger__=yes&cmd=resource&f=style.css'):
        r = client.get(path)
        assert b'Werkzeug' not in r.get_data() and b'debugger' not in r.get_data().lower()
    assert client.get('/config').status_code == 404


def test_security_headers(client):
    for path in ('/', '/api/diseases', '/txgnn_data_v2/node_types.json', '/nope'):
        h = client.get(path).headers
        assert h['X-Content-Type-Options'] == 'nosniff'
        assert h['X-Frame-Options'] == 'DENY'
        assert "frame-ancestors 'none'" in h['Content-Security-Policy']
        assert "object-src 'none'" in h['Content-Security-Policy']


def test_cors_is_read_only_and_without_credentials(client):
    r = client.get('/api/diseases', headers={'Origin': 'https://example.org'})
    assert r.headers.get('Access-Control-Allow-Origin') == '*'
    assert 'Access-Control-Allow-Credentials' not in r.headers
    pre = client.options('/api/diseases', headers={
        'Origin': 'https://example.org', 'Access-Control-Request-Method': 'DELETE'})
    assert 'DELETE' not in pre.headers.get('Access-Control-Allow-Methods', '')
    assert 'Access-Control-Allow-Origin' not in client.get('/', headers={'Origin': 'https://example.org'}).headers


def test_missing_environment_fails_at_startup():
    env = {k: v for k, v in os.environ.items() if not k.startswith('NEO4J_')}
    p = subprocess.run([sys.executable, '-c', 'import application'], cwd=SERVER,
                       env=env, capture_output=True, text=True)
    assert p.returncode != 0
    assert 'Missing required environment variable(s): NEO4J_URI, NEO4J_USER, NEO4J_PASSWORD' in p.stderr


def test_web_queries_have_a_transaction_timeout():
    # Neo4j stops these transactions after NEO4J_QUERY_TIMEOUT seconds (default 20).
    for fn in (database.Neo4jApp.commit_edge_type_query,
               database.Neo4jApp.commit_batch_attention_query):
        assert getattr(fn, 'timeout', None) == database.QUERY_TIMEOUT
    assert database.QUERY_TIMEOUT == 20
