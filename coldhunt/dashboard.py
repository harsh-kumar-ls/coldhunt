"""A small local dashboard: the outbox to approve, edit or reject, ATS scores
and resume previews, and the pipeline.

Security: it listens on 127.0.0.1 only, refuses any Host header that isn't
localhost (DNS rebinding), and every /api call needs the token in
data/dashboard-token as ``Authorization: Bearer``. The page itself carries no
data; it takes the token once from the link's #fragment.
"""

from __future__ import annotations

import hmac
import os
import re
import secrets
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from coldhunt import paths
from coldhunt.config import load_config
from coldhunt.db import Store

_HOST = re.compile(r"^(localhost|127\.0\.0\.1)(:\d+)?$")


def token() -> str:
    path = paths.data_dir() / "dashboard-token"
    if not path.exists():
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(32))
    return path.read_text().strip()


def build_app(store: Store | None = None, tok: str | None = None) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    store = store or Store(paths.db_path())
    tok = tok or token()

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if not _HOST.match(request.headers.get("host", "")):
            return JSONResponse({"error": "bad host"}, status_code=400)
        origin = request.headers.get("origin")
        if origin and not re.match(r"^http://(localhost|127\.0\.0\.1)(:\d+)?$", origin):
            return JSONResponse({"error": "cross-origin"}, status_code=403)
        if request.url.path.startswith("/api/"):
            given = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
            if not given or not hmac.compare_digest(given, tok):
                return JSONResponse({"error": "sign in with the link `coldhunt dashboard` prints"}, status_code=401)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        return response

    @app.get("/", response_class=HTMLResponse)
    async def page():
        return (paths.PACKAGE_DIR / "web" / "index.html").read_text(encoding="utf-8")

    @app.get("/api/summary")
    async def summary():
        await store.init()
        contacts = await store.rows(
            "SELECT c.id, c.first_name, c.last_name, c.title, c.email, c.priority, c.unlocked, c.tier, c.state, "
            "c.angle, c.reply_kind, c.reply_snippet, r.company, r.title AS role, r.fit_score, r.jd_url, "
            "s.state AS resume_state, s.ats_score, s.drive_link, s.pdf_path != '' AS has_pdf "
            "FROM contacts c JOIN roles r ON r.id = c.role_id LEFT JOIN resumes s ON s.role_id = c.role_id "
            "ORDER BY c.updated_at DESC LIMIT 300")
        outbox = await store.rows(
            "SELECT o.*, c.first_name, c.domain FROM outbox o JOIN contacts c ON c.id = o.contact_id "
            "WHERE o.status IN ('pending_review', 'approved', 'failed') ORDER BY o.created_at")
        roles = await store.rows("SELECT id, company, domain, title, location, remote, fit_score, tier, state "
                                 "FROM roles WHERE state IN ('JD_QUALIFIED', 'NO_CONTACTS') "
                                 "ORDER BY fit_score DESC LIMIT 100")
        return {"counts": await store.counts(), "contacts": contacts, "outbox": outbox, "roles": roles,
                "events": await store.recent_events(40)}

    @app.post("/api/outbox/{oid}/{action}")
    async def outbox_action(oid: str, action: str, request: Request):
        if action == "approve":
            ok = await store.approve(oid)
        elif action == "reject":
            ok = await store.reject(oid)
        elif action == "edit":
            data = await request.json()
            ok = await store.edit(oid, str(data.get("subject", ""))[:200], str(data.get("body", ""))[:5000])
        else:
            raise HTTPException(404)
        return {"ok": ok}

    @app.get("/api/resume/{contact_id}/pdf")
    async def resume_pdf(contact_id: str):
        c = await store.get_contact(contact_id)
        r = await store.get_resume(c["role_id"]) if c else None
        if not r or not r.get("pdf_path"):
            raise HTTPException(404)
        pdf = Path(r["pdf_path"]).resolve()
        ws = load_config().resume.workspace
        root = (Path(ws).expanduser() / "cv").resolve() if ws else None
        if not root or root not in pdf.parents or pdf.suffix != ".pdf" or not pdf.is_file():
            raise HTTPException(404)
        return FileResponse(str(pdf), media_type="application/pdf")

    return app


def serve(port: int = 8765) -> int:
    import uvicorn
    print(f"\n  coldhunt dashboard: http://127.0.0.1:{port}/#token={token()}\n  (keep this link private)\n")
    uvicorn.run(build_app(), host="127.0.0.1", port=port, log_level="warning")
    return 0
