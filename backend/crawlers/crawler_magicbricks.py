"""
Magicbricks.com crawler.

Search URL pattern:
  https://www.magicbricks.com/property-for-{buy|rent}/...?cityName=...
"""

import json
import logging
import re
from typing import List, Optional, Tuple

from bs4 import BeautifulSoup

from .base_crawler import BaseCrawler, PropertyData

logger = logging.getLogger(__name__)


class CrawlerMagicbricks(BaseCrawler):
    BASE_URL = "https://www.magicbricks.com"
    SITE_NAME = "magicbricks.com"

    _PURPOSE = {"Buy": "sale", "Rent": "rent"}

    _PTYPE_MAP = {
        "Residential": "Residential",
        "Commercial": "Commercial",
        "Agricultural": "Agricultural",
    }

    _BHK_PARAM = {
        "1 BHK Flat":           "1BHK",
        "2 BHK Flat":           "2BHK",
        "3 BHK Flat":           "3BHK",
        "4 and above BHK Flat": "4BHK,5BHK,6BHK",
        "Standalone house":     "IND",        # Independent house code
    }

    _BUY_RANGES = {
        "10k to 50L":    (0,          5000000),
        "50L to 2 Cr":   (5000000,    20000000),
        "2 Cr to 5 Cr":  (20000000,   50000000),
        "5 Cr to 10Cr":  (50000000,   100000000),
        "10 Cr to 50Cr": (100000000,  500000000),
        "50 Cr+":        (500000000,  None),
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
        p = self._PURPOSE.get(purpose, "sale")
        path = f"/property-for-{p}/residential-real-estate"

        # Magicbricks only recognises major cities in cityName; prefer district
        # (e.g. "Gurugram") over a small town (e.g. "Farukh Nagar")
        city = district or location
        params: dict = {
            "cityName": city,
            "proptype": self._PTYPE_MAP.get(property_type, "Residential"),
        }

        if residential_subtype and residential_subtype in self._BHK_PARAM:
            params["bedroom"] = self._BHK_PARAM[residential_subtype]

        ranges = self._BUY_RANGES if purpose == "Buy" else self._RENT_RANGES
        if amount_range in ranges:
            lo, hi = ranges[amount_range]
            if lo:
                params["minBudget"] = lo
            if hi:
                params["maxBudget"] = hi

        return path, params

    def parse_listings(
        self, html: str, purpose: str, property_type: str
    ) -> List[PropertyData]:
        soup = BeautifulSoup(html, "lxml")
        results: List[PropertyData] = []

        # Magicbricks injects JSON in window.__INITIAL_STATE__ or similar
        scripts = soup.find_all("script")
        for script in scripts:
            raw = script.string or ""
            if "searchResult" in raw or "propertyList" in raw:
                # Extract embedded JSON array
                match = re.search(r'"properties"\s*:\s*(\[.*?\])', raw, re.DOTALL)
                if match:
                    try:
                        props = json.loads(match.group(1))
                        for p in props[:self.max_listings]:
                            prop = self._from_json(p, purpose, property_type)
                            if prop:
                                results.append(prop)
                        return results
                    except (json.JSONDecodeError, Exception):
                        pass

        # DOM fallback
        cards = soup.select(
            "div.mb-srp__card, div[class*='srp__card'], "
            "div[class*='propertyCard'], div.srpCard"
        )
        for card in cards[:self.max_listings]:
            try:
                prop = PropertyData()
                prop.website = self.SITE_NAME
                prop.purpose = purpose
                prop.property_type = property_type

                title_el = card.select_one("h2, h3, [class*='title'], [class*='name']")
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
            prop.title = data.get("propertyName", data.get("title", "Property"))
            prop.exact_location = data.get("localityName", data.get("address", ""))
            prop.price = str(data.get("price", data.get("priceDetails", "Price on Request")))
            prop.price_numeric = self.normalize_price(prop.price)
            slug = data.get("propertyUrl", data.get("url", ""))
            prop.url = slug if slug.startswith("http") else f"{self.BASE_URL}{slug}"
            prop.description = data.get("description", "")
            return prop if prop.url else None
        except Exception:
            return None
