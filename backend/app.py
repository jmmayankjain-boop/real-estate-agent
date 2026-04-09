"""
Real Estate Listings Agent — FastAPI Backend
============================================
Endpoints:
  GET  /                        → serve frontend/index.html
  GET  /api/locations           → return india_locations.json
  POST /api/subscribe           → save user preference, trigger immediate crawl
  GET  /api/subscriptions/{id}  → view a subscription
  DELETE /api/subscriptions/{id}→ deactivate a subscription
"""

import json
import logging
import os
import re
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import List, Optional

import pytz
from fastapi import FastAPI, HTTPException, Depends, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, EmailStr, field_validator, model_validator
from sqlalchemy.orm import Session

from config          import settings
from models.database import (
    create_tables, get_db,
    UserPreference, PropertyListing, SessionLocal,
)
from services.scheduler_service import (
    start_scheduler, shutdown_scheduler,
    run_immediately, schedule_next_run,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s — %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)

IST = pytz.timezone("Asia/Kolkata")

# ─────────────────────────────────────────────────────────────────────────────
#  Startup / shutdown
# ─────────────────────────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    create_tables()
    start_scheduler()
    yield
    shutdown_scheduler()


app = FastAPI(
    title="Real Estate Listings Agent",
    description="Crawls 6 Indian real-estate websites and delivers listings via WhatsApp & Email.",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Serve frontend
FRONTEND_DIR = Path(__file__).parent.parent / "frontend"
if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


# ─────────────────────────────────────────────────────────────────────────────
#  Pydantic request models
# ─────────────────────────────────────────────────────────────────────────────

VALID_PROPERTY_TYPES   = {"Residential", "Commercial", "Agricultural"}
VALID_RESIDENTIAL_SUB  = {
    "1 BHK Flat", "2 BHK Flat", "3 BHK Flat",
    "4 and above BHK Flat", "Standalone house",
}
VALID_PURPOSES         = {"Buy", "Rent"}
VALID_FREQUENCIES      = {"3days", "7days", "30days"}
VALID_BUY_RANGES       = {
    "10k to 50L", "50L to 2 Cr", "2 Cr to 5 Cr",
    "5 Cr to 10Cr", "10 Cr to 50Cr", "50 Cr+",
}
VALID_RENT_RANGES      = {
    "Up to 5k", "5k to 10k", "10k to 25k", "25k to 50k", "50k+",
}

EMAIL_RE = re.compile(r"^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+$")
PHONE_RE = re.compile(r"^\+[1-9]\d{6,14}$")      # E.164 format, e.g. +919876543210


class SubscribeRequest(BaseModel):
    location_state:       str
    location_district:    str
    location_town:        Optional[str] = None

    property_types:       List[str]
    residential_subtypes: Optional[List[str]] = None
    purposes:             List[str]

    amount_ranges_buy:    Optional[List[str]] = None
    amount_ranges_rent:   Optional[List[str]] = None

    whatsapp_number:      str         # include country code, e.g. +919876543210
    email:                str
    frequency:            str         # "3days" | "7days" | "30days"

    # ── validators ────────────────────────────────────────────────────────────
    @field_validator("property_types")
    @classmethod
    def validate_property_types(cls, v):
        invalid = set(v) - VALID_PROPERTY_TYPES
        if invalid:
            raise ValueError(f"Invalid property types: {invalid}")
        if not v:
            raise ValueError("At least one property type is required")
        return v

    @field_validator("purposes")
    @classmethod
    def validate_purposes(cls, v):
        invalid = set(v) - VALID_PURPOSES
        if invalid:
            raise ValueError(f"Invalid purposes: {invalid}")
        if not v:
            raise ValueError("At least one purpose is required")
        return v

    @field_validator("frequency")
    @classmethod
    def validate_frequency(cls, v):
        if v not in VALID_FREQUENCIES:
            raise ValueError(f"frequency must be one of {VALID_FREQUENCIES}")
        return v

    @field_validator("email")
    @classmethod
    def validate_email(cls, v):
        if not EMAIL_RE.match(v):
            raise ValueError("Invalid email address")
        return v.lower()

    @field_validator("whatsapp_number")
    @classmethod
    def validate_whatsapp(cls, v):
        cleaned = v.replace(" ", "").replace("-", "")
        if not PHONE_RE.match(cleaned):
            raise ValueError(
                "WhatsApp number must be in E.164 format with country code, e.g. +919876543210"
            )
        return cleaned

    @model_validator(mode="after")
    def validate_amount_ranges(self):
        if "Buy" in self.purposes:
            if not self.amount_ranges_buy:
                raise ValueError("amount_ranges_buy is required when purpose includes 'Buy'")
            invalid = set(self.amount_ranges_buy) - VALID_BUY_RANGES
            if invalid:
                raise ValueError(f"Invalid buy ranges: {invalid}")

        if "Rent" in self.purposes:
            if not self.amount_ranges_rent:
                raise ValueError("amount_ranges_rent is required when purpose includes 'Rent'")
            invalid = set(self.amount_ranges_rent) - VALID_RENT_RANGES
            if invalid:
                raise ValueError(f"Invalid rent ranges: {invalid}")

        if "Residential" in self.property_types:
            if not self.residential_subtypes:
                raise ValueError(
                    "residential_subtypes is required when property_types includes 'Residential'"
                )
            invalid = set(self.residential_subtypes) - VALID_RESIDENTIAL_SUB
            if invalid:
                raise ValueError(f"Invalid residential subtypes: {invalid}")

        return self


# ─────────────────────────────────────────────────────────────────────────────
#  Routes
# ─────────────────────────────────────────────────────────────────────────────

@app.get("/", include_in_schema=False)
async def serve_frontend():
    index = FRONTEND_DIR / "index.html"
    if index.exists():
        return FileResponse(str(index))
    return JSONResponse({"message": "Real Estate Listings Agent API — see /docs"})


@app.get("/api/locations")
async def get_locations():
    """Return the India state → district → town hierarchy."""
    data_path = Path(__file__).parent / "data" / "india_locations.json"
    with open(data_path, "r", encoding="utf-8") as f:
        return json.load(f)


@app.post("/api/subscribe", status_code=201)
async def subscribe(payload: SubscribeRequest, db: Session = Depends(get_db)):
    """
    Save a user preference.
    Rules:
      • Same WhatsApp number ≤ 5 active subscriptions.
      • Same email ≤ 5 active subscriptions.
      • Triggers an immediate crawl (per spec: crawl whenever form is submitted).
      • Schedules the next recurring crawl.
    """
    # ── rate limits per phone / email ─────────────────────────────────────────
    wa_count = (
        db.query(UserPreference)
          .filter_by(whatsapp_number=payload.whatsapp_number, is_active=True)
          .count()
    )
    if wa_count >= 5:
        raise HTTPException(
            status_code=429,
            detail="This WhatsApp number already has 5 active subscriptions (maximum allowed).",
        )

    email_count = (
        db.query(UserPreference)
          .filter_by(email=payload.email, is_active=True)
          .count()
    )
    if email_count >= 5:
        raise HTTPException(
            status_code=429,
            detail="This email already has 5 active subscriptions (maximum allowed).",
        )

    # ── persist ───────────────────────────────────────────────────────────────
    pref = UserPreference(
        whatsapp_number     = payload.whatsapp_number,
        email               = payload.email,
        location_state      = payload.location_state,
        location_district   = payload.location_district,
        location_town       = payload.location_town,
        property_types      = payload.property_types,
        residential_subtypes= payload.residential_subtypes,
        purposes            = payload.purposes,
        amount_ranges_buy   = payload.amount_ranges_buy,
        amount_ranges_rent  = payload.amount_ranges_rent,
        frequency           = payload.frequency,
    )
    db.add(pref)
    db.commit()
    db.refresh(pref)

    # ── schedule next recurring run ────────────────────────────────────────────
    next_run = schedule_next_run(pref.id, pref.frequency)
    pref.next_crawl_at = next_run
    db.commit()

    # ── trigger immediate crawl (runs in background thread) ────────────────────
    run_immediately(pref.id)

    freq_label = {"3days": "3 days", "7days": "7 days", "30days": "30 days"}.get(
        pref.frequency, pref.frequency
    )

    return {
        "subscription_id": pref.id,
        "message": (
            "Subscription created! Your first crawl is running now. "
            f"After that, results will be sent every {freq_label} at 8:00 AM IST."
        ),
        "next_scheduled": next_run.isoformat(),
    }


@app.get("/api/subscriptions/{subscription_id}")
async def get_subscription(subscription_id: int, db: Session = Depends(get_db)):
    pref = db.query(UserPreference).filter_by(id=subscription_id).first()
    if not pref:
        raise HTTPException(status_code=404, detail="Subscription not found")
    return {
        "id":                 pref.id,
        "location_state":     pref.location_state,
        "location_district":  pref.location_district,
        "location_town":      pref.location_town,
        "property_types":     pref.property_types,
        "residential_subtypes": pref.residential_subtypes,
        "purposes":           pref.purposes,
        "amount_ranges_buy":  pref.amount_ranges_buy,
        "amount_ranges_rent": pref.amount_ranges_rent,
        "frequency":          pref.frequency,
        "is_active":          pref.is_active,
        "created_at":         pref.created_at.isoformat() if pref.created_at else None,
        "next_crawl_at":      pref.next_crawl_at.isoformat() if pref.next_crawl_at else None,
    }


@app.delete("/api/subscriptions/{subscription_id}", status_code=200)
async def cancel_subscription(subscription_id: int, db: Session = Depends(get_db)):
    pref = db.query(UserPreference).filter_by(id=subscription_id).first()
    if not pref:
        raise HTTPException(status_code=404, detail="Subscription not found")
    pref.is_active = False
    db.commit()

    from services.scheduler_service import cancel_jobs
    cancel_jobs(subscription_id)

    return {"message": f"Subscription #{subscription_id} cancelled."}


@app.get("/health")
async def health():
    return {"status": "ok", "timestamp": datetime.now(IST).isoformat()}
