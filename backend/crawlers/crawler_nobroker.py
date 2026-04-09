"""
NoBroker.in crawler.

Search URL pattern:
  https://www.nobroker.in/property/{rent|buy}/{city-slug}/

NoBroker is a React SPA with a JSON API. We attempt to hit the
internal search endpoint used by the frontend.
"""

import json
import logging
import re
from typing import List, Optional, Tuple

from bs4 import BeautifulSoup

from .base_crawler import BaseCrawler, PropertyData

logger = logging.getLogger(__name__)


class CrawlerNoBroker(BaseCrawler):
    BASE_URL = "https://www.nobroker.in"
    SITE_NAME = "nobroker.in"

    _PURPOSE = {"Buy": "buy", "Rent": "rent"}

    _BHK_MAP = {
        "1 BHK Flat":           "1",
        "2 BHK Flat":           "2",
        "3 BHK Flat":           "3",
        "4 and above BHK Flat": "4,5",
        "Standalone house":     None,
    }

    _PTYPE_MAP = {
        "Residential": "APARTMENT",
        "Commercial":  "COMMERCIAL",
        "Agricultural":"PLOT",
    }

    _BUY_RANGES = {
        "10k to 50L":    (0,         5000000),
        "50L to 2 Cr":   (5000000,   20000000),
        "2 Cr to 5 Cr":  (20000000,  50000000),
        "5 Cr to 10Cr":  (50000000,  100000000),
        "10 Cr to 50Cr": (100000000, 500000000),
        "50 Cr+":        (500000000, None),
    }
    _RENT_RANGES = {
        "Up to 5k":  (0,     5000),
        "5k to 10k": (5000,  10000),
        "10k to 25k":(10000, 25000),
        "25k to 50k":(25000, 50000),
        "50k+":      (50000, None),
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
        p = self._PURPOSE.get(purpose, "rent")
        # NoBroker only recognises major city slugs (e.g. "gurugram"), not
        # small-town slugs (e.g. "farukh-nagar") which return 404.
        # Prefer district when available; fall back to the locality name.
        city = district or location
        loc_slug = self.slug(city)
        path = f"/property/{p}/{loc_slug}/"

        params: dict = {
            "propertyType": self._PTYPE_MAP.get(property_type, "APARTMENT"),
        }

        if residential_subtype and residential_subtype in self._BHK_MAP:
            bhk = self._BHK_MAP[residential_subtype]
            if bhk:
                params["bedrooms"] = bhk

        ranges = self._BUY_RANGES if purpose == "Buy" else self._RENT_RANGES
        if amount_range in ranges:
            lo, hi = ranges[amount_range]
            if lo:
                params["priceMin"] = lo
            if hi:
                params["priceMax"] = hi

        return path, params

    def parse_listings(
        self, html: str, purpose: str, property_type: str
    ) -> List[PropertyData]:
        soup = BeautifulSoup(html, "lxml")
        results: List[PropertyData] = []

        # NoBroker embeds data in <script type="application/ld+json"> blocks
        for script in soup.find_all("script", type="application/ld+json"):
            try:
                data = json.loads(script.string or "{}")
                if isinstance(data, list):
                    for item in data[:self.max_listings]:
                        prop = self._from_schema(item, purpose, property_type)
                        if prop:
                            results.append(prop)
                elif isinstance(data, dict):
                    prop = self._from_schema(data, purpose, property_type)
                    if prop:
                        results.append(prop)
            except json.JSONDecodeError:
                pass

        if results:
            return results

        # DOM fallback
        cards = soup.select(
            "div.nobroker-card, div[class*='property-card'], "
            "div[class*='propertyCard'], div[data-testid*='property']"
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

                price_el = card.select_one("[class*='price'], [class*='rent'], [class*='cost']")
                prop.price = price_el.get_text(strip=True) if price_el else "Price on Request"
                prop.price_numeric = self.normalize_price(prop.price)

                loc_el = card.select_one("[class*='location'], [class*='locality'], [class*='address']")
                prop.exact_location = loc_el.get_text(strip=True) if loc_el else ""

                if prop.url:
                    results.append(prop)
            except Exception as exc:
                logger.debug(f"[{self.SITE_NAME}] Card parse error: {exc}")

        return results

    def _from_schema(self, data: dict, purpose: str, property_type: str) -> Optional[PropertyData]:
        """Parse from JSON-LD / schema.org format."""
        try:
            prop = PropertyData()
            prop.website = self.SITE_NAME
            prop.purpose = purpose
            prop.property_type = property_type
            prop.title = data.get("name", "Property")
            prop.exact_location = data.get("address", {}).get("streetAddress", "") \
                if isinstance(data.get("address"), dict) else str(data.get("address", ""))
            offers = data.get("offers", {})
            prop.price = str(offers.get("price", "Price on Request"))
            prop.price_numeric = self.normalize_price(prop.price)
            prop.url = data.get("url", "")
            prop.description = data.get("description", "")
            return prop if prop.url else None
        except Exception:
            return None
