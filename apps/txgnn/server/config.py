import os

SERVER_ROOT = os.path.dirname(os.path.abspath(__file__))

# Neo4j connection settings come only from the environment (see apps/txgnn/README.md).
REQUIRED_ENV = ('NEO4J_URI', 'NEO4J_USER', 'NEO4J_PASSWORD')


class Config(object):
    # Never run Flask in debug mode; there is no setting that turns it on.
    DEBUG = False
    TESTING = False
    FRONT_ROOT = os.path.join(SERVER_ROOT, 'build')
    DATA_FOLDER = os.path.join(SERVER_ROOT, 'txgnn_data_v2')
    STATIC_FOLDER = os.path.join(SERVER_ROOT, 'build/static')


def neo4j_settings():
    """Read the Neo4j settings from the environment, or fail with a clear message."""
    missing = [name for name in REQUIRED_ENV if not os.environ.get(name)]
    if missing:
        raise RuntimeError(
            'Missing required environment variable(s): {}. '
            'See apps/txgnn/README.md.'.format(', '.join(missing)))
    return {
        'uri': os.environ['NEO4J_URI'],
        'user': os.environ['NEO4J_USER'],
        'password': os.environ['NEO4J_PASSWORD'],
        'database': os.environ.get('NEO4J_DATABASE') or 'neo4j',
    }
