"""
99acres.com crawler.

Search URL pattern:
  https://www.99acres.com/search/property/{buy|rent}/{city-slug}?...

NOTE: 99acres is a JavaScript-heavy React application. The HTML returned by a
plain GET request may not contain full listing data. The selectors below target
the server-side rendered (SSR) markup that is embedded in the initial HTML
payload. If the site changes its SSR output these selectors will need updating.
Always verify robots.txt compliance before running.
"""

import logging
import re
from typing import List, Optional, Tuple

from bs4 import BeautifulSoup

from .base_crawler import BaseCrawler, PropertyData

logger = logging.getLogger(__name__)


class Crawler99Acres(BaseCrawler):
    BASE_URL = "https://www.99acres.com"
    SITE_NAME = "99acres.com"

    _PURPOSE = {"Buy": "buy", "Rent": "rent"}

    _PTYPE = {
        "Residential": "Residential",
        "Commercial": "Commercial",
        "Agricultural": "Agricultural",
    }

    # Buy budget params (min, max) in rupees
    _BUY_RANGES: dict = {
        "10k to 50L":    (10_000,      5_000_000),
        "50L to 2 Cr":   (5_000_000,   20_000_000),
        "2 Cr to 5 Cr":  (20_000_000,  50_000_000),
        "5 Cr to 10Cr":  (50_000_000,  100_000_000),
        "10 Cr to 50Cr": (100_000_000, 500_000_000),
        "50 Cr+":        (500_000_000, None),
    }
    # Rent budget params (monthly, in rupees)
    _RENT_RANGES: dict = {
        "Up to 5k":  (0,      5_000),
        "5k to 10k": (5_000,  10_000),
        "10k to 25k":(10_000, 25_000),
        "25k to 50k":(25_000, 50_000),
        "50k+":      (50_000, None),
    }

    _BHK_MAP = {
        "1 BHK Flat":          "1",
        "2 BHK Flat":          "2",
        "3 BHK Flat":          "3",
        "4 and above BHK Flat":"4",
        "Standalone house":    None,   # no BHK filter; use property type
    }

    def build_search_url(
        self,
        location: str,
        purpose: str,
        property_type: str,
        amount_range: str,
        residential_subtype: Optional[str] = None,
        district: Optional[str] = None,
    ) -> Tuple[str, dict]:
        purpose_slug = self._PURPOSE.get(purpose, "buy")
        loc_slug = self.slug(location)
        path = f"/search/property/{purpose_slug}/{loc_slug}"

        params: dict = {}

        # BHK filter
        if residential_subtype and residential_subtype in self._BHK_MAP:
            bhk = self._BHK_MAP[residential_subtype]
            if bhk:
                params["bedrooms"] = bhk

        # Budget filter
        ranges = self._BUY_RANGES if purpose == "Buy" else self._RENT_RANGES
        if amount_range and amount_range in ranges:
            lo, hi = ranges[amount_range]
            if lo:
                params["budget_min"] = lo
            if hi:
                params["budget_max"] = hi

        return path, params

    def parse_listings(
        self, html: str, purpose: str, property_type: str
    ) -> List[PropertyData]:
        soup = BeautifulSoup(html, "lxml")
        results: List[PropertyData] = []

        # 99acres embeds listing JSON in <script id="__NEXT_DATA__">
        # Try JSON extraction first, fall back to DOM selectors
        import json
        next_data_tag = soup.find("script", id="__NEXT_DATA__")
        if next_data_tag:
            try:
                data = json.loads(next_data_tag.string or "{}")
                props = (
                    data.get("props", {})
                       .get("pageProps", {})
                       .get("searchResults", {})
                       .get("properties", [])
                )
                for p in props[:self.max_listings]:
                    prop = PropertyData()
                    prop.website = self.SITE_NAME
                    prop.purpose = purpose
                    prop.property_type = property_type
                    prop.title = p.get("propertyName", p.get("title", "Property"))
                    prop.exact_location = p.get("localityName", p.get("address", ""))
                    prop.price = p.get("price", p.get("priceDetails", "Price on Request"))
                    prop.price_numeric = self.normalize_price(str(prop.price))
                    slug = p.get("propertySlug", p.get("id", ""))
                    prop.url = f"{self.BASE_URL}/{slug}" if slug else ""
                    prop.description = p.get("description", "")
                    if prop.url:
                        results.append(prop)
                return results
            except (json.JSONDecodeError, AttributeError):
                pass  # fall through to DOM scraping

        # DOM fallback — selectors based on 99acres SSR class names
        cards = soup.select(
            "div.srpTuple__propertyCard, div[class*='propertyCard'], "
            "div[class*='srpTuple']"
        )
        for card in cards[:self.max_listings]:
            try:
                prop = PropertyData()
                prop.website = self.SITE_NAME
                prop.purpose = purpose
                prop.property_type = property_type

                title_el = card.select_one("[class*='title'], [class*='name'], h2, h3")
                prop.title = title_el.get_text(strip=True) if title_el else "Property"

                link_el = card.select_one("a[href]")
                if link_el:
                    href = link_el["href"]
                    prop.url = href if href.startswith("http") else f"{self.BASE_URL}{href}"

                price_el = card.select_one("[class*='price'], [class*='amount']")
                prop.price = price_el.get_text(strip=True) if price_el else "Price on Request"
                prop.price_numeric = self.normalize_price(prop.price)

                loc_el = card.select_one("[class*='location'], [class*='locality'], [class*='address']")
                prop.exact_location = loc_el.get_text(strip=True) if loc_el else ""

                if prop.url:
                    results.append(prop)
            except Exception as exc:
                logger.debug(f"[{self.SITE_NAME}] Card parse error: {exc}")

        return results
