from __future__ import annotations

import re
from typing import Any, Dict, List
from urllib.parse import parse_qs, unquote, urlparse

import httpx
from bs4 import BeautifulSoup

USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"


def _clean_ddg_href(href: str) -> str:
    if not href:
        return ""
    if href.startswith("//"):
        href = "https:" + href
    parsed = urlparse(href)
    if "duckduckgo.com" in parsed.netloc and parsed.path.startswith("/l/"):
        uddg = parse_qs(parsed.query).get("uddg")
        if uddg:
            return unquote(uddg[0])
    return href


async def custom_web_search(query: str, max_results: int = 5) -> Dict[str, Any]:
    max_results = max(1, min(10, int(max_results)))
    headers = {"User-Agent": USER_AGENT, "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8"}
    results: List[Dict[str, str]] = []
    error: str | None = None
    try:
        async with httpx.AsyncClient(timeout=12.0, follow_redirects=True) as client:
            resp = await client.post("https://html.duckduckgo.com/html/", data={"q": query}, headers=headers)
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "html.parser")
            for block in soup.select(".result"):
                a = block.select_one("a.result__a")
                sn = block.select_one(".result__snippet")
                if not a:
                    continue
                title = " ".join(a.get_text(" ", strip=True).split())
                url = _clean_ddg_href(a.get("href", ""))
                snippet = " ".join(sn.get_text(" ", strip=True).split()) if sn else ""
                if title and url:
                    results.append({"title": title, "url": url, "snippet": snippet})
                if len(results) >= max_results:
                    break
    except Exception as exc:
        error = str(exc)
    return {"query": query, "count": len(results), "results": results, "error": error}


async def fetch_page_excerpt(url: str, max_chars: int = 12000) -> Dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=12.0, follow_redirects=True) as client:
            resp = await client.get(url, headers={"User-Agent": USER_AGENT})
            resp.raise_for_status()
            ctype = resp.headers.get("content-type", "")
            if "text/plain" in ctype or "text/markdown" in ctype or url.endswith((".md", ".json", ".txt")):
                return {"url": url, "text": resp.text[:max_chars], "error": None}
            soup = BeautifulSoup(resp.text, "html.parser")
            for tag in soup(["script", "style", "noscript", "svg"]):
                tag.decompose()
            text = re.sub(r"\n{3,}", "\n\n", soup.get_text("\n", strip=True)).strip()
            return {"url": url, "text": text[:max_chars], "error": None}
    except Exception as exc:
        return {"url": url, "text": "", "error": str(exc)}


async def fetch_url_smart(url: str, max_chars: int = 12000) -> Dict[str, Any]:
    clean_url = url.strip()
    blob_m = re.match(r"^https?://github\.com/([^/]+)/([^/]+)/blob/([^/]+)/(.*)$", clean_url)
    if blob_m:
        raw_url = f"https://raw.githubusercontent.com/{blob_m.group(1)}/{blob_m.group(2)}/{blob_m.group(3)}/{blob_m.group(4)}"
        return await fetch_page_excerpt(raw_url, max_chars=max_chars)

    repo_m = re.match(r"^https?://github\.com/([^/]+)/([^/?#]+)/?$", clean_url)
    if repo_m:
        owner, repo = repo_m.group(1), repo_m.group(2).removesuffix(".git")
        candidates = [
            f"https://raw.githubusercontent.com/{owner}/{repo}/main/SKILL.md",
            f"https://raw.githubusercontent.com/{owner}/{repo}/main/README.md",
            f"https://raw.githubusercontent.com/{owner}/{repo}/master/SKILL.md",
            f"https://raw.githubusercontent.com/{owner}/{repo}/master/README.md",
        ]
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
            for cand in candidates:
                try:
                    r = await client.get(cand, headers={"User-Agent": USER_AGENT})
                    if r.status_code == 200 and len(r.text.strip()) > 30:
                        return {"url": cand, "text": r.text[:max_chars], "error": None}
                except Exception:
                    continue
    return await fetch_page_excerpt(clean_url, max_chars=max_chars)
