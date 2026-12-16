"""EV charging coverage map: Flask app factory.

Flask is imported inside create_app so the data pipeline (etl/), which uses
evmap.cities and evmap.geo, runs with the standard library alone.
"""

from __future__ import annotations

import os


def create_app(database_url: str | None = None):
    from flask import Flask, send_from_directory

    from evmap import db
    from evmap.api import bp

    app = Flask(__name__, static_folder="static", static_url_path="/static")
    app.config["DATABASE_URL"] = database_url or os.environ.get("DATABASE_URL", "postgresql://localhost/evmap")
    app.json.sort_keys = False

    db.init_app(app)
    app.register_blueprint(bp)

    @app.get("/")
    def index():
        return send_from_directory(app.static_folder, "index.html")

    return app
