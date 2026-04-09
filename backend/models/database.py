from sqlalchemy import (
    create_engine, Column, Integer, String, Float, Boolean,
    DateTime, ForeignKey, Text
)
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker, relationship
from sqlalchemy.types import JSON
from datetime import datetime
import sys, os

sys.path.append(os.path.dirname(os.path.dirname(__file__)))
from config import settings

engine = create_engine(
    settings.DATABASE_URL,
    connect_args={"check_same_thread": False}
)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


# ─────────────────────────────────────────────────────────────────────────────
class UserPreference(Base):
    """One row per form submission from the user."""
    __tablename__ = "user_preferences"

    id                  = Column(Integer, primary_key=True, index=True)
    whatsapp_number     = Column(String, nullable=False)
    email               = Column(String, nullable=False, index=True)

    location_state      = Column(String, nullable=False)
    location_district   = Column(String, nullable=False)
    location_town       = Column(String, nullable=True)

    # JSON arrays, e.g. ["Residential", "Commercial"]
    property_types      = Column(JSON, nullable=False)
    # e.g. ["1 BHK Flat", "2 BHK Flat"]  — only when Residential is selected
    residential_subtypes = Column(JSON, nullable=True)
    # e.g. ["Buy", "Rent"]
    purposes            = Column(JSON, nullable=False)
    # amount ranges for Buy and Rent kept separately
    amount_ranges_buy   = Column(JSON, nullable=True)
    amount_ranges_rent  = Column(JSON, nullable=True)

    # "3days" | "7days" | "30days"
    frequency           = Column(String, nullable=False, default="7days")
    is_active           = Column(Boolean, default=True)
    created_at          = Column(DateTime, default=datetime.utcnow)
    next_crawl_at       = Column(DateTime, nullable=True)

    sent_listings = relationship("SentListing", back_populates="user_preference",
                                 cascade="all, delete-orphan")


# ─────────────────────────────────────────────────────────────────────────────
class PropertyListing(Base):
    """Deduplicated listing fetched from any of the 6 websites."""
    __tablename__ = "property_listings"

    id                  = Column(Integer, primary_key=True, index=True)
    title               = Column(String)
    exact_location      = Column(String)
    property_type       = Column(String)          # Residential / Commercial / Agricultural
    residential_subtype = Column(String, nullable=True)
    purpose             = Column(String)          # Buy | Rent
    price               = Column(String)          # human-readable
    price_numeric       = Column(Float, nullable=True)
    website             = Column(String)
    url                 = Column(String, unique=True)
    listing_hash        = Column(String, unique=True, index=True)  # MD5 for dedup
    search_location     = Column(String)          # state/district/town used in search
    description         = Column(Text, nullable=True)
    created_at          = Column(DateTime, default=datetime.utcnow)

    sent_listings = relationship("SentListing", back_populates="listing")


# ─────────────────────────────────────────────────────────────────────────────
class SentListing(Base):
    """Tracks which listing was already sent to which user — avoids re-sending."""
    __tablename__ = "sent_listings"

    id                  = Column(Integer, primary_key=True, index=True)
    user_preference_id  = Column(Integer, ForeignKey("user_preferences.id"), nullable=False)
    listing_id          = Column(Integer, ForeignKey("property_listings.id"), nullable=False)
    sent_at             = Column(DateTime, default=datetime.utcnow)

    user_preference = relationship("UserPreference", back_populates="sent_listings")
    listing         = relationship("PropertyListing", back_populates="sent_listings")


# ─────────────────────────────────────────────────────────────────────────────
def create_tables():
    Base.metadata.create_all(bind=engine)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
