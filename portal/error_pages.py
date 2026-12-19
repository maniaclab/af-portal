"""Error pages, served with the status code they describe.

Flask uses whatever status a handler returns, so a bare template would go
out as 200 OK, and monitoring and crawlers would take it for a real page.
"""

from flask import render_template


def not_found(e):
    return render_template("404.html"), 404


def internal_server_error(e):
    return render_template("500.html"), 500


def register(app):
    app.register_error_handler(404, not_found)
    app.register_error_handler(500, internal_server_error)
