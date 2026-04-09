"""
OLX.in crawler.

Search URL pattern:
  https://www.olx.in/items/q-{query}?catId=1200  (Real Estate category)

OLX is relatively scraping-friendly and returns server-side rendered HTML
for its search results, making it the most reliable crawler in this set.
"""

import json
import logging
import re
from typing import List, Optional, Tuple
from urllib.parse import quote_plus

from bs4 import BeautifulSoup

from .base_crawler import BaseCrawler, PropertyData

logger = logging.getLogger(__name__)


class CrawlerOLX(BaseCrawler):
    BASE_URL = "https://www.olx.in"
    SITE_NAME = "olx.in"

    # OLX real-estate category IDs (approximate)
    _CAT_IDS = {
        "Residential": "1200",
        "Commercial":  "1220",
        "Agricultural":"1230",
    }

    _BHK_KEYWORDS = {
        "1 BHK Flat":           "1 bhk",
        "2 BHK Flat":           "2 bhk",
        "3 BHK Flat":           "3 bhk",
        "4 and above BHK Flat": "4 bhk",
        "Standalone house":     "independent house",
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
        # Build natural-language query
        parts = [location]
        if residential_subtype and residential_subtype in self._BHK_KEYWORDS:
            parts.append(self._BHK_KEYWORDS[residential_subtype])
        elif property_type:
            parts.append(property_type.lower())
        if purpose:
            parts.append(f"for {purpose.lower()}")

        query = " ".join(parts)
        path = "/items/q-" + quote_plus(query)

        params: dict = {
            "catId": self._CAT_IDS.get(property_type, "1200"),
        }

        # OLX price filter
        lo, hi = self._price_range(amount_range, purpose)
        if lo:
            params["price_min"] = lo
        if hi:
            params["price_max"] = hi

        return path, params

    def _price_range(self, amount_range: str, purpose: str):
        buy = {
            "10k to 50L":    (10000,     5000000),
            "50L to 2 Cr":   (5000000,   20000000),
            "2 Cr to 5 Cr":  (20000000,  50000000),
            "5 Cr to 10Cr":  (50000000,  100000000),
            "10 Cr to 50Cr": (100000000, 500000000),
            "50 Cr+":        (500000000, None),
        }
        rent = {
            "Up to 5k":  (0,     5000),
            "5k to 10k": (5000,  10000),
            "10k to 25k":(10000, 25000),
            "25k to 50k":(25000, 50000),
            "50k+":      (50000, None),
        }
        ranges = buy if purpose == "Buy" else rent
        return ranges.get(amount_range, (None, None))

    def parse_listings(
        self, html: str, purpose: str, property_type: str
    ) -> List[PropertyData]:
        soup = BeautifulSoup(html, "lxml")
        results: List[PropertyData] = []

        # OLX embeds structured data in window.__PRELOADED_STATE__
        for script in soup.find_all("script"):
            raw = script.string or ""
            if "window.__PRELOADED_STATE__" in raw:
                match = re.search(
                    r"window\.__PRELOADED_STATE__\s*=\s*(\{.*?\});?\s*(?:window|$)",
                    raw, re.DOTALL
                )
                if match:
                    try:
                        state = json.loads(match.group(1))
                        items = (
                            state.get("listing", {})
                                 .get("listingStore", {})
                                 .get("ads", [])
                        )
                        for ad in items[:self.max_listings]:
                            prop = self._from_ad(ad, purpose, property_type)
                            if prop:
                                results.append(prop)
                        if results:
                            return results
                    except (json.JSONDecodeError, Exception) as exc:
                        logger.debug(f"[{self.SITE_NAME}] JSON parse error: {exc}")

        # OLX also has JSON-LD
        for script in soup.find_all("script", type="application/ld+json"):
            try:
                data = json.loads(script.string or "[]")
                items = data if isinstance(data, list) else [data]
                for item in items:
                    if item.get("@type") in ("Product", "RealEstateListing", "Offer"):
                        prop = PropertyData()
                        prop.website = self.SITE_NAME
                        prop.purpose = purpose
                        prop.property_type = property_type
                        prop.title = item.get("name", "Property")
                        prop.price = str(item.get("offers", {}).get("price", ""))
                        prop.price_numeric = self.normalize_price(prop.price)
                        prop.url = item.get("url", "")
                        prop.exact_location = item.get("address", "")
                        if prop.url:
                            results.append(prop)
            except Exception:
                pass

        if results:
            return results

        # DOM fallback — OLX has relatively stable card classes
        cards = soup.select(
            "li[data-aut-id='itemBox'], "
            "div[class*='EIR5N'], "
            "div[class*='listing'], "
            "article[class*='card']"
        )
        for card in cards[:self.max_listings]:
            try:
                prop = PropertyData()
                prop.website = self.SITE_NAME
                prop.purpose = purpose
                prop.property_type = property_type

                title_el = card.select_one(
                    "[data-aut-id='itemTitle'], span[class*='title'], "
                    "h2, h3, [class*='Title']"
                )
                prop.title = title_el.get_text(strip=True) if title_el else "Property"

                link_el = card.select_one("a[href]")
                if link_el:
                    href = link_el["href"]
                    prop.url = href if href.startswith("http") else f"{self.BASE_URL}{href}"

                price_el = card.select_one(
                    "[data-aut-id='itemPrice'], span[class*='price'], "
                    "[class*='Price'], strong"
                )
                prop.price = price_el.get_text(strip=True) if price_el else "Price on Request"
                prop.price_numeric = self.normalize_price(prop.price)

                loc_el = card.select_one(
                    "[data-aut-id='item-location'], span[class*='location'], "
                    "[class*='Location'], [class*='address']"
                )
                prop.exact_location = loc_el.get_text(strip=True) if loc_el else ""

                if prop.url:
                    results.append(prop)
            except Exception as exc:
                logger.debug(f"[{self.SITE_NAME}] Card parse error: {exc}")

        return results

    def _from_ad(self, ad: dict, purpose: str, property_type: str) -> Optional[PropertyData]:
        try:
            prop = PropertyData()
            prop.website = self.SITE_NAME
            prop.purpose = purpose
            prop.property_type = property_type
            prop.title = ad.get("title", "Property")
            prop.price = str(ad.get("price", {}).get("value", {}).get("raw", ""))
            prop.price_numeric = self.normalize_price(prop.price) if prop.price else None
            prop.price = ad.get("price", {}).get("value", {}).get("display", prop.price)
            prop.url = f"{self.BASE_URL}/item/{ad.get('slug', ad.get('id', ''))}"
            prop.exact_location = ad.get("location", {}).get("city", {}).get("name", "")
            return prop if prop.url and ad.get("id") else None
        except Exception:
            return None
