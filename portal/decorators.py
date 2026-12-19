"""
Decorators that are used by the application.

The Decorator pattern
======================

The @ operator in Python is a binary operator that takes two functions d and f as operands.

The @(d, f) operation does the following:

    @(d, f):
        f = d(f)

This operation updates the module's symbol table, and maps the symbol "f" to the address in memory
where the decorated function d(f) is located.

The decorator pattern allows us to replace a function, and give it an additional feature.

Examples:
======================

Example #1:

def timer(fn):
    def inner(*args, **kwargs):
        start = time.time()
        return_value = fn(*args, **kwargs)
        end = time.time()
        print('Fuction %s took %f seconds' %(fn.__name__, end-start))
        return return_value
    return inner

@timer
def add(a, b)
    return a + b

In the example above, the @ operator performs the following:

    add = timer(add)

The module's symbol table gets updated, and the symbol "add" gets mapped to a new address in memory.

The new address in memory stores the newly decorated function, timer(add).

This is possible because timer is a function that takes a function as an argument, and returns a function.

Thus we see how we can easily add functionality to any function by adding the code @timer directly above the function definition.

Example #2:

# module app
request_handlers = {}

def route(url):
    def inner(fn):
        request_handlers[url] = fn
        return fn
    return inner

# module views
@app.route("/")
def home():
    return "Hello world"

In the example above, we show how Flask maps URLs to request handlers.

When the line of code @app.route("/") is interpreted, the function call app.route("/") returns a decorator function.
Let's call this decorator d.

Thus @app.route("/") becomes @d.

@d
def home():
    return "Hello world"

The above code performs an operation.

@(d, home):
    home = d(home)

Since the decorator function d returns whatever function it is passed, the symbol table entry for "home" does not need to be updated.

But what the @(d, home) operation does accomplish is that it maps the "/" URL to the home function in the app.request_handlers dictionary.

We can actually do this without using the @ operator.

# module app
request_handlers = {}

# module views
def home():
    return "Hello world"

app.request_handlers["/"] = home

This is how the Django web framework maps URLs to request handlers, without using the @ operator.

Both the Flask web framework and the Django web framework have very helpful ways of organizing request handlers.

The Flask framework's @route decorator does more than map a URL to a request handler.
It also gives the request handler access to the request and response objects, which are in the namespace of the decorator.

These examples demonstrate a feature in the Python programming language, which is, the ability to pass a function as an argument.

In Python, a function is a type of object, and a reference to a function can be passed as an argument.

The decorator pattern makes use of this feature, and allows the programmer to add a pre-defined feature to any function in their code.
"""

import string
import time
from functools import wraps

