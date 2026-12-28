"""Build a distribution and use it once, as somebody who hosts it would (issue #608).

`erp build` writes the Compose file and the Dockerfiles; other jobs only look at
that text. This one builds the images, starts the stack with the settings that
the file asks for, and signs in, saves a customer, attaches a file, prints a
list, prints the customer in the company's color and gets a webhook. Everything
goes through the published ports, and the webhook goes to a receiver that only
the Compose network knows by name.

Usage: uv run python tools/ci/distribution_smoke.py [--keep]
  --keep leaves the stack and build/smoke for a look around.
Needs Docker with Compose v2, or podman with COMPOSE="podman compose". WEB_PORT,
API_PORT, RUSTFS_PORT, JUSTERP_COMPOSE_SUBNET and JUSTERP_WEB_ADDRESS keep it
apart from what else runs on the machine.
"""

from __future__ import annotations

import argparse
import base64
import http.cookiejar
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any, Final

ROOT: Final = Path(__file__).resolve().parents[2]
OUT: Final = ROOT / "build" / "smoke"
NAME: Final = "justerp-smoke"
EMAIL: Final = "admin@smoke.test"
#: How long a job of the worker may take: the first one also waits for its start.
JOB_SECONDS: Final = 180

# `crm` brings the standard modules, webhooks among them; printing has libraries
# of its own in the image.
MANIFEST: Final = f"""\
apiVersion: justerp/v1
kind: Distribution
name: {NAME}
version: 0.1.0
platform: ">=0.1,<0.2"
extends: crm
modules:
  - name: printing
    source: builtin
image:
  registry: local
  name: {NAME}
"""

RECEIVER: Final = """\
from http.server import BaseHTTPRequestHandler, HTTPServer
class Receiver(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(200 if self.headers["X-ERP-Signature"] else 400)
        self.send_header("Content-Length", "0")
        self.end_headers()
HTTPServer(("", 80), Receiver).serve_forever()
"""


class SmokeError(Exception):
    """A step did not work; the text says which, and never holds a secret."""


def _settings(web: str) -> dict[str, str]:
    """What the operator sets: the secrets, the web address and the webhook target."""
    key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
    return {
        "AUTH_SECRET": secrets.token_hex(32),
        "AUTH_INTERNAL_SECRET": secrets.token_hex(32),
        "S3_ACCESS_KEY": secrets.token_hex(8),
        "S3_SECRET_KEY": secrets.token_hex(32),
        "JUSTERP_WEBHOOK_SECRET_KEY": key,
        "JUSTERP_WEBHOOK_ALLOW_HTTP": "true",
        "JUSTERP_WEBHOOK_ALLOW_HOSTS": "receiver",
        "AUTH_PUBLIC_URL": web,
        "AUTH_WEB_URL": web,
        "JWT_ISS": f"{web}/auth",
    }


def write_files(web: str) -> None:
    """The manifest, the operator's settings and the receiver of the webhook."""
    shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir(parents=True)
    (OUT / "justerp.deploy.yaml").write_text(MANIFEST)
    env = OUT / ".env"
    env.touch(mode=0o600)
    env.write_text("".join(f"{name}={value}\n" for name, value in _settings(web).items()))
    receiver = {
        "image": f"local/{NAME}-backend:0.1.0",
        "entrypoint": ["python", "-c", RECEIVER],
        "user": "root",  # port 80
        "depends_on": ["api"],
    }
    # JSON is YAML, too.
    (OUT / "receiver.yml").write_text(json.dumps({"services": {"receiver": receiver}}))


def _command(*arguments: str) -> list[str]:
    return [
        *os.environ.get("COMPOSE", "docker compose").split(),
        *("-f", str(OUT / "docker-compose.yml"), "-f", str(OUT / "receiver.yml")),
        *arguments,
    ]


def _compose(*arguments: str, stdin: str | None = None, check: bool = True) -> None:
    subprocess.run(_command(*arguments), cwd=OUT, input=stdin, text=True, check=check)  # noqa: S603 -- fixed argv


def _log() -> str:
    """What the API and the worker wrote so far."""
    command = _command("logs", "--no-color", "api", "worker")
    ran = subprocess.run(  # noqa: S603 -- fixed argv
        command, cwd=OUT, text=True, check=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
    )
    return ran.stdout


