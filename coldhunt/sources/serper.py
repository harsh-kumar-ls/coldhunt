"""Google search through Serper, with a
per-run query budget so a run can't burn the free tier."""

from __future__ import annotations

import logging

logger = logging.getLogger("coldhunt.serper")


class SerperBudget:
    def __init__(self, limit: int):
        self.limit = limit
        self.used = 0

    def take(self) -> bool:
        if self.used >= self.limit:
            return False
        self.used += 1
        return True


async def news(query: str, api_key: str, budget: SerperBudget, *, tbs: str = "qdr:m", gl: str = "",
               page: int = 1) -> list[dict]:
    """Google News results as [{title, link, date, source}]: the same API, the news tab."""
    if not api_key or not budget.take():
        return []
    import httpx
    payload = {"q": query, "num": 10, "tbs": tbs, **({"gl": gl} if gl else {}), **({"page": page} if page > 1 else {})}
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.post("https://google.serper.dev/news",
                                  headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
                                  json=payload)
            r.raise_for_status()
            data = r.json()
    except Exception as e:
        logger.warning(f"Serper news failed: {type(e).__name__}")
        return []
    return [{"title": i.get("title") or "", "link": i["link"], "date": i.get("date") or "",
             "source": i.get("source") or ""} for i in data.get("news") or [] if i.get("link")]


async def search(query: str, api_key: str, budget: SerperBudget, *, num: int = 10,
                 tbs: str = "", gl: str = "", page: int = 1) -> list[dict]:
    """Organic results as [{title, link, snippet, date}]. [] without a key,
    out of budget, or on any error."""
    if not api_key or not budget.take():
        return []
    import httpx
    payload = {"q": query, "num": max(1, min(num, 10))}
    if tbs:
        payload["tbs"] = tbs          # e.g. "qdr:m" = past month
    if gl:
        payload["gl"] = gl            # country of the results, e.g. "in"
    if page > 1:
        payload["page"] = page
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.post("https://google.serper.dev/search",
                                  headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
                                  json=payload)
            r.raise_for_status()
            data = r.json()
    except Exception as e:
        logger.warning(f"Serper search failed: {type(e).__name__}")
        return []
    out = []
    for item in data.get("organic") or []:
        if item.get("link"):
            out.append({"title": item.get("title") or "", "link": item["link"],
                        "snippet": item.get("snippet") or "", "date": item.get("date") or ""})
    return out
