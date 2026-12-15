"""Google: one sign-in per inbox (installed-app OAuth on a loopback port),
then Gmail for sending and reading the threads it started, and Drive for
the resume folder.

Scopes, narrowest that work:
- gmail.send: send as you;
- gmail.readonly: read replies in the threads coldhunt started;
- drive.file (primary inbox only): only files and folders coldhunt creates.

Refresh tokens are kept in the system keychain (or, without one, in
data/tokens/ readable only by you). Nothing here ever sees your password.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from pathlib import Path

import httpx

from coldhunt import paths

logger = logging.getLogger("coldhunt.google")

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
DRIVE = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
SCOPE_SEND = "https://www.googleapis.com/auth/gmail.send"
SCOPE_READ = "https://www.googleapis.com/auth/gmail.readonly"
SCOPE_DRIVE = "https://www.googleapis.com/auth/drive.file"
KEYRING_SERVICE = "coldhunt"
LOOPBACK_PORT = 8767


class GoogleError(RuntimeError):
    pass


# ── token storage ──

def _token_file(address: str) -> Path:
    d = paths.data_dir() / "tokens"
    d.mkdir(mode=0o700, exist_ok=True)
    return d / (re.sub(r"[^a-z0-9@._-]", "_", address.lower()) + ".json")


def save_token(address: str, record: dict) -> None:
    raw = json.dumps(record)
    try:
        import keyring
        keyring.set_password(KEYRING_SERVICE, address.lower(), raw)
        return
    except Exception:
        pass
    path = _token_file(address)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(raw)


def load_token(address: str) -> dict | None:
    try:
        import keyring
        raw = keyring.get_password(KEYRING_SERVICE, address.lower())
        if raw:
            return json.loads(raw)
    except Exception:
        pass
    path = _token_file(address)
    return json.loads(path.read_text()) if path.exists() else None


def is_connected(address: str) -> bool:
    return bool(load_token(address))


# ── sign-in ──

def sign_in(address: str, keys, *, drive: bool, read_only: bool = False) -> bool:
    """Open the browser for Google's consent screen and store the refresh token.
    The account you pick must be ``address``. ``read_only``: only gmail.readonly,
    for an inbox coldhunt watches but never sends from."""
    import http.server
    import secrets
    import threading
    import urllib.parse
    import webbrowser

    if not (keys.google_client_id and keys.google_client_secret):
        print("  Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in .env (a Google Cloud OAuth client\n"
              "  of type Desktop app, with the Gmail API and Google Drive API enabled).")
        return False
    scopes = [SCOPE_READ, "email"] if read_only else \
        [SCOPE_SEND, SCOPE_READ, "email"] + ([SCOPE_DRIVE] if drive else [])
    state = secrets.token_urlsafe(16)
    redirect = f"http://localhost:{LOOPBACK_PORT}"
    url = AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": keys.google_client_id, "redirect_uri": redirect, "response_type": "code",
        "scope": " ".join(scopes), "access_type": "offline", "prompt": "consent", "state": state,
        "login_hint": address})
    got: dict = {}
    done = threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if q.get("state", [""])[0] != state:
                self.send_response(400)
                self.end_headers()
                return
            got["code"], got["error"] = q.get("code", [""])[0], q.get("error", [""])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<h3>coldhunt is connected. You can close this tab.</h3>")
            done.set()

        def log_message(self, *a):
            pass

    server = http.server.HTTPServer(("localhost", LOOPBACK_PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"\n  Sign in as {address} in your browser:\n  {url}\n")
    webbrowser.open(url)
    ok = done.wait(300)
    server.shutdown()
    if not ok or got.get("error") or not got.get("code"):
        print(f"  Sign-in didn't finish: {got.get('error') or 'timed out'}")
        return False
    r = httpx.post(TOKEN_URL, data={"client_id": keys.google_client_id,
                                    "client_secret": keys.google_client_secret, "code": got["code"],
                                    "grant_type": "authorization_code", "redirect_uri": redirect}, timeout=30)
    data = r.json() if r.status_code == 200 else {}
    if not data.get("refresh_token"):
        print(f"  Token exchange failed ({r.status_code}).")
        return False
    who = httpx.get("https://www.googleapis.com/oauth2/v3/userinfo",
                    headers={"Authorization": f"Bearer {data['access_token']}"}, timeout=30).json()
    if (who.get("email") or "").lower() != address.lower():
        print(f"  You signed in as {who.get('email')}, not {address}. Nothing was saved.")
        return False
    save_token(address, {"refresh_token": data["refresh_token"], "scope": data.get("scope", ""),
                         "obtained_at": int(time.time())})
    print(f"  ✓ {address} connected" + (" (read-only)" if read_only else " (with Drive)" if drive else ""))
    return True


# ── API access ──

class Account:
    def __init__(self, address: str, keys):
        self.address = address.lower()
        self.keys = keys
        self._token = ""
        self._expires = 0.0

    async def token(self) -> str:
        if self._token and time.time() < self._expires - 60:
            return self._token
        record = load_token(self.address)
        if not record:
            raise GoogleError(f"{self.address} isn't connected: run `coldhunt connect {self.address}`")
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(TOKEN_URL, data={"client_id": self.keys.google_client_id,
                                              "client_secret": self.keys.google_client_secret,
                                              "refresh_token": record["refresh_token"],
                                              "grant_type": "refresh_token"})
        if r.status_code != 200:
            raise GoogleError(f"{self.address}: token refresh failed ({r.status_code}); connect it again")
        data = r.json()
        self._token, self._expires = data["access_token"], time.time() + int(data.get("expires_in", 3600))
        return self._token

    async def request(self, method: str, url: str, **kw) -> httpx.Response:
        headers = {"Authorization": f"Bearer {await self.token()}", **kw.pop("headers", {})}
        async with httpx.AsyncClient(timeout=60) as c:
            return await c.request(method, url, headers=headers, **kw)


@dataclass
class Sent:
    gmail_id: str
    thread_id: str
    message_id: str


async def send(account: Account, *, to: str, subject: str, body: str, sender_name: str = "",
               thread_id: str = "", in_reply_to: str = "") -> Sent:
    """Send one plain-text email. With ``thread_id``/``in_reply_to`` it lands
    in the same Gmail thread as the email before it."""
    msg = EmailMessage()
    msg["From"] = formataddr((sender_name, account.address)) if sender_name else account.address
    msg["To"] = to
    msg["Subject"] = ("Re: " + subject) if in_reply_to and not subject.lower().startswith("re:") else subject
    message_id = make_msgid(domain=account.address.partition("@")[2] or None)
    msg["Message-ID"] = message_id
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = in_reply_to
    msg.set_content(body)
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    payload = {"raw": raw, **({"threadId": thread_id} if thread_id else {})}
    r = await account.request("POST", f"{GMAIL}/messages/send", json=payload)
    if r.status_code != 200:
        raise GoogleError(f"Gmail refused the email ({r.status_code}): {r.text[:200]}")
    data = r.json()
    return Sent(gmail_id=data.get("id", ""), thread_id=data.get("threadId", ""), message_id=message_id)


@dataclass
class Incoming:
    sender: str
    subject: str
    text: str
    headers: dict
    internal_ms: int


def _decode(part: dict) -> str:
    data = (part.get("body") or {}).get("data")
    if data:
        try:
            return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")
        except (ValueError, TypeError):
            return ""
    out = ""
    for sub in part.get("parts") or []:
        if sub.get("mimeType") == "text/plain" or sub.get("parts"):
            out += _decode(sub)
    return out


async def thread_replies(account: Account, thread_id: str) -> list[Incoming]:
    """Messages in one thread that weren't sent from this account."""
    r = await account.request("GET", f"{GMAIL}/threads/{thread_id}", params={"format": "full"})
    if r.status_code != 200:
        return []
    out = []
    for m in r.json().get("messages") or []:
        headers = {h["name"].lower(): h["value"] for h in (m.get("payload") or {}).get("headers", [])}
        sender = headers.get("from", "")
        if account.address in sender.lower() or "SENT" in (m.get("labelIds") or []):
            continue
        out.append(Incoming(sender=sender, subject=headers.get("subject", ""),
                            text=_decode(m.get("payload") or {}) or m.get("snippet", ""),
                            headers=headers, internal_ms=int(m.get("internalDate") or 0)))
    return out


