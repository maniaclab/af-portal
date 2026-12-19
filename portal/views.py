"""
A module for all of the view functions.

The phrase "view function" gets its name from the Model-View-Template (MVT) design pattern.
A view function is a request handler that returns a view.

The view functions in this module are often preceded by an @app.route decorator.

The @app.route decorator maps a URL to a view function (request handler).
The @app.route decorator also gives the view function access to the request and response objects
in the decorator's namespace.

For more documentation on decorators and the @app.route decorator, see decorators.py
"""

import queue
import threading
from urllib.parse import urljoin, urlparse

import globus_sdk
from flask import flash, jsonify, redirect, render_template, request, session, url_for
from flask_qrcode import QRcode

from portal import (
    connect,
    decorators,
    downtime,
    email,
    jupyterlab,
    math,
    services,
    wrapped,
)
from portal.app import app, logger
from portal.errors import ConnectApiError

QRcode(app)

# Global job queue
my_job_queue = queue.Queue()


def worker():
    logger.info("[worker] Background worker started")
    while True:
        func, args = my_job_queue.get()
        try:
            logger.info("[worker] Running job: %s args=%s", func.__name__, args)
            func(*args)
            logger.info("[worker] Job finished: %s", func.__name__)
        except Exception:  # noqa: BLE001 -- deliberately broad: the background worker thread must keep running no matter which job function raises
            logger.exception("[worker] Job failed")
        finally:
            my_job_queue.task_done()


# Start worker thread once when Flask starts
threading.Thread(target=worker, daemon=True).start()


def send_membership_approval_email(approver, unix_name, group_name):
    logger.info("[email-job] Preparing email for %s", unix_name)

    profile = connect.get_user_profile(unix_name)
    logger.info("[email-job] Profile: %s", profile)

    subject = "Account approval"
    body = f"""
User {approver} approved a request from {unix_name} to join group {group_name}.

Unix name: {profile["unix_name"]}
Full name: {profile["name"]}
Email: {profile["email"]}
Institution: {profile["institution"]}
"""

    email.email_staff(subject, body)
    logger.info("[email-job] Email sent successfully!")


@app.context_processor
def inject_services():
    return {
        "services": services.SERVICES,
        "disabled_services": app.config["DISABLED_SERVICES"],
    }


@app.route("/")
def home():
    return render_template("home.html", downtimes=downtime.get_downtimes())


@app.route("/about")
def about():
    return render_template("about.html")


@app.route("/chat")
@decorators.login_required
@decorators.service_enabled("assistant")
def chat():
    unix_name = session.get("unix_name")
    return render_template("chat.html", unix_name=unix_name)


@app.route("/hardware")
def hardware():
    return render_template("hardware.html")


@app.route("/hardware/gpus")
def get_gpus():
    gpus = jupyterlab.get_gpu_availability()
    return jsonify(gpus=gpus)


@app.route("/signup")
def signup():
    return render_template("signup.html")


@app.route("/login")
def login():
    redirect_uri = url_for("login", _scheme="https", _external=True)
    logger.info("redirect_uri: " + redirect_uri)
    client = globus_sdk.ConfidentialAppAuthClient(
        app.config["CLIENT_ID"], app.config["CLIENT_SECRET"]
    )
    client.oauth2_start_flow(redirect_uri, refresh_tokens=True)
    if "code" not in request.args:
        auth_uri = client.oauth2_get_authorize_url()
        return redirect(auth_uri)
    else:
        code = request.args.get("code")
        tokens = client.oauth2_exchange_code_for_tokens(code)
        id_token = tokens.decode_id_token()
        session.update(
            tokens=tokens.by_resource_server,
            is_authenticated=True,
            name=id_token.get("name", ""),
            email=id_token.get("email", ""),
            institution=id_token.get("organization", ""),
            globus_id=id_token.get("sub", ""),
            last_authentication=id_token.get("last_authentication", -1),
        )
        username = connect.get_username(session["globus_id"])
        if username:
            profile = connect.get_user_profile(username)
            if profile:
                session["unix_name"] = profile["unix_name"]
                session["unix_id"] = profile["unix_id"]
                session["role"] = profile["role"]
            else:
                session["role"] = "nonmember"
            return redirect(url_for("home"))
        # Username not found, so try to create a new profile
        else:
            return redirect(url_for("create_profile"))


