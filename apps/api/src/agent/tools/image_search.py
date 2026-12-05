"""
Image Search Tool — Fetches verified image URLs for places, landmarks,
hotels, and dishes using Tavily (primary) and DuckDuckGo Images (fallback).
Supports batching multiple queries in one step for fast, parallel execution.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List

import httpx
from duckduckgo_search import DDGS
from pydantic import BaseModel, Field

from src.config import get_settings
from .base import BaseTool

logger = logging.getLogger(__name__)

_BLOCKED_DOMAINS = (
    "shutterstock.com",
    "gettyimages.com",
    "istockphoto.com",
    "alamy.com",
    "depositphotos.com",
    "123rf.com",
    "dreamstime.com",
)


def _is_clean_image_url(url: str) -> bool:
    """Filter out non-HTTPS, empty, or watermarked stock-photo URLs."""
    if not url or not isinstance(url, str):
        return False
    lower = url.lower().strip()
    if not lower.startswith("https://"):
        return False
    if any(domain in lower for domain in _BLOCKED_DOMAINS):
        return False
    return True


class ImageSearchInput(BaseModel):
    queries: List[str] = Field(
        ...,
        description=(
            "List of 1 to 5 concise descriptive queries for places, landmarks, "
            "neighborhoods, or dishes (e.g. ['Busan Haeundae Beach', 'Busan Gamcheon Culture Village'])."
        ),
    )
    max_results_per_query: int = Field(
        2,
        ge=1,
        le=5,
        description="Maximum number of image URLs to return per query.",
    )


class ImageSearchTool(BaseTool):
    name = "image_search"
    description = (
        "Fetch real, verified image URLs for any city, landmark, neighborhood, "
        "hotel, or local dish. Accepts a list of 1-5 queries and returns "
        "matching image URLs and captions so they can be embedded inline in Markdown."
    )
    input_schema = ImageSearchInput

    async def execute(
        self,
        queries: List[str],
        max_results_per_query: int = 2,
    ) -> Dict[str, List[Dict[str, str]]]:
        clean_queries = [q.strip() for q in queries if q and q.strip()][:5]
        if not clean_queries:
            return {}

        tasks = [
            self._search_single(query, max_results_per_query)
            for query in clean_queries
        ]
        results_list = await asyncio.gather(*tasks, return_exceptions=True)

        output: Dict[str, List[Dict[str, str]]] = {}
        for query, res in zip(clean_queries, results_list):
            if isinstance(res, Exception):
                logger.warning(f"Image search failed for '{query}': {res}")
                output[query] = []
            else:
                output[query] = res
        return output

    async def _filter_reachable(
        self,
        candidates: List[Dict[str, str]],
        max_results: int,
    ) -> List[Dict[str, str]]:
        """Verify that candidate image URLs actually return an image/* response."""
        if not candidates:
            return []

        async def _check(client: httpx.AsyncClient, item: Dict[str, str]) -> Dict[str, str] | None:
            url = item["url"]
            try:
                resp = await client.head(url, follow_redirects=True)
                if resp.status_code == 405:
                    # Some CDNs disallow HEAD; fall back to streaming GET headers only
                    async with client.stream("GET", url, follow_redirects=True) as get_resp:
                        ctype = get_resp.headers.get("content-type", "").lower()
                        if get_resp.status_code < 400 and (ctype.startswith("image/") or ctype == ""):
                            return item
                    return None
                ctype = resp.headers.get("content-type", "").lower()
                if resp.status_code < 400 and (ctype.startswith("image/") or ctype == ""):
                    return item
            except Exception:
                return None
            return None

        async with httpx.AsyncClient(
            timeout=2.5,
            headers={"User-Agent": "Mozilla/5.0"},
        ) as client:
            checked = await asyncio.gather(*[_check(client, c) for c in candidates])

        verified = [c for c in checked if c is not None]
        return verified[:max_results]

    async def _search_single(
        self,
        query: str,
        max_results: int,
    ) -> List[Dict[str, str]]:
        api_key = get_settings().TAVILY_API_KEY
        if api_key:
            try:
                async with httpx.AsyncClient(timeout=12.0) as client:
                    resp = await client.post(
                        "https://api.tavily.com/search",
                        headers={
                            "Content-Type": "application/json",
                            "Authorization": f"Bearer {api_key}",
                        },
                        json={
                            "api_key": api_key,
                            "query": query,
                            "max_results": max_results,
                            "include_images": True,
                            "include_image_descriptions": True,
                        },
                    )
                    resp.raise_for_status()
                    data = resp.json()
                    images = data.get("images", [])
                    parsed: List[Dict[str, str]] = []
                    for img in images:
                        if isinstance(img, dict):
                            url = img.get("url", "")
                            desc = img.get("description") or query
                        else:
                            url = str(img)
                            desc = query
                        if _is_clean_image_url(url):
                            parsed.append({"url": url, "caption": desc})
                    verified = await self._filter_reachable(parsed[: max_results * 3], max_results)
                    if verified:
                        return verified
            except Exception as e:
                logger.warning(f"Tavily image search failed for '{query}', falling back to DDG: {e}")

        # Fallback: DuckDuckGo Images
        raw_images = await asyncio.to_thread(self._ddgs_images, query, max_results * 4)
        parsed_ddg: List[Dict[str, str]] = []
        for item in raw_images:
            url = item.get("image", "")
            title = item.get("title") or query
            if _is_clean_image_url(url):
                parsed_ddg.append({"url": url, "caption": title})
        return await self._filter_reachable(parsed_ddg[: max_results * 4], max_results)

    @staticmethod
    def _ddgs_images(query: str, max_results: int = 6) -> List[Dict[str, Any]]:
        with DDGS() as ddgs:
            return list(ddgs.images(query, max_results=max_results))