from flask import (
    current_app,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from portal import connect, jupyterlab, services
from portal.app import logger
from portal.errors import InvalidFormError, InvalidParameter, MissingParameter


def timer(fn):
    """Times a function, and logs how much time it takes."""

    @wraps(fn)
    def inner(*args, **kwargs):
        start = time.time()
        return_value = fn(*args, **kwargs)
        end = time.time()
        logger.info(f"Function {fn.__name__} took {end - start:f} seconds")
        return return_value

    return inner


def permit_keys(*keys):
    """A function that returns a decorator. The decorator raises an Exception when a key is not permitted."""

    def outer(fn):
        @wraps(fn)
        def inner(*args, **kwargs):
            for kw in kwargs:
                if kw not in keys:
                    raise InvalidParameter(kw)
            return fn(*args, **kwargs)

        return inner

    return outer


def require_keys(*keys):
    """A function that returns a decorator. The decorator raises an Exception when a required key is missing."""

    def outer(fn):
        @wraps(fn)
        def inner(*args, **kwargs):
            for key in keys:
                if key not in kwargs:
                    raise MissingParameter(key)
            return fn(*args, **kwargs)

        return inner

    return outer


def login_required(fn):
    """Requires the session user to be logged in."""

    @wraps(fn)
    def inner(*args, **kwargs):
        if not session.get("is_authenticated"):
            return redirect(url_for("login", next=request.url))
        return fn(*args, **kwargs)

    return inner


def members_only(fn):
    """Requires the session user to be a member."""

    @wraps(fn)
    def inner(*args, **kwargs):
        if not session.get("is_authenticated"):
            return redirect(url_for("login", next=request.url))
        unix_name = session.get("unix_name")
        if not unix_name:
            return redirect(url_for("create_profile"))
        profile = connect.get_user_profile(unix_name)
        if profile:
            if not session.get("unix_id"):
                session["unix_id"] = profile["unix_id"]
            role = profile["role"]
            if role == "admin" or role == "active":
                return fn(*args, **kwargs)
        return render_template("request_membership.html", role=role)

    return inner


def _session_role():
    """Looks up the session user's current role, so a revoked admin loses access immediately."""
    unix_name = session.get("unix_name")
    if not unix_name:
        return "nonmember"
    profile = connect.get_user_profile(unix_name)
    return profile["role"] if profile else "nonmember"


def admins_only(fn):
    """Requires the session user to be an admin."""

    @wraps(fn)
    def inner(*args, **kwargs):
        if not session.get("is_authenticated"):
            return redirect(url_for("login", next=request.url))
        if _session_role() == "admin":
            return fn(*args, **kwargs)
        return render_template("404.html"), 404

    return inner


def service_enabled(key):
    """A function that returns a decorator. The decorator turns non-admins away from a service listed in DISABLED_SERVICES."""
    # Look the service up now so a mistyped key fails at import time, not on the first request.
    service = services.get(key)

    def outer(fn):
        @wraps(fn)
        def inner(*args, **kwargs):
            if (
                key in current_app.config["DISABLED_SERVICES"]
                and _session_role() != "admin"
            ):
                flash(f"{service.label} is temporarily unavailable.", "warning")
                return redirect(url_for("home"))
            return fn(*args, **kwargs)

        return inner

    return outer


def validate_notebook(fn):
    """Validates the form for creating a new Jupyter notebook."""

    @wraps(fn)
    def inner(*args, **kwargs):
        try:
            valid_chars = set(
                string.ascii_lowercase
                + string.ascii_uppercase
                + string.digits
                + "_"
                + "-"
                + "."
            )
            notebook_name = request.form["notebook-name"]
            image = request.form["image"]
            cpu_request = int(request.form["cpu"])
            memory_request = int(request.form["memory"])
            gpu_request = int(request.form["gpu"])
            gpu_product_request = request.form["gpu-product"]
            duration_request = int(request.form["duration"])
            if " " in notebook_name:
                raise InvalidFormError(
                    "The notebook name cannot have whitespace characters."
                )
            if len(notebook_name) > 30:
                raise InvalidFormError("The notebook name cannot exceed 30 characters.")
            if not set(notebook_name) <= valid_chars:
                raise InvalidFormError("Valid characters are [a-zA-Z0-9._-]")
            if not jupyterlab.notebook_name_available(notebook_name):
                raise InvalidFormError(f"The name {notebook_name} is already taken.")
            if image not in jupyterlab.supported_images():
                raise InvalidFormError(f"Docker image {image} is not supported.")
            if cpu_request < 1 or cpu_request > 16:
                msg = f"Requests must be between 1 and 16 CPUs. You requested {cpu_request}."
                raise InvalidFormError(msg)
            # TODO : Check group membership
            if memory_request < 0 or memory_request > 256:
                msg = f"Requests must be between 1 and 256 GB RAM. You requested {memory_request}."
                raise InvalidFormError(msg)
            if gpu_request < 0 or gpu_request > 7:
                msg = f"Requests must be between 0 and 7 GPUs. You requested {gpu_request}."
                raise InvalidFormError(msg)
            if duration_request < 1 or duration_request > jupyterlab.MAX_LIFETIME_HOURS:
                msg = f"Requests must be between 1 and {jupyterlab.MAX_LIFETIME_HOURS} hours. You requested {duration_request}."
                raise InvalidFormError(msg)
            # if not gpus:
            #    raise InvalidFormError('The GPU product is not supported.')
            if gpu_request:
                gpus = jupyterlab.get_gpu_availability(product=gpu_product_request)
                gpu_product = gpus[0]["product"]
                gpu_available = gpus[0]["available"]
                if gpu_available < gpu_request:
                    if gpu_available == 0:
                        raise InvalidFormError(
                            f"The {gpu_product} is currently not available"
                        )
                    if gpu_available == 1:
                        raise InvalidFormError(
                            f"The {gpu_product} has only 1 instance available."
                        )
                    if gpu_available > 1:
                        raise InvalidFormError(
                            f"The {gpu_product} has only {gpu_available} instances available."
                        )
                if cpu_request > gpus[0]["cpu_request_max"]:
                    raise InvalidFormError(
                        "The request of {} CPUs is more than maximum available({}) for the selelected GPU type".format(
                            cpu_request, gpus[0]["cpu_request_max"]
                        )
                    )
                if memory_request > gpus[0]["mem_request_max"]:
                    raise InvalidFormError(
                        "The request of {} GB Mem is more than maximum available({}) for the selelected GPU type".format(
                            memory_request, gpus[0]["mem_request_max"]
                        )
                    )
            return fn(*args, **kwargs)
        except InvalidFormError as err:
            flash(str(err), "warning")
            return redirect(url_for("configure_notebook"))

    return inner
