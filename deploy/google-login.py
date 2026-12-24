#!/usr/bin/env python3
"""Sign in to Google once and save the login for subwire in .env, next to this file.

    python3 google-login.py ~/.config/google/client.json

client.json: Google Cloud Console > Google Auth Platform > Clients > Desktop app.
Access is read-only: Search Console, Analytics, AdSense and Chrome Web Store. No packages needed.
To revoke it: https://myaccount.google.com/connections
"""

import base64
import hashlib
import http.server
import json
import os
import secrets
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

SCOPES = [
    "https://www.googleapis.com/auth/webmasters.readonly",
    "https://www.googleapis.com/auth/analytics.readonly",
    "https://www.googleapis.com/auth/adsense.readonly",
    "https://www.googleapis.com/auth/chromewebstore.readonly",
]
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
ENV = Path(__file__).resolve().parent / ".env"


def trusted() -> ssl.SSLContext:
    """Python from python.org for macOS comes without root certificates: use the system's."""
    context = ssl.create_default_context()
    system = Path("/etc/ssl/cert.pem")
    if not context.cert_store_stats()["x509_ca"] and system.exists():
        context.load_verify_locations(system)
    return context


def save(values: dict[str, str]) -> None:
    """Replace these names in .env, keep every other line."""
    old = ENV.read_text().splitlines() if ENV.exists() else []
    lines = [line for line in old if line.split("=", 1)[0].strip() not in values]
    lines += [f"{name}={value}" for name, value in values.items()]
    tmp = ENV.with_name(".env.new")
    tmp.unlink(missing_ok=True)
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
        out.write("\n".join(lines) + "\n")
    os.replace(tmp, ENV)


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    app = json.loads(Path(sys.argv[1]).expanduser().read_text()).get("installed")
    if not app:
        sys.exit('This is not a client of type "Desktop app".')

    tls = trusted()
    try:  # find connection problems before the user signs in
        urllib.request.urlopen(TOKEN_URL, b"", timeout=30, context=tls)
    except urllib.error.HTTPError:
        pass  # an empty request is refused, so Google can be reached
    except urllib.error.URLError as exc:
        sys.exit(f"Could not reach Google: {exc.reason}")

    state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    answer: dict[str, str] = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.path).query))
            ok = secrets.compare_digest(query.get("state", "").encode(), state.encode())
            if ok:
                answer.update(query)
            self.send_response(200 if ok else 404)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Done. You can close this tab and go back to the terminal." if ok else b"")

        def log_message(self, *args: object) -> None:
            pass  # the address contains the sign-in code

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    redirect = f"http://127.0.0.1:{server.server_port}"
    url = AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": app["client_id"], "redirect_uri": redirect, "response_type": "code",
        "scope": " ".join(SCOPES), "state": state, "access_type": "offline", "prompt": "consent",
        "code_challenge": challenge, "code_challenge_method": "S256",
    })
    print("Opening the Google sign-in page. If nothing opens, use this address:\n\n" + url + "\n")
    webbrowser.open(url)
    while not answer:
        server.handle_request()
    if "code" not in answer:
        sys.exit(f"Google answered: {answer.get('error', 'no code')}")

    form = urllib.parse.urlencode({
        "client_id": app["client_id"], "client_secret": app["client_secret"], "code": answer["code"],
        "code_verifier": verifier, "grant_type": "authorization_code", "redirect_uri": redirect,
    }).encode()
    try:
        with urllib.request.urlopen(TOKEN_URL, form, timeout=30, context=tls) as resp:
            token = json.load(resp)
    except urllib.error.HTTPError as exc:
        sys.exit(f"Google refused the login: {exc.code} {json.load(exc).get('error', '')}")
    except urllib.error.URLError as exc:
        sys.exit(f"Could not reach Google: {exc.reason}")

    missing = [s.rsplit("/", 1)[1] for s in SCOPES if s not in token.get("scope", "").split()]
    if missing:
        sys.exit(f"Not saved, these boxes were not ticked: {', '.join(missing)}. Run it again and tick all.")
    save({
        "GOOGLE_CLIENT_ID": app["client_id"],
        "GOOGLE_CLIENT_SECRET": app["client_secret"],
        "GOOGLE_REFRESH_TOKEN": token["refresh_token"],
    })
    print(f"Saved in {ENV}. Restart subwire to use it.")


if __name__ == "__main__":
    main()
