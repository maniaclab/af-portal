"""Unit tests for portal/error_pages.py: error pages carry their status code."""

import logging

import error_pages  # imported directly from portal/ via conftest.py sys.path
import flask
import jinja2
import pytest


@pytest.fixture
def app():
    app = flask.Flask(__name__)
    # Stand-ins for the real templates, which need the whole portal layout.
    app.jinja_env.loader = jinja2.DictLoader(
        {"404.html": "not found page", "500.html": "error page"}
    )
    error_pages.register(app)

    @app.route("/boom")
    def boom():
        msg = "boom"
        raise RuntimeError(msg)

    return app


class TestErrorPages:
    def test_unknown_url_is_404(self, app):
        response = app.test_client().get("/no-such-page")
        assert response.status_code == 404
        assert response.get_data(as_text=True) == "not found page"

    def test_unhandled_exception_is_500(self, app, caplog):
        with caplog.at_level(logging.ERROR):
            response = app.test_client().get("/boom")
        assert response.status_code == 500
        assert response.get_data(as_text=True) == "error page"
        # Flask logs the exception before handing it to the handler.
        assert any(
            "Exception on /boom" in record.getMessage() for record in caplog.records
        )
