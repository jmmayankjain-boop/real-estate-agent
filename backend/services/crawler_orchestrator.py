"""
Crawler Orchestrator
--------------------
• Runs each crawler in the mandated order (99acres → Magicbricks → Housing →
  NoBroker → SquareYards → OLX).
• Checks robots.txt via each crawler's own is_allowed() method.
• Deduplicates listings against the database (listing_hash).
• Persists new listings and returns only the unseen ones for this user.
"""

import logging
import random
from typing import List, Optional

from sqlalchemy.orm import Session

from crawlers.crawler_99acres    import Crawler99Acres
from crawlers.crawler_magicbricks import CrawlerMagicbricks
from crawlers.crawler_housing    import CrawlerHousing
from crawlers.crawler_nobroker   import CrawlerNoBroker
from crawlers.crawler_squareyards import CrawlerSquareYards
from crawlers.crawler_olx        import CrawlerOLX
from crawlers.base_crawler       import PropertyData
from models.database             import PropertyListing, SentListing, UserPreference
from config                      import settings

logger = logging.getLogger(__name__)

# Ordered list of crawlers (spec requires this exact order)
CRAWLER_CLASSES = [
    Crawler99Acres,
    CrawlerMagicbricks,
    CrawlerHousing,
    CrawlerNoBroker,
    CrawlerSquareYards,
    CrawlerOLX,
]


# ─────────────────────────────────────────────────────────────────────────────
def run_crawl(user_pref: UserPreference, db: Session) -> List[PropertyListing]:
    """
    Execute a full crawl cycle for a given user preference.
    Returns a list of PropertyListing objects that have NOT been sent to this
    user before (new listings only).
    """
    # display_location is the full human-readable string used for logging/storage
    display_location = _build_location_string(user_pref)
    # search_location is the most specific place name for building site URLs
    # (town if given, otherwise district — never the full "State, District, Town" string
    #  which sites don't recognise as a valid city identifier)
    search_location = _search_location_string(user_pref)
    logger.info(
        f"Starting crawl for user_pref #{user_pref.id} | "
        f"display={display_location} | search={search_location}"
    )

    raw_results: List[PropertyData] = []

    for CrawlerClass in CRAWLER_CLASSES:
        crawler = CrawlerClass(
            crawl_delay=settings.CRAWL_DELAY,
            max_listings=settings.MAX_LISTINGS_PER_SITE,
        )
        try:
            batch = crawler.search(
                location=search_location,
                purposes=user_pref.purposes or [],
                property_types=user_pref.property_types or [],
                amount_ranges_buy=user_pref.amount_ranges_buy or [],
                amount_ranges_rent=user_pref.amount_ranges_rent or [],
                residential_subtypes=user_pref.residential_subtypes or [],
                district=user_pref.location_district,
            )
            logger.info(f"  [{crawler.SITE_NAME}] returned {len(batch)} listings")
            # Tag each result with the full display location for storage
            for prop in batch:
                if not prop.exact_location:
                    prop.exact_location = display_location
            raw_results.extend(batch)
        except Exception as exc:
            logger.error(f"  [{crawler.SITE_NAME}] crawl failed: {exc}")
            # Per spec: if no data / error, move to next site immediately

    if not raw_results:
        logger.info("No listings found on any website — stopping.")
        return []

    # ── Persist + deduplicate ─────────────────────────────────────────────────
    new_listings: List[PropertyListing] = []
    seen_hashes = set()

    # Hashes already sent to this user
    already_sent_ids = {
        sl.listing_id
        for sl in db.query(SentListing)
                    .filter(SentListing.user_preference_id == user_pref.id)
                    .all()
    }
    already_sent_hashes = {
        rl.listing_hash
        for rl in db.query(PropertyListing)
                    .filter(PropertyListing.id.in_(already_sent_ids))
                    .all()
    } if already_sent_ids else set()

    for prop in raw_results:
        h = prop.generate_hash()

        # Skip cross-batch duplicates
        if h in seen_hashes:
            continue
        seen_hashes.add(h)

        # Skip listings already sent to this user
        if h in already_sent_hashes:
            continue

        # Upsert into DB (ignore if URL already exists globally)
        db_listing = db.query(PropertyListing).filter_by(listing_hash=h).first()
        if not db_listing:
            db_listing = PropertyListing(
                title=prop.title,
                exact_location=prop.exact_location,
                property_type=prop.property_type,
                residential_subtype=prop.residential_subtype,
                purpose=prop.purpose,
                price=prop.price,
                price_numeric=prop.price_numeric,
                website=prop.website,
                url=prop.url,
                listing_hash=h,
                search_location=display_location,
                description=prop.description,
            )
            db.add(db_listing)
            db.flush()  # get id without committing

        new_listings.append(db_listing)

    db.commit()
    logger.info(f"Crawl complete. New (unseen) listings: {len(new_listings)}")
    return new_listings


def select_listings_to_send(
    all_new: List[PropertyListing],
) -> tuple[List[PropertyListing], List[PropertyListing]]:
    """
    Apply the output-format rule:
    • > 3  → pick 3 random, rest go to Excel
    • 1–3  → send all, no Excel
    • 0    → return empty lists

    Returns (listings_to_inline, listings_for_excel).
    """
    if len(all_new) > 3:
        inline = random.sample(all_new, 3)
        excel  = [l for l in all_new if l not in inline]
        return inline, excel
    return all_new, []


def mark_as_sent(
    user_pref_id: int,
    listings: List[PropertyListing],
    db: Session,
) -> None:
    """Record that these listings were sent to this user."""
    for listing in listings:
        db.add(SentListing(user_preference_id=user_pref_id, listing_id=listing.id))
    db.commit()


# ── helpers ───────────────────────────────────────────────────────────────────
def _build_location_string(pref: UserPreference) -> str:
    """Full human-readable location: 'Maharashtra, Pune, Baner'."""
    parts = [pref.location_state, pref.location_district]
    if pref.location_town:
        parts.append(pref.location_town)
    return ", ".join(p for p in parts if p)


def _search_location_string(pref: UserPreference) -> str:
    """
    Most specific single place-name to use in site search URLs.
    Sites like 99acres, MagicBricks, etc. expect a city/town name,
    not a composite 'State, District, Town' string.
    Priority: town > district (state alone is too broad to be useful).
    """
    if pref.location_town:
        return pref.location_town
    return pref.location_district
