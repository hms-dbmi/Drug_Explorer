from vis import vis
from api import api
from config import Config, neo4j_settings
import database

from flask_cors import CORS
from flask import Flask, g, jsonify, request
from neo4j.exceptions import DriverError
from werkzeug.exceptions import HTTPException

import os

# build/index.html has two inline scripts (the webpack runtime and the Google
# Analytics setup); they are allowed by hash. Recompute both hashes if build/
# changes.
_CSP = '; '.join([
    "default-src 'self'",
    "script-src 'self' https://www.googletagmanager.com"
    " 'sha256-9/JklwKk/bxCaviHm5gavh0DRbm2L1P9XzqwXl9jSWU='"
    " 'sha256-fGKIKGjQv6lgHNTuFSjdfQXzzaMfGCZ5gHqVBfVhUkM='",
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: https://www.googletagmanager.com https://*.google-analytics.com",
    "connect-src 'self' https://www.googletagmanager.com"
    " https://*.google-analytics.com https://*.analytics.google.com",
    "font-src 'self' data:",
    "worker-src 'self'",
    "manifest-src 'self'",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
])

_SECURITY_HEADERS = {
    'Content-Security-Policy': _CSP,
    'X-Content-Type-Options': 'nosniff',
    'X-Frame-Options': 'DENY',
    'Referrer-Policy': 'strict-origin-when-cross-origin',
    'Cross-Origin-Opener-Policy': 'same-origin',
    'Permissions-Policy': 'camera=(), microphone=(), geolocation=()',
}


def create_app():
    """Create and configure an instance of the Flask application."""
    settings = neo4j_settings()  # fails at startup if a variable is missing

    # static_folder=None: build/ is served by the vis blueprint only.
    app = Flask(__name__, static_folder=None)
    app.config.from_object(Config)
    app.config['NEO4J_DATABASE'] = settings['database']

    # Public, read-only data: any origin may read the API and data files, but
    # only with simple GET requests and never with credentials.
    CORS(app,
         resources={r'/api/*': {}, r'/txgnn_data_v2/*': {}},
         origins='*', send_wildcard=True, methods=['GET', 'HEAD', 'OPTIONS'],
         supports_credentials=False)

    database.init_driver(settings)

    @app.after_request
    def security_headers(response):
        for name, value in _SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        return response

    @app.teardown_appcontext
    def close_db(error):
        db = g.pop('db', None)
        if db is not None:
            db.close_session()

    # Error responses never include exception text or stack traces; the
    # details go to the log only.
    @app.errorhandler(HTTPException)
    def http_error(e):
        if request.path.startswith('/api/'):
            return jsonify({'error': e.name}), e.code
        return e

    # DriverError covers ServiceUnavailable, SessionExpired and other
    # connection problems.
    @app.errorhandler(DriverError)
    def database_unavailable(e):
        app.logger.error('Neo4j unavailable: %s', type(e).__name__)
        return jsonify({'error': 'Service Unavailable'}), 503

    @app.errorhandler(Exception)
    def unexpected_error(e):
        app.logger.exception('Unhandled error on %s', request.path)
        return jsonify({'error': 'Internal Server Error'}), 500

    @app.route('/hello')
    def hello():
        return 'hello world'

    # Liveness for the container HEALTHCHECK: no database query, no details.
    @app.route('/healthz')
    def healthz():
        return {'status': 'ok'}

    app.register_blueprint(api, url_prefix='/api')
    app.register_blueprint(vis, url_prefix='/')

    return app


application = create_app()


if __name__ == '__main__':
    # Local development only; production runs gunicorn (see Dockerfile).
    # Debug mode stays off: the Werkzeug debugger allows code execution.
    application.run(
        debug=False,
        host='127.0.0.1',
        port=int(os.environ.get('PORT', '8002'))
    )
