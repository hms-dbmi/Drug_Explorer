from vis import vis
from api import api
from config import Config, neo4j_settings
import database

from flask_cors import CORS
from flask import Flask, g

import os


def create_app():
    """Create and configure an instance of the Flask application."""
    settings = neo4j_settings()  # fails at startup if a variable is missing

    app = Flask(__name__)
    app.config.from_object(Config)
    app.config['NEO4J_DATABASE'] = settings['database']
    CORS(app)

    database.init_driver(settings)

    @app.teardown_appcontext
    def close_db(error):
        db = g.pop('db', None)
        if db is not None:
            db.close_session()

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