def look_for_warnings(log: str) -> None:
    """Something that an image lacks may only be told in the log (issue #633)."""
    found = [
        line
        for line in log.splitlines()
        # The level is the start of the message, after the name of the container.
        if re.search(r"(^|\| )(WARNING|ERROR|CRITICAL):|Traceback", line)
        # The Compose file's own database password, which nobody outside can use.
        and not re.search(r"erp_core\.example_secrets: .* in use: DATABASE_URL\.", line)
    ]
    if found:
        raise SmokeError("\n".join(["the log has warnings:", *found]))


class Browser:
    """Requests as the web app sends them: with the session's cookies and its origin."""

    def __init__(self, web: str) -> None:
        self.web = web
        self._token: str | None = None
        cookies = urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        self._opener = urllib.request.build_opener(cookies)

    def send(
        self, what: str, method: str, url: str, body: bytes | None, headers: dict[str, str]
    ) -> tuple[bytes, Any]:
        """The answer and its headers; a :exc:`SmokeError` unless it is a 2xx."""
        request = urllib.request.Request(  # noqa: S310 -- our own stack
            url, method=method, data=body, headers={"Origin": self.web, **headers}
        )
        try:
            with self._opener.open(request, timeout=60) as answer:
                return answer.read(), answer.headers
        except urllib.error.HTTPError as exc:
            said = exc.read(500).decode(errors="replace")
            raise SmokeError(f"{what}: HTTP {exc.code} {said}") from exc
        except OSError as exc:
            raise SmokeError(f"{what}: no answer ({exc})") from exc

    def call(self, what: str, method: str, path: str, body: object = None) -> Any:
        """One JSON request to the app's own address."""
        headers = {"Content-Type": "application/json"}
        if self._token is not None:
            headers["Authorization"] = f"Bearer {self._token}"
        data = None if body is None else json.dumps(body).encode()
        answer, _ = self.send(what, method, self.web + path, data, headers)
        return json.loads(answer)

    def sign_in(self, password: str) -> None:
        """Start a session and use its access token from now on."""
        credentials = {"email": EMAIL, "password": password}
        self.call("signing in", "POST", "/auth/sign-in/email", credentials)
        self._token = self.call("getting an access token", "GET", "/auth/token")["token"]


def wait_for[T](what: str, look: Callable[[], T | None], seconds: float = JOB_SECONDS) -> T:
    """What ``look`` finds; it is asked again until it finds something."""
    end = time.monotonic() + seconds
    while (found := look()) is None:
        if time.monotonic() > end:
            raise SmokeError(f"{what}: not done after {seconds:g} seconds")
        time.sleep(1)
    return found


def attach_a_file(browser: Browser, customer: str) -> None:
    """Upload to the storage and read it back, both with the links a browser gets."""
    content = b"%PDF-1.4\n% a file of the smoke test\n%%EOF\n"
    base = "/api/v1/resource/crm.Customer"
    started = browser.call(
        "starting an upload",
        "POST",
        f"{base}/{customer}/attachments/uploads",
        {"filename": "note.pdf", "size": len(content), "content_type": "application/pdf"},
    )
    _, headers = browser.send(
        "uploading the file",
        "PUT",
        started["upload_url"],
        content,
        {"Content-Type": "application/pdf"},
    )
    if headers["Access-Control-Allow-Origin"] not in (browser.web, "*"):
        raise SmokeError("uploading the file: a browser may not, the storage allows other origins")
    browser.call("finishing the upload", "POST", f"{base}/attachments/{started['id']}/finalize", {})
    listed = browser.call("listing the files", "GET", f"{base}/{customer}/attachments")["items"]
    stored, _ = browser.send("downloading the file", "GET", listed[0]["download_url"], None, {})
    if stored != content:
        raise SmokeError("downloading the file: it is not the one that was uploaded")


def print_a_list(browser: Browser) -> None:
    """The worker makes the PDF and keeps it in the storage."""
    batch = browser.call(
        "printing", "POST", "/api/v1/m/printing/lists/render", {"entity": "crm.Customer"}
    )

    def finished() -> str | None:
        job = browser.call("printing", "GET", f"/api/v1/m/printing/batches/{batch['batch_id']}")
        if job["status"] == "failed":
            raise SmokeError(f"printing: {job['error']}")
        link: str | None = job["download_url"]
        return link

    pdf, _ = browser.send("opening the print", "GET", wait_for("printing", finished), None, {})
    if not pdf.startswith(b"%PDF-"):
        raise SmokeError("opening the print: it is no PDF")


