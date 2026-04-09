"""
Housing.com crawler.

Search URL pattern:
  https://housing.com/in/{buy|rent}/{property-type}/{city-slug}/

Housing.com is a heavy React SPA. The best approach is to target their
internal search API (JSON), which is less fragile than HTML scraping.
"""

import json
import logging
import re
from typing import List, Optional, Tuple

from bs4 import BeautifulSoup

from .base_crawler import BaseCrawler, PropertyData

logger = logging.getLogger(__name__)


class CrawlerHousing(BaseCrawler):
    BASE_URL = "https://housing.com"
    SITE_NAME = "housing.com"

    _PURPOSE = {"Buy": "buy", "Rent": "rent"}

    _PTYPE_SLUG = {
        "Residential": "residential-real-estate",
        "Commercial":  "commercial-real-estate",
        "Agricultural": "plots-land",
    }

    _BHK_FILTER = {
        "1 BHK Flat":           "1",
        "2 BHK Flat":           "2",
        "3 BHK Flat":           "3",
        "4 and above BHK Flat": "4,5",
        "Standalone house":     None,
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
        p = self._PURPOSE.get(purpose, "buy")
        pt = self._PTYPE_SLUG.get(property_type, "residential-real-estate")
        # Housing.com uses city-level paths; fall back to district if town is passed
        city = district or location
        loc_slug = self.slug(city)
        path = f"/in/{p}/{pt}/{loc_slug}/"

        params: dict = {}

        if residential_subtype and residential_subtype in self._BHK_FILTER:
            bhk = self._BHK_FILTER[residential_subtype]
            if bhk:
                params["bedroom"] = bhk

        ranges = self._BUY_RANGES if purpose == "Buy" else self._RENT_RANGES
        if amount_range in ranges:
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

        # Try to extract from __NEXT_DATA__ or window.__STATE__
        next_tag = soup.find("script", id="__NEXT_DATA__")
        if next_tag:
            try:
                data = json.loads(next_tag.string or "{}")
                # Path differs by page version; try common keys
                listings = (
                    data.get("props", {})
                       .get("pageProps", {})
                       .get("results", [])
                    or
                    data.get("props", {})
                       .get("pageProps", {})
                       .get("listings", [])
                )
                for item in listings[:self.max_listings]:
                    prop = self._from_json(item, purpose, property_type)
                    if prop:
                        results.append(prop)
                return results
            except (json.JSONDecodeError, AttributeError):
                pass

        # Inline JSON blob fallback
        for script in soup.find_all("script"):
            raw = script.string or ""
            if '"listings"' in raw or '"properties"' in raw:
                match = re.search(
                    r'"(?:listings|properties)"\s*:\s*(\[.*?\])\s*[,}]',
                    raw, re.DOTALL
                )
                if match:
                    try:
                        items = json.loads(match.group(1))
                        for item in items[:self.max_listings]:
                            prop = self._from_json(item, purpose, property_type)
                            if prop:
                                results.append(prop)
                        if results:
                            return results
                    except Exception:
                        pass

        # DOM fallback
        cards = soup.select(
            "div[class*='listing-card'], div[class*='propertyCard'], "
            "div[class*='srpCard'], article[class*='property']"
        )
        for card in cards[:self.max_listings]:
            try:
                prop = PropertyData()
                prop.website = self.SITE_NAME
                prop.purpose = purpose
                prop.property_type = property_type

                title_el = card.select_one("h2, h3, [class*='title']")
                prop.title = title_el.get_text(strip=True) if title_el else "Property"

                link_el = card.select_one("a[href]")
                if link_el:
                    href = link_el["href"]
                    prop.url = href if href.startswith("http") else f"{self.BASE_URL}{href}"

                price_el = card.select_one("[class*='price'], [class*='amount']")
                prop.price = price_el.get_text(strip=True) if price_el else "Price on Request"
                prop.price_numeric = self.normalize_price(prop.price)

                loc_el = card.select_one("[class*='location'], [class*='locality']")
                prop.exact_location = loc_el.get_text(strip=True) if loc_el else ""

                if prop.url:
                    results.append(prop)
            except Exception as exc:
                logger.debug(f"[{self.SITE_NAME}] Card parse error: {exc}")

        return results

    def _from_json(self, data: dict, purpose: str, property_type: str) -> Optional[PropertyData]:
        try:
            prop = PropertyData()
            prop.website = self.SITE_NAME
            prop.purpose = purpose
            prop.property_type = property_type
            prop.title = data.get("name", data.get("title", "Property"))
            prop.exact_location = data.get("localityName", data.get("address", ""))
            prop.price = str(data.get("price", data.get("priceFormatted", "Price on Request")))
            prop.price_numeric = self.normalize_price(prop.price)
            url = data.get("url", data.get("propertyUrl", ""))
            prop.url = url if url.startswith("http") else f"{self.BASE_URL}{url}"
            prop.description = data.get("description", "")
            return prop if prop.url else None
        except Exception:
            return None