# ── Drive ──

async def drive_folder(account: Account, name: str, store) -> str:
    known = await store.get_setting("drive_folder_id")
    if known:
        r = await account.request("GET", f"{DRIVE}/files/{known}", params={"fields": "id,trashed"})
        if r.status_code == 200 and not r.json().get("trashed"):
            return known
    r = await account.request("POST", f"{DRIVE}/files",
                              json={"name": name, "mimeType": "application/vnd.google-apps.folder"})
    if r.status_code not in (200, 201):
        raise GoogleError(f"couldn't create the Drive folder ({r.status_code})")
    folder = r.json()["id"]
    await store.set_setting("drive_folder_id", folder)
    return folder


async def upload_pdf(account: Account, path, *, name: str, folder: str, share: bool,
                     replace_id: str = "") -> tuple[str, str]:
    """Upload or replace one PDF. Returns (file_id, view link)."""
    data = Path(path).read_bytes()
    boundary = "coldhunt" + str(int(time.time() * 1000))
    meta = {"name": name, "mimeType": "application/pdf", **({} if replace_id else {"parents": [folder]})}
    body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{json.dumps(meta)}\r\n"
            f"--{boundary}\r\nContent-Type: application/pdf\r\n\r\n").encode() + data + f"\r\n--{boundary}--\r\n".encode()
    headers = {"Content-Type": f"multipart/related; boundary={boundary}"}
    params = {"uploadType": "multipart", "fields": "id,webViewLink"}
    if replace_id:
        r = await account.request("PATCH", f"{UPLOAD}/{replace_id}", params=params, headers=headers, content=body)
    else:
        r = await account.request("POST", UPLOAD, params=params, headers=headers, content=body)
    if r.status_code not in (200, 201):
        raise GoogleError(f"Drive upload failed ({r.status_code})")
    info = r.json()
    if share:
        p = await account.request("POST", f"{DRIVE}/files/{info['id']}/permissions",
                                  json={"role": "reader", "type": "anyone"})
        if p.status_code not in (200, 201):
            raise GoogleError(f"couldn't share the resume by link ({p.status_code})")
    return info["id"], info.get("webViewLink") or f"https://drive.google.com/file/d/{info['id']}/view"
