"""
Base crawler — all site-specific crawlers inherit from this.

Key responsibilities
  • robots.txt checking (mandatory, per project spec)
  • Respectful rate-limiting between requests
  • Session management with a realistic (but honest bot) User-Agent
  • Price normalisation helper
  • Abstract interface every crawler must implement
"""

import hashlib
import logging
import re
import time
import urllib.robotparser
from abc import ABC, abstractmethod
from typing import List, Optional, Tuple

import requests

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
class PropertyData:
    """Value object representing a single scraped property listing."""

    def __init__(self):
        self.title: str = ""
        self.exact_location: str = ""
        self.property_type: str = ""         # Residential | Commercial | Agricultural
        self.residential_subtype: str = ""   # 1 BHK Flat … only when Residential
        self.purpose: str = ""               # Buy | Rent
        self.price: str = ""                 # human-readable string
        self.price_numeric: Optional[float] = None
        self.website: str = ""
        self.url: str = ""
        self.description: str = ""

    # ── helpers ──────────────────────────────────────────────────────────────
    def generate_hash(self) -> str:
        """Stable dedup key based on URL (primary) + title + price."""
        raw = f"{self.url}||{self.title}||{self.price}"
        return hashlib.md5(raw.encode("utf-8")).hexdigest()

    def to_dict(self) -> dict:
        return {
            "title": self.title,
            "exact_location": self.exact_location,
            "property_type": self.property_type,
            "residential_subtype": self.residential_subtype,
            "purpose": self.purpose,
            "price": self.price,
            "price_numeric": self.price_numeric,
            "website": self.website,
            "url": self.url,
            "description": self.description,
            "listing_hash": self.generate_hash(),
        }

    def __repr__(self):  # noqa: D105
        return f"<PropertyData url={self.url!r} price={self.price!r}>"


# ─────────────────────────────────────────────────────────────────────────────
class BaseCrawler(ABC):
    """Abstract base class for all real-estate site crawlers."""

    BASE_URL: str = ""
    SITE_NAME: str = ""

    def __init__(self, crawl_delay: float = 2.5, max_listings: int = 10):
        self.crawl_delay = crawl_delay
        self.max_listings = max_listings
        self._robots_parser: Optional[urllib.robotparser.RobotFileParser] = None
        self._last_request_time: float = 0.0

        self.session = requests.Session()
        self.session.headers.update({
            # Honest bot identifier — important for ethical crawling
            "User-Agent": (
                "Mozilla/5.0 (compatible; RealEstateListingsBot/1.0; "
                "Responsible crawler - respects robots.txt)"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-IN,en;q=0.9,hi;q=0.5",
            "Accept-Encoding": "gzip, deflate, br",
        })

    # ── robots.txt ───────────────────────────────────────────────────────────
    def _load_robots(self) -> bool:
        """Fetch and parse the site's robots.txt. Returns False on failure."""
        if self._robots_parser is not None:
            return True
        rp = urllib.robotparser.RobotFileParser()
        rp.set_url(f"{self.BASE_URL}/robots.txt")
        try:
            rp.read()
            self._robots_parser = rp
            logger.info(f"[{self.SITE_NAME}] robots.txt loaded")
            return True
        except Exception as exc:
            logger.warning(f"[{self.SITE_NAME}] Could not load robots.txt: {exc}")
            return False

    def is_allowed(self, path: str) -> bool:
        """Return True only when robots.txt permits crawling the given path."""
        if not self._load_robots():
            # If we cannot read robots.txt we err on the side of caution
            logger.info(f"[{self.SITE_NAME}] Skipping — could not verify robots.txt")
            return False
        full_url = f"{self.BASE_URL}{path}"
        allowed = self._robots_parser.can_fetch("*", full_url)
        if not allowed:
            logger.info(f"[{self.SITE_NAME}] robots.txt disallows: {full_url}")
        return allowed

    # ── HTTP ─────────────────────────────────────────────────────────────────
    def fetch(self, url: str, params: dict = None) -> Optional[str]:
        """Rate-limited GET request. Returns response text or None on error."""
        elapsed = time.time() - self._last_request_time
        if elapsed < self.crawl_delay:
            time.sleep(self.crawl_delay - elapsed)

        try:
            resp = self.session.get(url, params=params, timeout=15)
            self._last_request_time = time.time()
            resp.raise_for_status()
            return resp.text
        except requests.RequestException as exc:
            logger.error(f"[{self.SITE_NAME}] Fetch error for {url}: {exc}")
            self._last_request_time = time.time()
            return None

    # ── abstract interface ────────────────────────────────────────────────────
    @abstractmethod
    def build_search_url(
        self,
        location: str,
        purpose: str,
        property_type: str,
        amount_range: str,
        residential_subtype: Optional[str] = None,
        district: Optional[str] = None,
    ) -> Tuple[str, dict]:
        """
        Return (url_path, query_params_dict).
        Only the path portion is needed for robots.txt checking.
        `location` is the most specific name (town > district).
        `district` is the parent district, available to crawlers that need a
        city-level slug (e.g. SquareYards, Housing.com) rather than locality-level.
        """

    @abstractmethod
    def parse_listings(
        self, html: str, purpose: str, property_type: str
    ) -> List[PropertyData]:
        """Parse the HTML search results page into a list of PropertyData."""

    # ── orchestration ────────────────────────────────────────────────────────
    def search(
        self,
        location: str,
        purposes: List[str],
        property_types: List[str],
        amount_ranges_buy: List[str],
        amount_ranges_rent: List[str],
        residential_subtypes: Optional[List[str]] = None,
        district: Optional[str] = None,
    ) -> List[PropertyData]:
        """
        Entry point called by the orchestrator.
        Iterates over every combination of purpose × property type × amount range.
        """
        results: List[PropertyData] = []

        for purpose in purposes:
            ranges = amount_ranges_buy if purpose == "Buy" else amount_ranges_rent
            if not ranges:
                ranges = [""]

            for ptype in property_types:
                subtypes = (
                    residential_subtypes
                    if ptype == "Residential" and residential_subtypes
                    else [None]
                )
                for ar in ranges:
                    for subtype in subtypes:
                        try:
                            path, params = self.build_search_url(
                                location, purpose, ptype, ar, subtype,
                                district=district,
                            )
                            if not self.is_allowed(path):
                                continue

                            full_url = f"{self.BASE_URL}{path}"
                            html = self.fetch(full_url, params)
                            if not html:
                                continue

                            batch = self.parse_listings(html, purpose, ptype)
                            for prop in batch:
                                prop.residential_subtype = subtype or ""
                                results.append(prop)

                            if len(results) >= self.max_listings:
                                return results[: self.max_listings]

                        except Exception as exc:
                            logger.error(
                                f"[{self.SITE_NAME}] Search error "
                                f"({purpose}/{ptype}/{ar}): {exc}"
                            )

        return results

    # ── utilities ────────────────────────────────────────────────────────────
    def normalize_price(self, price_str: str) -> Optional[float]:
        """Convert a human-readable Indian price string to a float (in INR)."""
        if not price_str:
            return None
        s = price_str.lower().replace(",", "").strip()

        multiplier = 1
        if "cr" in s or "crore" in s:
            multiplier = 10_000_000
        elif "lac" in s or "lakh" in s or re.search(r'\bl\b', s):
            multiplier = 100_000
        elif "k" in s:
            multiplier = 1_000

        nums = re.findall(r"\d+\.?\d*", s)
        return float(nums[0]) * multiplier if nums else None

    @staticmethod
    def slug(text: str) -> str:
        """Lower-case, hyphen-separated slug suitable for URLs."""
        return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