@app.route("/logout")
@decorators.login_required
def logout():
    client = globus_sdk.ConfidentialAppAuthClient(
        app.config["CLIENT_ID"], app.config["CLIENT_SECRET"]
    )
    for token in (
        token_info["access_token"] for token_info in session["tokens"].values()
    ):
        client.oauth2_revoke_token(token)
    session.clear()
    return redirect(url_for("home"))


def is_safe_redirect_url(target):
    host_url = urlparse(request.host_url)
    redirect_url = urlparse(urljoin(request.host_url, target))
    return (
        redirect_url.scheme in ("http", "https")
        and host_url.netloc == redirect_url.netloc
    )


def get_safe_redirect():
    url = request.args.get("next")
    if url and is_safe_redirect_url(url):
        return url
    url = request.referrer
    if url and is_safe_redirect_url(url):
        return url
    return "/"


@app.route("/profile")
@decorators.login_required
def profile():
    unix_name = session.get("unix_name")
    if unix_name:
        profile = connect.get_user_profile(unix_name)
        # The auth string should never get used if the totp_secret key doesn't exist anyhow.
        try:
            issuer = "CI Connect"
            authenticator_string = (
                "otpauth://totp/"
                + unix_name
                + "?secret="
                + profile["totp_secret"]
                + "&issuer="
                + issuer
            )
        except KeyError as e:
            print("Could not create an authenticator string: ", e)
            authenticator_string = None
        return render_template(
            "profile.html", profile=profile, authenticator_string=authenticator_string
        )
    else:
        return redirect(url_for("create_profile"))


@app.route("/profile/create", methods=["GET", "POST"])
@decorators.login_required
def create_profile():
    try:
        if request.method == "GET":
            return render_template("create_profile.html")
        if request.method == "POST":
            profile = {
                "globus_id": session["globus_id"],
                "unix_name": request.form["unix_name"].strip(),
                "name": request.form["name"].strip(),
                "email": request.form["email"].strip(),
                "phone": request.form["phone"].strip(),
                "institution": request.form["institution"].strip(),
                "public_key": request.form["public_key"].strip(),
            }
            connect.create_user_profile(**profile)
            connect.update_user_role(profile["unix_name"], "root.atlas-af", "pending")
            session.update(
                unix_name=profile["unix_name"],
                name=profile["name"],
                phone=profile["phone"],
                email=profile["email"],
                institution=profile["institution"],
            )
            flash("Successfully created profile", "success")
            return redirect(url_for("profile"))
    except ConnectApiError as err:
        flash(str(err), "warning")
        return redirect(url_for("create_profile"))


@app.route("/profile/edit", methods=["GET", "POST"])
@decorators.login_required
def edit_profile():
    unix_name = session["unix_name"]
    try:
        if request.method == "GET":
            profile = connect.get_user_profile(unix_name)
            return render_template("edit_profile.html", profile=profile)
        if request.method == "POST":
            profile = {
                "name": request.form["name"].strip(),
                "email": request.form["email"].strip(),
                "phone": request.form["phone"].strip(),
                "institution": request.form["institution"].strip(),
                "public_key": request.form["public_key"].strip(),
            }
            if request.form.get("totpsecret") is not None:
                profile["create_totp_secret"] = True
            connect.update_user_profile(unix_name, **profile)
            flash("Successfully updated profile", "success")
            return redirect(url_for("profile"))
    except ConnectApiError as err:
        flash(str(err), "warning")
        return redirect(url_for("edit_profile"))


@app.route("/profile/groups")
@decorators.login_required
def user_groups():
    return render_template("user_groups.html")


