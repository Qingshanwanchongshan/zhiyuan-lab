"""语料采集（pipeline/crawler.py）。

报告 3.4 合规约束与 5.3 采集要求：
- 只采公开页面，遵守 robots；
- 每次请求按站点限流，暂时性错误按指数退避重试；
- 每条语料记录来源 URL、抓取时间、站点，写进元数据；
- 支持断点式按 URL 去重（由上层用元数据做，不在内存里攒集合）。

有 aiohttp 时走异步并发，没有时退化为线程池 + urllib，接口不变。
"""
from __future__ import annotations

import asyncio
import re
import time
import urllib.parse
import urllib.error
import urllib.request
import urllib.robotparser
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Iterable, Sequence

try:  # 可选依赖
    import aiohttp
except ImportError:  # pragma: no cover
    aiohttp = None

try:
    from bs4 import BeautifulSoup
except ImportError:  # pragma: no cover
    BeautifulSoup = None

DEFAULT_UA = "ZhiYuanBot/0.1 (+Python course project; respect robots)"
RETRY_STATUS = {429, 500, 502, 503, 504}
REDIRECT_STATUS = {301, 302, 303, 307, 308}


@dataclass
class CrawlRecord:
    url: str
    title: str
    text: str
    site: str
    status: int = 200
    fetched_at: str = ""
    meta: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "url": self.url,
            "title": self.title,
            "text": self.text,
            "site": self.site,
            "status": self.status,
            "fetched_at": self.fetched_at,
            "meta": self.meta,
        }


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Crawler:
    def __init__(
        self,
        concurrency: int = 4,
        per_host_delay: float = 1.0,
        timeout: float = 15.0,
        retries: int = 3,
        user_agent: str = DEFAULT_UA,
        respect_robots: bool = True,
        url_allowed=None,
    ) -> None:
        self.concurrency = concurrency
        self.per_host_delay = per_host_delay
        self.timeout = timeout
        self.retries = retries
        self.user_agent = user_agent
        self.respect_robots = respect_robots
        self.url_allowed = url_allowed
        self._last_hit: dict[str, float] = {}
        self._robots: dict[str, urllib.robotparser.RobotFileParser] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    # ------------------------------------------------------------------
    async def crawl(self, urls: Iterable[str]) -> list[CrawlRecord]:
        sem = asyncio.Semaphore(self.concurrency)
        self._locks = {}

        async def worker(url: str) -> CrawlRecord | None:
            async with sem:
                return await self.crawl_one(url)

        results = await asyncio.gather(*(worker(u) for u in urls), return_exceptions=True)
        out: list[CrawlRecord] = []
        for item in results:
            if isinstance(item, CrawlRecord):
                out.append(item)
        return out

    def crawl_sync(self, urls: Iterable[str]) -> list[CrawlRecord]:
        return asyncio.run(self.crawl(urls))

    async def crawl_one(self, url: str) -> CrawlRecord | None:
        target = url
        visited = set()
        for _ in range(6):
            parsed = urllib.parse.urlsplit(target)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None:
                raise ValueError("请输入无需登录的 HTTP 或 HTTPS 页面")
            if self.url_allowed is not None and not self.url_allowed(target):
                return None
            if target in visited or (self.respect_robots and not await self._allowed(target)):
                return None
            visited.add(target)
            status, content_type, body, location = await self._fetch(target)
            if status in REDIRECT_STATUS and location:
                target = urllib.parse.urljoin(target, location)
                continue
            if status != 200 or not body or (content_type and not content_type.lower().startswith("text/")):
                return None
            title, text = self.html_to_text(body)
            return CrawlRecord(
                url=target, title=title, text=text, site=parsed.netloc, status=status,
                fetched_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                meta={"content_length": len(body), "user_agent": self.user_agent, "requested_url": url},
            )
        return None

    # ------------------------------------------------------------------
    async def _fetch(self, url: str) -> tuple[int, str, str, str]:
        host = urllib.parse.urlparse(url).netloc
        last_error: Exception | None = None
        for attempt in range(self.retries):
            try:
                await self._throttle(host)
                status, ctype, body, location = await self._fetch_once(url)
                if status in RETRY_STATUS and attempt < self.retries - 1:
                    await asyncio.sleep(2**attempt)
                    continue
                return status, ctype, body, location
            except Exception as exc:  # 网络错误、超时
                last_error = exc
                if attempt < self.retries - 1:
                    await asyncio.sleep(2**attempt)
        raise RuntimeError(f"抓取失败：{url}") from last_error

    async def _fetch_once(self, url: str) -> tuple[int, str, str, str]:
        if aiohttp is not None:
            timeout = aiohttp.ClientTimeout(total=self.timeout)
            headers = {"User-Agent": self.user_agent}
            async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
                async with session.get(url, allow_redirects=False) as resp:
                    body = await resp.text(errors="replace")
                    return resp.status, resp.headers.get("Content-Type", ""), body, resp.headers.get("Location", "")
        # 兜底：线程里跑 urllib
        def _blocking() -> tuple[int, str, str, str]:
            req = urllib.request.Request(url, headers={"User-Agent": self.user_agent})
            try:
                opener = urllib.request.build_opener(NoRedirect())
                with opener.open(req, timeout=self.timeout) as resp:
                    charset = resp.headers.get_content_charset() or "utf-8"
                    return (
                        resp.status, resp.headers.get("Content-Type", ""),
                        resp.read().decode(charset, "replace"), resp.headers.get("Location", ""),
                    )
            except urllib.error.HTTPError as exc:
                with exc:
                    return exc.code, exc.headers.get("Content-Type", ""), "", exc.headers.get("Location", "")

        return await asyncio.to_thread(_blocking)

    async def _throttle(self, host: str) -> None:
        lock = self._locks.setdefault(host, asyncio.Lock())
        async with lock:
            last = self._last_hit.get(host, 0.0)
            wait = self.per_host_delay - (time.monotonic() - last)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_hit[host] = time.monotonic()

    async def _allowed(self, url: str) -> bool:
        parts = urllib.parse.urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self._robots:
            robot = urllib.robotparser.RobotFileParser()
            robots_url = f"{origin}/robots.txt"
            try:
                status, _ctype, body, _location = await self._fetch(robots_url)
                if status == 200:
                    robot.parse(body.splitlines())
                elif status in {404, 410}:
                    robot.allow_all = True
                else:
                    return False
            except Exception:
                return False
            self._robots[origin] = robot
        return self._robots[origin].can_fetch(self.user_agent, url)

    # ------------------------------------------------------------------
    @staticmethod
    def html_to_text(html: str) -> tuple[str, str]:
        if BeautifulSoup is not None:
            soup = BeautifulSoup(html, "html.parser")
            for tag in soup(["script", "style", "noscript", "template"]):
                tag.decompose()
            title = soup.title.get_text(strip=True) if soup.title else ""
            text = soup.get_text("\n")
        else:  # pragma: no cover
            title_match = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
            title = re.sub(r"\s+", " ", title_match.group(1)).strip() if title_match else ""
            text = re.sub(r"<[^>]+>", "\n", html)
        lines = [re.sub(r"\s+", " ", ln).strip() for ln in text.splitlines()]
        return title, "\n".join(ln for ln in lines if ln)
