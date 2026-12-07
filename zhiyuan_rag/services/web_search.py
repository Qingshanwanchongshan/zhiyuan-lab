"""Discover public web evidence through a user-configured SearXNG instance."""

import json
import re
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, build_opener

from ..pipeline.crawler import Crawler, NoRedirect

HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}")


def validate_settings(endpoint, domains):
    endpoint = endpoint.strip()
    parsed = urlsplit(endpoint)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname
            or parsed.username is not None or parsed.query or parsed.fragment):
        raise ValueError("请输入完整的搜索接口地址，例如 https://search.example.org/search。")
    hosts = tuple(dict.fromkeys(domains.lower().split()))
    if not hosts or len(hosts) > 5 or any(not HOST.fullmatch(host) for host in hosts):
        raise ValueError("请输入一至五个完整域名，以空格分隔。")
    return endpoint, hosts


def search_pages(query, endpoint, hosts, cancelled):
    endpoint, hosts = validate_settings(endpoint, " ".join(hosts))

    def allowed(url):
        try:
            parts = urlsplit(url)
            return (parts.scheme == "https" and parts.hostname in hosts
                    and parts.username is None and parts.port in {None, 443})
        except ValueError:
            return False

    opener = build_opener(NoRedirect())
    urls = {}
    for host in hosts:
        if cancelled.is_set():
            return []
        params = urlencode({"q": f"site:{host} {query}", "format": "json"})
        request = Request(f"{endpoint}?{params}", headers={"Accept": "application/json"})
        with opener.open(request, timeout=8) as response:
            raw = response.read(1_000_001)
        if len(raw) > 1_000_000:
            raise ValueError("搜索接口响应过大。")
        payload = json.loads(raw)
        if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
            raise ValueError("搜索接口未返回预期的 JSON 搜索结果。")
        candidates = [entry.get("url") for entry in payload["results"] if isinstance(entry, dict)]
        urls.update(dict.fromkeys(url for url in candidates[:30] if isinstance(url, str) and allowed(url)))
    if cancelled.is_set():
        return []
    crawler = Crawler(timeout=6, retries=1, url_allowed=allowed)
    return [page for page in crawler.crawl_sync(list(urls)[:6]) if page.text.strip()][:3]