@app.route("/profile/get_user_groups")
@decorators.login_required
def get_user_groups():
    unix_name = session["unix_name"]
    groups = connect.get_user_groups(unix_name, pattern="root.atlas-af")
    return jsonify(groups=groups)


@app.route("/profile/request_membership/<unix_name>")
@decorators.login_required
def request_membership(unix_name):
    try:
        connect.update_user_role(unix_name, "root.atlas-af", "pending")
        flash("Requested membership in the ATLAS Analysis Facility group", "success")
        return redirect(url_for("profile"))
    except ConnectApiError as err:
        flash(str(err), "warning")
        return redirect(url_for("profile"))


@app.route("/aup")
def aup():
    return render_template("aup.html")


@app.route("/jupyterlab")
@decorators.members_only
@decorators.service_enabled("jupyterlab")
def open_jupyterlab():
    return render_template("jupyterlab.html", base_url=url_for("open_jupyterlab"))


@app.route("/jupyterlab/get_notebooks")
@decorators.members_only
@decorators.service_enabled("jupyterlab")
def get_notebooks():
    username = session["unix_name"]
    notebooks = jupyterlab.get_notebooks(owner=username, url=True)
    return jsonify(notebooks=notebooks)


@app.route("/jupyterlab/configure")
@decorators.members_only
@decorators.service_enabled("jupyterlab")
def configure_notebook():
    username = session["unix_name"]
    notebook_name = jupyterlab.generate_notebook_name(username)
    groups = connect.get_user_roles(username)
    max_mem = 256 if "root.atlas-af.bigmem" in groups else 32
    return render_template(
        "jupyterlab_form.html",
        max_mem=max_mem,
        notebook_name=notebook_name,
        cpu_images=jupyterlab.supported_cpu_images(),
        gpu_images=jupyterlab.supported_gpu_images(),
    )


@app.route("/jupyterlab/deploy", methods=["POST"])
@decorators.members_only
@decorators.service_enabled("jupyterlab")
@decorators.validate_notebook
def deploy_notebook():
    settings = {
        "notebook_name": request.form["notebook-name"].strip(),
        "notebook_id": request.form["notebook-name"].strip().lower(),
        "image": request.form["image"],
        "owner": session.get("unix_name"),
        "owner_uid": session.get("unix_id"),
        "globus_id": session.get("globus_id"),
        "cpu_request": int(request.form["cpu"]),
        "cpu_limit": int(request.form["cpu"]) * 2,
        "memory_request": "{}Gi".format(int(request.form["memory"])),
        "memory_limit": "{}Gi".format(int(request.form["memory"]) * 2),
        "gpu_request": int(request.form["gpu"]),
        "gpu_limit": int(request.form["gpu"]),
        "gpu_product": request.form["gpu-product"],
        "hours_remaining": int(request.form["duration"]),
    }
    jupyterlab.deploy_notebook(**settings)
    return redirect(url_for("open_jupyterlab"))


@app.route("/jupyterlab/remove/<notebook>")
@decorators.members_only
@decorators.service_enabled("jupyterlab")
def remove_notebook(notebook):
    pod = jupyterlab.get_pod(notebook)
    if (
        pod
        and pod.metadata.labels["owner"] == session["unix_name"]
        and jupyterlab.remove_notebook(notebook)
    ):
        return jsonify(success=True, message=f"Notebook {notebook} was deleted.")
    return jsonify(success=False, message=f"Unable to delete notebook {notebook}")


@app.route("/monitoring/login_nodes")
@decorators.members_only
def login_nodes():
    return render_template("login_nodes.html")


@app.route("/monitoring/notebooks")
@decorators.members_only
def notebooks_user():
    username = session["unix_name"]
    notebooks = jupyterlab.get_notebooks(username)
    return render_template("notebooks_user.html", notebooks=notebooks)


@app.route("/monitoring/job_queue")
@decorators.members_only
def job_queue():
    return render_template("job_queue.html")


@app.route("/monitoring/htcondor_usage")
@decorators.members_only
def htcondor_usage():
    return render_template("htcondor_usage.html")


