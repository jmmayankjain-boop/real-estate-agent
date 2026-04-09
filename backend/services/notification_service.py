"""
Notification Service
--------------------
• Formats and sends WhatsApp messages via Twilio.
• Formats and sends HTML emails via SMTP.
• Generates a downloadable Excel file when there are >3 listings.
"""

import io
import logging
import smtplib
import tempfile
import os
from datetime import datetime
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import List, Optional

import pytz
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment

from config import settings
from models.database import PropertyListing, UserPreference

logger = logging.getLogger(__name__)

IST = pytz.timezone("Asia/Kolkata")


# ─────────────────────────────────────────────────────────────────────────────
#  Formatting helpers
# ─────────────────────────────────────────────────────────────────────────────

def _next_date_str(next_crawl_at: Optional[datetime]) -> str:
    if not next_crawl_at:
        return "Not scheduled"
    ist_dt = next_crawl_at.astimezone(IST) if next_crawl_at.tzinfo else IST.localize(next_crawl_at)
    return ist_dt.strftime("%-d %B %Y")


def _format_listing_text(listing: PropertyListing, index: int) -> str:
    """Plain-text block for a single listing (WhatsApp friendly)."""
    lines = [
        f"*Listing {index}*",
        f"📌 {listing.title}",
        f"📍 Location: {listing.exact_location}",
        f"🏠 Property Type: {listing.property_type}"
        + (f" – {listing.residential_subtype}" if listing.residential_subtype else ""),
        f"💼 Available For: {listing.purpose}",
        f"💰 Price: {listing.price}",
        f"🌐 Website: {listing.website}",
        f"🔗 {listing.url}",
    ]
    return "\n".join(lines)


def _format_listing_html(listing: PropertyListing, index: int) -> str:
    """HTML block for a single listing (email)."""
    subtype = f" – {listing.residential_subtype}" if listing.residential_subtype else ""
    return f"""
    <div style="border:1px solid #e0e0e0;border-radius:8px;padding:16px;margin-bottom:16px;">
      <h3 style="margin:0 0 8px;color:#1a1a2e;">Listing {index}: {listing.title}</h3>
      <table style="border-collapse:collapse;width:100%;font-size:14px;">
        <tr><td style="padding:4px 8px;color:#555;width:140px;">📍 Location</td>
            <td style="padding:4px 8px;">{listing.exact_location}</td></tr>
        <tr><td style="padding:4px 8px;color:#555;">🏠 Property Type</td>
            <td style="padding:4px 8px;">{listing.property_type}{subtype}</td></tr>
        <tr><td style="padding:4px 8px;color:#555;">💼 Available For</td>
            <td style="padding:4px 8px;">{listing.purpose}</td></tr>
        <tr><td style="padding:4px 8px;color:#555;">💰 Price</td>
            <td style="padding:4px 8px;font-weight:bold;color:#e63946;">{listing.price}</td></tr>
        <tr><td style="padding:4px 8px;color:#555;">🌐 Website</td>
            <td style="padding:4px 8px;">{listing.website}</td></tr>
        <tr><td style="padding:4px 8px;color:#555;">🔗 Link</td>
            <td style="padding:4px 8px;">
              <a href="{listing.url}" style="color:#457b9d;">View Property</a>
            </td></tr>
      </table>
    </div>
    """


# ─────────────────────────────────────────────────────────────────────────────
#  Excel export
# ─────────────────────────────────────────────────────────────────────────────