def print_in_the_company_color(browser: Browser, customer: str) -> None:
    """Theme and print format of the company; both start from the built-in theme."""
    color = "#1d4f91"
    browser.call(
        "saving the theme",
        "PUT",
        "/api/v1/meta/theme",
        {
            "id": "smoke",
            "name": "Smoke",
            "extends": "justerp",
            "colors": {"primary": {"light": color}},
        },
    )
    template = "<p style='color: {{ theme.colors.primary }}'>{{ doc.customer_name }}</p>"
    form = browser.call(
        "creating a print format",
        "POST",
        "/api/v1/m/printing/formats",
        {"entity": "crm.Customer", "title": "Smoke", "template": template},
    )
    page = browser.call(
        "printing the customer",
        "POST",
        f"/api/v1/m/printing/formats/{form['id']}/html",
        {"entity": "crm.Customer", "document_id": customer},
    )["html"]
    if color not in page:
        raise SmokeError("printing the customer: the company's color is missing")


def wait_for_the_webhook(browser: Browser, subscription: str) -> None:
    """The receiver, which the server may call by its name, took the event."""

    def delivered() -> bool | None:
        path = f"/api/v1/webhooks/subscriptions/{subscription}/deliveries"
        for delivery in browser.call("reading the deliveries", "GET", path)["deliveries"]:
            if delivery["status"] == "succeeded":
                return True
            if delivery["last_error"]:
                raise SmokeError(f"sending the webhook: {delivery['last_error']}")
        return None

    wait_for("sending the webhook", delivered)


def use(browser: Browser, password: str) -> None:
    """The steps of a first day, in order."""
    browser.sign_in(password)
    subscription = browser.call(
        "creating a webhook",
        "POST",
        "/api/v1/webhooks/subscriptions",
        {
            "title": "Smoke",
            "target_url": "http://receiver/hook",
            "event_types": ["crm.Customer.created"],
        },
    )
    customer = browser.call(
        "saving a customer",
        "POST",
        "/api/v1/resource/crm.Customer",
        {"customer_name": "Smoke Test Ltd"},
    )
    attach_a_file(browser, customer["id"])
    print_a_list(browser)
    print_in_the_company_color(browser, customer["id"])
    wait_for_the_webhook(browser, subscription["id"])


def start(web: str, password: str) -> Browser:
    """Build the images, start the stack and create the first company."""
    write_files(web)
    build = ["erp", "build", "--manifest", str(OUT / "justerp.deploy.yaml")]
    build += ["--repo-root", str(ROOT), "--out", str(OUT)]
    subprocess.run(build, cwd=ROOT, check=True)  # noqa: S603 -- fixed argv
    # The names of the sidecar and the company's admin, as in the docs' first boot.
    _compose("up", "-d", "--build", "--wait", "--wait-timeout", "300")
    _compose(
        *("run", "--rm", "--no-deps", "-T", "--entrypoint", "erp"),
        *("-e", "AUTH_INTERNAL_URL=http://auth:8002", "-e", "AUTH_INTERNAL_SECRET"),
        *("migrate", "tenant", "create", "smoke", "--admin-email", EMAIL),
        *("--password-stdin", "--allow-remote"),
        stdin=password,
    )
    # The volume belongs to the user of the image, with every container engine.
    for service in ("api", "worker"):
        _compose("exec", "-T", service, "test", "-w", "/data/module-store")
    browser = Browser(web)

    def open_the_app() -> bytes | None:
        try:
            # nginx may still look for the services behind it.
            browser.call("reaching the sign-in service", "GET", "/auth/jwks")
            return browser.send("opening the web app", "GET", f"{web}/", None, {})[0]
        except SmokeError:
            return None

    if b"<div id=" not in wait_for("opening the web app", open_the_app, 60):
        raise SmokeError("opening the web app: the page is not the app")
    return browser


def main() -> int:
    """Run the test and remove what it started."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("--keep", action="store_true", help="leave the stack running")
    keep = parser.parse_args().keep
    web = f"http://127.0.0.1:{os.environ.get('WEB_PORT', '8080')}"
    password = secrets.token_hex(16)
    try:
        use(start(web, password), password)
        look_for_warnings(_log())
    except (SmokeError, subprocess.CalledProcessError) as exc:
        _compose("logs", "--no-color", "--tail", "100", check=False)
        print(f"distribution smoke test failed: {exc}", file=sys.stderr)
        return 1
    finally:
        if not keep:
            _compose("down", "--volumes", "--remove-orphans", check=False)
            shutil.rmtree(OUT, ignore_errors=True)
    print("distribution smoke test passed: files, prints and webhooks work")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