def _render_wrapped(unix_name, preview_of=None):
    """Render one user's year-in-review from the precomputed JSON.

    The file is built offline (see wrapped2026/DESIGN.md). Only the requested
    user's record and the facility totals reach the template.
    """
    path = app.config.get("WRAPPED_2026_JSON", "wrapped2026/data/wrapped2026.json")
    try:
        data = wrapped.load(path)
    except (OSError, ValueError):
        logger.exception("Could not load AF Wrapped data from %s", path)
        return render_template("404.html"), 404
    me = data["users"].get(unix_name)
    if me is None:
        return render_template("404.html"), 404
    return render_template(
        "wrapped2026.html",
        cards=wrapped.build_cards(me, data["facility"], data["_meta"]),
        year=data["_meta"]["year"],
        preview_of=preview_of,
    )


@app.route("/wrapped2026")
@decorators.members_only
@decorators.service_enabled("wrapped2026")
def wrapped2026():
    # The user comes from the session only, never from the URL.
    return _render_wrapped(session["unix_name"])


@app.route("/admin/wrapped2026/<unix_name>")
@decorators.admins_only
def wrapped2026_preview(unix_name):
    return _render_wrapped(unix_name, preview_of=unix_name)


@app.route("/admin/notebooks")
@decorators.admins_only
def notebooks_admin():
    return render_template("notebooks_admin.html")


@app.route("/admin/list_notebooks")
@decorators.admins_only
def list_notebooks():
    notebooks = jupyterlab.list_notebooks()
    return jsonify(notebooks=notebooks)


@app.route("/admin/get_notebook/<notebook_name>")
@decorators.admins_only
def get_notebook(notebook_name):
    notebook = jupyterlab.get_notebook(name=notebook_name, log=True)
    return jsonify(notebook=notebook)


@app.route("/admin/users")
@decorators.admins_only
def user_info():
    return render_template("users.html")


@app.route("/admin/get_user_spreadsheet")
@decorators.admins_only
def get_user_spreadsheet():
    users = connect.get_user_profiles("root.atlas-af", date_format="%m/%d/%Y")
    return jsonify(
        [
            {
                "unix_name": user["unix_name"],
                "name": user["name"],
                "email": user["email"],
                "join_date": user["join_date"],
                "institution": user["institution"],
            }
            for user in users
        ]
    )


@app.route("/admin/update_user_institution", methods=["POST"])
@decorators.admins_only
def update_user_institution():
    username = request.form["username"]
    institution = request.form["institution"]
    connect.update_user_profile(username, institution=institution)
    return jsonify(success=True)


@app.route("/admin/plot_users_over_time")
@decorators.admins_only
def plot_users_over_time():
    data = math.plot_users_over_time()
    return render_template("plot_users_over_time.html", base64_encoded_image=data)


@app.route("/admin/groups/<group_name>")
@decorators.admins_only
def groups(group_name):
    group = connect.get_group_info(group_name)
    return render_template(
        "groups.html",
        group=group,
        base_url=url_for("home", _external=True).replace("http:", "https:"),
    )


@app.route("/admin/get_members/<group_name>")
@decorators.admins_only
def get_members(group_name):
    profiles = connect.get_user_profiles(group_name)
    members = list(
        filter(lambda profile: profile["role"] in ("active", "admin"), profiles)
    )
    return jsonify(members=members)


@app.route("/admin/get_member_requests/<group_name>")
@decorators.admins_only
def get_member_requests(group_name):
    profiles = connect.get_user_profiles(group_name)
    member_requests = list(
        filter(lambda profile: profile["role"] == "pending", profiles)
    )
    return jsonify(member_requests=member_requests)


@app.route("/admin/get_subgroups/<group_name>")
@decorators.admins_only
def get_subgroups(group_name):
    subgroups = connect.get_subgroups(group_name)
    return jsonify(subgroups=subgroups)


