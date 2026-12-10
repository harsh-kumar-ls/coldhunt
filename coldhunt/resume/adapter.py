"""The seam to your own resume tool.

``claude_code`` (default) runs a slash command (``/tailor-cv``, see
examples/tailor-cv.md) headlessly in your resume workspace. It writes
``cv/<stem>.tex`` from your own profile files; coldhunt then compiles it with
pdflatex. The session gets read access plus write access to those CV files
only, because the JD it reads is scraped text.

``command`` runs any tool you have: an argv template with ``{request}``
(the request JSON) and ``{out}`` (the cv folder); it must write ``{out}/<stem>.pdf``.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

REQUEST_DIR = "cv/coldhunt_requests"
ALLOWED_TOOLS = [
    "Read", "Glob", "Grep",
    # An Edit rule covers the Write tool too (a Write rule alone can create a
    # file but not overwrite it, so a 2-page draft could never be trimmed).
    "Edit(cv/main_ch_*)",
    "Bash(cd cv && pdflatex:*)", "Bash(pdflatex:*)",
    "Bash(python3 tools/verify_pdf.py cv/build/main_ch_:*)",
]


def allowed_tools(ws: Path) -> list[str]:
    """ALLOWED_TOOLS plus the same rules by absolute path: a session that writes
    /abs/workspace/cv/main_ch_x.tex isn't covered by the relative rule."""
    root = str(Path(ws).expanduser().resolve())
    return ALLOWED_TOOLS + [f"Edit(/{root}/cv/main_ch_*)", f"Bash(cd {root}/cv && pdflatex:*)",
                            f"Bash(python3 tools/verify_pdf.py {root}/cv/build/main_ch_:*)"]


@dataclass
class Tailored:
    ok: bool
    pdf_path: str = ""
    tex_path: str = ""
    error: str = ""
    log_tail: str = ""


def slug(*parts: str) -> str:
    s = "_".join(re.sub(r"[^a-z0-9]+", "_", p.lower()).strip("_") for p in parts if p)
    return re.sub(r"_+", "_", s)[:60].strip("_") or "role"


async def _run(argv: list[str], cwd: Path, timeout_s: float) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(*argv, cwd=str(cwd), stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.STDOUT)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return -1, "timed out"
    return proc.returncode or 0, (out or b"").decode("utf-8", "replace")


def unwrap_json_output(raw: str) -> tuple[str, list[str]]:
    """``claude -p --output-format json`` → (the reply text, short descriptions of denied tool calls).
    Not JSON (an old CLI, an error): the raw text and no denials."""
    for line in reversed((raw or "").splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict) and "result" in data:
                denied = []
                for d in data.get("permission_denials") or []:
                    if isinstance(d, dict):
                        args = d.get("tool_input") or {}
                        what = args.get("file_path") or args.get("command") or ""
                        denied.append(f"{d.get('tool_name', '?')}({str(what)[:120]})")
                return str(data.get("result") or ""), denied
    return raw or "", []


def _result_line(output: str) -> dict | None:
    for line in reversed(output.splitlines()):
        line = line.strip().strip("`")
        if line.startswith("COLDHUNT_RESULT"):
            try:
                return json.loads(line[len("COLDHUNT_RESULT"):].strip())
            except json.JSONDecodeError:
                return None
    return None


async def compile_tex(cv: Path, stem: str) -> tuple[bool, str]:
    exe = shutil.which("pdflatex")
    if not exe:
        return False, "pdflatex isn't on PATH"
    (cv / "build").mkdir(exist_ok=True)
    target = cv / f"{stem}.pdf"
    target.unlink(missing_ok=True)
    _, out = await _run([exe, "-interaction=nonstopmode", "-output-directory=build", f"{stem}.tex"], cv, 180)
    built = cv / "build" / f"{stem}.pdf"
    if not built.exists():
        return False, out[-600:]
    built.replace(target)
    return True, ""


async def tailor(settings, *, stem: str, role: dict, parsed_jd: dict, feedback: list[str],
                 attempt: int) -> Tailored:
    ws = Path(settings.workspace).expanduser()
    cv = ws / "cv"
    if not settings.workspace or not cv.is_dir():
        return Tailored(False, error=f"resume.workspace must be a folder with a cv/ inside (got {settings.workspace!r})")
    (ws / REQUEST_DIR).mkdir(parents=True, exist_ok=True)
    (cv / "build").mkdir(exist_ok=True)
    request = ws / REQUEST_DIR / f"{stem}.json"
    request.write_text(json.dumps({
        "company": role["company"], "role": role["title"], "jd_url": role["jd_url"],
        "jd_text": role["jd_text"][:12000],
        "parsed_jd": {k: v for k, v in parsed_jd.items() if not k.startswith("_")},
        "output_stem": stem, "attempt": attempt, "feedback": feedback}, indent=2, ensure_ascii=False),
        encoding="utf-8")
    tex, pdf = cv / f"{stem}.tex", cv / f"{stem}.pdf"
    started = time.time()
    if settings.adapter == "command":
        if not settings.command:
            return Tailored(False, error="resume.adapter is 'command' but resume.command is empty")
        argv = [a.replace("{request}", str(request)).replace("{out}", str(cv)) for a in settings.command]
        code, out = await _run(argv, ws, settings.timeout_minutes * 60)
        if pdf.exists() and pdf.stat().st_mtime >= started - 1:
            return Tailored(True, pdf_path=str(pdf), tex_path=str(tex) if tex.exists() else "", log_tail=out[-800:])
        return Tailored(False, error=f"the command wrote no new {pdf.name} (exit {code})", log_tail=out[-800:])

    exe = shutil.which("claude")
    if not exe:
        return Tailored(False, error="the claude CLI isn't on PATH")
    argv = [exe, "-p", f"{settings.claude_slash_command} {request.relative_to(ws)}",
            "--permission-mode", "default", "--output-format", "json", "--allowedTools", *allowed_tools(ws)]
    code, raw = await _run(argv, ws, settings.timeout_minutes * 60)
    out, denied = unwrap_json_output(raw)
    why_denied = f" [denied: {'; '.join(denied[:4])}]" if denied else ""
    result = _result_line(out)
    if result and result.get("status") == "failed":
        return Tailored(False, error=(str(result.get("reason") or "tailoring failed") + why_denied)[:500],
                        log_tail=out[-800:])
    if not tex.exists() or tex.stat().st_mtime < started - 1:
        return Tailored(False, error=f"no new {tex.name} (exit {code}){why_denied}"[:500], log_tail=out[-800:])
    ok, log = await compile_tex(cv, stem)
    if not ok:
        return Tailored(False, error=f"pdflatex failed: {log[-200:]}", tex_path=str(tex))
    return Tailored(True, pdf_path=str(pdf), tex_path=str(tex), log_tail=out[-800:])


def profile_corpus(settings) -> str:
    ws = Path(settings.workspace).expanduser()
    return "\n".join((ws / rel).read_text(encoding="utf-8", errors="replace")
                     for rel in settings.master_profile_files if (ws / rel).is_file())
