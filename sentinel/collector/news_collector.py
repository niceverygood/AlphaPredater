"""
뉴스/공지 크롤러.
암호화폐 관련 뉴스와 거래소 공지를 수집합니다.

Data Sources:
- CoinDesk, CoinTelegraph RSS
- Binance Announcements API
- CryptoPanic API (aggregated news)
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from typing import Any

import aiohttp
import orjson
import redis.asyncio as aioredis

from core.event_bus import EventBus
from core.logger import get_logger

logger = get_logger("sentinel.news_collector")


class NewsCollector:
    """Collects crypto news and exchange announcements."""

    # High-impact keywords that trigger immediate alerts
    HIGH_IMPACT_KEYWORDS = {
        "hack", "exploit", "vulnerability", "breach", "stolen",
        "sec", "regulation", "ban", "lawsuit", "investigation",
        "delist", "suspend", "halt", "maintenance",
        "partnership", "acquisition", "listing", "airdrop",
        "upgrade", "fork", "mainnet", "testnet",
        "etf", "approval", "institutional",
    }

    def __init__(
        self,
        redis: aioredis.Redis,
        event_bus: EventBus,
        poll_interval: int = 120,  # 2 minutes
    ):
        self._redis = redis
        self._event_bus = event_bus
        self._poll_interval = poll_interval
        self._running = False
        self._tasks: list[asyncio.Task] = []
        self._session: aiohttp.ClientSession | None = None
        self._seen_hashes: set[str] = set()

    async def start(self) -> None:
        """Start news collection."""
        self._running = True
        self._session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=30),
        )

        self._tasks.append(asyncio.create_task(self._news_loop()))
        self._tasks.append(asyncio.create_task(self._announcements_loop()))

        logger.info("News collector started")

    async def stop(self) -> None:
        """Stop the collector."""
        self._running = False
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        if self._session:
            await self._session.close()
        logger.info("News collector stopped")

    async def _news_loop(self) -> None:
        """Main news collection loop."""
        while self._running:
            try:
                await self._fetch_cryptopanic()
                await asyncio.sleep(self._poll_interval)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"News collection error: {e}")
                await asyncio.sleep(self._poll_interval)

    async def _announcements_loop(self) -> None:
        """Exchange announcements loop."""
        while self._running:
            try:
                await self._fetch_binance_announcements()
                await asyncio.sleep(self._poll_interval * 2)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Announcement collection error: {e}")
                await asyncio.sleep(self._poll_interval * 2)

    async def _fetch_cryptopanic(self) -> None:
        """Fetch news from CryptoPanic API."""
        if not self._session:
            return

        try:
            url = "https://cryptopanic.com/api/free/v1/posts/"
            params = {
                "auth_token": "free",
                "filter": "hot",
                "kind": "news",
            }

            async with self._session.get(url, params=params) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    results = data.get("results", [])

                    for article in results:
                        await self._process_news(article, "cryptopanic")

        except Exception as e:
            logger.debug(f"CryptoPanic fetch failed: {e}")

    async def _fetch_binance_announcements(self) -> None:
        """Fetch Binance announcements."""
        if not self._session:
            return

        try:
            url = "https://www.binance.com/bapi/composite/v1/public/cms/article/list/query"
            params = {
                "type": 1,
                "catalogId": 48,  # New Listings
                "pageNo": 1,
                "pageSize": 20,
            }

            async with self._session.get(url, params=params) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    articles = data.get("data", {}).get("catalogs", [{}])[0].get("articles", [])

                    for article in articles:
                        await self._process_announcement(article, "binance")

        except Exception as e:
            logger.debug(f"Binance announcements fetch failed: {e}")

    async def _process_news(self, article: dict, source: str) -> None:
        """Process a news article."""
        title = article.get("title", "")
        url = article.get("url", "")
        published = article.get("published_at", "")

        # Dedup using hash
        content_hash = hashlib.md5(f"{title}{url}".encode()).hexdigest()
        if content_hash in self._seen_hashes:
            return
        self._seen_hashes.add(content_hash)
        # Limit memory usage
        if len(self._seen_hashes) > 10000:
            self._seen_hashes = set(list(self._seen_hashes)[-5000:])

        # Determine impact level
        title_lower = title.lower()
        impact_keywords = [kw for kw in self.HIGH_IMPACT_KEYWORDS if kw in title_lower]
        impact = "high" if impact_keywords else "normal"

        # Extract related currencies
        currencies = []
        for currency_info in article.get("currencies", []):
            currencies.append(currency_info.get("code", ""))

        data = {
            "source": source,
            "title": title,
            "url": url,
            "published_at": published,
            "currencies": currencies,
            "impact": impact,
            "impact_keywords": impact_keywords,
            "sentiment": article.get("votes", {}).get("positive", 0)
            - article.get("votes", {}).get("negative", 0),
            "collected_at": time.time(),
        }

        # Store in Redis
        key = f"news:{content_hash}"
        await self._redis.set(key, orjson.dumps(data), ex=86400)

        # Add to news feed sorted set
        feed_key = "news:feed"
        await self._redis.zadd(feed_key, {orjson.dumps(data): time.time()})
        cutoff = time.time() - 86400
        await self._redis.zremrangebyscore(feed_key, 0, cutoff)

        # Publish high-impact news
        if impact == "high":
            await self._event_bus.publish(
                "sentinel:high_impact_news",
                data,
                source="news_collector",
            )
            logger.warning(f"High-impact news: {title} (keywords: {impact_keywords})")

    async def _process_announcement(self, article: dict, source: str) -> None:
        """Process an exchange announcement."""
        title = article.get("title", "")
        article_id = str(article.get("id", ""))

        content_hash = hashlib.md5(f"{source}:{article_id}:{title}".encode()).hexdigest()
        if content_hash in self._seen_hashes:
            return
        self._seen_hashes.add(content_hash)

        data = {
            "source": source,
            "title": title,
            "article_id": article_id,
            "type": "announcement",
            "collected_at": time.time(),
        }

        key = f"announcement:{content_hash}"
        await self._redis.set(key, orjson.dumps(data), ex=86400)

        # Check for listing announcements
        if any(kw in title.lower() for kw in ["list", "will list", "new listing"]):
            await self._event_bus.publish(
                "sentinel:new_listing",
                data,
                source="news_collector",
            )
            logger.info(f"New listing announcement: {title}")