@app.route("/admin/get_potential_members/<group_name>")
@decorators.admins_only
def get_potential_members(group_name):
    users = connect.get_user_profiles("root")
    potential_members = list(
        filter(lambda user: user["role"] in ("nonmember", "pending"), users)
    )
    return jsonify(potential_members=potential_members)


@app.route("/admin/email/<group_name>", methods=["POST"])
@decorators.admins_only
def send_email(group_name):
    sender = "noreply@af.uchicago.edu"
    recipients = email.get_email_list(group_name)
    subject = request.form["subject"]
    body = request.form["body"]
    if email.email_users(sender, recipients, subject, body):
        return jsonify(success=True, message=f"Sent email to group {group_name}")
    return jsonify(success=False, message=f"Unable to send email to group {group_name}")


@app.route("/admin/add_group_member/<group_name>/<unix_name>")
@decorators.admins_only
def add_group_member(unix_name, group_name):
    connect.update_user_role(unix_name, group_name, "active")
    return jsonify(success=True)


@app.route("/admin/remove_group_member/<group_name>/<unix_name>")
@decorators.admins_only
def remove_group_member(unix_name, group_name):
    connect.remove_user_from_group(unix_name, group_name)
    return jsonify(success=True)


@app.route("/admin/approve_membership_request/<group_name>/<unix_name>")
@decorators.admins_only
def approve_membership_request(unix_name, group_name):
    approver = session["unix_name"]

    connect.update_user_role(unix_name, group_name, "active")
    logger.info("[approve] Updated role for %s in %s", unix_name, group_name)

    # Add job to queue
    my_job_queue.put(
        (send_membership_approval_email, (approver, unix_name, group_name))
    )
    logger.info("[approve] Queued email job for %s", unix_name)

    return jsonify(success=True)


@app.route("/admin/deny_membership_request/<group_name>/<unix_name>")
@decorators.admins_only
def deny_membership_request(unix_name, group_name):
    connect.remove_user_from_group(unix_name, group_name)
    return jsonify(success=True)


@app.route("/admin/edit_group/<group_name>", methods=["GET", "POST"])
@decorators.admins_only
def edit_group(group_name):
    group = connect.get_group_info(group_name)
    if request.method == "GET":
        return render_template("edit_group.html", group=group)
    elif request.method == "POST":
        try:
            settings = {
                "display_name": request.form["display-name"].strip(),
                "email": request.form["email"].strip(),
                "phone": request.form["phone"].strip(),
                "description": request.form["description"].strip(),
            }
            connect.update_group_info(group_name, **settings)
            flash(f"Updated group {group_name} successfully", "success")
            return redirect(url_for("groups", group_name=group_name))
        except ConnectApiError as err:
            flash(str(err), "warning")
            return redirect(url_for("edit_group", group_name=group_name))


@app.route("/admin/create_subgroup/<group_name>", methods=["GET", "POST"])
@decorators.admins_only
def create_subgroup(group_name):
    if request.method == "GET":
        group = connect.get_group_info(group_name)
        return render_template("create_subgroup.html", group=group)
    elif request.method == "POST":
        settings = {
            "name": request.form["short-name"],
            "display_name": request.form["display-name"],
            "purpose": request.form["purpose"],
            "email": request.form["email"],
            "phone": request.form["phone"],
            "description": request.form["description"],
        }
        connect.create_subgroup(group_name, **settings)
        flash("Created subgroup {}".format(settings["name"]), "success")
        return redirect(url_for("groups", group_name=group_name))


@app.route("/admin/remove_group/<group_name>")
@decorators.admins_only
def remove_group(group_name):
    connect.remove_group(group_name)
    flash(f"Removed group {group_name}", "success")
    return redirect(url_for("groups", group_name="root.atlas-af"))


@app.errorhandler(404)
def not_found(e):
    return render_template("404.html")


@app.errorhandler(500)
def internal_server_error(e):
    return render_template("500.html")


@app.after_request
def add_cache_control(response):
    response.cache_control.max_age = 0
    return response


@app.before_request
def start_notebook_maintenance():
    jupyterlab.start_notebook_maintenance()
