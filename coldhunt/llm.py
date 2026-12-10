"""Model calls. Two ways in:

- ``claude_cli``: your own Claude Code login (``claude -p``), no API key.
  Runs with no tools, so a prompt can only ever produce text.
- ``api``: the Anthropic API (``pip install 'coldhunt[api]'`` and
  ``ANTHROPIC_API_KEY``), Claude Opus 5.5 by default, with server-side
  fallback if a request is declined.

``auto`` picks the API when a key is set, else the CLI.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil

logger = logging.getLogger("coldhunt.llm")


class LLMUnavailable(RuntimeError):
    pass


def extract_json(text: str):
    """The first JSON object or array in a reply (fenced or not), or None."""
    if not text:
        return None
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.M)
    for opener, closer in (("{", "}"), ("[", "]")):
        start = text.find(opener)
        end = text.rfind(closer)
        if start != -1 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except json.JSONDecodeError:
                continue
    return None


class LLM:
    def __init__(self, cfg, keys):
        self.cfg = cfg
        self.keys = keys
        backend = cfg.backend
        if backend == "auto":
            backend = "api" if keys.anthropic else "claude_cli"
        self.backend = backend
        self.calls = 0

    async def text(self, prompt: str, *, system: str = "") -> str:
        self.calls += 1
        if self.backend == "api":
            return await self._api(prompt, system)
        return await self._cli(prompt, system)

    async def json(self, prompt: str, *, system: str = ""):
        reply = await self.text(prompt + "\n\nRespond with only the JSON, no prose and no code fence.",
                                system=system)
        data = extract_json(reply)
        if data is None and reply:
            logger.warning(f"model reply wasn't JSON: {reply[:160]!r}")
        return data

    async def _cli(self, prompt: str, system: str) -> str:
        exe = shutil.which("claude")
        if not exe:
            raise LLMUnavailable("the `claude` CLI isn't on PATH; install Claude Code or set ANTHROPIC_API_KEY")
        full = (system + "\n\n" + prompt) if system else prompt
        # --tools "" : no tools at all; the reply can only be text.
        argv = [exe, "-p", "--output-format", "text", "--tools", ""]
        if self.cfg.model:
            argv += ["--model", self.cfg.model]
        proc = await asyncio.create_subprocess_exec(
            *argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(proc.communicate(full.encode()), self.cfg.timeout_seconds)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            logger.warning("claude CLI timed out")
            return ""
        if proc.returncode != 0:
            why = (err.decode(errors="replace").strip() or out.decode(errors="replace").strip())[:200]
            logger.warning(f"claude CLI failed: {why or f'exit code {proc.returncode}'}")
            return ""
        return out.decode(errors="replace").strip()

    async def _api(self, prompt: str, system: str) -> str:
        try:
            import anthropic
        except ImportError as e:
            raise LLMUnavailable("pip install 'coldhunt[api]' to use the Anthropic API") from e
        client = anthropic.AsyncAnthropic(api_key=self.keys.anthropic or None)
        kwargs = dict(model=self.cfg.model, max_tokens=16000,
                      output_config={"effort": self.cfg.effort},
                      messages=[{"role": "user", "content": prompt}])
        if system:
            kwargs["system"] = system
        try:
            # Server-side fallback: a declined request is retried on a fallback model.
            response = await client.beta.messages.create(
                betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
        except anthropic.APIStatusError as e:
            logger.warning(f"Anthropic API error {e.status_code}: {str(e)[:200]}")
            return ""
        except anthropic.APIConnectionError:
            logger.warning("Anthropic API unreachable")
            return ""
        if response.stop_reason == "refusal":
            return ""
        return "".join(b.text for b in response.content if b.type == "text").strip()