def generate_excel(listings: List[PropertyListing]) -> bytes:
    """Return an xlsx file as bytes containing all listings."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Property Listings"

    header_font  = Font(bold=True, color="FFFFFF")
    header_fill  = PatternFill("solid", fgColor="1A1A2E")
    header_align = Alignment(horizontal="center", vertical="center")

    headers = [
        "Title", "Location", "Property Type", "Sub-Type",
        "Available For", "Price", "Website", "Link", "Found On",
    ]
    for col, header in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col, value=header)
        cell.font   = header_font
        cell.fill   = header_fill
        cell.alignment = header_align

    col_widths = [40, 30, 18, 20, 14, 18, 18, 50, 14]
    for i, w in enumerate(col_widths, 1):
        ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = w

    for row, listing in enumerate(listings, 2):
        ws.cell(row=row, column=1, value=listing.title)
        ws.cell(row=row, column=2, value=listing.exact_location)
        ws.cell(row=row, column=3, value=listing.property_type)
        ws.cell(row=row, column=4, value=listing.residential_subtype or "")
        ws.cell(row=row, column=5, value=listing.purpose)
        ws.cell(row=row, column=6, value=listing.price)
        ws.cell(row=row, column=7, value=listing.website)
        link_cell = ws.cell(row=row, column=8, value=listing.url)
        link_cell.hyperlink = listing.url
        link_cell.style = "Hyperlink"
        ws.cell(row=row, column=9,
                value=listing.created_at.strftime("%d %b %Y") if listing.created_at else "")

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ─────────────────────────────────────────────────────────────────────────────
#  WhatsApp via Twilio
# ─────────────────────────────────────────────────────────────────────────────

def send_whatsapp(
    to_number: str,
    inline_listings: List[PropertyListing],
    excel_listings: List[PropertyListing],
    user_pref: UserPreference,
    next_crawl_at: Optional[datetime],
) -> bool:
    """
    Send a WhatsApp message. Returns True on success.
    Excel listings are noted in the message (attachment not supported via
    standard Twilio text messages; the email covers the Excel file).
    """
    if not settings.TWILIO_ACCOUNT_SID or not settings.TWILIO_AUTH_TOKEN:
        logger.warning("Twilio credentials not configured — skipping WhatsApp")
        return False

    try:
        from twilio.rest import Client
        client = Client(settings.TWILIO_ACCOUNT_SID, settings.TWILIO_AUTH_TOKEN)
    except ImportError:
        logger.error("twilio package not installed")
        return False

    # Build message body
    location = _location_str(user_pref)
    lines: List[str] = [
        "🏡 *Real Estate Listings Update*",
        f"📍 Location: {location}",
        f"🔍 Filters: {', '.join(user_pref.property_types or [])} | "
        f"{', '.join(user_pref.purposes or [])}",
        "",
    ]

    if not inline_listings:
        lines.append("No new listings available at this time.")
    else:
        for i, listing in enumerate(inline_listings, 1):
            lines.append(_format_listing_text(listing, i))
            lines.append("")

        if excel_listings:
            lines.append(
                f"📊 *{len(excel_listings)} more listings* have been sent to "
                f"your email ({user_pref.email}) as an Excel file."
            )
            lines.append("")

    lines.append(f"📅 Next update: {_next_date_str(next_crawl_at)}")

    body = "\n".join(lines)
    to_wa = f"whatsapp:{to_number}" if not to_number.startswith("whatsapp:") else to_number

    try:
        msg = client.messages.create(
            body=body,
            from_=settings.TWILIO_WHATSAPP_FROM,
            to=to_wa,
        )
        logger.info(f"WhatsApp sent to {to_number} — SID: {msg.sid}")
        return True
    except Exception as exc:
        logger.error(f"WhatsApp send failed: {exc}")
        return False


# ─────────────────────────────────────────────────────────────────────────────
#  Email via SMTP
# ─────────────────────────────────────────────────────────────────────────────

def send_email(
    to_email: str,
    inline_listings: List[PropertyListing],
    excel_listings: List[PropertyListing],
    user_pref: UserPreference,
    next_crawl_at: Optional[datetime],
) -> bool:
    """Send an HTML email, optionally attaching an Excel file. Returns True on success."""
    if not settings.SMTP_USER or not settings.SMTP_PASSWORD:
        logger.warning("SMTP credentials not configured — skipping email")
        return False

    location = _location_str(user_pref)
    subject = f"Real Estate Listings – {location}"

    # ── HTML body ─────────────────────────────────────────────────────────────
    listing_html = ""
    if not inline_listings:
        listing_html = "<p>No new listings available at this time.</p>"
    else:
        for i, listing in enumerate(inline_listings, 1):
            listing_html += _format_listing_html(listing, i)

    excel_note = ""
    if excel_listings:
        excel_note = (
            f"<p style='background:#fff3cd;padding:12px;border-radius:6px;'>"
            f"📊 <strong>{len(excel_listings)} additional listings</strong> are "
            f"attached as an Excel file.</p>"
        )

    html_body = f"""
    <!DOCTYPE html>
    <html>
    <head><meta charset="utf-8"></head>
    <body style="font-family:Arial,sans-serif;max-width:700px;margin:auto;padding:24px;color:#333;">
      <div style="background:#1a1a2e;padding:20px;border-radius:10px;margin-bottom:24px;">
        <h1 style="color:#fff;margin:0;font-size:22px;">🏡 Real Estate Listings Update</h1>
        <p style="color:#aaa;margin:6px 0 0;">
          📍 {location} &nbsp;|&nbsp;
          🔍 {', '.join(user_pref.property_types or [])} &nbsp;|&nbsp;
          {', '.join(user_pref.purposes or [])}
        </p>
      </div>

      {listing_html}
      {excel_note}

      <hr style="border:none;border-top:1px solid #eee;margin:24px 0;">
      <p style="color:#888;font-size:13px;">
        📅 <strong>Next update:</strong> {_next_date_str(next_crawl_at)}
      </p>
      <p style="color:#aaa;font-size:11px;">
        You are receiving this because you subscribed to Real Estate Listings Agent.
      </p>
    </body>
    </html>
    """

    # ── Compose MIME ──────────────────────────────────────────────────────────
    msg = MIMEMultipart("mixed")
    msg["Subject"] = subject
    msg["From"]    = settings.SMTP_FROM
    msg["To"]      = to_email

    alt_part = MIMEMultipart("alternative")
    alt_part.attach(MIMEText(html_body, "html", "utf-8"))
    msg.attach(alt_part)

    if excel_listings:
        xlsx_bytes = generate_excel(excel_listings)
        attachment = MIMEApplication(xlsx_bytes, Name="property_listings.xlsx")
        attachment["Content-Disposition"] = 'attachment; filename="property_listings.xlsx"'
        msg.attach(attachment)

    # ── Send ──────────────────────────────────────────────────────────────────
    try:
        with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=15) as server:
            server.ehlo()
            server.starttls()
            server.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
            server.sendmail(settings.SMTP_FROM, [to_email], msg.as_string())
        logger.info(f"Email sent to {to_email}")
        return True
    except Exception as exc:
        logger.error(f"Email send failed to {to_email}: {exc}")
        return False


# ── helpers ───────────────────────────────────────────────────────────────────
def _location_str(pref: UserPreference) -> str:
    parts = [pref.location_state, pref.location_district]
    if pref.location_town:
        parts.append(pref.location_town)
    return ", ".join(p for p in parts if p)
