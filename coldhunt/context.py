"""What every agent run gets: settings, keys, the database, the model, and
whether it's a dry run."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from coldhunt import paths
from coldhunt.config import Config, Keys, load_config, load_keys
from coldhunt.db import Store
from coldhunt.llm import LLM

logger = logging.getLogger("coldhunt")


@dataclass
class Ctx:
    cfg: Config
    keys: Keys
    store: Store
    llm: LLM
    dry_run: bool = False
    verbose: bool = True
    report: list[str] = field(default_factory=list)

    def say(self, line: str) -> None:
        self.report.append(line)
        logger.info(line)
        if self.verbose:
            print(("  [dry run] " if self.dry_run else "  ") + line, flush=True)


async def make_ctx(*, dry_run: bool = False, verbose: bool = True) -> Ctx:
    cfg = load_config()
    keys = load_keys()
    store = await Store(paths.db_path()).init()
    return Ctx(cfg=cfg, keys=keys, store=store, llm=LLM(cfg.llm, keys), dry_run=dry_run, verbose=verbose)
