from __future__ import annotations

import json
import csv
import io
import ipaddress
import math
import os
import secrets
import shutil
import sqlite3
import tempfile
import zipfile
import uuid
import hmac
import hashlib
import re
import random
from difflib import SequenceMatcher
from collections import Counter
from datetime import datetime, timedelta, timezone
from functools import wraps, lru_cache
from pathlib import Path
from urllib.parse import urlparse, quote_plus

import qrcode
from PIL import Image, ImageOps, UnidentifiedImageError
from flask import (
    Flask, abort, flash, g, jsonify, redirect, render_template, request,
    send_file, send_from_directory, session, url_for
)
from markupsafe import Markup
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.datastructures import FileStorage
from werkzeug.utils import secure_filename
# Materialize the compressed gallery on services that use dashboard build commands
# instead of the repository's render.yaml. The regular Render build has already
# cached the images, so this fallback normally completes immediately. Any source
# failures are non-fatal and the templates retain image fallbacks.
import importlib as _pm_importlib
import photo_rails as _pm_photo_rails
_pm_gallery_dir = Path(__file__).resolve().parent / "static" / "img" / "gallery"
if not any(_pm_gallery_dir.glob("*.webp")):
    try:
        from cache_gallery_images import run as _pm_run_gallery_cache
        _pm_run_gallery_cache(only_missing=True)
        _pm_photo_rails = _pm_importlib.reload(_pm_photo_rails)
    except Exception as _pm_gallery_exc:
        print(f"WARNING: PataMahali gallery cache could not be built at startup: {_pm_gallery_exc}")
PHOTO_SECTIONS = _pm_photo_rails.PHOTO_SECTIONS
from source_listings import SOURCE_PROPERTY_SEEDS, SOURCE_PUBLIC_DESCRIPTIONS, SOURCE_UNIT_OPTIONS
from search_intent import interpret_search, normalize_text
from places import (
    COUNTY_CONSTITUENCIES, COUNTY_SUMMARIES, FINE_AREAS, all_known_localities,
    county_by_slug, county_fine_areas, constituency_by_slug, selector_data,
    slugify, ward_map
)
from werkzeug.middleware.proxy_fix import ProxyFix

BASE_DIR = Path(__file__).resolve().parent
configured_data_dir = Path(os.environ.get("DATA_DIR", "/var/data" if (os.environ.get("RENDER_SERVICE_ID") or os.environ.get("RENDER")) else str(BASE_DIR / "instance")))
BUILD_ID = "source-inventory-v3-20261222"
try:
    configured_data_dir.mkdir(parents=True, exist_ok=True)
    DATA_DIR = configured_data_dir
except OSError as exc:
    # Avoid failing the whole web service if a Render disk path is configured before
    # a disk is mounted. This fallback is ephemeral; see README for production setup.
    DATA_DIR = BASE_DIR / "instance"
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    print(f"WARNING: Could not use DATA_DIR={configured_data_dir}: {exc}. Using {DATA_DIR}; add a persistent Render disk.")

DB_PATH = DATA_DIR / "patamahali.sqlite3"
BACKUP_DIR = DATA_DIR / "backups"
LISTING_UPLOAD_DIR = DATA_DIR / "uploads" / "listings"
PRIVATE_DOC_DIR = DATA_DIR / "private_documents"
BRANDING_DIR = DATA_DIR / "uploads" / "branding"
PROMO_DIR = DATA_DIR / "uploads" / "promotions"
SOURCE_LISTING_UPLOAD_DIR = DATA_DIR / "uploads" / "source-listings"
for directory in (BACKUP_DIR, LISTING_UPLOAD_DIR, PRIVATE_DOC_DIR, BRANDING_DIR, PROMO_DIR, SOURCE_LISTING_UPLOAD_DIR):
    directory.mkdir(parents=True, exist_ok=True)

ADMIN_PATH = "promise212324"  # Fixed private admin entry; do not configure through Render variables.
ADMIN_ROOT = "/" + ADMIN_PATH
MAX_UPLOAD_BYTES = int(os.environ.get("MAX_UPLOAD_BYTES", str(100 * 1024 * 1024)))
MAX_FILE_BYTES = int(os.environ.get("MAX_FILE_BYTES", str(12 * 1024 * 1024)))
MAX_LISTING_IMAGES = 12
ALLOWED_IMAGE_EXTENSIONS = {"jpg", "jpeg", "png", "webp"}
ALLOWED_DOC_EXTENSIONS = {"jpg", "jpeg", "png", "webp", "pdf"}

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
app.config.update(
    MAX_CONTENT_LENGTH=MAX_UPLOAD_BYTES,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=bool(os.environ.get("RENDER_SERVICE_ID") or os.environ.get("RENDER")),
    PERMANENT_SESSION_LIFETIME=timedelta(days=14),
)


def load_secret_key() -> str:
    env_key = os.environ.get("SECRET_KEY")
    if env_key:
        return env_key
    key_file = DATA_DIR / ".secret_key"
    if key_file.exists():
        return key_file.read_text(encoding="utf-8").strip()
    value = secrets.token_urlsafe(48)
    key_file.write_text(value, encoding="utf-8")
    try:
        key_file.chmod(0o600)
    except OSError:
        pass
    return value


app.secret_key = load_secret_key()

DEFAULT_SETTINGS = {
    "site_name": "PataMahali",
    "tagline": "Find the right place.",
    "site_description": "House hunting in Kenya made easier: find houses, bedsitters and apartments for rent, homes for sale, land and plots, shops, offices, warehouses and short stays across all 47 counties. Search by county, constituency, ward and neighbourhood on PataMahali.",
    "brand_primary": "#6A1B35",
    "brand_accent": "#D6A7B3",
    "public_theme": "signature",
    "github_backup_enabled": "0",
    "site_logo": "",
    "show_landing_qr_enabled": "1",
    "show_visitor_counter_enabled": "1",
    "show_partner_directory_enabled": "1",
    "category_enabled_residential": "1",
    "category_enabled_short_stay": "1",
    "category_enabled_commercial": "1",
    "category_enabled_industrial": "1",
    "category_enabled_land_sale": "1",
    "category_enabled_property_sale": "1",
    "market_discoveries_enabled": "0",
    "promo_enabled": "0",
    "promo_title": "",
    "promo_text": "",
    "promo_link": "",
    "promo_link_label": "Learn more",
    "promo_video_url": "",
    "promo_image": "",
    "header_links_enabled": "0",
    "header_links": "",
    "management_url": "",
    "support_phone": "",
    "support_email": "",
    "social_instagram_enabled": "0", "social_instagram_url": "",
    "social_facebook_enabled": "0", "social_facebook_url": "",
    "social_tiktok_enabled": "0", "social_tiktok_url": "",
    "social_youtube_enabled": "0", "social_youtube_url": "",
    "social_linkedin_enabled": "0", "social_linkedin_url": "",
    "social_x_enabled": "0", "social_x_url": "",
    "payment_method": "M-Pesa",
    "payment_paybill": "",
    "payment_account": "",
    "payment_phone": "",
    "payment_instructions": "Pay the listing fee using the verified details below, then enter your payment reference. Your listing stays private until the payment and property checks are approved.",
    "fee_residential": "500",
    "fee_short_stay": "700",
    "fee_commercial": "1000",
    "fee_industrial": "1500",
    "fee_land_sale": "1000",
    "fee_property_sale": "1000",
    "fee_featured": "300",
    "boost_fee_vip": "1000",
    "boost_fee_vvip": "2500",
    "boost_duration_days_vip": "7",
    "boost_duration_days_vvip": "14",
    "listing_expiry_days": "30",
    "public_base_url": os.environ.get("PUBLIC_BASE_URL", "https://trorinovationstech.co.ke"),
    "terms_notice": "Never pay a deposit before independently confirming the property and the person receiving payment.",
}

CATEGORY_META = {
    "residential": {"label": "Homes & rentals", "short": "Homes", "description": "Bedsitters, studios, apartments and family homes.", "fee": "fee_residential", "types": ["Bedsitter", "Studio", "1-bedroom apartment", "2-bedroom apartment", "3+ bedroom house", "Maisonette", "Townhouse", "Furnished apartment", "Other home"]},
    "short_stay": {"label": "Hotels & short stays", "short": "Stays", "description": "Hotels, BnBs, guest houses and furnished stays.", "fee": "fee_short_stay", "types": ["Hotel room", "BnB", "Guest house", "Holiday home", "Serviced apartment", "Other stay"]},
    "commercial": {"label": "Shops & business premises", "short": "Shops & offices", "description": "Shops, stalls, offices and business premises.", "fee": "fee_commercial", "types": ["Shop", "Stall", "Office", "Showroom", "Restaurant space", "Workshop", "Other commercial space"]},
    "industrial": {"label": "Warehouses & industrial", "short": "Warehouses", "description": "Godowns, warehouses, yards and logistics space.", "fee": "fee_industrial", "types": ["Warehouse / godown", "Storage unit", "Industrial yard", "Workshop", "Logistics facility", "Other industrial space"]},
    "land_sale": {"label": "Land & plots", "short": "Land", "description": "Plots and land listings with location and terms.", "fee": "fee_land_sale", "types": ["Residential plot", "Agricultural land", "Commercial plot", "Industrial land", "Other land"]},
    "property_sale": {"label": "Property for sale", "short": "For sale", "description": "Homes, buildings and investment property for sale.", "fee": "fee_property_sale", "types": ["House for sale", "Apartment for sale", "Commercial building", "Apartment block", "Mixed-use property", "Other property"]},
}
PRICE_PERIODS = ["per month", "per night", "per day", "per year", "total price", "per square foot"]

# Human-readable search intent hubs. Each page combines a real category with the
# existing Kenya location hierarchy; pages without live matches are kept out of
# the index until there is useful inventory, rather than manufacturing fake listings.
SEO_CATEGORY_PAGES = {
    "real-estate-kenya": {"category": "all", "label": "Real Estate and Property in Kenya", "short": "Real estate", "description": "Explore property and real estate in Kenya, including houses and rooms to rent, furnished accommodation, hotels, land and plots, homes for sale, shops, offices, warehouses and student housing. Search by county, town, estate or neighbourhood and contact the advertiser for current details."},
    "rentals-kenya": {"category": "residential", "label": "Houses, Rooms and Bedsitters for Rent", "short": "Rentals", "description": "Find houses to rent, rooms to let, bedsitters, single rooms, studio flats, apartments, maisonettes, townhouses and affordable homes across Kenya. Search by county, estate and neighbourhood, then compare the advertised rent and details supplied by each landlord or agent."},
    "airbnb-kenya": {"category": "short_stay", "label": "Airbnb and Short-Stay Accommodation in Kenya", "short": "Airbnb & stays", "description": "Explore Airbnb-style stays, furnished apartments, daily and nightly rentals, holiday homes, serviced apartments and homestays across Kenya. Check the location, accommodation details, price and host information before arranging a stay."},
    "property-for-sale-kenya": {"category": "property_sale", "label": "Houses, Apartments and Property for Sale", "short": "Property for sale", "description": "Search houses, apartments, maisonettes, townhouses, villas, buildings and investment property for sale in Kenya. Compare advertised prices, location and property details, and independently verify ownership and transaction documents before paying."},
    "land-for-sale-kenya": {"category": "land_sale", "label": "Land, Plots and Farms for Sale", "short": "Land & plots", "description": "Explore residential plots, agricultural land, farms, commercial plots and other land parcels for sale across Kenya. Compare location, acreage, asking price and the details supplied by each advertiser. Independently verify title, boundaries and restrictions before any payment."},
    "commercial-property-kenya": {"category": "commercial", "label": "Shops, Offices and Commercial Property", "short": "Commercial space", "description": "Search shops, stalls, offices, showrooms, restaurant space, workshops and other commercial premises in Kenya. Narrow by county, town and neighbourhood, then confirm rent, permitted use, access and other terms with the advertiser."},
    "student-accommodation-kenya": {"category": "student_accommodation", "label": "Student Accommodation, Hostels and Campus Housing", "short": "Student housing", "description": "Find student rooms, hostels, campus accommodation, bedsitters and shared housing near colleges and universities in Kenya. Compare the location, room type, rent, facilities and distance to campus, and confirm availability directly with the accommodation provider."},
    "hotels-guesthouses-kenya": {"category": "short_stay", "label": "Hotels, Guest Houses and Lodges in Kenya", "short": "Hotels & guest houses", "description": "Discover hotel rooms, guest houses, guesthouses, lodges, BnBs, motels, resorts and serviced accommodation across Kenya. Review the advertised location, room details and price, then confirm availability and booking terms with the host."},
    "warehouses-godowns-kenya": {"category": "industrial", "label": "Warehouses, Godowns and Industrial Space", "short": "Warehouses & godowns", "description": "Search warehouses, godowns, storage facilities, industrial yards, workshops, factory space and logistics premises across Kenya. Compare location, floor area, access and asking price, then confirm suitability and terms with the advertiser."},
}
SEO_CATEGORY_ALIASES = {
    "homes-for-rent": "rentals-kenya",
    "hotels-and-short-stays": "hotels-guesthouses-kenya",
    "shops-and-commercial-property": "commercial-property-kenya",
    "warehouses-and-godowns": "warehouses-godowns-kenya",
    "land-and-plots-for-sale": "land-for-sale-kenya",
    "houses-and-property-for-sale": "property-for-sale-kenya",
}

# Indicative planning ranges for a new website/app request. These are estimates,
# not binding quotes; the final scope and price are confirmed with the requester.
SITE_BUILD_TYPES = {
    "business-website": {"label": "Business website", "min": 10000, "max": 20000},
    "online-store": {"label": "Online shop / e-commerce", "min": 22000, "max": 45000},
    "product-catalogue": {"label": "Product or service catalogue", "min": 15000, "max": 30000},
    "directory": {"label": "Business or service directory", "min": 25000, "max": 55000},
    "marketplace": {"label": "Online marketplace", "min": 45000, "max": 90000},
    "booking-platform": {"label": "Booking or reservations website", "min": 30000, "max": 65000},
    "web-app": {"label": "Web application / portal", "min": 35000, "max": 75000},
    "mobile-app": {"label": "Mobile application", "min": 50000, "max": 110000},
    "redesign": {"label": "Redesign an existing site", "min": 8000, "max": 22000},
    "automation": {"label": "Business automation / integrations", "min": 15000, "max": 40000},
    "seo": {"label": "SEO and search visibility", "min": 10000, "max": 30000},
    "other": {"label": "Something else", "min": 10000, "max": 40000},
}
SITE_BUILD_PAGE_RANGES = {
    "1-5": (0, 0), "6-10": (4000, 8000),
    "11-20": (10000, 20000), "21+": (20000, 35000),
}
SITE_BUILD_COMPLEXITY = {
    "basic": (0, 0), "standard": (6000, 12000), "advanced": (15000, 30000),
}
SITE_BUILD_CONTENT = {
    "ready": (0, 0), "some-help": (2500, 6000), "need-help": (5000, 12000),
}
SITE_BUILD_TIMELINE = {"flexible": 1.0, "normal": 1.05, "urgent": 1.2}
SITE_BUILD_FEATURES = {
    "payments": {"label": "Online payments / M-PESA", "min": 5000, "max": 12000},
    "accounts": {"label": "Customer or member accounts", "min": 4000, "max": 9000},
    "catalogue": {"label": "Product, service or property catalogue", "min": 4000, "max": 10000},
    "booking": {"label": "Bookings and appointments", "min": 5000, "max": 12000},
    "inventory": {"label": "Inventory / stock management", "min": 6000, "max": 14000},
    "delivery": {"label": "Delivery, dispatch or tracking", "min": 5000, "max": 12000},
    "maps": {"label": "Maps and location search", "min": 2500, "max": 6000},
    "dashboard": {"label": "Admin dashboard and reports", "min": 5000, "max": 12000},
    "whatsapp": {"label": "WhatsApp / email notifications", "min": 2000, "max": 5000},
}
TOROR_NETWORK_LINKS = [
    {"label": "Travel, tours & group retreats", "description": "Travel planning, experiences and events", "url": "https://travel.trorinovationstech.co.ke/"},
    {"label": "OEdge rides & delivery", "description": "Rides, moving, delivery and errands", "url": "https://oedge.onrender.com/services"},
    {"label": "TRT furniture & interiors", "description": "Furniture, lighting and home interiors", "url": "https://trt-isfa.onrender.com/"},
    {"label": "Luxhari fashion", "description": "Fashion, modelling and accessories", "url": "https://luxhari.onrender.com/"},
    {"label": "Denmart online supermarket", "description": "Groceries, drinks and household shopping", "url": "https://denmart.co.ke/"},
    {"label": "Toror apps & downloads", "description": "Android applications and digital releases", "url": "https://apps.trorinovationstech.co.ke/"},
    {"label": "Barcode tools", "description": "Barcode and product-data tools", "url": "https://barcode.trorinovationstech.co.ke/"},
]

def calculate_site_build_estimate(form):
    """Recalculate the indicative estimate server-side; never trust browser totals."""
    project_type = str(form.get("project_type", "business-website")).strip()
    project = SITE_BUILD_TYPES.get(project_type, SITE_BUILD_TYPES["other"])
    low, high = project["min"], project["max"]
    page_low, page_high = SITE_BUILD_PAGE_RANGES.get(str(form.get("pages_count", "1-5")), (0, 0))
    level_low, level_high = SITE_BUILD_COMPLEXITY.get(str(form.get("complexity", "basic")), (0, 0))
    content_low, content_high = SITE_BUILD_CONTENT.get(str(form.get("content_status", "ready")), (0, 0))
    low += page_low + level_low + content_low
    high += page_high + level_high + content_high
    selected_features = set(form.getlist("features") if hasattr(form, "getlist") else form.get("features", []))
    for feature in selected_features:
        config = SITE_BUILD_FEATURES.get(str(feature))
        if config:
            low += config["min"]
            high += config["max"]
    multiplier = SITE_BUILD_TIMELINE.get(str(form.get("timeline", "flexible")), 1.0)
    low = int(round(low * multiplier / 500) * 500)
    high = int(round(high * multiplier / 500) * 500)
    return max(0, low), max(low, high)

RECOVERY_QUESTIONS = (
    "What was the name of your first school?",
    "What town or village did you grow up in?",
    "What was the name of your first employer?",
    "What is your private recovery phrase?",
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role TEXT NOT NULL DEFAULT 'seeker',
    account_type TEXT NOT NULL DEFAULT 'seeker',
    full_name TEXT NOT NULL,
    business_name TEXT NOT NULL DEFAULT '',
    email TEXT UNIQUE,
    phone TEXT NOT NULL DEFAULT '',
    contact_preference TEXT NOT NULL DEFAULT 'whatsapp',
    website_url TEXT NOT NULL DEFAULT '',
    social_url TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL,
    identity_type TEXT NOT NULL DEFAULT 'national_id',
    identity_front TEXT NOT NULL DEFAULT '',
    identity_back TEXT NOT NULL DEFAULT '',
    verified INTEGER NOT NULL DEFAULT 0,
    suspended INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    last_login TEXT NOT NULL DEFAULT '',
    recovery_question TEXT NOT NULL DEFAULT '',
    recovery_answer_hash TEXT NOT NULL DEFAULT '',
    recovery_updated_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS listings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER NOT NULL,
    category TEXT NOT NULL,
    property_type TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    price_amount REAL NOT NULL DEFAULT 0,
    price_period TEXT NOT NULL DEFAULT 'per month',
    deposit_amount REAL,
    bedrooms INTEGER,
    bathrooms INTEGER,
    floor_area TEXT NOT NULL DEFAULT '',
    amenities TEXT NOT NULL DEFAULT '',
    water_quality TEXT NOT NULL DEFAULT '',
    location_name TEXT NOT NULL,
    county TEXT NOT NULL DEFAULT '',
    constituency TEXT NOT NULL DEFAULT '',
    ward TEXT NOT NULL DEFAULT '',
    local_area TEXT NOT NULL DEFAULT '',
    external_url TEXT NOT NULL DEFAULT '',
    boost_tier TEXT NOT NULL DEFAULT '',
    landmarks TEXT NOT NULL DEFAULT '',
    latitude REAL,
    longitude REAL,
    property_condition TEXT NOT NULL DEFAULT '',
    images TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'pending',
    approval_status TEXT NOT NULL DEFAULT 'pending',
    payment_status TEXT NOT NULL DEFAULT 'pending',
    payment_reference TEXT NOT NULL DEFAULT '',
    fee_amount REAL NOT NULL DEFAULT 0,
    property_verified INTEGER NOT NULL DEFAULT 0,
    featured_until TEXT NOT NULL DEFAULT '',
    posted_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_confirmed_at TEXT NOT NULL DEFAULT '',
    expires_at TEXT NOT NULL DEFAULT '',
    renewal_payment_status TEXT NOT NULL DEFAULT 'none',
    renewal_payment_reference TEXT NOT NULL DEFAULT '',
    renewal_submitted_at TEXT NOT NULL DEFAULT '',
    renewal_count INTEGER NOT NULL DEFAULT 0,
    archived_at TEXT NOT NULL DEFAULT '',
    is_sample INTEGER NOT NULL DEFAULT 0,
    admin_rank INTEGER NOT NULL DEFAULT 0,
    views INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY(owner_id) REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS interests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    listing_id INTEGER NOT NULL,
    seeker_id INTEGER,
    full_name TEXT NOT NULL,
    phone TEXT NOT NULL,
    email TEXT NOT NULL DEFAULT '',
    message TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'new',
    created_at TEXT NOT NULL,
    FOREIGN KEY(listing_id) REFERENCES listings(id)
);
CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    listing_id INTEGER NOT NULL,
    reporter_id INTEGER,
    reporter_name TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL,
    resolved_at TEXT NOT NULL DEFAULT '',
    FOREIGN KEY(listing_id) REFERENCES listings(id)
);
CREATE TABLE IF NOT EXISTS visitor_sessions (
    visitor_key TEXT PRIMARY KEY,
    user_id INTEGER,
    role TEXT NOT NULL DEFAULT 'visitor',
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    last_path TEXT NOT NULL DEFAULT '/',
    referrer TEXT NOT NULL DEFAULT '',
    device TEXT NOT NULL DEFAULT 'Unknown',
    page_views INTEGER NOT NULL DEFAULT 0,
    visit_count INTEGER NOT NULL DEFAULT 1,
    last_visit_at TEXT NOT NULL DEFAULT '',
    contact_name TEXT NOT NULL DEFAULT '',
    contact_phone TEXT NOT NULL DEFAULT '',
    latitude_approx REAL,
    longitude_approx REAL,
    location_shared INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY(user_id) REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS visitor_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    visitor_key TEXT NOT NULL,
    user_id INTEGER,
    event_type TEXT NOT NULL,
    path TEXT NOT NULL DEFAULT '',
    details TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ratings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    listing_id INTEGER NOT NULL,
    reviewer_id INTEGER NOT NULL,
    stars INTEGER NOT NULL CHECK(stars BETWEEN 1 AND 5),
    review TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE(listing_id, reviewer_id),
    FOREIGN KEY(listing_id) REFERENCES listings(id),
    FOREIGN KEY(reviewer_id) REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_id INTEGER,
    action TEXT NOT NULL,
    target_type TEXT NOT NULL DEFAULT '',
    target_id TEXT NOT NULL DEFAULT '',
    details TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS auth_attempts (
    identity_key TEXT PRIMARY KEY,
    window_started TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS boost_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    listing_id INTEGER NOT NULL,
    owner_id INTEGER NOT NULL,
    tier TEXT NOT NULL CHECK(tier IN ('vip','vvip')),
    fee_amount REAL NOT NULL DEFAULT 0,
    payment_reference TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    admin_note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(listing_id) REFERENCES listings(id),
    FOREIGN KEY(owner_id) REFERENCES users(id)
);
CREATE INDEX IF NOT EXISTS idx_boost_requests_status ON boost_requests(status, created_at);
CREATE TABLE IF NOT EXISTS market_discoveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'residential',
    property_type TEXT NOT NULL DEFAULT 'Apartment',
    price_amount REAL,
    price_period TEXT NOT NULL DEFAULT 'per month',
    location_name TEXT NOT NULL DEFAULT '',
    bedrooms INTEGER,
    bathrooms INTEGER,
    summary TEXT NOT NULL DEFAULT '',
    source_name TEXT NOT NULL DEFAULT '',
    source_url TEXT NOT NULL DEFAULT '',
    image_url TEXT NOT NULL DEFAULT '',
    social_url TEXT NOT NULL DEFAULT '',
    source_checked_at TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    display_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_listings_public ON listings(status, approval_status, payment_status, category);
CREATE INDEX IF NOT EXISTS idx_listings_owner ON listings(owner_id, posted_at);
CREATE INDEX IF NOT EXISTS idx_interests_listing ON interests(listing_id, created_at);
CREATE INDEX IF NOT EXISTS idx_visitor_events_time ON visitor_events(created_at);
CREATE TABLE IF NOT EXISTS site_errors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    status_code INTEGER NOT NULL DEFAULT 500,
    method TEXT NOT NULL DEFAULT '',
    path TEXT NOT NULL DEFAULT '',
    endpoint TEXT NOT NULL DEFAULT '',
    details TEXT NOT NULL DEFAULT '',
    user_id INTEGER,
    user_agent TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    resolved_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_site_errors_status ON site_errors(status, created_at);
CREATE TABLE IF NOT EXISTS site_reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    reviewer_id INTEGER NOT NULL UNIQUE,
    stars INTEGER NOT NULL CHECK(stars BETWEEN 1 AND 5),
    review TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    FOREIGN KEY(reviewer_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_site_reviews_time ON site_reviews(created_at);
CREATE TABLE IF NOT EXISTS site_build_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    phone TEXT NOT NULL,
    email TEXT NOT NULL DEFAULT '',
    business_name TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    project_type TEXT NOT NULL,
    pages_count TEXT NOT NULL DEFAULT '1-5',
    complexity TEXT NOT NULL DEFAULT 'basic',
    features_json TEXT NOT NULL DEFAULT '[]',
    content_status TEXT NOT NULL DEFAULT 'ready',
    domain_status TEXT NOT NULL DEFAULT 'not-sure',
    timeline TEXT NOT NULL DEFAULT 'flexible',
    budget_range TEXT NOT NULL DEFAULT 'not-sure',
    project_summary TEXT NOT NULL,
    estimated_min INTEGER NOT NULL DEFAULT 0,
    estimated_max INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'New',
    admin_note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_site_build_requests_status ON site_build_requests(status, created_at);
CREATE TABLE IF NOT EXISTS source_listings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_key TEXT NOT NULL UNIQUE,
    category TEXT NOT NULL DEFAULT 'residential',
    property_type TEXT NOT NULL DEFAULT 'Other home',
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    price_amount REAL NOT NULL DEFAULT 0,
    price_period TEXT NOT NULL DEFAULT 'per month',
    bedrooms INTEGER,
    bathrooms INTEGER,
    floor_area TEXT NOT NULL DEFAULT '',
    location_name TEXT NOT NULL,
    county TEXT NOT NULL DEFAULT '',
    local_area TEXT NOT NULL DEFAULT '',
    image_url TEXT NOT NULL DEFAULT '',
    source_url TEXT NOT NULL,
    source_name TEXT NOT NULL,
    advertiser TEXT NOT NULL DEFAULT '',
    source_reference TEXT NOT NULL DEFAULT '',
    source_added_at TEXT NOT NULL DEFAULT '',
    source_checked_at TEXT NOT NULL DEFAULT '',
    gallery_images TEXT NOT NULL DEFAULT '[]',
    unit_options TEXT NOT NULL DEFAULT '[]',
    active INTEGER NOT NULL DEFAULT 1,
    display_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_source_listings_public ON source_listings(active, category, county, local_area, price_amount);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def connect_db(path: Path = DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


def init_db() -> None:
    with connect_db() as conn:
        conn.executescript(SCHEMA)
        # Forward-only, additive schema migrations keep existing Render SQLite databases usable.
        migrations = {
            "users": {
                "contact_preference": "TEXT NOT NULL DEFAULT 'whatsapp'",
                "website_url": "TEXT NOT NULL DEFAULT ''",
                "social_url": "TEXT NOT NULL DEFAULT ''",
                "recovery_question": "TEXT NOT NULL DEFAULT ''",
                "recovery_answer_hash": "TEXT NOT NULL DEFAULT ''",
                "recovery_updated_at": "TEXT NOT NULL DEFAULT ''",
            },
            "listings": {
                "water_quality": "TEXT NOT NULL DEFAULT ''",
                "county": "TEXT NOT NULL DEFAULT ''",
                "constituency": "TEXT NOT NULL DEFAULT ''",
                "ward": "TEXT NOT NULL DEFAULT ''",
                "local_area": "TEXT NOT NULL DEFAULT ''",
                "external_url": "TEXT NOT NULL DEFAULT ''",
                "boost_tier": "TEXT NOT NULL DEFAULT ''",
                "expires_at": "TEXT NOT NULL DEFAULT ''",
                "renewal_payment_status": "TEXT NOT NULL DEFAULT 'none'",
                "renewal_payment_reference": "TEXT NOT NULL DEFAULT ''",
                "renewal_submitted_at": "TEXT NOT NULL DEFAULT ''",
                "renewal_count": "INTEGER NOT NULL DEFAULT 0",
                "archived_at": "TEXT NOT NULL DEFAULT ''",
                "is_sample": "INTEGER NOT NULL DEFAULT 0",
                "admin_rank": "INTEGER NOT NULL DEFAULT 0",
            },
            "visitor_sessions": {
                "visit_count": "INTEGER NOT NULL DEFAULT 1",
                "last_visit_at": "TEXT NOT NULL DEFAULT ''",
                "contact_name": "TEXT NOT NULL DEFAULT ''",
                "contact_phone": "TEXT NOT NULL DEFAULT ''",
                "traffic_class": "TEXT NOT NULL DEFAULT 'legacy_unknown'",
                "engaged": "INTEGER NOT NULL DEFAULT 0",
                "engaged_at": "TEXT NOT NULL DEFAULT ''",
                "network_fingerprint": "TEXT NOT NULL DEFAULT ''",
                "user_agent_hash": "TEXT NOT NULL DEFAULT ''",
            },
            "source_listings": {
                "gallery_images": "TEXT NOT NULL DEFAULT '[]'",
                "unit_options": "TEXT NOT NULL DEFAULT '[]'",
                "permission_granted": "INTEGER NOT NULL DEFAULT 0",
                "availability_confirmed": "INTEGER NOT NULL DEFAULT 0",
                "advertiser_authorized": "INTEGER NOT NULL DEFAULT 0",
                "location_confirmed": "INTEGER NOT NULL DEFAULT 0",
                "permission_notes": "TEXT NOT NULL DEFAULT ''",
                "contact_phone": "TEXT NOT NULL DEFAULT ''",
                "contact_email": "TEXT NOT NULL DEFAULT ''",
                "import_batch": "TEXT NOT NULL DEFAULT ''",
                "verified_at": "TEXT NOT NULL DEFAULT ''",
                "fresh_until": "TEXT NOT NULL DEFAULT ''",
                "public_source_lead": "INTEGER NOT NULL DEFAULT 0",
                "lead_expires_at": "TEXT NOT NULL DEFAULT ''",
            },
        }
        for table, columns in migrations.items():
            present = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
            for column, declaration in columns.items():
                if column not in present:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")
        for key, value in DEFAULT_SETTINGS.items():
            conn.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (key, str(value)))
        # Remove only the fictional sample rows created by the previous pilot
        # under its private, reserved demo-owner email. Do not touch any real
        # owner's listings or any rows from any other account.
        demo_cleanup_flag = conn.execute("SELECT value FROM settings WHERE key='previous_demo_pilot_cleanup'").fetchone()
        if not demo_cleanup_flag or demo_cleanup_flag[0] != "1":
            demo_owner = conn.execute(
                "SELECT id FROM users WHERE email='patamahali-demo-owner@example.invalid'"
            ).fetchone()
            if demo_owner:
                demo_ids = [r[0] for r in conn.execute(
                    "SELECT id FROM listings WHERE owner_id=? AND COALESCE(is_sample,0)=1",
                    (demo_owner[0],)
                ).fetchall()]
                if demo_ids:
                    marks = ",".join("?" for _ in demo_ids)
                    for child_table in ("interests", "reports", "ratings", "boost_requests"):
                        conn.execute(f"DELETE FROM {child_table} WHERE listing_id IN ({marks})", tuple(demo_ids))
                    conn.execute(f"DELETE FROM listings WHERE id IN ({marks})", tuple(demo_ids))
                conn.execute(
                    "DELETE FROM users WHERE id=? AND NOT EXISTS(SELECT 1 FROM listings WHERE owner_id=?) AND NOT EXISTS(SELECT 1 FROM visitor_sessions WHERE user_id=?)",
                    (demo_owner[0], demo_owner[0], demo_owner[0])
                )
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('previous_demo_pilot_cleanup','1')")

        # Additive, separately managed public-source inventory. Per-advert seed
        # markers let us add later batches without recreating an advert that the
        # admin has already removed.
        seeded_at = now_iso()
        for item in SOURCE_PROPERTY_SEEDS:
            seed_marker = "source_ad_seeded:" + item["source_key"]
            already_seeded = conn.execute("SELECT value FROM settings WHERE key=?", (seed_marker,)).fetchone()
            public_description = SOURCE_PUBLIC_DESCRIPTIONS.get(item["source_key"], item["description"])
            unit_options = SOURCE_UNIT_OPTIONS.get(item["source_key"], [])
            if already_seeded and already_seeded[0] == "1":
                # Refresh the visitor-facing wording and known unit choices without
                # re-creating an advert deliberately deleted by the administrator.
                conn.execute("UPDATE source_listings SET description=?,unit_options=? WHERE source_key=?",
                             (public_description, json.dumps(unit_options, ensure_ascii=False), item["source_key"]))
                if item.get("public_source_lead"):
                    checked_text = str(item.get("source_checked_at") or "")
                    try:
                        checked_date = datetime.fromisoformat(checked_text.replace("Z", "+00:00")).date()
                    except (TypeError, ValueError):
                        checked_date = datetime.now(timezone.utc).date()
                    lead_fresh_until = (datetime.combine(checked_date, datetime.min.time(), tzinfo=timezone.utc) + timedelta(days=14)).replace(hour=23, minute=59, second=59).isoformat()
                    lead_expires_at = (datetime.combine(checked_date, datetime.min.time(), tzinfo=timezone.utc) + timedelta(days=60)).replace(hour=23, minute=59, second=59).isoformat()
                    conn.execute("UPDATE source_listings SET public_source_lead=1,source_checked_at=?,fresh_until=?,lead_expires_at=? WHERE source_key=?",
                                 (checked_text, lead_fresh_until, lead_expires_at, item["source_key"]))
                continue
            lead_days = 60
            checked_text = str(item.get("source_checked_at") or "")
            try:
                checked_date = datetime.fromisoformat(checked_text.replace("Z", "+00:00")).date()
            except (TypeError, ValueError):
                checked_date = datetime.now(timezone.utc).date()
            lead_fresh_until = (datetime.combine(checked_date, datetime.min.time(), tzinfo=timezone.utc) + timedelta(days=14)).replace(hour=23, minute=59, second=59).isoformat()
            lead_expires_at = (datetime.combine(checked_date, datetime.min.time(), tzinfo=timezone.utc) + timedelta(days=lead_days)).replace(hour=23, minute=59, second=59).isoformat()
            is_public_source_lead = int(bool(item.get("public_source_lead", False)))
            conn.execute("""INSERT OR IGNORE INTO source_listings(
                source_key,category,property_type,title,description,price_amount,price_period,
                bedrooms,bathrooms,floor_area,location_name,county,local_area,image_url,
                source_url,source_name,advertiser,source_reference,source_added_at,
                source_checked_at,gallery_images,unit_options,active,display_order,created_at,updated_at,
                public_source_lead,lead_expires_at,fresh_until,import_batch
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?,?,?,?,?,?)""", (
                item["source_key"], item.get("category", "residential"), item["property_type"], item["title"],
                public_description, item["price_amount"], item["price_period"],
                item.get("bedrooms"), item.get("bathrooms"), item.get("floor_area", ""),
                item["location_name"], item["county"], item.get("local_area", ""), item.get("image_url", ""),
                item["source_url"], item["source_name"], item.get("advertiser", ""),
                item.get("source_reference", ""), item.get("source_added_at", ""), checked_text,
                "[]", json.dumps(unit_options, ensure_ascii=False),
                item.get("display_order", 0), seeded_at, seeded_at,
                is_public_source_lead, lead_expires_at, lead_fresh_until, "pata-source-batch-2026-12-22"
            ))
            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?, '1')", (seed_marker,))
        # The prior default was 14 days; switch that default to the requested one-month term.
        conn.execute("UPDATE settings SET value='30' WHERE key='listing_expiry_days' AND value='14'")
        # If this database ever held the old Discovery brand, rename only that legacy value.
        previous_brand = conn.execute("SELECT value FROM settings WHERE key='site_name'").fetchone()
        if previous_brand and "discovery" in str(previous_brand[0]).casefold():
            conn.execute("UPDATE settings SET value='PataMahali' WHERE key='site_name'")
            conn.execute("UPDATE settings SET value='Find the right place.' WHERE key='tagline'")
            # Stop displaying an old-branded uploaded logo but keep its file in storage for recovery.
            conn.execute("UPDATE settings SET value='' WHERE key='site_logo'")
        conn.execute("UPDATE settings SET value=? WHERE key='site_description' AND (value='' OR value LIKE '%Find verified homes, stays%')", (DEFAULT_SETTINGS['site_description'],))
        conn.execute("UPDATE settings SET value='https://trorinovationstech.co.ke' WHERE key='public_base_url' AND (value='' OR lower(value) LIKE '%discovery%')")
        # Give every existing listing a one-month lifecycle without deleting user data.
        try:
            lifecycle_days = max(1, min(365, int(conn.execute("SELECT value FROM settings WHERE key='listing_expiry_days'").fetchone()[0])))
        except (TypeError, ValueError, IndexError):
            lifecycle_days = 30
        lifecycle_rows = conn.execute("SELECT id,status,posted_at,last_confirmed_at,expires_at FROM listings WHERE expires_at IS NULL OR expires_at='' ").fetchall()
        migration_now = datetime.now(timezone.utc).replace(microsecond=0)
        for listing_row in lifecycle_rows:
            anchor_text = (listing_row["last_confirmed_at"] or listing_row["posted_at"] or "").strip()
            try:
                anchor = datetime.fromisoformat(anchor_text)
                if anchor.tzinfo is None:
                    anchor = anchor.replace(tzinfo=timezone.utc)
            except (TypeError, ValueError):
                anchor = migration_now
            expiry = (anchor + timedelta(days=lifecycle_days)).astimezone(timezone.utc).replace(microsecond=0).isoformat()
            state = "expired" if listing_row["status"] == "available" and expiry <= migration_now.isoformat() else listing_row["status"]
            conn.execute("UPDATE listings SET expires_at=?,status=?,updated_at=CASE WHEN ?='expired' THEN ? ELSE updated_at END WHERE id=?",
                         (expiry, state, state, migration_now.isoformat(), listing_row["id"]))
        # Turn off the old external property feed without deleting its historical records.
        # These records remain private to the admin and can be recovered from backups, but
        # are not shown to visitors or added to the public search index.
        conn.execute("UPDATE settings SET value='0' WHERE key='market_discoveries_enabled'")
        old_brand = conn.execute("SELECT value FROM settings WHERE key='brand_primary'").fetchone()
        if old_brand and old_brand[0].strip().lower() in {"#176b4d", "#223a63", "#283a62", "#303030"}:
            conn.execute("UPDATE settings SET value='#102641' WHERE key='brand_primary'")
        old_accent = conn.execute("SELECT value FROM settings WHERE key='brand_accent'").fetchone()
        if old_accent and old_accent[0].strip().lower() in {"#d9a441", "#c88a62", "#c5a044"}:
            conn.execute("UPDATE settings SET value='#C8A45D' WHERE key='brand_accent'")
        admin = conn.execute("SELECT id FROM users WHERE role='admin' LIMIT 1").fetchone()
        if not admin:
            username = os.environ.get("ADMIN_USERNAME", "admin").strip() or "admin"
            email = os.environ.get("ADMIN_EMAIL", "").strip() or None
            password = os.environ.get("ADMIN_PASSWORD")
            generated = False
            if not password:
                password = secrets.token_urlsafe(15)
                generated = True
            conn.execute(
                "INSERT INTO users(role,account_type,full_name,email,phone,password_hash,verified,created_at) VALUES('admin','admin',?,?,?,?,1,?)",
                (username, email, "", generate_password_hash(password), now_iso()),
            )
            if generated:
                print("\n=== INITIAL ADMIN LOGIN ===")
                print(f"Admin path: {ADMIN_ROOT}")
                print(f"Username: {username}")
                print(f"Password (copy now; stored as a hash): {password}")
                print("Set ADMIN_USERNAME and ADMIN_PASSWORD in Render environment variables and keep these credentials private.\n")

        # Do not seed pretend property records or generic demonstration photos.
        # The homepage photo galleries are discovery imagery only; public inventory
        # must come from real owner submissions that pass the existing approval rules.
        conn.execute("PRAGMA journal_mode = WAL")


init_db()


def create_db_snapshot(destination: Path) -> Path:
    destination.parent.mkdir(parents=True, exist_ok=True)
    source = connect_db()
    try:
        target = sqlite3.connect(str(destination))
        try:
            source.backup(target)
            target.commit()
        finally:
            target.close()
    finally:
        source.close()
    return destination


def create_full_backup_archive(destination: Path) -> Path:
    """Create a portable ZIP of the database and uploaded property/account media."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    snapshot = destination.with_name(f".snapshot-{uuid.uuid4().hex}.sqlite3")
    try:
        create_db_snapshot(snapshot)
        with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            archive.write(snapshot, "database/patamahali.sqlite3")
            for folder in (LISTING_UPLOAD_DIR, PRIVATE_DOC_DIR, BRANDING_DIR, PROMO_DIR, SOURCE_LISTING_UPLOAD_DIR):
                if not folder.exists():
                    continue
                for file_path in folder.rglob("*"):
                    if file_path.is_file():
                        archive.write(file_path, file_path.relative_to(DATA_DIR).as_posix())
            manifest = (
                "PataMahali full recovery archive\n"
                f"Created: {now_iso()}\n"
                "Contents: database/patamahali.sqlite3 plus uploads/listings, uploads/branding, "
                "uploads/promotions, and private_documents.\n"
                "Security note: this archive may contain personal data, identity documents, and account records. "
                "Keep it in a private, encrypted location.\n"
                "Restore note: first make a fresh backup of the destination. Move database/patamahali.sqlite3 to "
                "DATA_DIR/patamahali.sqlite3, then restore uploads/listings, uploads/source-listings, uploads/branding, uploads/promotions, "
                "and private_documents to the same relative paths under DATA_DIR. Run application migrations after restoring.\n"
            )
            archive.writestr("RECOVERY-README.txt", manifest)
        return destination
    finally:
        snapshot.unlink(missing_ok=True)


def maybe_daily_backup() -> None:
    stamp = datetime.now().strftime("%Y-%m-%d")
    existing = list(BACKUP_DIR.glob(f"auto-{stamp}-*.sqlite3"))
    if not existing and DB_PATH.exists() and DB_PATH.stat().st_size > 0:
        target = BACKUP_DIR / f"auto-{stamp}-{datetime.now().strftime('%H%M%S')}.sqlite3"
        try:
            create_db_snapshot(target)
            backups = sorted(BACKUP_DIR.glob("auto-*.sqlite3"), key=lambda p: p.stat().st_mtime, reverse=True)
            for old in backups[14:]:
                old.unlink(missing_ok=True)
        except Exception as exc:
            print(f"WARNING: automatic SQLite backup failed: {exc}")


maybe_daily_backup()


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = connect_db()
    return g.db


@app.teardown_appcontext
def close_db(_error=None):
    db = g.pop("db", None)
    if db is not None:
        try:
            if _error is None:
                db.commit()
            else:
                db.rollback()
        finally:
            db.close()


def setting(key: str, default: str = "") -> str:
    row = get_db().execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def visible_categories() -> dict[str, dict]:
    """Categories currently enabled for public discovery by the administrator."""
    return {key: meta for key, meta in CATEGORY_META.items()
            if setting(f"category_enabled_{key}", "1") == "1"}


def set_setting(key: str, value: str) -> None:
    get_db().execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))


def all_settings() -> dict[str, str]:
    return {row["key"]: row["value"] for row in get_db().execute("SELECT key,value FROM settings")}


def get_current_user():
    if not getattr(g, "_current_user_loaded", False):
        uid = session.get("user_id")
        g.current_user = get_db().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone() if uid else None
        g._current_user_loaded = True
    return g.current_user


def refresh_current_user_cache():
    g._current_user_loaded = False
    g.current_user = None


def csrf_field() -> Markup:
    token = session.get("csrf_token", "")
    return Markup(f'<input type="hidden" name="csrf_token" value="{token}">')


def current_visitor_key() -> str:
    return getattr(g, "visitor_key", None) or session.get("visitor_key", "")


def normalize_visitor_phone(value: str) -> str:
    """Normalize a voluntarily supplied phone number for duplicate-count reduction."""
    digits = re.sub(r"\D", "", value or "")
    if len(digits) == 10 and digits.startswith("0"):
        digits = "254" + digits[1:]
    return digits[:20]


@app.before_request
def prepare_request():
    if not session.get("csrf_token"):
        session["csrf_token"] = secrets.token_urlsafe(24)
    # A first-party cookie keeps the same anonymous browser identifier across
    # ordinary closes/reopens. It does not reveal a phone number or a real identity.
    stable_key = request.cookies.get("pm_visitor", "").strip()
    if not stable_key or len(stable_key) > 100:
        stable_key = session.get("visitor_key") or secrets.token_urlsafe(24)
    g.visitor_key = stable_key
    session["visitor_key"] = stable_key
    if request.method == "POST":
        expected = session.get("csrf_token", "")
        supplied = request.form.get("csrf_token", "") or request.headers.get("X-CSRFToken", "")
        if not expected or not supplied or not secrets.compare_digest(expected, supplied):
            abort(400, description="Your form session expired. Refresh the page and try again.")
    if request.endpoint not in {"static", "manifest", "service_worker", "icon_svg", "favicon", "robots_txt", "sitemap_xml", "qr_platform", "promo_media"}:
        try:
            maybe_daily_backup()
        except Exception:
            pass
        try:
            expire_due_listings()
        except Exception as exc:
            print(f"WARNING: listing expiry sweep failed: {exc}")


def audit(action: str, target_type: str = "", target_id: str | int = "", details: str = "") -> None:
    user = get_current_user()
    get_db().execute(
        "INSERT INTO audit_log(actor_id,action,target_type,target_id,details,created_at) VALUES(?,?,?,?,?,?)",
        (user["id"] if user else None, action, target_type, str(target_id), details[:2000], now_iso()),
    )


def _auth_attempt_key(scope: str) -> str:
    # Store a short-lived keyed fingerprint, never the raw network address.
    address = request.remote_addr or "unknown"
    value = f"{scope}:{address}".encode("utf-8", "ignore")
    return hmac.new(app.secret_key.encode("utf-8"), value, hashlib.sha256).hexdigest()


def auth_is_limited(scope: str) -> bool:
    key = _auth_attempt_key(scope)
    row = get_db().execute("SELECT window_started,attempts FROM auth_attempts WHERE identity_key=?", (key,)).fetchone()
    if not row:
        return False
    try:
        started = datetime.fromisoformat(row["window_started"])
    except ValueError:
        return False
    if datetime.now(timezone.utc) - started > timedelta(minutes=15):
        get_db().execute("DELETE FROM auth_attempts WHERE identity_key=?", (key,))
        return False
    return row["attempts"] >= 8


def auth_failed(scope: str) -> None:
    key = _auth_attempt_key(scope)
    row = get_db().execute("SELECT window_started,attempts FROM auth_attempts WHERE identity_key=?", (key,)).fetchone()
    expired = False
    if row:
        try:
            expired = datetime.now(timezone.utc) - datetime.fromisoformat(row["window_started"]) > timedelta(minutes=15)
        except ValueError:
            expired = True
    if not row or expired:
        get_db().execute("INSERT INTO auth_attempts(identity_key,window_started,attempts) VALUES(?,?,1) ON CONFLICT(identity_key) DO UPDATE SET window_started=excluded.window_started,attempts=1", (key, now_iso()))
    else:
        get_db().execute("UPDATE auth_attempts SET attempts=attempts+1 WHERE identity_key=?", (key,))


def auth_succeeded(scope: str) -> None:
    get_db().execute("DELETE FROM auth_attempts WHERE identity_key=?", (_auth_attempt_key(scope),))


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not get_current_user():
            flash("Please sign in to continue.", "info")
            return redirect(url_for("login", next=request.path))
        return view(*args, **kwargs)
    return wrapped


def partner_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        user = get_current_user()
        if not user:
            flash("Sign in to manage your properties.", "info")
            return redirect(url_for("partner_login", next=request.path))
        if user["role"] not in {"owner", "agent", "host", "business"}:
            flash("This page is for property partners.", "warning")
            return redirect(url_for("index"))
        if user["suspended"]:
            abort(403, description="This partner account is temporarily suspended. Contact support.")
        return view(*args, **kwargs)
    return wrapped


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        user = get_current_user()
        if not user or user["role"] != "admin":
            flash("Administrator sign-in is required.", "warning")
            return redirect(ADMIN_ROOT)
        return view(*args, **kwargs)
    return wrapped


def money(value) -> str:
    try:
        return f"KES {float(value):,.0f}"
    except (TypeError, ValueError):
        return "Price on request"


def safe_external_url(value: str) -> str:
    value = (value or "").strip()
    if not value:
        return ""
    parsed = urlparse(value)
    if parsed.scheme not in {"https", "http"} or not parsed.netloc:
        return ""
    return value


_BLOCKED_PROPERTY_PORTAL_DOMAINS = (
    "property254.co.ke", "property254.com", "property24.co.ke",
    "buyrentkenya.com", "buyrentkenya.co.ke", "jiji.co.ke",
)


def is_competitor_property_portal_url(value: str) -> bool:
    """Identify property-marketplace URLs the public site must not promote."""
    raw = safe_external_url(value)
    if not raw:
        return False
    parsed = urlparse(raw)
    host = (parsed.hostname or "").lower().rstrip(".")
    if any(host == domain or host.endswith("." + domain)
           for domain in _BLOCKED_PROPERTY_PORTAL_DOMAINS):
        return True
    # Also prevent a Google search shortcut from bypassing the host check.
    if host in {"google.com", "www.google.com", "google.co.ke", "www.google.co.ke"}:
        search_text = (parsed.query + " " + parsed.fragment).lower()
        return any(domain in search_text for domain in _BLOCKED_PROPERTY_PORTAL_DOMAINS)
    return False


def public_base() -> str:
    # Deployment environment is authoritative so canonical links stay on the desired domain,
    # even if an older database contains an obsolete public_base_url setting.
    configured = safe_external_url(os.environ.get("PUBLIC_BASE_URL", "") or setting("public_base_url", "") or "https://trorinovationstech.co.ke")
    return configured.rstrip("/") if configured else request.url_root.rstrip("/")


def listing_lifecycle_days() -> int:
    try:
        return max(1, min(365, int(setting("listing_expiry_days", "30"))))
    except (TypeError, ValueError):
        return 30


def expiry_days_remaining(value: str | None):
    if not value:
        return None
    try:
        due = datetime.fromisoformat(value)
        if due.tzinfo is None:
            due = due.replace(tzinfo=timezone.utc)
        return math.ceil((due - datetime.now(timezone.utc)).total_seconds() / 86400)
    except (TypeError, ValueError):
        return None


def normalized_recovery_answer(value: str) -> str:
    return " ".join((value or "").strip().casefold().split())[:160]


def expire_due_listings() -> None:
    """Take expired adverts out of public search while retaining their history and media."""
    now = now_iso()
    db = get_db()
    changed = db.execute(
        "UPDATE listings SET status='expired',updated_at=? WHERE status='available' AND expires_at<>'' AND expires_at<=?",
        (now, now),
    ).rowcount
    if changed:
        print(f"PataMahali: {changed} expired listing(s) hidden from public search; records retained.")
    # After a 7-day renewal grace period, move unrenewed expiry records to a private archive.
    cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).replace(microsecond=0).isoformat()
    db.execute("UPDATE listings SET status='archived',archived_at=CASE WHEN archived_at='' THEN ? ELSE archived_at END,updated_at=? WHERE status='expired' AND expires_at<>'' AND expires_at<=? AND renewal_payment_status<>'submitted'",
               (now, now, cutoff))


def fee_for_category(category: str) -> float:
    meta = CATEGORY_META.get(category, CATEGORY_META["residential"])
    try:
        return max(0, float(setting(meta["fee"], DEFAULT_SETTINGS[meta["fee"]])))
    except ValueError:
        return 0


def listing_images(row) -> list[str]:
    try:
        return json.loads(row["images"] or "[]")
    except (TypeError, json.JSONDecodeError):
        return []


def freshness_threshold() -> str:
    # Kept for compatibility with any older local integrations; expiry is now
    # controlled by the explicit expires_at field instead of a 14-day heartbeat.
    return (datetime.now(timezone.utc) - timedelta(days=listing_lifecycle_days())).replace(microsecond=0).isoformat()


def is_public_listing(row) -> bool:
    if not row:
        return False
    owner = get_db().execute("SELECT verified,suspended FROM users WHERE id=?", (row["owner_id"],)).fetchone()
    expiry = row["expires_at"] if "expires_at" in row.keys() else ""
    still_in_term = bool(expiry and expiry > now_iso())
    sample = bool("is_sample" in row.keys() and row["is_sample"])
    return bool(owner and not sample and not owner["suspended"] and row["payment_status"] == "paid" and row["approval_status"] == "approved" and row["status"] == "available" and still_in_term and owner["verified"] and row["property_verified"])


def log_event(event_type: str, path: str, details: str = "") -> None:
    try:
        user = get_current_user()
        visitor_key = current_visitor_key()
        get_db().execute(
            "INSERT INTO visitor_events(visitor_key,user_id,event_type,path,details,created_at) VALUES(?,?,?,?,?,?)",
            (visitor_key, user["id"] if user else None, event_type, path[:500], details[:1500], now_iso()),
        )
    except Exception as exc:
        print(f"Visitor event not recorded: {exc}")


def device_label(user_agent: str) -> str:
    ua = (user_agent or "").lower()
    if "iphone" in ua:
        return "iPhone"
    if "ipad" in ua:
        return "iPad"
    if "android" in ua and "mobile" in ua:
        return "Android phone"
    if "android" in ua:
        return "Android tablet / device"
    if any(token in ua for token in ("mobile", "windows phone")):
        return "Mobile browser"
    if ua:
        return "Desktop browser"
    return "Unknown"


_SEARCH_CRAWLER_TOKENS = (
    "googlebot", "google-inspectiontool", "bingbot", "msnbot", "duckduckbot",
    "baiduspider", "yandexbot", "slurp", "facebookexternalhit", "facebot",
    "twitterbot", "linkedinbot", "pinterestbot", "applebot", "telegrambot",
)
_AI_CRAWLER_TOKENS = (
    "gptbot", "chatgpt-user", "oai-searchbot", "claudebot", "claude-user",
    "anthropic-ai", "perplexitybot", "bytespider", "cohere-ai", "meta-externalagent",
)
_AUTOMATION_TOKENS = (
    "headless", "phantomjs", "selenium", "playwright", "puppeteer", "scrapy",
    "python-requests", "python-urllib", "aiohttp", "curl/", "wget/", "go-http-client",
    "httpclient", "libwww-perl", "mechanize", "bot/", "spider/", "crawler/",
)


def classify_traffic(user_agent: str) -> str:
    ua = (user_agent or "").strip().lower()
    if not ua:
        return "suspected_automation"
    if any(token in ua for token in _AI_CRAWLER_TOKENS):
        return "ai_crawler"
    if any(token in ua for token in _SEARCH_CRAWLER_TOKENS):
        return "known_crawler"
    if any(token in ua for token in _AUTOMATION_TOKENS):
        return "suspected_automation"
    return "human_candidate"


def _analytics_hash(purpose: str, value: str) -> str:
    material = f"pata-analytics-v2:{purpose}:{value}".encode("utf-8", "ignore")
    return hmac.new(app.secret_key.encode("utf-8"), material, hashlib.sha256).hexdigest()


def analytics_fingerprints(user_agent: str):
    """Return keyed fingerprints only; raw IP addresses are never persisted."""
    address = (request.remote_addr or "unknown").strip()
    try:
        ip = ipaddress.ip_address(address)
        # Use a full address as input to the keyed hash; the hash cannot be reversed
        # from the analytics table and is not shown to dashboard users.
        address = ip.compressed
    except ValueError:
        address = "unknown"
    ua = (user_agent or "")[:500]
    return _analytics_hash("network", address), _analytics_hash("ua", ua)


def _classify_high_volume_sweep(conn, network_fingerprint: str, user_agent_hash: str, now_text: str):
    if not network_fingerprint or not user_agent_hash:
        return
    since = (datetime.now(timezone.utc) - timedelta(minutes=5)).replace(microsecond=0).isoformat()
    stats = conn.execute("""SELECT COUNT(DISTINCT s.visitor_key) AS browsers,
        COUNT(e.id) AS events, COUNT(DISTINCT e.path) AS paths
        FROM visitor_sessions s LEFT JOIN visitor_events e ON e.visitor_key=s.visitor_key AND e.event_type='page_view'
        WHERE s.network_fingerprint=? AND s.user_agent_hash=? AND s.first_seen>=?""",
        (network_fingerprint, user_agent_hash, since)).fetchone()
    # Conservative signal: many fresh browser IDs, many requests, and a wide path
    # sweep in five minutes. This is only a suspected-automation classification.
    if stats and stats["browsers"] >= 12 and stats["events"] >= 24 and stats["paths"] >= 8:
        conn.execute("UPDATE visitor_sessions SET traffic_class='suspected_automation' WHERE network_fingerprint=? AND user_agent_hash=? AND first_seen>=? AND traffic_class='human_candidate'",
                     (network_fingerprint, user_agent_hash, since))


@app.after_request
def record_page_view(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "geolocation=(self), camera=(), microphone=()")
    response.headers["X-PataMahali-Build"] = BUILD_ID
    if request.path.startswith(("/manage-admin", ADMIN_ROOT, "/partner/", "/login", "/join")):
        response.headers["Cache-Control"] = "no-store"
    admin_root_path = ADMIN_ROOT.rstrip("/") or "/"
    is_admin_traffic = (
        request.path == admin_root_path
        or request.path.startswith(admin_root_path + "/")
        or request.path == "/manage-admin"
        or request.path.startswith("/manage-admin/")
    )
    is_private_account_traffic = is_admin_traffic or request.path.startswith(("/partner/", "/login", "/join"))
    if is_private_account_traffic:
        response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
    # The parameter-driven finder is a tool, not a page to index in all of its
    # possible combinations. Curated category and property-detail pages are indexed.
    if request.path == "/homes" or (request.path.startswith("/homes/") and request.method == "GET"):
        response.headers["X-Robots-Tag"] = "noindex, follow"
    if (not is_private_account_traffic and request.method == "GET" and response.status_code == 200 and response.mimetype == "text/html" and request.endpoint not in {
        "static", "manifest", "service_worker", "icon_svg", "favicon", "robots_txt", "sitemap_xml", "qr_platform", "listing_qr", "promo_media"
    }):
        try:
            user = get_current_user()
            visitor_key = current_visitor_key()
            now = datetime.now(timezone.utc)
            now_text = now.replace(microsecond=0).isoformat()
            existing = get_db().execute("SELECT * FROM visitor_sessions WHERE visitor_key=?", (visitor_key,)).fetchone()
            role = "administrator" if user and user["role"] == "admin" else (
                "partner" if user and user["role"] in {"owner", "agent", "host", "business"} else
                "house seeker" if user and user["role"] == "seeker" else "visitor"
            )
            referrer = ""
            if request.referrer:
                try:
                    referrer = urlparse(request.referrer).netloc[:200]
                except Exception:
                    referrer = ""
            account_phone = normalize_visitor_phone(user["phone"] or "") if user else ""
            account_name = (user["full_name"] or "") if user else ""
            user_agent = request.headers.get("User-Agent", "")[:500]
            traffic_class = classify_traffic(user_agent)
            network_fingerprint, user_agent_hash = analytics_fingerprints(user_agent)
            if existing:
                try:
                    last_seen_dt = datetime.fromisoformat(existing["last_seen"])
                    new_visit = (now - last_seen_dt) > timedelta(minutes=30)
                except (TypeError, ValueError):
                    new_visit = True
                visit_count = int(existing["visit_count"] or 1) + (1 if new_visit else 0)
                last_visit_at = now_text if new_visit or not existing["last_visit_at"] else existing["last_visit_at"]
                known_phone = account_phone or existing["contact_phone"] or ""
                known_name = account_name or existing["contact_name"] or ""
                # Legacy rows deliberately retain their unknown historical label.
                next_class = existing["traffic_class"] if existing["traffic_class"] == "legacy_unknown" else traffic_class
                get_db().execute(
                    "UPDATE visitor_sessions SET user_id=?,role=?,last_seen=?,last_path=?,referrer=?,device=?,page_views=page_views+1,visit_count=?,last_visit_at=?,contact_phone=?,contact_name=?,traffic_class=?,network_fingerprint=CASE WHEN network_fingerprint='' THEN ? ELSE network_fingerprint END,user_agent_hash=CASE WHEN user_agent_hash='' THEN ? ELSE user_agent_hash END WHERE visitor_key=?",
                    (user["id"] if user else existing["user_id"], role, now_text, request.path[:500], referrer, device_label(user_agent), visit_count, last_visit_at, known_phone, known_name, next_class, network_fingerprint, user_agent_hash, visitor_key),
                )
            else:
                get_db().execute(
                    "INSERT INTO visitor_sessions(visitor_key,user_id,role,first_seen,last_seen,last_path,referrer,device,page_views,visit_count,last_visit_at,contact_phone,contact_name,traffic_class,network_fingerprint,user_agent_hash) VALUES(?,?,?,?,?,?,?,?,1,1,?,?,?,?,?,?)",
                    (visitor_key, user["id"] if user else None, role, now_text, now_text, request.path[:500], referrer, device_label(user_agent), now_text, account_phone, account_name, traffic_class, network_fingerprint, user_agent_hash),
                )
            get_db().execute(
                "INSERT INTO visitor_events(visitor_key,user_id,event_type,path,details,created_at) VALUES(?,?,?,?,?,?)",
                (visitor_key, user["id"] if user else None, "page_view", request.path[:500], role, now_text),
            )
            if traffic_class == "human_candidate" and not (user and user["role"] in {"admin", "owner", "agent", "host", "business"}):
                _classify_high_volume_sweep(get_db(), network_fingerprint, user_agent_hash, now_text)
        except Exception as exc:
            print(f"Visitor analytics not recorded: {exc}")
    stable_key = current_visitor_key()
    if stable_key and not is_admin_traffic:
        response.set_cookie(
            "pm_visitor", stable_key, max_age=180 * 24 * 60 * 60,
            httponly=True, secure=request.is_secure, samesite="Lax", path="/"
        )
    return response


def safe_video_embed_url(value: str) -> str:
    """Allow only well-formed YouTube/Vimeo videos in the campaign placement."""
    raw = safe_external_url(value)
    if not raw:
        return ""
    parsed = urlparse(raw)
    host = (parsed.hostname or "").lower()
    path_parts = [part for part in parsed.path.split("/") if part]
    video_id = ""
    if host in {"youtube.com", "www.youtube.com", "m.youtube.com"}:
        if parsed.path == "/watch":
            from urllib.parse import parse_qs
            video_id = (parse_qs(parsed.query).get("v") or [""])[0]
        elif len(path_parts) >= 2 and path_parts[0] in {"embed", "shorts", "live"}:
            video_id = path_parts[1]
        if re.fullmatch(r"[A-Za-z0-9_-]{6,20}", video_id or ""):
            return f"https://www.youtube-nocookie.com/embed/{video_id}"
    elif host == "youtu.be" and path_parts and re.fullmatch(r"[A-Za-z0-9_-]{6,20}", path_parts[0]):
        return f"https://www.youtube-nocookie.com/embed/{path_parts[0]}"
    elif host in {"vimeo.com", "www.vimeo.com"} and path_parts and path_parts[0].isdigit():
        return f"https://player.vimeo.com/video/{path_parts[0]}"
    elif host == "player.vimeo.com" and len(path_parts) >= 2 and path_parts[0] == "video" and path_parts[1].isdigit():
        return f"https://player.vimeo.com/video/{path_parts[1]}"
    return ""


def _safe_admin_error_count():
    try:
        user = get_current_user()
        if user and user["role"] == "admin":
            return int(get_db().execute("SELECT COUNT(*) FROM site_errors WHERE status='open'").fetchone()[0])
    except Exception:
        pass
    return 0

@app.context_processor
def inject_globals():
    user = get_current_user()
    settings = all_settings()
    enabled_categories = {
        key: meta for key, meta in CATEGORY_META.items()
        if settings.get(f"category_enabled_{key}", "1") == "1"
    }
    header_resource_links = []
    if settings.get("header_links_enabled", "0") == "1":
        for raw_line in settings.get("header_links", "").splitlines()[:8]:
            if "|" not in raw_line:
                continue
            label, target = raw_line.split("|", 1)
            label, target = label.strip(), safe_external_url(target.strip())
            if label and target and not is_competitor_property_portal_url(target):
                header_resource_links.append({"label": label[:55], "url": target})
    return {
        "site_settings": settings,
        "header_resource_links": header_resource_links,
        "header_popular_categories": [] if request.endpoint == "index" or (request.endpoint or "").startswith("admin_") else popular_category_buttons(4),
        "promo_embed_url": safe_video_embed_url(settings.get("promo_video_url", "")),
        "is_competitor_property_portal_url": is_competitor_property_portal_url,
        "current_user": user,
        "csrf_field": csrf_field,
        "listing_images": listing_images,
        "category_meta": CATEGORY_META,
        "seo_category_pages": SEO_CATEGORY_PAGES,
        "toror_network_links": TOROR_NETWORK_LINKS,
        "site_build_request_count": (get_db().execute("SELECT COUNT(*) FROM site_build_requests WHERE status IN ('New','Reviewing')").fetchone()[0] if request.endpoint and request.endpoint.startswith("admin_") else 0),
        "public_base": public_base,
        "public_categories": enabled_categories,
        "money": money,
        "fee_for_category": fee_for_category,
        "expiry_days_remaining": expiry_days_remaining,
        "recovery_questions": RECOVERY_QUESTIONS,
        "admin_root": ADMIN_ROOT,
        "current_year": datetime.now().year,
        "current_date": datetime.now(timezone.utc).date().isoformat(),
        "storage_warning": bool(os.environ.get("RENDER_SERVICE_ID") or os.environ.get("RENDER")) and DATA_DIR.resolve() == (BASE_DIR / "instance").resolve(),
        "admin_error_count": _safe_admin_error_count(),
        "site_rating_average": get_db().execute("SELECT ROUND(AVG(stars),1) FROM site_reviews").fetchone()[0] or 0,
        "site_rating_count": get_db().execute("SELECT COUNT(*) FROM site_reviews").fetchone()[0],
        "place_selector_data": selector_data(),
        "slugify": slugify,
    }


def safe_next_url(value: str | None) -> str | None:
    if not value:
        return None
    if value.startswith("/") and not value.startswith("//"):
        return value
    return None


def save_upload(file, target_dir: Path, allowed: set[str]) -> str:
    if not file or not file.filename:
        return ""
    original = secure_filename(file.filename)
    ext = original.rsplit(".", 1)[-1].lower() if "." in original else ""
    if ext not in allowed:
        raise ValueError(f"Unsupported file type for {original}. Allowed: {', '.join(sorted(allowed))}.")
    file.stream.seek(0, os.SEEK_END)
    size = file.stream.tell()
    file.stream.seek(0)
    if size > MAX_FILE_BYTES:
        raise ValueError(f"{original} is too large. Each image/document must be no more than {MAX_FILE_BYTES // (1024*1024)} MB.")
    target_dir.mkdir(parents=True, exist_ok=True)
    if ext == "pdf":
        header = file.stream.read(5)
        file.stream.seek(0)
        if header != b"%PDF-":
            raise ValueError(f"{original} does not look like a valid PDF document.")
        filename = f"{uuid.uuid4().hex}.pdf"
        file.save(target_dir / filename)
        return filename
    try:
        with Image.open(file.stream) as probe:
            probe.verify()
        file.stream.seek(0)
        with Image.open(file.stream) as opened:
            image = ImageOps.exif_transpose(opened).convert("RGB")
            image.thumbnail((1800, 1600), Image.Resampling.LANCZOS)
            filename = f"{uuid.uuid4().hex}.webp"
            image.save(target_dir / filename, format="WEBP", quality=86, method=5)
            image.close()
        file.stream.seek(0)
        return filename
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise ValueError(f"{original} is not a valid supported image. Upload a real JPG, PNG or WebP file.") from exc


def public_listings(where: str = "", params: tuple = (), limit: int = 100):
    sql = """
        SELECT l.*,u.full_name AS partner_name,u.business_name,u.role AS partner_role,u.verified AS partner_verified,
               (SELECT ROUND(AVG(r.stars),1) FROM ratings r WHERE r.listing_id=l.id) AS rating_average,
               (SELECT COUNT(*) FROM ratings r WHERE r.listing_id=l.id) AS rating_count
        FROM listings l JOIN users u ON u.id=l.owner_id
        WHERE l.status='available' AND l.approval_status='approved' AND l.payment_status='paid'
          AND u.suspended=0
          AND COALESCE(l.is_sample,0)=0 AND l.property_verified=1 AND u.verified=1
    """
    if where:
        sql += " AND " + where
    sql += " AND l.expires_at <> '' AND l.expires_at > ?"
    sql += """ ORDER BY CASE WHEN COALESCE(l.admin_rank,0)>0 THEN 0 ELSE 1 END,
                 CASE WHEN l.featured_until > ? AND lower(l.boost_tier)='vvip' THEN 0 WHEN l.featured_until > ? AND lower(l.boost_tier)='vip' THEN 1 WHEN l.featured_until > ? THEN 2 ELSE 3 END,
                 CASE WHEN COALESCE(l.is_sample,0)=1 THEN 1 ELSE 0 END, RANDOM(), l.posted_at DESC LIMIT ?"""
    now = now_iso()
    return get_db().execute(sql, (*params, now, now, now, now, limit)).fetchall()


def haversine_km(lat1, lon1, lat2, lon2):
    radius = 6371.0
    p1, p2 = math.radians(float(lat1)), math.radians(float(lat2))
    dlat, dlon = math.radians(float(lat2) - float(lat1)), math.radians(float(lon2) - float(lon1))
    a = math.sin(dlat / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlon / 2) ** 2
    return radius * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def popular_category_buttons(limit: int = 4):
    """Rank the four top shortcuts by recorded category/type searches."""
    enabled = visible_categories()
    fallback_order = ["residential", "hotels", "short_stay", "land_sale", "property_sale", "commercial", "industrial"]
    definitions = {
        "residential": {"label": "Rentals", "url": url_for("homes", category="residential")},
        "hotels": {"label": "Hotels", "url": url_for("homes", category="short_stay", type="Hotel room")},
        "short_stay": {"label": "Airbnb & stays", "url": url_for("homes", category="short_stay")},
        "land_sale": {"label": "Land & plots", "url": url_for("homes", category="land_sale")},
        "property_sale": {"label": "Homes for sale", "url": url_for("homes", category="property_sale")},
        "commercial": {"label": "Shops & offices", "url": url_for("homes", category="commercial")},
        "industrial": {"label": "Warehouses", "url": url_for("homes", category="industrial")},
    }
    available = []
    for key in fallback_order:
        base_key = "short_stay" if key == "hotels" else key
        if base_key in enabled:
            available.append(key)
    counts = Counter()
    rows = get_db().execute(
        "SELECT details FROM visitor_events WHERE event_type='property_search' ORDER BY id DESC LIMIT 1000"
    ).fetchall()
    for row in rows:
        try:
            details = json.loads(row["details"] or "{}")
        except (TypeError, json.JSONDecodeError):
            continue
        category = str(details.get("category", "")).strip()
        property_type = str(details.get("type", "")).strip().casefold()
        query_text = str(details.get("q", "")).casefold()
        if category == "short_stay":
            key = "hotels" if property_type == "hotel room" or "hotel" in query_text else "short_stay"
        else:
            key = category
        if key in definitions:
            counts[key] += 1
    ranked = sorted(available, key=lambda key: (-counts.get(key, 0), fallback_order.index(key)))
    return [{"key": key, "label": definitions[key]["label"], "url": definitions[key]["url"], "searches": counts.get(key, 0)} for key in ranked[:max(1, min(int(limit), 4))]]



PREVIEW_AREA_GUIDES = [
    ("Kawangware, Nairobi", "Bedsitter / single room"),
    ("Githurai 45, Nairobi", "Bedsitter or studio"),
    ("Pipeline, Embakasi, Nairobi", "Apartment rental"),
    ("Umoja, Nairobi", "One-bedroom flat"),
    ("Kayole, Nairobi", "Family apartment"),
    ("Kahawa West, Nairobi", "Bedsitter or studio"),
    ("Zimmerman, Nairobi", "Apartment rental"),
    ("Kasarani, Nairobi", "One-bedroom flat"),
    ("Roysambu, Nairobi", "Apartment rental"),
    ("Ruiru, Kiambu", "Family home / apartment"),
    ("Thika, Kiambu", "Bedsitter or one-bedroom"),
    ("Kitengela, Kajiado", "Apartment or maisonette"),
    ("Ongata Rongai, Kajiado", "Apartment rental"),
    ("Mlolongo, Machakos", "Apartment rental"),
    ("Syokimau, Machakos", "Family apartment"),
    ("Nakuru, Nakuru", "Apartment or family home"),
    ("Kisumu, Kisumu", "Apartment or family home"),
    ("Mombasa, Mombasa", "Apartment or coastal home"),
    ("Bamburi, Mombasa", "Apartment rental"),
    ("Changamwe, Mombasa", "Bedsitter or apartment"),
]
PREVIEW_TITLES = {
    "residential": ["Bedsitter-style rental", "Single-room rental", "Studio apartment", "One-bedroom flat", "Two-bedroom apartment", "Apartment block", "Family rental home", "Simple residential house", "Furnished apartment", "Townhouse-style home"],
    "short_stay": ["Hotel room", "Guest room", "Short-stay apartment", "Furnished stay", "Family room", "Serviced room", "Holiday apartment"],
    "commercial": ["Street-front shop", "Small business premises", "Retail unit", "Shop with frontage", "Office space", "Commercial unit"],
    "industrial": ["Warehouse unit", "Godown / storage space", "Industrial yard", "Small workshop", "Commercial storage"],
    "land_sale": ["Residential plot", "Open land parcel", "Development plot", "Agricultural land", "Commercial plot"],
    "property_sale": ["Residential property", "Apartment building", "Family house", "Townhouse-style property", "Property for sale"],
}

def build_discovery_previews(category="residential", property_type="", limit=None, location_filter=""):
    """Build clearly UNVERIFIED photo previews without inventing live property listings."""
    section = None
    if property_type:
        section = next((item for item in PHOTO_SECTIONS if item["category"] == category and item.get("type") == property_type), None)
    if section is None:
        section = next((item for item in PHOTO_SECTIONS if item["category"] == category and not item.get("type")), None)
    if section is None:
        section = next((item for item in PHOTO_SECTIONS if item["category"] == category), None)
    if not section:
        section = PHOTO_SECTIONS[0]
    # Rotate discovery photography on every fresh page response so the shelves feel active.
    # This only changes unverified preview order; real listings keep their ranking.
    cards = list(section.get("cards", []))
    random.shuffle(cards)
    if limit is not None:
        cards = cards[:limit]

    titles = PREVIEW_TITLES.get(category, PREVIEW_TITLES["residential"])
    category_areas = {
        "residential": ["Kahawa West, Nairobi", "Juja, Kiambu", "Embu Town, Embu", "Ruiru, Kiambu", "Huruma, Nairobi", "Thika, Kiambu"],
        "short_stay": ["Nairobi, Nairobi", "Mombasa, Mombasa", "Kisumu, Kisumu", "Nakuru, Nakuru", "Naivasha, Nakuru", "Eldoret, Uasin Gishu"],
        "commercial": ["Parklands, Nairobi", "Nairobi CBD, Nairobi", "Eastleigh, Nairobi", "Thika Town, Kiambu", "Kisumu CBD, Kisumu", "Mombasa CBD, Mombasa"],
        "industrial": ["Athi River, Machakos", "Industrial Area, Nairobi", "Ruiru, Kiambu", "Mombasa Road, Nairobi", "Changamwe, Mombasa"],
        "land_sale": ["Kamakis, Ruiru, Kiambu", "Juja, Kiambu", "Juja Farm, Juja, Kiambu", "Murera, Ruiru, Kiambu", "Kitengela, Kajiado", "Nakuru, Nakuru"],
        "property_sale": ["Kasarani, Nairobi", "Kasarani Mwiki, Nairobi", "Syokimau, Machakos", "Ruiru, Kiambu", "Nakuru, Nakuru", "Mombasa, Mombasa"],
    }
    results = []
    for index, source in enumerate(cards):
        default_area = category_areas.get(category, category_areas["residential"])[index % len(category_areas.get(category, category_areas["residential"]))]
        title = source.get("title") or source.get("label") or titles[index % len(titles)]
        area = source.get("area") or default_area
        local_type = source.get("local_type") or title
        fallback3 = source.get("fallback3") or {
            "residential": "/static/img/property-scenes/apartment-building.webp",
            "short_stay": "/static/img/property-scenes/modern-interior.webp",
            "commercial": "/static/img/property-scenes/modern-interior.webp",
            "industrial": "/static/img/property-scenes/apartment-building.webp",
            "land_sale": "/static/img/property-scenes/residential-land.webp",
            "property_sale": "/static/img/property-scenes/apartment-building.webp",
        }.get(category, "/static/img/property-scenes/neighbourhood-hero.webp")
        results.append({
            "title": title, "area": area, "local_type": local_type,
            "label": source.get("label", title), "src": source.get("src", ""),
            "fallback": source.get("fallback", ""), "fallback2": source.get("fallback2", ""),
            "fallback3": fallback3, "unverified": True, "category": category,
        })
    requested_area = (location_filter or "").strip().casefold()
    if requested_area:
        matching = [item for item in results if requested_area in item["area"].casefold()]
        if matching:
            results = matching
    return results


@app.route("/")
def index():
    # Keep the original animated two-action gateway. Property discovery and
    # category content remain inside /homes; the public SEO signals live in
    # metadata, the sitemap, and the dedicated indexable pages.
    return render_template("index.html", invite_url=public_base() + "/")


def build_listing_location(form, existing=None):
    """Validate the owner's Kenya location hierarchy and build its public label."""
    existing = existing or {}
    def get_existing(key):
        try:
            return existing[key] or ""
        except (KeyError, IndexError, TypeError):
            return ""
    raw_county = (form.get("county") or get_existing("county") or "").strip()
    county = next((name for name in COUNTY_CONSTITUENCIES if name.casefold() == raw_county.casefold() or slugify(name) == slugify(raw_county)), "")
    raw_constituency = (form.get("constituency") or get_existing("constituency") or "").strip()
    constituency = next((name for name in COUNTY_CONSTITUENCIES.get(county, []) if name.casefold() == raw_constituency.casefold() or slugify(name) == slugify(raw_constituency)), "")
    if not county or not constituency:
        return {"county": county, "constituency": constituency, "ward": "", "local_area": "", "location_name": ""}
    known_localities = selector_data().get(county, {}).get(constituency, [])
    raw_ward = (form.get("area_select") or form.get("ward") or get_existing("ward") or "").strip()
    ward = next((name for name in known_localities if name.casefold() == raw_ward.casefold() or slugify(name) == slugify(raw_ward)), "")
    raw_local = (form.get("local_area") or get_existing("local_area") or "").strip()[:180]
    # Existing listings with no separate structured fields can keep their address
    # while a landlord completes the hierarchy on the next edit.
    if not ward and not raw_local and not (form.get("county") or form.get("constituency")):
        old_label = (form.get("location_name") or get_existing("location_name") or "").strip()[:180]
        raw_local = old_label
    most_specific = raw_local or ward or constituency
    parts = []
    for part in (most_specific, constituency, county):
        if part and part.casefold() not in [p.casefold() for p in parts]:
            parts.append(part)
    label = ", ".join(parts)[:180]
    return {"county": county, "constituency": constituency, "ward": ward, "local_area": raw_local,
            "location_name": label}


def _search_tokens(value: str) -> list[str]:
    return [token for token in re.findall(r"[a-z0-9]+", (value or "").casefold()) if len(token) > 1]


def _fuzzy_search_score(query: str, searchable_text: str) -> float:
    """Return a 0..1 score, tolerating typos without broadening every empty search."""
    query_tokens = _search_tokens(query)
    if not query_tokens:
        return 0.0
    words = set(_search_tokens(searchable_text))
    if not words:
        return 0.0
    scores = []
    for token in query_tokens:
        if token in words:
            scores.append(1.0)
            continue
        if len(token) >= 3 and any((token in word or word in token) and min(len(token), len(word)) >= 3 for word in words):
            scores.append(0.88)
            continue
        if len(token) < 4:
            scores.append(0.0)
            continue
        best = max((SequenceMatcher(None, token, word).ratio() for word in words), default=0.0)
        scores.append(best if best >= 0.72 else 0.0)
    matched = sum(1 for score in scores if score > 0)
    if matched == len(scores):
        return sum(scores) / len(scores)
    # Allow one missed token in longer queries, but not a single lucky match.
    if len(scores) >= 3 and matched >= len(scores) - 1:
        return (sum(scores) / len(scores)) * 0.94
    return 0.0


@lru_cache(maxsize=1)
def _searchable_location_names():
    names = set(COUNTY_CONSTITUENCIES)
    for county in COUNTY_CONSTITUENCIES:
        names.update(all_known_localities(county))
    # Common Kenyan town and locality names that are used as broad searches even
    # where a county data set represents the area under a constituency name.
    names.update({"Nairobi", "Mombasa", "Kisumu", "Nakuru", "Eldoret", "Thika", "Ruiru", "Juja", "Kitengela", "Naivasha", "Malindi", "Diani", "Watamu", "Nyeri", "Meru", "Embu", "Garissa", "Kakamega", "Bungoma", "Kericho", "Nanyuki", "Voi", "Kilifi", "Machakos", "Athi River", "Mlolongo", "Ongata Rongai"})
    return tuple(sorted((name for name in names if name), key=lambda value: len(normalize_text(value)), reverse=True))


def extract_known_location(query: str):
    """Split a recognised county/town/estate from residual property keywords."""
    normalized = normalize_text(query)
    for name in _searchable_location_names():
        term = normalize_text(name)
        if not term:
            continue
        pattern = re.compile(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])")
        if pattern.search(normalized):
            remainder = pattern.sub(" ", normalized)
            remainder = re.sub(r"\s+", " ", remainder).strip()
            return name, remainder
    return "", normalized


def _listing_search_text(row) -> str:
    category_label = CATEGORY_META.get(row["category"], {}).get("label", "")
    return " ".join(str(row[key] or "") for key in (
        "title", "description", "location_name", "landmarks", "property_type", "amenities", "water_quality", "county", "constituency", "ward", "local_area"
    )) + " " + category_label


def source_local_photo_count(item) -> int:
    """Count locally processed gallery images; remote image URLs are not enough."""
    try:
        saved = json.loads(item["gallery_images"] or "[]")
    except (TypeError, ValueError, KeyError):
        return 0
    if not isinstance(saved, list):
        return 0
    count = 0
    for photo in saved:
        if not isinstance(photo, dict):
            continue
        filename = str(photo.get("file") or "")
        if filename and Path(filename).name == filename and (SOURCE_LISTING_UPLOAD_DIR / filename).is_file():
            count += 1
    return count


def is_source_listing_public(item) -> bool:
    """Check public source-advert leads separately from owner-authorised imports.

    A source lead badge means the linked advert was inspected recently; it does
    not mean PataMahali has verified ownership, agent authority or the property.
    """
    try:
        if not item or int(item["active"] or 0) != 1:
            return False
        if int(item["public_source_lead"] or 0) == 1:
            now_text = now_iso()
            try:
                checked_date = datetime.fromisoformat(str(item["source_checked_at"] or "").replace("Z", "+00:00")).date()
            except (TypeError, ValueError):
                return False
            age_days = (datetime.now(timezone.utc).date() - checked_date).days
            source_url = str(item["source_url"] or "").strip()
            parsed_source = urlparse(source_url)
            return bool(
                0 <= age_days <= 14
                and str(item["fresh_until"] or "") > now_text
                and str(item["lead_expires_at"] or "") > now_text
                and parsed_source.scheme in {"http", "https"}
                and bool(parsed_source.netloc)
                and bool(str(item["source_name"] or "").strip())
                and bool(str(item["title"] or "").strip())
                and float(item["price_amount"] or 0) > 0
                and bool(str(item["location_name"] or "").strip())
                and bool(str(item["county"] or "").strip())
            )
        # This is the separate, stronger lane for listings with documented
        # republication permission and completed property/advertiser checks.
        return bool(
            int(item["permission_granted"] or 0) == 1
            and int(item["availability_confirmed"] or 0) == 1
            and int(item["advertiser_authorized"] or 0) == 1
            and int(item["location_confirmed"] or 0) == 1
            and bool(str(item["permission_notes"] or "").strip())
            and bool(str(item["verified_at"] or "").strip())
            and bool(str(item["fresh_until"] or "").strip())
            and str(item["fresh_until"]) > now_iso()
            and float(item["price_amount"] or 0) > 0
            and bool(str(item["location_name"] or "").strip())
            and bool(str(item["contact_phone"] or item["contact_email"] or "").strip())
            and source_local_photo_count(item) > 0
        )
    except (KeyError, TypeError, ValueError):
        return False


def source_public_listings(category: str, property_type: str = "", q: str = "", location: str = "",
                           min_price: str = "", max_price: str = "", min_beds: str = ""):
    """Return third-party source adverts separately from PataMahali-verified stock."""
    if category == "all":
        allowed = list(CATEGORY_META)
    elif category == "student_accommodation":
        allowed = ["residential", "short_stay"]
    elif category in CATEGORY_META:
        allowed = [category]
    else:
        return []
    now_text = now_iso()
    checked_since = (datetime.now(timezone.utc) - timedelta(days=14)).date().isoformat()
    owner_verified_clause = "(public_source_lead=0 AND permission_granted=1 AND availability_confirmed=1 AND advertiser_authorized=1 AND location_confirmed=1 AND permission_notes<>'' AND verified_at<>'' AND fresh_until>? AND (contact_phone<>'' OR contact_email<>''))"
    source_lead_clause = "(public_source_lead=1 AND source_checked_at>=? AND fresh_until>? AND lead_expires_at>? AND source_name<>'' AND source_url LIKE 'https://%')"
    clauses = ["active=1", "category IN (" + ",".join("?" for _ in allowed) + ")",
               "price_amount>0", "location_name<>''", f"({owner_verified_clause} OR {source_lead_clause})"]
    params = list(allowed) + [now_text, checked_since, now_text, now_text]
    if category == "student_accommodation":
        student_terms = ("hostel", "student", "dorm", "mabweni", "campus")
        clauses.append("(" + " OR ".join("lower(title) LIKE ? OR lower(description) LIKE ? OR lower(property_type) LIKE ?" for _ in student_terms) + ")")
        params.extend([f"%{term}%" for term in student_terms for _ in range(3)])
    if property_type:
        # Keep externally sourced homes aligned with the original finder types.
        if property_type.casefold() in {"2-bedroom apartment", "two-bedroom apartment"}:
            clauses.append("bedrooms=2")
        elif property_type.casefold() == "3+ bedroom house":
            clauses.append("COALESCE(bedrooms,0)>=3 AND (lower(property_type) LIKE '%house%' OR lower(property_type) LIKE '%townhouse%' OR lower(property_type) LIKE '%maisonette%')")
        elif property_type.casefold() in {"3-bedroom apartment", "three-bedroom apartment"}:
            clauses.append("COALESCE(bedrooms,0)=3")
        elif property_type.casefold() not in {"other home", "other"}:
            clauses.append("lower(property_type) LIKE ?")
            params.append(f"%{property_type.casefold()}%")
    if q:
        # Normalize hyphens so a search for "2 bedroom" also finds titles such as
        # "2-Bedroom Apartment" without weakening the rest of the match.
        normalized_q = q.casefold().replace("-", " ").strip()
        clauses.append("(replace(lower(title),'-',' ') LIKE ? OR replace(lower(description),'-',' ') LIKE ? OR lower(location_name) LIKE ? OR lower(county) LIKE ? OR lower(local_area) LIKE ? OR lower(advertiser) LIKE ?)")
        params.extend([f"%{normalized_q}%", f"%{normalized_q}%", f"%{q.casefold()}%", f"%{q.casefold()}%", f"%{q.casefold()}%", f"%{q.casefold()}%"])
    if location:
        clauses.append("(lower(location_name) LIKE ? OR lower(county) LIKE ? OR lower(local_area) LIKE ?)")
        params.extend([f"%{location.casefold()}%"] * 3)
    if min_price:
        try:
            clauses.append("price_amount>=?")
            params.append(max(0, float(min_price)))
        except (TypeError, ValueError):
            pass
    if max_price:
        try:
            clauses.append("price_amount<=?")
            params.append(max(0, float(max_price)))
        except (TypeError, ValueError):
            pass
    if min_beds:
        try:
            clauses.append("COALESCE(bedrooms,0)>=?")
            params.append(max(0, int(min_beds)))
        except (TypeError, ValueError):
            pass
    sql = "SELECT * FROM source_listings WHERE " + " AND ".join(clauses)
    sql += " ORDER BY display_order ASC, source_checked_at DESC, id DESC LIMIT 100"
    return [row for row in get_db().execute(sql, tuple(params)).fetchall() if is_source_listing_public(row)]


def source_photo_entries(item):
    """Return PataMahali gallery entries, with an uploaded exterior before interiors."""
    try:
        saved = json.loads(item["gallery_images"] or "[]")
    except (TypeError, ValueError, KeyError):
        saved = []
    saved = [photo for photo in saved if isinstance(photo, dict) and photo.get("file")]
    exterior = [photo for photo in saved if str(photo.get("label", "")).casefold() == "exterior"]
    other_saved = [photo for photo in saved if photo not in exterior]
    entries = []
    for photo in exterior:
        entries.append({"src": url_for("source_listing_media", filename=photo["file"]), "label": "Exterior"})
    if item["image_url"]:
        entries.append({"src": item["image_url"], "label": "Property photo"})
    for photo in other_saved:
        entries.append({"src": url_for("source_listing_media", filename=photo["file"]), "label": photo.get("label") or "Interior"})
    # Preserve order while removing duplicate URLs.
    unique, seen = [], set()
    for photo in entries:
        if photo["src"] and photo["src"] not in seen:
            unique.append(photo); seen.add(photo["src"])
    return unique[:MAX_LISTING_IMAGES]


def source_unit_options(item):
    try:
        options = json.loads(item["unit_options"] or "[]")
        return [x for x in options if isinstance(x, dict)] if isinstance(options, list) else []
    except (TypeError, ValueError, KeyError):
        return []


@app.route("/property/<int:item_id>")
def source_listing_detail(item_id: int):
    item = get_db().execute("SELECT * FROM source_listings WHERE id=?", (item_id,)).fetchone()
    if not item:
        abort(404)
    user = get_current_user()
    admin_preview = bool(user and user["role"] == "admin")
    public_listing = is_source_listing_public(item)
    if not public_listing and not admin_preview:
        abort(404)
    photos = source_photo_entries(item)
    unit_options = source_unit_options(item)
    canonical_url = public_base() + request.path
    response = render_template("source_listing_detail.html", item=item, photos=photos,
                               unit_options=unit_options, canonical_url=canonical_url,
                               admin_preview=admin_preview and not public_listing,
                               category_label=CATEGORY_META.get(item["category"], {}).get("label", "Properties"))
    if not public_listing:
        response = app.make_response(response)
        response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
    return response


@app.route("/homes")
def homes():
    raw_q = request.args.get("q", "").strip()[:120]
    q = raw_q
    category_arg = request.args.get("category", "").strip()
    category = category_arg or "residential"
    property_type = request.args.get("type", "").strip()
    location = request.args.get("location", "").strip()[:120]
    min_price = request.args.get("min_price", "").strip()
    max_price = request.args.get("max_price", "").strip()
    min_beds = request.args.get("bedrooms", "").strip()
    category_meta = visible_categories()

    # Understand common property intent even when the visitor types it into the
    # general search box instead of opening a category first.
    interpreted = interpret_search(raw_q) if raw_q else {"intent": "", "category": "", "cleaned_query": ""}
    intent = interpreted.get("intent", "")
    if intent:
        category = interpreted.get("category") or category
        q = interpreted.get("cleaned_query", "")
        if category == "short_stay" and not property_type:
            raw_lower = normalize_text(raw_q)
            if "hotel" in raw_lower:
                property_type = "Hotel room"
            elif "guest house" in raw_lower or "guesthouse" in raw_lower:
                property_type = "Guest house"
            elif "bnb" in raw_lower and "airbnb" not in raw_lower:
                property_type = "BnB"
    # Extract a known Kenyan county, town, constituency, ward or estate from a
    # free-text query, leaving any remaining descriptive terms for text matching.
    extracted_location, remaining_terms = extract_known_location(q)
    if extracted_location:
        if not location:
            location = extracted_location
        q = remaining_terms
    category_is_special = category in {"all", "student_accommodation"}
    if category not in category_meta and not category_is_special:
        category = "residential" if "residential" in category_meta else (next(iter(category_meta), ""))
        property_type = ""

    base_clauses, base_params = [], []
    if category == "all":
        active_keys = list(category_meta)
        if active_keys:
            base_clauses.append("l.category IN (" + ",".join("?" for _ in active_keys) + ")")
            base_params.extend(active_keys)
        else:
            base_clauses.append("1=0")
    elif category == "student_accommodation":
        student_categories = [key for key in ("residential", "short_stay") if key in category_meta]
        if student_categories:
            base_clauses.append("l.category IN (" + ",".join("?" for _ in student_categories) + ")")
            base_params.extend(student_categories)
            student_fields = ("l.title", "l.description", "l.property_type", "l.amenities", "l.location_name")
            student_terms = ["lower(COALESCE(" + field + ",'')) LIKE ?" for field in student_fields for _ in ("hostel", "student", "dorm", "mabweni", "campus")]
            base_clauses.append("(" + " OR ".join(student_terms) + ")")
            base_params.extend([f"%{term}%" for _field in student_fields for term in ("hostel", "student", "dorm", "mabweni", "campus")])
        else:
            base_clauses.append("1=0")
    elif category in category_meta:
        base_clauses.append("l.category=?")
        base_params.append(category)
    else:
        base_clauses.append("1=0")
    if property_type:
        base_clauses.append("l.property_type=?")
        base_params.append(property_type)
    valid_min = valid_max = None
    if min_price:
        try:
            valid_min = max(0, float(min_price))
        except ValueError:
            min_price = ""
    if max_price:
        try:
            valid_max = max(0, float(max_price))
        except ValueError:
            max_price = ""
    if valid_min is not None and valid_max is not None and valid_min > valid_max:
        valid_min, valid_max = valid_max, valid_min
        min_price, max_price = str(valid_min), str(valid_max)
    if valid_min is not None:
        base_clauses.append("l.price_amount>=?")
        base_params.append(valid_min)
    if valid_max is not None:
        base_clauses.append("l.price_amount<=?")
        base_params.append(valid_max)
    if min_beds:
        try:
            base_clauses.append("COALESCE(l.bedrooms,0)>=?")
            base_params.append(int(min_beds))
        except ValueError:
            min_beds = ""
    base_where = " AND ".join(base_clauses)
    clauses, params = list(base_clauses), list(base_params)
    if q:
        clauses.append("(l.title LIKE ? OR l.description LIKE ? OR l.location_name LIKE ? OR l.landmarks LIKE ? OR l.property_type LIKE ? OR l.amenities LIKE ? OR l.water_quality LIKE ? OR l.county LIKE ? OR l.constituency LIKE ? OR l.ward LIKE ? OR l.local_area LIKE ?)")
        params.extend([f"%{q}%"] * 11)
    if location:
        clauses.append("(l.location_name LIKE ? OR l.landmarks LIKE ? OR l.county LIKE ? OR l.constituency LIKE ? OR l.ward LIKE ? OR l.local_area LIKE ?)")
        params.extend([f"%{location}%"] * 6)
    where = " AND ".join(clauses)
    results = public_listings(where, tuple(params), 300)
    fuzzy_used = False
    user_lat, user_lon = request.args.get("lat", ""), request.args.get("lon", "")
    if not results and (q or location):
        # Search within other exact filters first. This handles common typos such as
        # "Ruyaka" for "Ruaka" and "apartmant" for "apartment".
        candidates = public_listings(base_where, tuple(base_params), 600)
        search_text = " ".join(x for x in (q, location) if x)
        scored = []
        for candidate in candidates:
            score = _fuzzy_search_score(search_text, _listing_search_text(candidate))
            if score >= 0.70:
                scored.append((score, candidate))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        results = [row for _, row in scored[:200]]
        fuzzy_used = bool(results)
    if user_lat and user_lon:
        try:
            latf, lonf = float(user_lat), float(user_lon)
            results = sorted(results, key=lambda r: haversine_km(latf, lonf, r["latitude"], r["longitude"]) if r["latitude"] is not None and r["longitude"] is not None else 1e9)
        except (ValueError, TypeError):
            user_lat, user_lon = "", ""
    details = {
        "q": q, "raw_q": raw_q, "intent": intent, "category": category, "type": property_type,
        "location": location, "extracted_location": extracted_location,
        "min_price": min_price, "max_price": max_price, "bedrooms": min_beds,
        "count": len(results), "fuzzy_used": fuzzy_used,
        "no_match": not bool(results), "sort_nearby": bool(user_lat and user_lon),
    }
    log_event("property_search", request.path, json.dumps(details))
    source_results = source_public_listings(category, property_type, q, location, min_price, max_price, min_beds)
    # Do not substitute illustrative photos for live property inventory. Search
    # results contain only current listings; empty categories show a clear notice.
    if category == "residential":
        search_place = location[:55].strip()
        if search_place:
            seo_page_title = f"Houses and Apartments for Rent in {search_place}, Kenya | PataMahali"
            seo_meta_description = f"Search houses, apartments and rentals in {search_place}, Kenya. Compare advertised rent, bedrooms, location and listing details on PataMahali. Confirm availability and terms with each advertiser."
        else:
            seo_page_title = "Houses for Rent, Bedsitters and Apartments in Kenya | PataMahali"
            seo_meta_description = "Find houses for rent, apartments, bedsitters and family homes across Kenya. Search by county, estate and neighbourhood, then compare rent, bedrooms and location on PataMahali."
    else:
        seo_page_title = "Property Search in Kenya | PataMahali"
        seo_meta_description = f"Search {CATEGORY_META.get(category, {}).get('label', 'property')} across Kenya by area, type and asking price on PataMahali."
    source_photo_map = {row["id"]: source_photo_entries(row) for row in source_results}
    return render_template(
        "homes.html", listings=results, source_listings=source_results,
        source_photo_map=source_photo_map,
        source_inventory_count=len(source_results), seo_page_title=seo_page_title,
        seo_meta_description=seo_meta_description,
        preview_cards=[], show_preview_cards=False, q=raw_q, category=category, property_type=property_type,
        location=location, min_price=min_price, max_price=max_price, bedrooms=min_beds,
        types=CATEGORY_META.get(category, {}).get("types", []),
        sorted_by_distance=bool(user_lat and user_lon), fuzzy_used=fuzzy_used,
        search_intent=intent, extracted_location=extracted_location,
        category_meta=category_meta,
        photo_section=(next((section for section in PHOTO_SECTIONS if section["category"] == category and section.get("type") == property_type), None) if property_type else next((section for section in PHOTO_SECTIONS if section["category"] == category and not section.get("type")), None)) or next((section for section in PHOTO_SECTIONS if section["category"] == category), None),
        external_searches=external_property_searches(" ".join(x for x in (q, location) if x), category),
        featured_area_cards=[
            {"name":"Nairobi","slug":"nairobi"}, {"name":"Kiambu","slug":"kiambu"},
            {"name":"Mombasa","slug":"mombasa"}, {"name":"Nakuru","slug":"nakuru"},
            {"name":"Kisumu","slug":"kisumu"}, {"name":"Uasin Gishu","slug":"uasin-gishu"}
        ],
    )


def _place_category():
    requested = request.args.get("category", "residential").strip()
    return requested if requested in visible_categories() else ("residential" if "residential" in visible_categories() else next(iter(visible_categories()), "residential"))


def external_property_searches(area: str, category: str = "residential") -> list[dict]:
    """No third-party marketplace promotion: visitors stay within this platform."""
    return []


def _place_listing_results(terms: list[str], limit: int = 300, county: str | None = None,
                           constituency: str | None = None):
    """Search a place page without leaking results from neighbouring locations."""
    terms = list(dict.fromkeys(t.strip() for t in terms if t and t.strip()))[:150]
    if not terms:
        return []
    scope_clauses, scope_params = [], []
    if county:
        scope_clauses.append("l.county=?")
        scope_params.append(county)
    if constituency:
        scope_clauses.append("l.constituency=?")
        scope_params.append(constituency)
    match_clauses, match_params = [], []
    for term in terms:
        match_clauses.append("(lower(COALESCE(l.location_name,'')) LIKE ? OR lower(COALESCE(l.landmarks,'')) LIKE ? OR lower(COALESCE(l.ward,'')) LIKE ? OR lower(COALESCE(l.local_area,'')) LIKE ?)")
        pattern = f"%{term.casefold()}%"
        match_params.extend([pattern, pattern, pattern, pattern])
    match_sql = "(" + " OR ".join(match_clauses) + ")"
    where = " AND ".join([*scope_clauses, match_sql])
    params = tuple([*scope_params, *match_params])
    try:
        return public_listings(where, params, limit)
    except Exception:
        # Retain the county/constituency scope if an older SQLite build imposes
        # a tighter bind-parameter limit than expected.
        fallback = " AND ".join([*scope_clauses,
            "(lower(COALESCE(l.location_name,'')) LIKE ? OR lower(COALESCE(l.landmarks,'')) LIKE ? OR lower(COALESCE(l.ward,'')) LIKE ? OR lower(COALESCE(l.local_area,'')) LIKE ?)"])
        pattern = f"%{terms[0].casefold()}%"
        return public_listings(fallback, tuple([*scope_params, pattern, pattern, pattern, pattern]), limit)


def published_area_cards(county: str, constituency: str | None = None) -> list[dict]:
    """Return curated local-area links plus exact locality names on live listings.

    Owner-entered locations become discoverable without requiring a code update,
    but only after the listing is genuinely public and has passed platform checks.
    """
    cards = [row.copy() for row in county_fine_areas(county)
             if not constituency or row.get("constituency") == constituency]
    seen = {row["slug"] for row in cards}
    where = "l.county=?"
    params: tuple = (county,)
    if constituency:
        where += " AND l.constituency=?"
        params = (county, constituency)
    for row in public_listings(where, params, 10000):
        name = (row["local_area"] or row["ward"] or "").strip()
        if not name:
            continue
        slug = slugify(name)
        if not slug or slug in seen:
            continue
        row_constituency = (row["constituency"] or constituency or "").strip()
        cards.append({"name": name, "slug": slug, "constituency": row_constituency})
        seen.add(slug)
    return cards


def _place_context(county: str, area: str, category: str, listings: list, related: list | None = None):
    return {
        "county": county,
        "area": area,
        "category": category,
        "listings": listings,
        "other_sites": external_property_searches(f"{area}, {county}", category),
        "maps_url": "https://www.google.com/maps/search/?api=1&query=" + quote_plus(f"{area}, {county}, Kenya"),
        "related_places": related or [],
    }


@app.route("/places")
def places_index():
    counties = [{"name": name, "slug": slugify(name), "constituency_count": len(constituencies),
                 "summary": COUNTY_SUMMARIES.get(name, f"Browse homes, land and commercial property by constituency and local area across {name} County."),
                 "search_terms": " ".join([name, *constituencies, *all_known_localities(name)]),
                 "counties": None}
                for name, constituencies in sorted(COUNTY_CONSTITUENCIES.items())]
    focus_order = ["Nairobi", "Kiambu", "Kajiado", "Machakos", "Nakuru", "Mombasa", "Murang'a", "Kisumu", "Kilifi", "Nyeri", "Uasin Gishu", "Laikipia"]
    counties.sort(key=lambda row: (focus_order.index(row["name"]) if row["name"] in focus_order else 99, row["name"]))
    return render_template("places_index.html", counties=counties)


@app.route("/places/<county_slug>")
def county_page(county_slug: str):
    county = county_by_slug(county_slug)
    if not county:
        abort(404)
    category = _place_category()
    constituency_names = COUNTY_CONSTITUENCIES[county]
    wards = ward_map(county)
    areas = published_area_cards(county)
    terms = [county, *constituency_names, *[a["name"] for a in areas]]
    listings = _place_listing_results(terms, county=county)
    summary = COUNTY_SUMMARIES.get(county, f"Browse property opportunities throughout {county} County. Use the constituency directory and local-area links to narrow your search. Owners can publish an exact neighbourhood, ward, landmark and property photos.")
    constituency_cards = [{"name": con, "slug": slugify(con), "wards": wards.get(con, [])}
                          for con in constituency_names]
    return render_template("place_page.html", page_kind="county", county=county,
        area=county, summary=summary, category=category, listings=listings,
        constituency_cards=constituency_cards, area_cards=areas,
        other_sites=external_property_searches(county, category),
        maps_url="https://www.google.com/maps/search/?api=1&query=" + quote_plus(f"{county} County, Kenya"),
        canonical_url=public_base() + request.path)


@app.route("/places/<county_slug>/<constituency_slug>")
def constituency_page(county_slug: str, constituency_slug: str):
    county = county_by_slug(county_slug)
    constituency = constituency_by_slug(county, constituency_slug) if county else None
    if not county or not constituency:
        abort(404)
    category = _place_category()
    wards = ward_map(county).get(constituency, [])
    area_cards = published_area_cards(county, constituency)
    area_names = [item["name"] for item in area_cards]
    terms = [constituency, *wards, *area_names]
    listings = _place_listing_results(terms, county=county, constituency=constituency)
    summary = (f"Browse property in {constituency}, {county} County. Narrow the search by ward or neighbourhood and explore locally published listings."
               if county not in COUNTY_SUMMARIES else f"Explore {constituency} in {county} County with a more exact search by ward, estate, road or neighbourhood. The directory below helps owners and visitors move beyond a broad county search.")
    # Show other local constituencies nearby as easy navigation instead of a dead end.
    all_cons = COUNTY_CONSTITUENCIES[county]
    at = all_cons.index(constituency)
    nearby = [{"name": name, "slug": slugify(name)} for name in all_cons[max(0, at-2):at] + all_cons[at+1:at+3]]
    return render_template("place_page.html", page_kind="constituency", county=county,
        area=constituency, summary=summary, category=category, listings=listings,
        constituency=constituency, wards=wards, area_cards=area_cards,
        nearby_constituencies=nearby,
        other_sites=external_property_searches(f"{constituency}, {county}", category),
        maps_url="https://www.google.com/maps/search/?api=1&query=" + quote_plus(f"{constituency}, {county}, Kenya"),
        canonical_url=public_base() + request.path)


@app.route("/places/<county_slug>/<constituency_slug>/ward/<ward_slug>")
def ward_page(county_slug: str, constituency_slug: str, ward_slug: str):
    county = county_by_slug(county_slug)
    constituency = constituency_by_slug(county, constituency_slug) if county else None
    if not county or not constituency:
        abort(404)
    ward = next((name for name in ward_map(county).get(constituency, []) if slugify(name) == slugify(ward_slug)), None)
    if not ward:
        abort(404)
    category = _place_category()
    listings = _place_listing_results([ward], county=county, constituency=constituency)
    context = _place_context(county, ward, category, listings)
    return render_template("place_page.html", page_kind="locality", **context,
        summary=f"Find property listings associated with {ward}, within {constituency}, {county} County. Search by an exact estate, nearby road or landmark, or expand to the wider constituency.",
        constituency=constituency, parent_slug=slugify(constituency),
        area_cards=[], wards=[], nearby_constituencies=[], canonical_url=public_base() + request.path)


@app.route("/places/<county_slug>/area/<area_slug>")
def place_area_page(county_slug: str, area_slug: str):
    county = county_by_slug(county_slug)
    if not county:
        abort(404)
    row = next((area for area in published_area_cards(county) if area["slug"] == slugify(area_slug)), None)
    if not row:
        abort(404)
    category = _place_category()
    constituency = row["constituency"]
    related = [{"name": item["name"], "slug": item["slug"], "constituency": item["constituency"]}
               for item in published_area_cards(county, constituency) if item["slug"] != row["slug"]][:18]
    listings = _place_listing_results([row["name"]], county=county, constituency=constituency)
    context = _place_context(county, row["name"], category, listings, related)
    return render_template("place_page.html", page_kind="locality", **context,
        summary=f"Explore homes, stays, commercial spaces and property search links for {row['name']} in {constituency}, {county} County. Use the location name together with your budget and property type to narrow the result.",
        constituency=constituency, parent_slug=slugify(constituency), area_cards=[], wards=[],
        nearby_constituencies=[], canonical_url=public_base() + request.path)

@app.route("/real-estate-kenya", defaults={"category_slug": "real-estate-kenya"})
@app.route("/rentals-kenya", defaults={"category_slug": "rentals-kenya"})
@app.route("/airbnb-kenya", defaults={"category_slug": "airbnb-kenya"})
@app.route("/property-for-sale-kenya", defaults={"category_slug": "property-for-sale-kenya"})
@app.route("/land-for-sale-kenya", defaults={"category_slug": "land-for-sale-kenya"})
@app.route("/commercial-property-kenya", defaults={"category_slug": "commercial-property-kenya"})
@app.route("/student-accommodation-kenya", defaults={"category_slug": "student-accommodation-kenya"})
@app.route("/hotels-guesthouses-kenya", defaults={"category_slug": "hotels-guesthouses-kenya"})
@app.route("/warehouses-godowns-kenya", defaults={"category_slug": "warehouses-godowns-kenya"})
@app.route("/property-search/<category_slug>")
@app.route("/property-search/<category_slug>/<county_slug>")
@app.route("/property-search/<category_slug>/<county_slug>/<constituency_slug>")
@app.route("/property-search/<category_slug>/<county_slug>/<constituency_slug>/<area_slug>")
def property_search_page(category_slug: str, county_slug: str | None = None, constituency_slug: str | None = None, area_slug: str | None = None):
    # Keep established category URLs working but move their primary entry pages
    # to the nine short, explicit search-intent URLs.
    if category_slug in SEO_CATEGORY_ALIASES:
        target_slug = SEO_CATEGORY_ALIASES[category_slug]
        if county_slug:
            target = "/property-search/" + target_slug + "/" + county_slug
            if constituency_slug:
                target += "/" + constituency_slug
                if area_slug:
                    target += "/" + area_slug
            return redirect(target, code=301)
        return redirect("/" + target_slug, code=301)
    page = SEO_CATEGORY_PAGES.get(category_slug)
    if not page:
        abort(404)
    category = page["category"]
    enabled = visible_categories()
    if category not in enabled and category not in {"all", "student_accommodation"}:
        abort(404)
    if category == "all" and not enabled:
        abort(404)
    if category == "student_accommodation" and not any(x in enabled for x in ("residential", "short_stay")):
        abort(404)
    county = county_by_slug(county_slug) if county_slug else None
    if county_slug and not county:
        abort(404)
    constituency = constituency_by_slug(county, constituency_slug) if county and constituency_slug else None
    if constituency_slug and not constituency:
        abort(404)
    area_name = None
    if area_slug:
        if not county or not constituency:
            abort(404)
        area_card = next((item for item in published_area_cards(county, constituency) if item["slug"] == slugify(area_slug)), None)
        if area_card:
            area_name = area_card["name"]
        else:
            area_name = next((ward for ward in ward_map(county).get(constituency, []) if slugify(ward) == slugify(area_slug)), None)
        if not area_name:
            abort(404)
    clauses, params = [], []
    if category == "all":
        active_keys = list(enabled)
        clauses.append("l.category IN (" + ",".join("?" for _ in active_keys) + ")")
        params.extend(active_keys)
    elif category == "student_accommodation":
        student_categories = [key for key in ("residential", "short_stay") if key in enabled]
        clauses.append("l.category IN (" + ",".join("?" for _ in student_categories) + ")")
        params.extend(student_categories)
        student_terms = ("hostel", "student", "dorm", "mabweni", "campus")
        text_fields = ("l.title", "l.description", "l.property_type", "l.amenities", "l.location_name")
        clauses.append("(" + " OR ".join("lower(COALESCE(" + field + ",'')) LIKE ?" for field in text_fields for _ in student_terms) + ")")
        params.extend([f"%{term}%" for _field in text_fields for term in student_terms])
    else:
        clauses.append("l.category=?")
        params.append(category)
    if county:
        clauses.append("l.county=?"); params.append(county)
    if constituency:
        clauses.append("l.constituency=?"); params.append(constituency)
    if area_name:
        clauses.append("(lower(COALESCE(l.local_area,''))=lower(?) OR lower(COALESCE(l.ward,''))=lower(?) OR lower(COALESCE(l.location_name,'')) LIKE ? OR lower(COALESCE(l.landmarks,'')) LIKE ?)")
        area_pattern = f"%{area_name.casefold()}%"
        params.extend([area_name, area_name, area_pattern, area_pattern])
    listings = public_listings(" AND ".join(clauses), tuple(params), 300)
    place_name = area_name or constituency or county or "Kenya"
    if area_name:
        place_suffix = f" in {area_name}, {constituency}, {county} County, Kenya"
    elif constituency:
        place_suffix = f" in {constituency}, {county} County, Kenya"
    elif county:
        place_suffix = f" in {county} County, Kenya"
    else:
        place_suffix = " across Kenya"
    seo_title = f"{page['label']}{place_suffix} | PataMahali"
    if len(seo_title) > 68:
        seo_title = f"{page['short']} in {place_name} | PataMahali"
    description = f"{page['description']}"
    if area_name:
        description = f"{page['label']} in {area_name}, {constituency}, {county} County, Kenya. {page['description']} Browse active property adverts for this exact ward or neighbourhood and compare the details supplied by each advertiser."
    elif constituency:
        description = f"{page['label']} in {constituency}, {county} County, Kenya. {page['description']} Browse live listings where available, explore nearby wards, and list a property in this exact area."
    elif county:
        description = f"{page['label']} in {county} County, Kenya. {page['description']} Explore the county's constituencies and local areas, then open any live listings published here."
    nearby_areas = [item for item in published_area_cards(county, constituency) if not area_name or item["slug"] != slugify(area_name)][:60] if county else []
    wards = ward_map(county).get(constituency, []) if county and constituency else []
    constituency_cards = []
    if county and not constituency:
        constituency_cards = [{"name": name, "slug": slugify(name)} for name in COUNTY_CONSTITUENCIES.get(county, [])]
    enabled = visible_categories()
    category_links = [{"slug": slug, "label": item["label"], "count": item["category"]} for slug, item in SEO_CATEGORY_PAGES.items() if slug != category_slug and (item["category"] == "all" or item["category"] == "student_accommodation" or item["category"] in enabled)]
    photo_section = next((section for section in PHOTO_SECTIONS if section["category"] == category and not section.get("type")), None) if category in CATEGORY_META else None
    hero_cards = list(photo_section.get("cards", [])) if photo_section else []
    # Give each county / constituency / locality page its own stable photo choice.
    # This avoids repeating one identical hero image across the entire directory.
    hero_key = "|".join(str(value or "") for value in (category, county, constituency, area_name))
    hero_index = int(hashlib.sha256(hero_key.encode("utf-8")).hexdigest()[:8], 16) % len(hero_cards) if hero_cards else 0
    hero_photo = hero_cards[hero_index] if hero_cards else None
    canonical_url = public_base() + request.path
    page_faqs = [
        ("How do I confirm a property is available?", "Contact the named owner, agent or accommodation provider directly. Availability can change, so confirm the price, viewing or booking terms before making arrangements."),
        ("Does a PataMahali check replace title or legal verification?", "No. A PataMahali checked label describes the platform's stated listing checks. Independently verify land or property ownership, documents, boundaries and the person receiving payment."),
        ("Can I search outside Nairobi?", "Yes. PataMahali's location directory covers counties, constituencies and supported local areas across Kenya. Search by county, town, estate or neighbourhood."),
        ("How can I advertise a property?", "Property owners and authorised agents can register, submit a property and provide the requested contact and verification information. A listing is not public until the platform's approval requirements are completed."),
    ]
    faq_schema = {"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": [
        {"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in page_faqs
    ]}
    # Don't index empty, nearly-identical category/location combinations. The main
    # county and constituency directory pages remain indexable and discoverable.
    allow_index = (county is None) or bool(listings)
    if county is None:
        allow_index = True
    return render_template("property_search_page.html", page=page, category=category, county=county,
        constituency=constituency, area_name=area_name, place_name=place_name, listings=listings, seo_title=seo_title,
        description=description, canonical_url=canonical_url, allow_index=allow_index,
        nearby_areas=nearby_areas, wards=wards, constituency_cards=constituency_cards,
        category_links=category_links, counties=sorted(COUNTY_CONSTITUENCIES.keys()), hero_photo=hero_photo,
        page_faqs=page_faqs, faq_schema=faq_schema)


@app.route("/listing/<int:listing_id>")
def listing_detail(listing_id: int):
    row = get_db().execute("SELECT l.*,u.full_name AS partner_name,u.business_name,u.role AS partner_role,u.phone AS partner_phone,u.email AS partner_email,u.contact_preference AS contact_preference,u.website_url AS website_url,u.social_url AS social_url,u.verified AS partner_verified FROM listings l JOIN users u ON l.owner_id=u.id WHERE l.id=?", (listing_id,)).fetchone()
    if not row or not is_public_listing(row):
        abort(404)
    get_db().execute("UPDATE listings SET views=views+1 WHERE id=?", (listing_id,))
    log_event("listing_view", request.path, json.dumps({"listing_id": listing_id, "category": row["category"]}))
    try:
        posted = datetime.fromisoformat(row["posted_at"])
        posted_display = posted.strftime("%d %b %Y")
    except (ValueError, TypeError):
        posted_display = row["posted_at"][:10]
    rating_summary = get_db().execute("SELECT ROUND(AVG(stars),1) AS average,COUNT(*) AS count FROM ratings WHERE listing_id=?", (listing_id,)).fetchone()
    my_rating = None
    viewer = get_current_user()
    if viewer and viewer["role"] == "seeker":
        my_rating = get_db().execute("SELECT stars,review FROM ratings WHERE listing_id=? AND reviewer_id=?", (listing_id, viewer["id"])).fetchone()
    return render_template("listing_detail.html", listing=row, images=listing_images(row), category=CATEGORY_META.get(row["category"], CATEGORY_META["residential"]), posted_display=posted_display, rating_summary=rating_summary, my_rating=my_rating)


@app.post("/listing/<int:listing_id>/rate")
@login_required
def rate_listing(listing_id: int):
    user = get_current_user()
    if not user or user["role"] != "seeker":
        flash("Property ratings are available to signed-in house seekers.", "warning")
        return redirect(url_for("listing_detail", listing_id=listing_id) + "#ratings")
    row = get_db().execute("SELECT * FROM listings WHERE id=?", (listing_id,)).fetchone()
    if not row or not is_public_listing(row): abort(404)
    if row["owner_id"] == user["id"]:
        flash("You cannot rate your own property.", "warning")
        return redirect(url_for("listing_detail", listing_id=listing_id) + "#ratings")
    try:
        stars = int(request.form.get("stars", "5"))
        if stars < 1 or stars > 5: raise ValueError()
    except ValueError:
        flash("Choose a rating from 1 to 5 stars.", "error")
        return redirect(url_for("listing_detail", listing_id=listing_id) + "#ratings")
    review = request.form.get("review", "").strip()[:1200]
    get_db().execute("INSERT INTO ratings(listing_id,reviewer_id,stars,review,created_at) VALUES(?,?,?,?,?) ON CONFLICT(listing_id,reviewer_id) DO UPDATE SET stars=excluded.stars,review=excluded.review,created_at=excluded.created_at", (listing_id, user["id"], stars, review, now_iso()))
    audit("property_rating_saved", "listing", listing_id, f"Stars={stars}")
    flash("Your rating has been saved.", "success")
    return redirect(url_for("listing_detail", listing_id=listing_id) + "#ratings")


@app.post("/listing/<int:listing_id>/interest")
def express_interest(listing_id: int):
    row = get_db().execute("SELECT * FROM listings WHERE id=?", (listing_id,)).fetchone()
    if not row or not is_public_listing(row):
        abort(404)
    name = request.form.get("full_name", "").strip()[:120]
    phone = request.form.get("phone", "").strip()[:40]
    email = request.form.get("email", "").strip()[:160]
    message = request.form.get("message", "").strip()[:2000]
    if not name or not phone:
        flash("Please add your name and phone number so the property partner can reply.", "error")
        return redirect(url_for("listing_detail", listing_id=listing_id) + "#interest")
    user = get_current_user()
    cur = get_db().execute("INSERT INTO interests(listing_id,seeker_id,full_name,phone,email,message,created_at) VALUES(?,?,?,?,?,?,?)", (listing_id, user["id"] if user and user["role"] == "seeker" else None, name, phone, email, message, now_iso()))
    # Link the voluntary enquiry contact to this browser, reducing repeat counts when
    # the same person returns on another visit/device using the same supplied number.
    visitor_key = current_visitor_key()
    normalized_phone = normalize_visitor_phone(phone)
    stamp = now_iso()
    tracked = get_db().execute("SELECT visitor_key FROM visitor_sessions WHERE visitor_key=?", (visitor_key,)).fetchone()
    if tracked:
        get_db().execute("UPDATE visitor_sessions SET user_id=COALESCE(?,user_id),role='house seeker',contact_name=?,contact_phone=?,last_seen=?,last_path=? WHERE visitor_key=?", (user["id"] if user and user["role"] == "seeker" else None, name, normalized_phone, stamp, request.path[:500], visitor_key))
    else:
        get_db().execute("INSERT INTO visitor_sessions(visitor_key,user_id,role,first_seen,last_seen,last_path,device,page_views,visit_count,last_visit_at,contact_name,contact_phone) VALUES(?,?,?,?,?,?,?,0,1,?,?,?)", (visitor_key, user["id"] if user and user["role"] == "seeker" else None, "house seeker", stamp, stamp, request.path[:500], device_label(request.headers.get("User-Agent", "")), stamp, name, normalized_phone))
    log_event("interest_submitted", request.path, json.dumps({"listing_id": listing_id, "interest_id": cur.lastrowid}))
    audit("interest_submitted", "listing", listing_id, f"Enquiry submitted by {name}")
    flash("Your interest has been sent. The property partner can now contact you to confirm availability and viewing details.", "success")
    return redirect(url_for("listing_detail", listing_id=listing_id) + "#interest")


@app.post("/listing/<int:listing_id>/report-taken")
def report_taken(listing_id: int):
    row = get_db().execute("SELECT * FROM listings WHERE id=?", (listing_id,)).fetchone()
    if not row or not is_public_listing(row):
        abort(404)
    reason = request.form.get("reason", "").strip()[:800] or "Reported as no longer available"
    user = get_current_user()
    name = (user["full_name"] if user else request.form.get("reporter_name", "Visitor").strip()[:120])
    get_db().execute("INSERT INTO reports(listing_id,reporter_id,reporter_name,reason,created_at) VALUES(?,?,?,?,?)", (listing_id, user["id"] if user else None, name, reason, now_iso()))
    get_db().execute("UPDATE listings SET status='reported_taken',updated_at=? WHERE id=?", (now_iso(), listing_id))
    log_event("listing_reported_taken", request.path, json.dumps({"listing_id": listing_id}))
    audit("listing_reported_taken", "listing", listing_id, reason)
    flash("Thank you. The listing has been hidden while the report is reviewed by an administrator.", "success")
    return redirect(url_for("homes"))


@app.route("/privacy")
def privacy_policy():
    return render_template("privacy.html")


@app.route("/terms")
def terms_of_use():
    return render_template("terms.html")


@app.route("/about")
def about_patamahali():
    return render_template("about.html")


@app.route("/company")
def company_profile():
    """Public profile of the company behind PataMahali and other digital products."""
    return render_template("company.html")


@app.route("/how-to-use")
def how_to_use():
    return render_template("how_to_use.html")

@app.route("/contact")
def contact_us():
    return render_template("contact.html")

@app.route("/get-your-own-site", methods=["GET", "POST"])
def get_your_own_site():
    """Collect a website/app brief and show a live, server-verified planning range."""
    estimate_min, estimate_max = calculate_site_build_estimate({})
    submitted = request.args.get("submitted", "") == "1"
    if request.method == "POST":
        # Quiet honeypot: bots that fill the hidden field receive the same success flow.
        if request.form.get("company_website", "").strip():
            return redirect(url_for("get_your_own_site", submitted=1))
        form = request.form
        name = re.sub(r"\s+", " ", form.get("name", "").strip())[:100]
        phone = form.get("phone", "").strip()[:50]
        phone_digits = re.sub(r"\D", "", phone)
        email = form.get("email", "").strip()[:160]
        business_name = form.get("business_name", "").strip()[:150]
        location = form.get("location", "").strip()[:120]
        project_type = form.get("project_type", "other").strip()
        project_summary = form.get("project_summary", "").strip()[:4000]
        pages_count = form.get("pages_count", "1-5").strip()
        complexity = form.get("complexity", "basic").strip()
        content_status = form.get("content_status", "ready").strip()
        domain_status = form.get("domain_status", "not-sure").strip()
        timeline = form.get("timeline", "flexible").strip()
        budget_range = form.get("budget_range", "not-sure").strip()
        selected_features = sorted({value for value in form.getlist("features") if value in SITE_BUILD_FEATURES})
        valid_email = not email or bool(re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email))
        valid = (
            bool(name) and 9 <= len(phone_digits) <= 15 and valid_email
            and project_type in SITE_BUILD_TYPES and pages_count in SITE_BUILD_PAGE_RANGES
            and complexity in SITE_BUILD_COMPLEXITY and content_status in SITE_BUILD_CONTENT
            and domain_status in {"not-sure", "have-domain", "need-domain", "have-hosting", "need-both"}
            and timeline in SITE_BUILD_TIMELINE
            and budget_range in {"not-sure", "under-10000", "10000-25000", "25000-50000", "50000-100000", "100000-plus"}
            and len(project_summary) >= 20
        )
        if not valid:
            flash("Please check your name, phone, email and project brief. The brief should describe what you need in at least a few words.", "warning")
            estimate_min, estimate_max = calculate_site_build_estimate(form)
            return render_template(
                "get_your_own_site.html", estimate_min=estimate_min, estimate_max=estimate_max,
                form_data=form, selected_features=set(selected_features), pricing_config={
                    "types": SITE_BUILD_TYPES, "pages": SITE_BUILD_PAGE_RANGES,
                    "complexity": SITE_BUILD_COMPLEXITY, "content": SITE_BUILD_CONTENT,
                    "features": SITE_BUILD_FEATURES, "timeline": SITE_BUILD_TIMELINE,
                }, submitted=False
            ), 400
        estimate_min, estimate_max = calculate_site_build_estimate(form)
        stamp = now_iso()
        cursor = get_db().execute(
            "INSERT INTO site_build_requests(name,phone,email,business_name,location,project_type,pages_count,complexity,features_json,content_status,domain_status,timeline,budget_range,project_summary,estimated_min,estimated_max,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?, 'New',?,?)",
            (name, phone, email, business_name, location, project_type, pages_count, complexity,
             json.dumps(selected_features), content_status, domain_status, timeline, budget_range,
             project_summary, estimate_min, estimate_max, stamp, stamp)
        )
        request_id = cursor.lastrowid
        log_event("site_build_request", request.path, json.dumps({"request_id": request_id, "project_type": project_type, "estimate_min": estimate_min, "estimate_max": estimate_max}))
        flash(f"Your request has been received. Reference #{request_id}. The range is an initial estimate; we will confirm the final scope and price with you.", "success")
        return redirect(url_for("get_your_own_site", submitted=1))
    return render_template(
        "get_your_own_site.html", estimate_min=estimate_min, estimate_max=estimate_max,
        form_data={}, selected_features=set(), submitted=submitted,
        pricing_config={"types": SITE_BUILD_TYPES, "pages": SITE_BUILD_PAGE_RANGES,
            "complexity": SITE_BUILD_COMPLEXITY, "content": SITE_BUILD_CONTENT,
            "features": SITE_BUILD_FEATURES, "timeline": SITE_BUILD_TIMELINE},
    )


@app.route("/rate-us", methods=["GET", "POST"])
def rate_site():
    user = get_current_user()
    if request.method == "POST":
        if not user:
            flash("Sign in first so each account can leave or update one site rating.", "warning")
            return redirect(url_for("login", next=url_for("rate_site")))
        if user["role"] == "admin":
            flash("Administrator accounts cannot submit public site ratings.", "warning")
            return redirect(url_for("rate_site"))
        try:
            stars = int(request.form.get("stars", "0"))
        except (TypeError, ValueError):
            stars = 0
        review = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", request.form.get("review", "")).strip()[:600]
        if stars not in {1,2,3,4,5}:
            flash("Choose a rating from 1 to 5 stars.", "error")
            return redirect(url_for("rate_site"))
        get_db().execute("INSERT INTO site_reviews(reviewer_id,stars,review,created_at) VALUES(?,?,?,?) ON CONFLICT(reviewer_id) DO UPDATE SET stars=excluded.stars,review=excluded.review,created_at=excluded.created_at", (user["id"], stars, review, now_iso()))
        audit("site_rating_submitted", "site_review", user["id"], f"Stars={stars}")
        flash("Thanks for rating PataMahali. Your rating is now included in the public site score.", "success")
        return redirect(url_for("rate_site"))
    reviews = get_db().execute("SELECT r.stars,r.review,r.created_at,u.full_name,u.business_name FROM site_reviews r JOIN users u ON u.id=r.reviewer_id ORDER BY r.created_at DESC LIMIT 30").fetchall()
    mine = get_db().execute("SELECT stars,review FROM site_reviews WHERE reviewer_id=?", (user["id"],)).fetchone() if user and user["role"] != "admin" else None
    return render_template("rate_us.html", reviews=reviews, my_review=mine)

@app.route("/partners")
def partners_directory():
    rows = get_db().execute("SELECT u.id,u.full_name,u.business_name,u.role,u.created_at,COUNT(l.id) AS listing_count FROM users u LEFT JOIN listings l ON l.owner_id=u.id AND l.status='available' AND l.approval_status='approved' AND l.payment_status='paid' AND l.property_verified=1 WHERE u.role IN ('owner','agent','host','business') AND u.verified=1 AND u.suspended=0 GROUP BY u.id ORDER BY listing_count DESC,u.full_name").fetchall()
    return render_template("partners.html", partners=rows)


@app.route("/partner/register", methods=["GET", "POST"])
def partner_register():
    if request.method == "POST":
        full_name = request.form.get("full_name", "").strip()[:120]
        business_name = request.form.get("business_name", "").strip()[:160]
        role = request.form.get("role", "owner").strip()
        email = request.form.get("email", "").strip().lower()[:160] or None
        phone = request.form.get("phone", "").strip()[:40]
        contact_preference = request.form.get("contact_preference", "whatsapp").strip()
        website_url = safe_external_url(request.form.get("website_url", "").strip())[:300]
        social_url = safe_external_url(request.form.get("social_url", "").strip())[:300]
        if is_competitor_property_portal_url(website_url) or is_competitor_property_portal_url(social_url):
            flash("Please use your own website or social profile, not a competing property marketplace.", "error")
            return render_template("partner_register.html", form=request.form)
        password = request.form.get("password", "")
        recovery_question = request.form.get("recovery_question", "").strip()
        recovery_answer = normalized_recovery_answer(request.form.get("recovery_answer", ""))
        # Identity-card uploads are optional and are not required to create a partner account.
        identity_type = "none"
        if contact_preference not in {"whatsapp", "call", "email", "website"}: contact_preference = "whatsapp"
        front = ""
        back = ""
        if role not in {"owner", "agent", "host", "business"}:
            role = "owner"
        if not full_name or not phone or not password or len(password) < 10:
            flash("Add your name and phone, and use a password of at least 10 characters.", "error")
            return render_template("partner_register.html", form=request.form)
        if recovery_question not in RECOVERY_QUESTIONS or len(recovery_answer) < 3:
            flash("Choose a private account-recovery question and enter an answer you can remember. The answer is stored as a password hash.", "error")
            return render_template("partner_register.html", form=request.form)
        # New accounts remain unverified until an administrator reviews contact and property evidence.
        try:
            cur = get_db().execute("INSERT INTO users(role,account_type,full_name,business_name,email,phone,contact_preference,website_url,social_url,password_hash,identity_type,identity_front,identity_back,created_at,recovery_question,recovery_answer_hash,recovery_updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (role, role, full_name, business_name, email, phone, contact_preference, website_url, social_url, generate_password_hash(password), identity_type, front, back, now_iso(), recovery_question, generate_password_hash(recovery_answer), now_iso()))
        except sqlite3.IntegrityError:
            flash("That email address is already registered. Please sign in instead or use another email.", "error")
            return render_template("partner_register.html", form=request.form)
        session.clear()
        session["user_id"] = cur.lastrowid
        session["csrf_token"] = secrets.token_urlsafe(24)
        session["visitor_key"] = secrets.token_urlsafe(20)
        refresh_current_user_cache()
        audit("partner_registered", "user", cur.lastrowid, f"Partner role={role}")
        flash("Partner application received. Your identity check is pending. You can submit listings and payment references, but nothing publishes until the required checks pass.", "success")
        return redirect(url_for("partner_dashboard"))
    return render_template("partner_register.html", form={})


@app.route("/partner/login", methods=["GET", "POST"])
def partner_login():
    if request.method == "POST":
        if auth_is_limited("partner"):
            flash("Too many unsuccessful sign-in attempts. Try again in 15 minutes.", "error")
            return render_template("partner_login.html"), 429
        identity = request.form.get("identity", "").strip().lower()
        password = request.form.get("password", "")
        user = get_db().execute("SELECT * FROM users WHERE (lower(email)=? OR phone=?) AND role IN ('owner','agent','host','business')", (identity, identity)).fetchone()
        if not user or not check_password_hash(user["password_hash"], password):
            auth_failed("partner")
            flash("Those sign-in details did not match a partner account.", "error")
        elif user["suspended"]:
            flash("This partner account is temporarily suspended. Please contact support.", "error")
        else:
            auth_succeeded("partner")
            session.clear(); session["user_id"] = user["id"]; session["csrf_token"] = secrets.token_urlsafe(24); session["visitor_key"] = secrets.token_urlsafe(20)
            refresh_current_user_cache()
            get_db().execute("UPDATE users SET last_login=? WHERE id=?", (now_iso(), user["id"]))
            audit("partner_login", "user", user["id"])
            return redirect(safe_next_url(request.args.get("next")) or url_for("partner_dashboard"))
    return render_template("partner_login.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        if auth_is_limited("seeker"):
            flash("Too many unsuccessful sign-in attempts. Try again in 15 minutes.", "error")
            return render_template("login.html"), 429
        identity = request.form.get("identity", "").strip().lower()
        password = request.form.get("password", "")
        user = get_db().execute("SELECT * FROM users WHERE (lower(email)=? OR phone=?) AND role='seeker'", (identity, identity)).fetchone()
        if not user or not check_password_hash(user["password_hash"], password):
            auth_failed("seeker")
            flash("Those sign-in details did not match a house-seeker account.", "error")
        elif user["suspended"]:
            flash("This account is temporarily suspended.", "error")
        else:
            auth_succeeded("seeker")
            session.clear(); session["user_id"] = user["id"]; session["csrf_token"] = secrets.token_urlsafe(24); session["visitor_key"] = secrets.token_urlsafe(20)
            refresh_current_user_cache()
            get_db().execute("UPDATE users SET last_login=? WHERE id=?", (now_iso(), user["id"]))
            audit("seeker_login", "user", user["id"])
            return redirect(safe_next_url(request.args.get("next")) or url_for("index"))
    return render_template("login.html")


@app.route("/join", methods=["GET", "POST"])
def join():
    if request.method == "POST":
        name = request.form.get("full_name", "").strip()[:120]
        phone = request.form.get("phone", "").strip()[:40]
        email = request.form.get("email", "").strip().lower()[:160] or None
        password = request.form.get("password", "")
        if not name or not phone or len(password) < 10:
            flash("Add your name and phone number, and use a password of at least 10 characters.", "error")
        else:
            try:
                cur = get_db().execute("INSERT INTO users(role,account_type,full_name,email,phone,password_hash,created_at) VALUES('seeker','seeker',?,?,?,?,?)", (name, email, phone, generate_password_hash(password), now_iso()))
                session.clear(); session["user_id"] = cur.lastrowid; session["csrf_token"] = secrets.token_urlsafe(24); session["visitor_key"] = secrets.token_urlsafe(20)
                refresh_current_user_cache()
                audit("seeker_registered", "user", cur.lastrowid)
                flash("Your house-seeker account is ready.", "success")
                return redirect(url_for("index"))
            except sqlite3.IntegrityError:
                flash("That email address is already registered. Please sign in.", "error")
    return render_template("join.html")


@app.post("/logout")
@login_required
def logout():
    user = get_current_user()
    audit("logout", "user", user["id"] if user else "")
    session.clear()
    return redirect(url_for("index"))


@app.post("/partner/profile")
@partner_required
def partner_profile_update():
    user = get_current_user()
    phone = request.form.get("phone", "").strip()[:40]
    email = request.form.get("email", "").strip().lower()[:160] or None
    preference = request.form.get("contact_preference", "whatsapp").strip()
    website = safe_external_url(request.form.get("website_url", "").strip())[:300]
    social = safe_external_url(request.form.get("social_url", "").strip())[:300]
    if is_competitor_property_portal_url(website) or is_competitor_property_portal_url(social):
        flash("Please use your own website or social profile, not a competing property marketplace.", "error")
        return redirect(url_for("partner_dashboard") + "#contact-profile")
    if preference not in {"whatsapp", "call", "email", "website"}: preference = "whatsapp"
    if not phone:
        flash("Add a phone number so people can contact you.", "error")
        return redirect(url_for("partner_dashboard") + "#contact-profile")
    if request.form.get("website_url", "").strip() and not website:
        flash("Website URL must be a valid HTTP or HTTPS link.", "error")
        return redirect(url_for("partner_dashboard") + "#contact-profile")
    if request.form.get("social_url", "").strip() and not social:
        flash("Social profile URL must be a valid HTTP or HTTPS link.", "error")
        return redirect(url_for("partner_dashboard") + "#contact-profile")
    try:
        get_db().execute("UPDATE users SET phone=?,email=?,contact_preference=?,website_url=?,social_url=? WHERE id=?", (phone,email,preference,website,social,user["id"]))
    except sqlite3.IntegrityError:
        flash("That email is already associated with another account.", "error")
        return redirect(url_for("partner_dashboard") + "#contact-profile")
    audit("partner_contact_profile_updated", "user", user["id"])
    flash("Your public contact options have been updated.", "success")
    return redirect(url_for("partner_dashboard") + "#contact-profile")


@app.route("/partner/dashboard")
@partner_required
def partner_dashboard():
    user = get_current_user()
    listing_rows = get_db().execute("SELECT * FROM listings WHERE owner_id=? ORDER BY posted_at DESC", (user["id"],)).fetchall()
    listings = [dict(row) for row in listing_rows]
    interests = get_db().execute("SELECT i.*,l.title AS listing_title,l.owner_id FROM interests i JOIN listings l ON l.id=i.listing_id WHERE l.owner_id=? ORDER BY i.created_at DESC LIMIT 30", (user["id"],)).fetchall()
    stats = {
        "listings": len(listings),
        "published": sum(1 for x in listings if x["status"] == "available" and x["approval_status"] == "approved" and x["payment_status"] == "paid" and x["property_verified"]),
        "enquiries": get_db().execute("SELECT COUNT(*) FROM interests i JOIN listings l ON i.listing_id=l.id WHERE l.owner_id=?", (user["id"],)).fetchone()[0],
    }
    return render_template("partner_dashboard.html", listings=listings, interests=interests, stats=stats)


@app.route("/partner/listings/<int:listing_id>/renew", methods=["GET", "POST"])
@partner_required
def partner_renew_listing(listing_id):
    user = get_current_user()
    listing = get_db().execute("SELECT * FROM listings WHERE id=? AND owner_id=?", (listing_id, user["id"])).fetchone()
    if not listing:
        abort(404)
    if listing["status"] not in {"available", "expired", "archived"} or not (listing["approval_status"] == "approved" and listing["property_verified"] and listing["payment_status"] == "paid"):
        flash("Only a previously approved and paid listing that has not been marked taken, rejected or withdrawn can be renewed.", "warning")
        return redirect(url_for("partner_dashboard"))
    if request.method == "POST":
        reference = request.form.get("payment_reference", "").strip()[:120]
        if not reference:
            flash("Enter the new M-Pesa/payment reference after paying the same fee shown below.", "error")
        elif listing["renewal_payment_status"] == "submitted":
            flash("A renewal payment is already awaiting administrator review for this property.", "warning")
        else:
            get_db().execute("UPDATE listings SET renewal_payment_status='submitted',renewal_payment_reference=?,renewal_submitted_at=?,updated_at=? WHERE id=? AND owner_id=?", (reference, now_iso(), now_iso(), listing_id, user["id"]))
            audit("listing_renewal_payment_submitted", "listing", listing_id, f"Fee={float(listing['fee_amount'] or fee_for_category(listing['category']))}; reference supplied")
            flash("Renewal payment submitted. The listing stays hidden after its expiry until an administrator confirms the payment.", "success")
            return redirect(url_for("partner_dashboard"))
    return render_template("partner_renew_listing.html", listing=listing,
        renewal_fee=float(listing["fee_amount"] or fee_for_category(listing["category"])),
        payment_method=setting("payment_method", "M-Pesa"), payment_paybill=setting("payment_paybill", ""),
        payment_account=setting("payment_account", ""), payment_phone=setting("payment_phone", ""),
        payment_instructions=setting("payment_instructions", DEFAULT_SETTINGS["payment_instructions"]),
        expiry_days=listing_lifecycle_days())


@app.route("/partner/listings/<int:listing_id>/boost", methods=["GET", "POST"])
@partner_required
def partner_boost(listing_id):
    user = get_current_user()
    listing = get_db().execute("SELECT * FROM listings WHERE id=? AND owner_id=?", (listing_id, user["id"])).fetchone()
    if not listing:
        abort(404)
    requests_for_listing = get_db().execute("SELECT * FROM boost_requests WHERE listing_id=? AND owner_id=? ORDER BY created_at DESC", (listing_id, user["id"])).fetchall()
    if request.method == "POST":
        tier = (request.form.get("tier") or "").strip().lower()
        if tier not in {"vip", "vvip"}:
            flash("Choose either VIP or VVIP visibility.", "error")
            return redirect(url_for("partner_boost", listing_id=listing_id))
        if not (listing["status"] == "available" and listing["approval_status"] == "approved" and listing["payment_status"] == "paid" and listing["property_verified"]):
            flash("Boost requests open once this property is live and approved. Finish the normal listing checks first.", "warning")
            return redirect(url_for("partner_boost", listing_id=listing_id))
        pending = get_db().execute("SELECT id FROM boost_requests WHERE listing_id=? AND status='pending' LIMIT 1", (listing_id,)).fetchone()
        if pending:
            flash("A boost payment is already waiting for admin review for this property.", "warning")
            return redirect(url_for("partner_boost", listing_id=listing_id))
        payment_reference = request.form.get("payment_reference", "").strip()[:120]
        if not payment_reference:
            flash("Enter the payment transaction/reference code. A real boost is applied only after an administrator reconciles it.", "error")
            return redirect(url_for("partner_boost", listing_id=listing_id))
        fee_key = "boost_fee_vvip" if tier == "vvip" else "boost_fee_vip"
        try:
            fee_amount = max(0, float(setting(fee_key, DEFAULT_SETTINGS[fee_key])))
        except (ValueError, TypeError):
            fee_amount = float(DEFAULT_SETTINGS[fee_key])
        timestamp = now_iso()
        get_db().execute("INSERT INTO boost_requests(listing_id,owner_id,tier,fee_amount,payment_reference,status,created_at,updated_at) VALUES(?,?,?,?,?,'pending',?,?)",
            (listing_id, user["id"], tier, fee_amount, payment_reference, timestamp, timestamp))
        audit("boost_payment_submitted", "listing", listing_id, f"Tier={tier}; fee={fee_amount}; reference supplied")
        flash("Boost request submitted. It will be applied after the admin confirms payment and reviews the request.", "success")
        return redirect(url_for("partner_boost", listing_id=listing_id))
    return render_template("partner_boost.html", listing=listing, boost_requests=requests_for_listing,
        vip_fee=setting("boost_fee_vip", DEFAULT_SETTINGS["boost_fee_vip"]),
        vvip_fee=setting("boost_fee_vvip", DEFAULT_SETTINGS["boost_fee_vvip"]),
        vip_days=setting("boost_duration_days_vip", DEFAULT_SETTINGS["boost_duration_days_vip"]),
        vvip_days=setting("boost_duration_days_vvip", DEFAULT_SETTINGS["boost_duration_days_vvip"]))


@app.route("/partner/recover", methods=["GET", "POST"])
def partner_recover():
    account = None
    stage = "lookup"
    identity = ""
    if request.method == "POST":
        if auth_is_limited("recovery"):
            flash("Too many recovery attempts. Please try again in 15 minutes.", "error")
            return render_template("partner_recover.html", stage="lookup", identity=""), 429
        stage = request.form.get("stage", "lookup")
        if stage == "lookup":
            identity = request.form.get("identity", "").strip().lower()[:160]
            account = get_db().execute("SELECT id,recovery_question,recovery_answer_hash FROM users WHERE (lower(email)=? OR phone=?) AND role IN ('owner','agent','host','business')", (identity, identity)).fetchone()
            if account and account["recovery_question"] and account["recovery_answer_hash"]:
                return render_template("partner_recover.html", stage="reset", identity=identity, account_id=account["id"], recovery_question=account["recovery_question"])
            auth_failed("recovery")
            flash("We could not verify an owner account with recovery details. Try the account's registered email or phone, or contact support.", "error")
            return render_template("partner_recover.html", stage="lookup", identity=identity)
        try:
            account_id = int(request.form.get("account_id", "0"))
        except ValueError:
            account_id = 0
        account = get_db().execute("SELECT * FROM users WHERE id=? AND role IN ('owner','agent','host','business')", (account_id,)).fetchone()
        answer = normalized_recovery_answer(request.form.get("recovery_answer", ""))
        new_password = request.form.get("new_password", "")
        if not account or not account["recovery_answer_hash"] or not check_password_hash(account["recovery_answer_hash"], answer):
            auth_failed("recovery")
            flash("The recovery answer did not match. Please try again.", "error")
            if account:
                return render_template("partner_recover.html", stage="reset", identity=account["email"] or account["phone"], account_id=account["id"], recovery_question=account["recovery_question"]), 401
            return render_template("partner_recover.html", stage="lookup", identity=""), 401
        if len(new_password) < 10:
            flash("Use a new password with at least 10 characters.", "error")
            return render_template("partner_recover.html", stage="reset", identity=account["email"] or account["phone"], account_id=account["id"], recovery_question=account["recovery_question"]), 400
        get_db().execute("UPDATE users SET password_hash=? WHERE id=?", (generate_password_hash(new_password), account["id"]))
        auth_succeeded("recovery")
        audit("partner_password_recovered", "user", account["id"], "Password reset using configured recovery answer")
        flash("Password updated. You can now sign in to your existing PataMahali account.", "success")
        return redirect(url_for("partner_login"))
    return render_template("partner_recover.html", stage=stage, identity=identity)


@app.post("/partner/recovery-settings")
@partner_required
def partner_recovery_settings():
    user = get_current_user()
    question = request.form.get("recovery_question", "").strip()
    answer = normalized_recovery_answer(request.form.get("recovery_answer", ""))
    current_password = request.form.get("current_password", "")
    stored = get_db().execute("SELECT password_hash FROM users WHERE id=?", (user["id"],)).fetchone()
    if question not in RECOVERY_QUESTIONS or len(answer) < 3:
        flash("Choose a question and provide an answer of at least 3 characters.", "error")
    elif not stored or not check_password_hash(stored["password_hash"], current_password):
        flash("Enter your current password to protect recovery settings.", "error")
    else:
        get_db().execute("UPDATE users SET recovery_question=?,recovery_answer_hash=?,recovery_updated_at=? WHERE id=?", (question, generate_password_hash(answer), now_iso(), user["id"]))
        audit("partner_recovery_settings_updated", "user", user["id"])
        flash("Account recovery details saved. Your answer is stored as a password hash, not as readable text.", "success")
    return redirect(url_for("partner_dashboard") + "#account-recovery")


@app.route("/partner/management")
@partner_required
def partner_management():
    target = safe_external_url(setting("management_url", ""))
    if target:
        return redirect(target, code=302)
    return render_template("management_not_connected.html")


@app.route("/partner/listings/new", methods=["GET", "POST"])
@partner_required
def partner_new_listing():
    user = get_current_user()
    if request.method == "POST":
        category = request.form.get("category", "residential")
        if category not in CATEGORY_META:
            category = "residential"
        property_type = request.form.get("property_type", "").strip()[:120]
        title = request.form.get("title", "").strip()[:180]
        description = request.form.get("description", "").strip()[:5000]
        location = build_listing_location(request.form)
        location_name = location["location_name"]
        external_url = safe_external_url(request.form.get("external_url", ""))
        if is_competitor_property_portal_url(external_url):
            flash("Links to competing property marketplaces are not published here. Add your own website or booking page, or leave this optional field blank.", "error")
            return render_template("listing_form.html", form=request.form, categories=CATEGORY_META, price_periods=PRICE_PERIODS, location_catalog=selector_data())
        landmarks = request.form.get("landmarks", "").strip()[:1200]
        price_period = request.form.get("price_period", "per month").strip()
        property_condition = request.form.get("property_condition", "").strip()[:120]
        if price_period not in PRICE_PERIODS:
            price_period = "per month"
        try:
            price_amount = float(request.form.get("price_amount", "0") or 0)
            deposit_amount = float(request.form.get("deposit_amount", "") or 0)
            bedrooms = int(request.form.get("bedrooms", "") or 0) or None
            bathrooms = int(request.form.get("bathrooms", "") or 0) or None
        except ValueError:
            flash("Check that rent, deposit and bedroom fields contain valid numbers.", "error")
            return render_template("listing_form.html", form=request.form, categories=CATEGORY_META, price_periods=PRICE_PERIODS, location_catalog=selector_data())
        floor_area = request.form.get("floor_area", "").strip()[:80]
        amenities = request.form.get("amenities", "").strip()[:1200]
        water_quality = request.form.get("water_quality", "").strip()[:180]
        try:
            latitude = float(request.form.get("latitude", "").strip()) if request.form.get("latitude", "").strip() else None
            longitude = float(request.form.get("longitude", "").strip()) if request.form.get("longitude", "").strip() else None
            if latitude is not None and not -90 <= latitude <= 90: raise ValueError()
            if longitude is not None and not -180 <= longitude <= 180: raise ValueError()
        except ValueError:
            flash("Map coordinates are not valid. Use the map pin or leave coordinates blank for now.", "error")
            return render_template("listing_form.html", form=request.form, categories=CATEGORY_META, price_periods=PRICE_PERIODS, location_catalog=selector_data())
        if not title or not property_type or not location_name or not location["county"] or not location["constituency"] or not (location["ward"] or location["local_area"]) or price_amount < 0:
            flash("Please complete property name, type, price, county, constituency and a ward/neighbourhood or exact local area.", "error")
            return render_template("listing_form.html", form=request.form, categories=CATEGORY_META, price_periods=PRICE_PERIODS, location_catalog=selector_data())
        if latitude is None or longitude is None:
            flash("Add the property's map coordinates to help house seekers reach the real location. You can save this listing, but it cannot be approved until its location is checked.", "info")
        image_names = []
        selected_image_files = [file for file in request.files.getlist("images") if file and file.filename]
        if len(selected_image_files) > MAX_LISTING_IMAGES:
            flash(f"Choose no more than {MAX_LISTING_IMAGES} photos for one property. The first photo becomes the cover image.", "error")
            return render_template("listing_form.html", form=request.form, categories=CATEGORY_META, price_periods=PRICE_PERIODS, location_catalog=selector_data())
        try:
            for file in selected_image_files:
                if file and file.filename:
                    image_names.append(save_upload(file, LISTING_UPLOAD_DIR, ALLOWED_IMAGE_EXTENSIONS))
        except ValueError as exc:
            for name in image_names: (LISTING_UPLOAD_DIR / name).unlink(missing_ok=True)
            flash(str(exc), "error")
            return render_template("listing_form.html", form=request.form, categories=CATEGORY_META, price_periods=PRICE_PERIODS, location_catalog=selector_data())
        if not image_names:
            flash("Upload at least one genuine property photo so the review team can assess the listing.", "error")
            return render_template("listing_form.html", form=request.form, categories=CATEGORY_META, price_periods=PRICE_PERIODS, location_catalog=selector_data())
        fee = fee_for_category(category)
        payment_reference = request.form.get("payment_reference", "").strip()[:120]
        payment_status = "submitted" if payment_reference else "pending"
        cur = get_db().execute("""INSERT INTO listings(owner_id,category,property_type,title,description,price_amount,price_period,deposit_amount,bedrooms,bathrooms,floor_area,amenities,water_quality,location_name,county,constituency,ward,local_area,external_url,landmarks,latitude,longitude,property_condition,images,status,approval_status,payment_status,payment_reference,fee_amount,posted_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'pending','pending',?,?,?,?,?)""",
            (user["id"], category, property_type, title, description, price_amount, price_period, deposit_amount, bedrooms, bathrooms, floor_area, amenities, water_quality, location_name, location["county"], location["constituency"], location["ward"], location["local_area"], external_url, landmarks, latitude, longitude, property_condition, json.dumps(image_names), payment_status, payment_reference, fee, now_iso(), now_iso()))
        listing_id = cur.lastrowid
        log_event("property_submitted", request.path, json.dumps({"listing_id": listing_id, "category": category}))
        audit("property_submitted", "listing", listing_id, f"Fee {fee}; payment reference supplied={bool(payment_reference)}")
        flash("Listing saved privately. It will not appear in public searches until the payment is confirmed, your partner account is verified, and an administrator approves the property.", "success")
        return redirect(url_for("partner_dashboard"))
    return render_template("listing_form.html", form={}, categories=CATEGORY_META, price_periods=PRICE_PERIODS, location_catalog=selector_data())


@app.route("/partner/listings/<int:listing_id>/edit", methods=["GET", "POST"])
@partner_required
def partner_edit_listing(listing_id):
    user = get_current_user()
    row = get_db().execute("SELECT * FROM listings WHERE id=? AND owner_id=?", (listing_id, user["id"])).fetchone()
    if not row:
        abort(404)
    if request.method == "POST":
        category = request.form.get("category", row["category"])
        if category not in CATEGORY_META:
            category = row["category"]
        property_type = request.form.get("property_type", "").strip()[:120]
        title = request.form.get("title", "").strip()[:180]
        description = request.form.get("description", "").strip()[:5000]
        location = build_listing_location(request.form, row)
        location_name = location["location_name"]
        external_url = safe_external_url(request.form.get("external_url", row["external_url"] or ""))
        if is_competitor_property_portal_url(external_url):
            flash("Links to competing property marketplaces are not published here. Remove that link and add your own website or booking page, or leave the field blank.", "error")
            return redirect(url_for("partner_edit_listing", listing_id=listing_id))
        landmarks = request.form.get("landmarks", "").strip()[:1200]
        price_period = request.form.get("price_period", "per month").strip()
        condition = request.form.get("property_condition", "").strip()[:120]
        water_quality = request.form.get("water_quality", row["water_quality"] or "").strip()[:180]
        if price_period not in PRICE_PERIODS: price_period = "per month"
        try:
            price_amount = float(request.form.get("price_amount", "0") or 0)
            deposit_amount = float(request.form.get("deposit_amount", "") or 0)
            bedrooms = int(request.form.get("bedrooms", "") or 0) or None
            bathrooms = int(request.form.get("bathrooms", "") or 0) or None
            latitude = float(request.form.get("latitude", "").strip()) if request.form.get("latitude", "").strip() else None
            longitude = float(request.form.get("longitude", "").strip()) if request.form.get("longitude", "").strip() else None
            if latitude is not None and not -90 <= latitude <= 90: raise ValueError()
            if longitude is not None and not -180 <= longitude <= 180: raise ValueError()
        except ValueError:
            flash("Check the price, room and coordinate fields.", "error")
            return redirect(url_for("partner_edit_listing", listing_id=listing_id))
        if not title or not property_type or not location_name or not location["county"] or not location["constituency"] or not (location["ward"] or location["local_area"]) or price_amount < 0:
            flash("Property name, type, price, county, constituency and a ward/neighbourhood or exact local area are required.", "error")
            return redirect(url_for("partner_edit_listing", listing_id=listing_id))
        original_names = listing_images(row)
        remove_names = set(request.form.getlist("remove_images"))
        names = [name for name in original_names if name not in remove_names]
        try:
            additions = []
            selected_files = [file for file in request.files.getlist("images") if file and file.filename]
            remaining_slots = max(0, MAX_LISTING_IMAGES - len(names))
            if len(selected_files) > remaining_slots:
                flash(f"This property can have up to {MAX_LISTING_IMAGES} photos in total. Remove a saved photo or select fewer new photos.", "error")
                return redirect(url_for("partner_edit_listing", listing_id=listing_id))
            for file in selected_files:
                additions.append(save_upload(file, LISTING_UPLOAD_DIR, ALLOWED_IMAGE_EXTENSIONS))
            if additions:
                names = names + additions
        except ValueError as exc:
            flash(str(exc), "error")
            return redirect(url_for("partner_edit_listing", listing_id=listing_id))
        if not names:
            flash("At least one genuine property photo is required.", "error")
            return redirect(url_for("partner_edit_listing", listing_id=listing_id))
        fee = fee_for_category(category)
        payment_status = row["payment_status"]
        payment_reference = row["payment_reference"]
        if category != row["category"]:
            payment_status = "pending"
            payment_reference = ""
        elif row["payment_status"] == "paid":
            fee = float(row["fee_amount"])
        # Any substantive edit puts the property back into the review queue.
        get_db().execute("""UPDATE listings SET category=?,property_type=?,title=?,description=?,price_amount=?,price_period=?,deposit_amount=?,bedrooms=?,bathrooms=?,floor_area=?,amenities=?,water_quality=?,location_name=?,county=?,constituency=?,ward=?,local_area=?,external_url=?,landmarks=?,latitude=?,longitude=?,property_condition=?,images=?,status='pending',approval_status='pending',payment_status=?,payment_reference=?,fee_amount=?,property_verified=0,last_confirmed_at='',updated_at=? WHERE id=? AND owner_id=?""",
            (category, property_type, title, description, price_amount, price_period, deposit_amount, bedrooms, bathrooms, request.form.get("floor_area", "").strip()[:80], request.form.get("amenities", "").strip()[:1200], water_quality, location_name, location["county"], location["constituency"], location["ward"], location["local_area"], external_url, landmarks, latitude, longitude, condition, json.dumps(names), payment_status, payment_reference, fee, now_iso(), listing_id, user["id"]))
        # Remove deleted photo files only if no other listing references them.
        if remove_names:
            other_rows = get_db().execute("SELECT images FROM listings WHERE id<>?", (listing_id,)).fetchall()
            referenced = set()
            for other in other_rows:
                try:
                    referenced.update(json.loads(other["images"] or "[]"))
                except (TypeError, json.JSONDecodeError):
                    pass
            for filename in remove_names - referenced:
                if filename in original_names and Path(filename).name == filename:
                    (LISTING_UPLOAD_DIR / filename).unlink(missing_ok=True)
        audit("partner_edited_property", "listing", listing_id, "Listing returned to verification queue after edit")
        flash("Listing updated and returned to review. It stays private until the property is checked again. If its category changed, the new fee must be paid.", "success")
        return redirect(url_for("partner_dashboard"))
    form = dict(row)
    return render_template("listing_form.html", form=form, categories=CATEGORY_META, price_periods=PRICE_PERIODS, edit_mode=True, existing_images=listing_images(row), existing_listing=row, location_catalog=selector_data())


@app.route("/partner/listings/<int:listing_id>/availability", methods=["POST"])
@partner_required
def partner_confirm_availability(listing_id):
    user = get_current_user()
    row = get_db().execute("SELECT * FROM listings WHERE id=? AND owner_id=?", (listing_id, user["id"])).fetchone()
    if not row:
        abort(404)
    action = request.form.get("availability", "available")
    if action == "taken":
        get_db().execute("UPDATE listings SET status='occupied',updated_at=? WHERE id=?", (now_iso(), listing_id))
        audit("partner_marked_taken", "listing", listing_id)
        flash("The property is now marked as taken and is hidden from available searches.", "success")
    elif action == "available":
        # Partners can re-confirm but cannot unilaterally reverse an admin-reviewed taken/report status.
        if row["status"] in {"occupied", "reported_taken"}:
            flash("An administrator must review a taken/report status before the property can be listed again.", "warning")
        elif row["approval_status"] == "approved" and row["payment_status"] == "paid" and row["property_verified"]:
            get_db().execute("UPDATE listings SET status='available',last_confirmed_at=?,updated_at=? WHERE id=?", (now_iso(), now_iso(), listing_id))
            audit("availability_confirmed", "listing", listing_id)
            flash("Availability confirmation recorded.", "success")
        else:
            flash("This property is not yet approved for publication.", "warning")
    return redirect(url_for("partner_dashboard"))


@app.route("/partner/listings/<int:listing_id>/withdraw", methods=["POST"])
@partner_required
def partner_withdraw_listing(listing_id):
    user = get_current_user()
    row = get_db().execute("SELECT id,title,status FROM listings WHERE id=? AND owner_id=?", (listing_id, user["id"])).fetchone()
    if not row:
        abort(404)
    get_db().execute("UPDATE listings SET status='removed',approval_status='removed',updated_at=? WHERE id=? AND owner_id=?", (now_iso(), listing_id, user["id"]))
    audit("partner_withdrew_property", "listing", listing_id, "Owner withdrew listing from public search; record retained")
    flash("This property has been withdrawn from public search. Its record and enquiry history have been kept.", "success")
    return redirect(url_for("partner_dashboard"))


@app.route("/manage-admin", methods=["GET"])
def admin_base_redirect():
    return redirect(ADMIN_ROOT)


def admin_entry():
    user = get_current_user()
    if user and user["role"] == "admin":
        return redirect(url_for("admin_dashboard"))
    if request.method == "POST":
        if auth_is_limited("admin"):
            flash("Too many unsuccessful sign-in attempts. Try again in 15 minutes.", "error")
            return render_template("admin_login.html", admin_path=ADMIN_ROOT), 429
        identity = request.form.get("identity", "").strip()
        password = request.form.get("password", "")
        admin = get_db().execute("SELECT * FROM users WHERE role='admin' AND full_name=? LIMIT 1", (identity,)).fetchone()
        if not admin and identity:
            admin = get_db().execute("SELECT * FROM users WHERE role='admin' AND lower(COALESCE(email,''))=lower(?) LIMIT 1", (identity,)).fetchone()
        if not admin or not check_password_hash(admin["password_hash"], password):
            auth_failed("admin")
            flash("Administrator sign-in failed.", "error")
            return render_template("admin_login.html", admin_path=ADMIN_ROOT)
        auth_succeeded("admin")
        session.clear(); session["user_id"] = admin["id"]; session["csrf_token"] = secrets.token_urlsafe(24); session["visitor_key"] = secrets.token_urlsafe(20)
        refresh_current_user_cache()
        get_db().execute("UPDATE users SET last_login=? WHERE id=?", (now_iso(), admin["id"]))
        audit("admin_login", "user", admin["id"])
        return redirect(url_for("admin_dashboard"))
    return render_template("admin_login.html", admin_path=ADMIN_ROOT)


app.add_url_rule(ADMIN_ROOT, endpoint="admin_entry", view_func=admin_entry, methods=["GET", "POST"])


@app.route("/manage-admin/logout", methods=["POST"])
@admin_required
def admin_logout():
    audit("admin_logout", "user", get_current_user()["id"])
    session.clear()
    return redirect(ADMIN_ROOT)


@app.route("/manage-admin/dashboard")
@admin_required
def admin_dashboard():
    conn = get_db()
    day_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    stats = {
        "listings": conn.execute("SELECT COUNT(*) FROM listings").fetchone()[0],
        "published": conn.execute("SELECT COUNT(*) FROM listings WHERE status='available' AND approval_status='approved' AND payment_status='paid' AND property_verified=1").fetchone()[0],
        "pending_payment": conn.execute("SELECT COUNT(*) FROM listings WHERE payment_status IN ('pending','submitted')").fetchone()[0],
        "pending_review": conn.execute("SELECT COUNT(*) FROM listings WHERE payment_status='paid' AND approval_status='pending'").fetchone()[0],
        "partners": conn.execute("SELECT COUNT(*) FROM users WHERE role IN ('owner','agent','host','business')").fetchone()[0],
        "partners_pending": conn.execute("SELECT COUNT(*) FROM users WHERE role IN ('owner','agent','host','business') AND verified=0 AND suspended=0").fetchone()[0],
        "visitors_total": conn.execute("SELECT COUNT(DISTINCT visitor_key) FROM visitor_sessions WHERE role != 'administrator' AND last_path NOT LIKE ? AND last_path NOT LIKE '/manage-admin%'", (ADMIN_ROOT.rstrip('/') + '%',)).fetchone()[0],
        "interests": conn.execute("SELECT COUNT(*) FROM interests").fetchone()[0],
        "reports": conn.execute("SELECT COUNT(*) FROM reports WHERE status='open'").fetchone()[0],
        "site_errors": conn.execute("SELECT COUNT(*) FROM site_errors WHERE status='open'").fetchone()[0],
        "site_build_requests": conn.execute("SELECT COUNT(*) FROM site_build_requests WHERE status IN ('New','Reviewing')").fetchone()[0],
        "visitors_today": conn.execute("SELECT COUNT(DISTINCT CASE WHEN v.contact_phone != '' THEN 'phone:' || v.contact_phone WHEN v.user_id IS NOT NULL THEN 'account:' || v.user_id ELSE 'browser:' || v.visitor_key END) FROM visitor_events e JOIN visitor_sessions v ON v.visitor_key=e.visitor_key WHERE e.event_type='page_view' AND e.details != 'administrator' AND e.path NOT LIKE ? AND e.path NOT LIKE '/manage-admin%' AND e.created_at>=?", (ADMIN_ROOT + '%', day_start)).fetchone()[0],
    }
    listings = conn.execute("SELECT l.*,u.full_name AS partner_name,u.business_name FROM listings l JOIN users u ON u.id=l.owner_id ORDER BY l.posted_at DESC LIMIT 8").fetchall()
    latest_events = conn.execute("SELECT * FROM visitor_events ORDER BY id DESC LIMIT 10").fetchall()
    return render_template("admin_dashboard.html", stats=stats, listings=listings, events=latest_events)


@app.route("/manage-admin/site-build-requests")
@admin_required
def admin_site_build_requests():
    rows = get_db().execute(
        "SELECT * FROM site_build_requests ORDER BY CASE status WHEN 'New' THEN 0 WHEN 'Reviewing' THEN 1 WHEN 'Contacted' THEN 2 ELSE 3 END, created_at DESC LIMIT 300"
    ).fetchall()
    requests_with_features = []
    for row in rows:
        item = dict(row)
        try:
            item["selected_features"] = [SITE_BUILD_FEATURES[key]["label"] for key in json.loads(item.get("features_json") or "[]") if key in SITE_BUILD_FEATURES]
        except (TypeError, json.JSONDecodeError):
            item["selected_features"] = []
        item["project_label"] = SITE_BUILD_TYPES.get(item["project_type"], SITE_BUILD_TYPES["other"])["label"]
        requests_with_features.append(item)
    return render_template("admin_site_build_requests.html", requests=requests_with_features, page_title="Website & app requests")


@app.post("/manage-admin/site-build-requests/<int:request_id>")
@admin_required
def admin_site_build_request_update(request_id: int):
    row = get_db().execute("SELECT id FROM site_build_requests WHERE id=?", (request_id,)).fetchone()
    if not row:
        abort(404)
    status = request.form.get("status", "New").strip()
    if status not in {"New", "Reviewing", "Contacted", "Quoted", "Accepted", "Closed"}:
        flash("Choose a valid request status.", "warning")
        return redirect(url_for("admin_site_build_requests"))
    note = request.form.get("admin_note", "").strip()[:3000]
    get_db().execute("UPDATE site_build_requests SET status=?,admin_note=?,updated_at=? WHERE id=?", (status, note, now_iso(), request_id))
    audit("site_build_request_updated", "site_build_request", request_id, f"Status: {status}")
    flash(f"Website request #{request_id} updated.", "success")
    return redirect(url_for("admin_site_build_requests") + f"#request-{request_id}")


@app.route("/manage-admin/discoveries", methods=["GET", "POST"])
@admin_required
def admin_market_discoveries():
    flash("External property-feed cards are disabled. Public listings now come only from owner/agent submissions approved by the site administrator.", "info")
    return redirect(url_for("admin_listings"))


@app.post("/manage-admin/discoveries/<int:item_id>/delete")
@admin_required
def admin_market_discovery_delete(item_id):
    return redirect(url_for("admin_listings"))


def remove_orphaned_source_uploads(filenames):
    """Remove uploaded source-gallery files only when no listing still uses them."""
    names = {Path(str(name)).name for name in filenames if name}
    if not names:
        return
    referenced = set()
    rows = get_db().execute("SELECT gallery_images FROM source_listings").fetchall()
    for row in rows:
        try:
            photos = json.loads(row["gallery_images"] or "[]")
        except (TypeError, ValueError, KeyError):
            photos = []
        for photo in photos if isinstance(photos, list) else []:
            if isinstance(photo, dict) and photo.get("file"):
                referenced.add(Path(str(photo["file"])).name)
    for name in names - referenced:
        (SOURCE_LISTING_UPLOAD_DIR / name).unlink(missing_ok=True)


@app.route("/manage-admin/source-listings", methods=["GET", "POST"])
@app.route("/manage-admin/imported-properties", methods=["GET", "POST"])
@admin_required
def admin_source_listings():
    if request.method == "POST":
        action = request.form.get("action", "")
        if action == "delete_all":
            old_rows = get_db().execute("SELECT gallery_images FROM source_listings").fetchall()
            old_files = []
            for old_row in old_rows:
                try:
                    old_gallery = json.loads(old_row["gallery_images"] or "[]")
                except (TypeError, ValueError, KeyError):
                    old_gallery = []
                old_files.extend(photo.get("file") for photo in old_gallery if isinstance(photo, dict) and photo.get("file"))
            deleted = get_db().execute("DELETE FROM source_listings").rowcount
            remove_orphaned_source_uploads(old_files)
            audit("source_inventory_cleared", "source_listings", 0, f"Removed {deleted} source adverts")
            flash(f"Removed {deleted} imported properties. Partner-submitted listings were not changed.", "success")
        elif action == "import_csv":
            csv_file = request.files.get("csv_file")
            zip_file = request.files.get("photos_zip")
            uploaded_files = []
            imported = 0
            skipped = []
            batch_id = uuid.uuid4().hex
            photo_bytes = {}
            try:
                if not csv_file or not csv_file.filename or Path(secure_filename(csv_file.filename)).suffix.lower() != ".csv":
                    raise ValueError("Choose a CSV inventory file.")
                csv_bytes = csv_file.read(5 * 1024 * 1024 + 1)
                if len(csv_bytes) > 5 * 1024 * 1024:
                    raise ValueError("The CSV file must be no larger than 5 MB.")
                if zip_file and zip_file.filename:
                    if Path(secure_filename(zip_file.filename)).suffix.lower() != ".zip":
                        raise ValueError("Property photographs must be supplied as a ZIP archive.")
                    zip_bytes = zip_file.read(100 * 1024 * 1024 + 1)
                    if len(zip_bytes) > 100 * 1024 * 1024:
                        raise ValueError("The photo ZIP must be no larger than 100 MB.")
                    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
                        entries = [info for info in archive.infolist() if not info.is_dir()]
                        if len(entries) > 3000:
                            raise ValueError("The ZIP archive contains too many files.")
                        total_uncompressed = sum(info.file_size for info in entries)
                        if total_uncompressed > 100 * 1024 * 1024:
                            raise ValueError("The expanded photo archive must be no larger than 100 MB.")
                        for info in entries:
                            member = Path(info.filename.replace("\\", "/"))
                            if member.is_absolute() or ".." in member.parts:
                                continue
                            basename = secure_filename(member.name)
                            ext = basename.rsplit(".", 1)[-1].lower() if "." in basename else ""
                            if ext not in ALLOWED_IMAGE_EXTENSIONS or info.file_size <= 0 or info.file_size > MAX_FILE_BYTES:
                                continue
                            content = archive.read(info)
                            photo_bytes.setdefault(basename.casefold(), content)
                text_data = csv_bytes.decode("utf-8-sig")
                reader = csv.DictReader(io.StringIO(text_data))
                if not reader.fieldnames:
                    raise ValueError("The CSV file needs a header row.")
                headers = {str(h or "").strip().casefold() for h in reader.fieldnames}
                required_headers = {"title", "category", "property_type", "price_amount", "price_period", "location_name", "county", "advertiser"}
                if not required_headers.issubset(headers):
                    missing = ", ".join(sorted(required_headers - headers))
                    raise ValueError(f"CSV is missing required column(s): {missing}.")
                conn = get_db()
                for row_number, raw in enumerate(reader, start=2):
                    if row_number > 251:
                        skipped.append("Import capped at 250 property rows.")
                        break
                    row = {str(k or "").strip().casefold(): str(v or "").strip() for k, v in (raw or {}).items()}
                    row_uploaded = []
                    try:
                        title = row.get("title", "")[:180]
                        category = row.get("category", "").casefold().replace(" ", "_").replace("-", "_")
                        category_aliases = {"rental": "residential", "rentals": "residential", "short_stay": "short_stay", "bnb": "short_stay", "airbnb": "short_stay", "land": "land_sale", "plots": "land_sale", "sale": "property_sale", "property_for_sale": "property_sale", "commercial_property": "commercial", "warehouse": "industrial", "warehouses": "industrial", "student_accommodation": "residential"}
                        category = category_aliases.get(category, category)
                        property_type = row.get("property_type", "")[:120]
                        price_amount = float(row.get("price_amount", "0").replace(",", "").replace("KSh", "").replace("KES", "").strip() or 0)
                        price_period = row.get("price_period", "per month").casefold()
                        price_period = {"monthly": "per month", "nightly": "per night", "daily": "per day", "yearly": "per year", "sale": "total price"}.get(price_period, price_period)
                        location_name = row.get("location_name", "")[:180]
                        county_raw = row.get("county", "")
                        county = next((name for name in COUNTY_CONSTITUENCIES if name.casefold() == county_raw.casefold() or slugify(name) == slugify(county_raw)), "")
                        advertiser = row.get("advertiser", "")[:180]
                        if not title or category not in CATEGORY_META or not property_type or price_amount <= 0 or price_period not in PRICE_PERIODS or not location_name or not county or not advertiser:
                            raise ValueError("title, valid category/type, positive actual price, price period, recognised county, location and advertiser are required")
                        gallery = []
                        requested_photos = [x.strip() for x in re.split(r"[;,]", row.get("photos", "")) if x.strip()]
                        for photo_name in requested_photos[:MAX_LISTING_IMAGES]:
                            content = photo_bytes.get(Path(photo_name.replace("\\", "/")).name.casefold())
                            if not content:
                                continue
                            from werkzeug.datastructures import FileStorage as _FileStorage
                            fs = _FileStorage(stream=io.BytesIO(content), filename=Path(photo_name.replace("\\", "/")).name)
                            saved_name = save_upload(fs, SOURCE_LISTING_UPLOAD_DIR, ALLOWED_IMAGE_EXTENSIONS)
                            uploaded_files.append(saved_name)
                            row_uploaded.append(saved_name)
                            gallery.append({"file": saved_name, "label": "Exterior" if not gallery else "Interior"})
                        source_url = safe_external_url(row.get("source_url", ""))
                        source_name = row.get("source_name", "Authorised inventory import")[:160]
                        source_reference = row.get("source_reference", "")[:160]
                        description = row.get("description", "")[:5000]
                        bedrooms = int(row.get("bedrooms", "") or 0) or None
                        bathrooms = int(row.get("bathrooms", "") or 0) or None
                        conn.execute("""INSERT INTO source_listings(
                            source_key,category,property_type,title,description,price_amount,price_period,
                            bedrooms,bathrooms,floor_area,location_name,county,local_area,image_url,source_url,
                            source_name,advertiser,source_reference,source_added_at,source_checked_at,gallery_images,
                            unit_options,active,display_order,created_at,updated_at,permission_granted,
                            availability_confirmed,advertiser_authorized,location_confirmed,permission_notes,
                            contact_phone,contact_email,import_batch,verified_at,fresh_until
                        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                            (f"csv-{uuid.uuid4().hex}", category, property_type, title, description, price_amount,
                             price_period, bedrooms, bathrooms, row.get("floor_area", "")[:80], location_name,
                             county, row.get("local_area", "")[:180], "", source_url, source_name, advertiser,
                             source_reference, now_iso(), "", json.dumps(gallery), "[]", 0, 0, now_iso(), now_iso(),
                             0, 0, 0, 0, row.get("permission_notes", "")[:1000], row.get("contact_phone", "")[:80],
                             row.get("contact_email", "")[:180], batch_id, "", ""))
                        imported += 1
                    except (ValueError, TypeError, sqlite3.IntegrityError) as exc:
                        for filename in row_uploaded:
                            (SOURCE_LISTING_UPLOAD_DIR / filename).unlink(missing_ok=True)
                            if filename in uploaded_files:
                                uploaded_files.remove(filename)
                        skipped.append(f"Row {row_number}: {str(exc)[:160]}")
                if imported:
                    audit("source_inventory_csv_imported", "source_listings", batch_id, f"Imported {imported} private records; skipped {len(skipped)} rows")
                    flash(f"Imported {imported} private property records. None are public until permissions, authority, availability and location are checked. {len(skipped)} row(s) skipped.", "success")
                else:
                    for filename in uploaded_files:
                        (SOURCE_LISTING_UPLOAD_DIR / filename).unlink(missing_ok=True)
                    flash("No property rows were imported. " + (skipped[0] if skipped else "Check the CSV data and required columns."), "error")
                if skipped:
                    flash("Import notes: " + " | ".join(skipped[:6]), "warning")
            except (ValueError, UnicodeDecodeError, zipfile.BadZipFile, OSError) as exc:
                for filename in uploaded_files:
                    (SOURCE_LISTING_UPLOAD_DIR / filename).unlink(missing_ok=True)
                flash(f"Import failed: {exc}", "error")
        return redirect(url_for("admin_source_listings"))
    rows = get_db().execute("SELECT * FROM source_listings ORDER BY display_order,id").fetchall()
    source_photo_counts = {row["id"]: len(source_photo_entries(row)) for row in rows}
    source_public_status = {row["id"]: is_source_listing_public(row) for row in rows}
    return render_template("admin_source_listings.html", source_rows=rows,
                           source_photo_counts=source_photo_counts,
                           source_public_status=source_public_status,
                           page_title="Imported properties")


@app.post("/manage-admin/imported-properties/<int:item_id>/verify")
@admin_required
def admin_verify_imported_property(item_id: int):
    item = get_db().execute("SELECT * FROM source_listings WHERE id=?", (item_id,)).fetchone()
    if not item:
        abort(404)
    checks = {
        "permission_granted": bool(request.form.get("permission_granted")),
        "availability_confirmed": bool(request.form.get("availability_confirmed")),
        "advertiser_authorized": bool(request.form.get("advertiser_authorized")),
        "location_confirmed": bool(request.form.get("location_confirmed")),
    }
    notes = request.form.get("permission_notes", "").strip()[:1000]
    has_price = float(item["price_amount"] or 0) > 0
    has_location = bool(str(item["location_name"] or "").strip() and str(item["county"] or "").strip())
    has_contact = bool(str(item["contact_phone"] or item["contact_email"] or "").strip())
    has_photo = source_local_photo_count(item) > 0
    ready = all(checks.values()) and bool(notes) and has_price and has_location and has_contact and has_photo
    checked_at = now_iso()
    fresh_until = (datetime.now(timezone.utc) + timedelta(days=14)).replace(microsecond=0).isoformat() if ready else ""
    get_db().execute("""UPDATE source_listings SET permission_granted=?,availability_confirmed=?,advertiser_authorized=?,
        location_confirmed=?,permission_notes=?,active=?,verified_at=?,fresh_until=?,source_checked_at=?,updated_at=? WHERE id=?""",
        (int(checks["permission_granted"]), int(checks["availability_confirmed"]), int(checks["advertiser_authorized"]),
         int(checks["location_confirmed"]), notes, int(ready), checked_at if ready else "", fresh_until,
         checked_at if ready else "", checked_at, item_id))
    audit("source_listing_verified" if ready else "source_listing_verification_incomplete", "source_listing", item_id,
          "Four checks, price, contact, location and local photos passed; fresh for 14 days" if ready else "Kept private because one or more checks or required details were missing")
    if ready:
        flash("PataMahali checked: property published for 14 days. Reconfirm availability before the freshness period ends.", "success")
    else:
        flash("The property remains private. Complete all four checks, add permission evidence, a real price, county/location, contact and a local photograph.", "warning")
    return redirect(url_for("admin_source_listings"))


@app.post("/manage-admin/source-listings/<int:item_id>/refresh")
@admin_required
def admin_refresh_source_advert(item_id: int):
    """Manually renew the 14-day freshness window after an admin reopens the source advert."""
    item = get_db().execute("SELECT * FROM source_listings WHERE id=?", (item_id,)).fetchone()
    if not item:
        abort(404)
    if int(item["public_source_lead"] or 0) != 1:
        flash("Only source-advert leads use this refresh action. Owner-authorised records use the four-check workflow.", "warning")
        return redirect(url_for("admin_source_listings"))
    if not request.form.get("confirm_still_live"):
        flash("Confirm that you reopened the source advert and it is still live before refreshing it.", "warning")
        return redirect(url_for("admin_source_listings"))
    try:
        expires = datetime.fromisoformat(str(item["lead_expires_at"] or "").replace("Z", "+00:00"))
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        expires = datetime.min.replace(tzinfo=timezone.utc)
    checked_at_dt = datetime.now(timezone.utc).replace(microsecond=0)
    if expires <= checked_at_dt:
        flash("This advert has reached its 60-day maximum. Add a newly checked advert instead of extending the old one.", "warning")
        return redirect(url_for("admin_source_listings"))
    checked_at = checked_at_dt.isoformat()
    fresh_until = min(checked_at_dt + timedelta(days=14), expires).isoformat()
    get_db().execute("UPDATE source_listings SET source_checked_at=?,fresh_until=?,updated_at=? WHERE id=?",
                     (checked_at, fresh_until, checked_at, item_id))
    audit("source_advert_refreshed", "source_listing", item_id,
          "Administrator reopened the source advert and confirmed it was still live; freshness renewed for up to 14 days")
    flash("Advert check refreshed for up to 14 days. The original 60-day maximum expiry has not changed.", "success")
    return redirect(url_for("admin_source_listings"))


@app.route("/manage-admin/source-listings/<int:item_id>/photos", methods=["GET", "POST"])
@admin_required
def admin_source_listing_photos(item_id: int):
    row = get_db().execute("SELECT * FROM source_listings WHERE id=?", (item_id,)).fetchone()
    if not row:
        abort(404)
    if request.method == "POST":
        try:
            gallery = json.loads(row["gallery_images"] or "[]")
            if not isinstance(gallery, list):
                gallery = []
            remove_names = set(request.form.getlist("remove_images"))
            removed = [x for x in gallery if isinstance(x, dict) and x.get("file") in remove_names]
            gallery = [x for x in gallery if not (isinstance(x, dict) and x.get("file") in remove_names)]
            uploaded = []
            cover_file = request.files.get("cover_photo")
            if cover_file and cover_file.filename:
                filename = save_upload(cover_file, SOURCE_LISTING_UPLOAD_DIR, ALLOWED_IMAGE_EXTENSIONS)
                uploaded.append(filename)
                gallery = [x for x in gallery if str(x.get("label", "")).casefold() != "exterior"]
                gallery.insert(0, {"file": filename, "label": "Exterior"})
            interior_label = request.form.get("interior_label", "Interior")
            if interior_label not in {"Living room", "Bedroom", "Kitchen", "Bathroom", "Balcony", "Staircase / floor", "Floor plan", "Other interior"}:
                interior_label = "Interior"
            interior_files = [f for f in request.files.getlist("interior_photos") if f and f.filename]
            if len(gallery) + len(interior_files) > MAX_LISTING_IMAGES:
                raise ValueError(f"A property can show up to {MAX_LISTING_IMAGES} photos. Remove a few before adding more.")
            for photo_file in interior_files:
                filename = save_upload(photo_file, SOURCE_LISTING_UPLOAD_DIR, ALLOWED_IMAGE_EXTENSIONS)
                uploaded.append(filename)
                gallery.append({"file": filename, "label": interior_label})
            if len(gallery) + (1 if row["image_url"] else 0) > MAX_LISTING_IMAGES:
                raise ValueError(f"A property can show up to {MAX_LISTING_IMAGES} photos including its existing main photo.")
            get_db().execute("UPDATE source_listings SET gallery_images=?,updated_at=? WHERE id=?",
                             (json.dumps(gallery, ensure_ascii=False), now_iso(), item_id))
            remove_orphaned_source_uploads(old.get("file") for old in removed)
            audit("source_listing_photos_updated", "source_listing", item_id, f"Saved {len(gallery)} uploaded gallery photos")
            flash("Property photos updated.", "success")
            return redirect(url_for("admin_source_listing_photos", item_id=item_id))
        except ValueError as exc:
            for filename in locals().get("uploaded", []):
                (SOURCE_LISTING_UPLOAD_DIR / filename).unlink(missing_ok=True)
            flash(str(exc), "error")
    row = get_db().execute("SELECT * FROM source_listings WHERE id=?", (item_id,)).fetchone()
    return render_template("admin_source_listing_photos.html", item=row,
                           uploaded_photos=json.loads(row["gallery_images"] or "[]"),
                           page_title="Property photo gallery")


@app.route("/source-media/<path:filename>")
def source_listing_media(filename):
    if Path(filename).name != filename or Path(filename).suffix.lower().lstrip(".") not in ALLOWED_IMAGE_EXTENSIONS:
        abort(404)
    rows = get_db().execute("SELECT * FROM source_listings WHERE gallery_images LIKE ?", (f"%{filename}%",)).fetchall()
    user = get_current_user()
    is_admin = bool(user and user["role"] == "admin")
    if not any(is_source_listing_public(row) for row in rows) and not (is_admin and rows):
        abort(404)
    if not (SOURCE_LISTING_UPLOAD_DIR / filename).is_file():
        abort(404)
    response = send_from_directory(SOURCE_LISTING_UPLOAD_DIR, filename, max_age=86400 if any(is_source_listing_public(row) for row in rows) else 0)
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.post("/manage-admin/source-listings/<int:item_id>/delete")
@admin_required
def admin_source_listing_delete(item_id: int):
    row = get_db().execute("SELECT title,gallery_images FROM source_listings WHERE id=?", (item_id,)).fetchone()
    if not row:
        abort(404)
    try:
        old_gallery = json.loads(row["gallery_images"] or "[]")
    except (TypeError, ValueError, KeyError):
        old_gallery = []
    old_files = [photo.get("file") for photo in old_gallery if isinstance(photo, dict) and photo.get("file")]
    get_db().execute("DELETE FROM source_listings WHERE id=?", (item_id,))
    remove_orphaned_source_uploads(old_files)
    audit("source_listing_removed", "source_listing", item_id, row["title"])
    flash("Imported source advert removed. Your own listings were not changed.", "success")
    return redirect(url_for("admin_source_listings"))


@app.route("/manage-admin/listings")
@admin_required
def admin_listings():
    status = request.args.get("status", "").strip()
    category = request.args.get("category", "").strip()
    clauses, params = [], []
    if status:
        clauses.append("l.status=?"); params.append(status)
    if category in CATEGORY_META:
        clauses.append("l.category=?"); params.append(category)
    sql = "SELECT l.*,u.full_name AS partner_name,u.business_name,u.phone AS partner_phone,u.email AS partner_email,u.contact_preference AS contact_preference,u.website_url AS website_url,u.social_url AS social_url,u.verified AS partner_verified FROM listings l JOIN users u ON l.owner_id=u.id"
    if clauses: sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY l.posted_at DESC LIMIT 300"
    listings = get_db().execute(sql, params).fetchall()
    return render_template("admin_listings.html", listings=listings, status=status, category=category)


@app.route("/manage-admin/listings/<int:listing_id>/edit", methods=["GET", "POST"])
@admin_required
def admin_edit_listing(listing_id):
    row = get_db().execute("SELECT * FROM listings WHERE id=?", (listing_id,)).fetchone()
    if not row: abort(404)
    if request.method == "POST":
        category = request.form.get("category", row["category"])
        if category not in CATEGORY_META: category = row["category"]
        property_type = request.form.get("property_type", "").strip()[:120]
        title = request.form.get("title", "").strip()[:180]
        description = request.form.get("description", "").strip()[:5000]
        location_name = request.form.get("location_name", "").strip()[:180]
        landmarks = request.form.get("landmarks", "").strip()[:1200]
        condition = request.form.get("property_condition", "").strip()[:120]
        water_quality = request.form.get("water_quality", "").strip()[:180]
        price_period = request.form.get("price_period", "per month").strip()
        if price_period not in PRICE_PERIODS: price_period = "per month"
        try:
            price_amount = float(request.form.get("price_amount", "0") or 0)
            deposit_amount = float(request.form.get("deposit_amount", "") or 0)
            bedrooms = int(request.form.get("bedrooms", "") or 0) or None
            bathrooms = int(request.form.get("bathrooms", "") or 0) or None
            latitude = float(request.form.get("latitude", "").strip()) if request.form.get("latitude", "").strip() else None
            longitude = float(request.form.get("longitude", "").strip()) if request.form.get("longitude", "").strip() else None
            if latitude is not None and not -90 <= latitude <= 90: raise ValueError()
            if longitude is not None and not -180 <= longitude <= 180: raise ValueError()
            if price_amount < 0 or deposit_amount < 0: raise ValueError()
        except ValueError:
            flash("Check the price, deposit, room and coordinate fields.", "error")
            return redirect(url_for("admin_edit_listing", listing_id=listing_id))
        if not title or not property_type or not location_name:
            flash("Property title, type and location are required.", "error")
            return redirect(url_for("admin_edit_listing", listing_id=listing_id))
        images = listing_images(row)
        additions = []
        selected_files = [file for file in request.files.getlist("images") if file and file.filename]
        if len(images) + len(selected_files) > MAX_LISTING_IMAGES:
            flash(f"A property can have up to {MAX_LISTING_IMAGES} photos in total. Remove photos before adding more.", "error")
            return redirect(url_for("admin_edit_listing", listing_id=listing_id))
        try:
            for file in selected_files:
                additions.append(save_upload(file, LISTING_UPLOAD_DIR, ALLOWED_IMAGE_EXTENSIONS))
        except ValueError as exc:
            for name in additions: (LISTING_UPLOAD_DIR / name).unlink(missing_ok=True)
            flash(str(exc), "error")
            return redirect(url_for("admin_edit_listing", listing_id=listing_id))
        images = images + additions
        changed_category = category != row["category"]
        payment_status = "pending" if changed_category else row["payment_status"]
        payment_reference = "" if changed_category else row["payment_reference"]
        fee_amount = fee_for_category(category) if changed_category else float(row["fee_amount"])
        admin_rank = int(row["admin_rank"] or 0)
        get_db().execute("""UPDATE listings SET category=?,property_type=?,title=?,description=?,price_amount=?,price_period=?,deposit_amount=?,bedrooms=?,bathrooms=?,floor_area=?,amenities=?,water_quality=?,location_name=?,landmarks=?,latitude=?,longitude=?,property_condition=?,images=?,status='pending',approval_status='pending',payment_status=?,payment_reference=?,fee_amount=?,property_verified=0,admin_rank=?,last_confirmed_at='',updated_at=? WHERE id=?""",
            (category,property_type,title,description,price_amount,price_period,deposit_amount,bedrooms,bathrooms,request.form.get("floor_area", "").strip()[:80],request.form.get("amenities", "").strip()[:1200],water_quality,location_name,landmarks,latitude,longitude,condition,json.dumps(images),payment_status,payment_reference,fee_amount,admin_rank,now_iso(),listing_id))
        audit("admin_edited_listing", "listing", listing_id, "Listing returned to verification after admin edit")
        flash("Property updated. It is in the review queue and will be republished only after the required checks pass.", "success")
        return redirect(url_for("admin_listings"))
    return render_template("admin_listing_edit.html", listing=row, form=dict(row), categories=CATEGORY_META, price_periods=PRICE_PERIODS, existing_images=listing_images(row))


@app.post("/manage-admin/listings/<int:listing_id>/action")
@admin_required
def admin_listing_action(listing_id):
    row = get_db().execute("SELECT l.*,u.verified AS owner_verified FROM listings l JOIN users u ON u.id=l.owner_id WHERE l.id=?", (listing_id,)).fetchone()
    if not row: abort(404)
    action = request.form.get("action", "")
    if action == "mark_paid":
        reference = (request.form.get("payment_reference", "").strip() or row["payment_reference"] or "")[:120]
        if not reference:
            flash("Add and reconcile the actual payment reference before marking this listing paid.", "error")
        else:
            get_db().execute("UPDATE listings SET payment_status='paid',payment_reference=?,updated_at=? WHERE id=?", (reference, now_iso(), listing_id))
            audit("payment_confirmed_manually", "listing", listing_id, f"ref={reference}")
            flash("Payment marked as confirmed. Listing approval is still a separate step.", "success")
    elif action == "approve":
        if request.form.get("checks_confirmed") != "yes":
            flash("Confirm that you checked the property's existence and the partner's authority to advertise it.", "error")
        elif row["payment_status"] != "paid":
            flash("Cannot approve a listing until payment is confirmed.", "error")
        elif not row["owner_verified"]:
            flash("Verify the owner/agent account first.", "error")
        elif row["latitude"] is None or row["longitude"] is None:
            flash("Add and verify the property's actual map coordinates before approval.", "error")
        elif not listing_images(row):
            flash("A property photo is required before approval.", "error")
        else:
            published_at = now_iso()
            listing_expires = (datetime.now(timezone.utc) + timedelta(days=listing_lifecycle_days())).replace(microsecond=0).isoformat()
            get_db().execute("UPDATE listings SET approval_status='approved',property_verified=1,status='available',last_confirmed_at=?,expires_at=?,archived_at='',updated_at=? WHERE id=?", (published_at, listing_expires, published_at, listing_id))
            audit("listing_verified_and_approved", "listing", listing_id, f"Publication term ends {listing_expires}")
            flash("Property approved and published. It now passes the payment, partner and property verification gates.", "success")
    elif action == "confirm_renewal":
        reference = (request.form.get("payment_reference", "").strip() or row["renewal_payment_reference"] or "")[:120]
        if row["renewal_payment_status"] != "submitted" or not reference:
            flash("A submitted renewal reference is required before confirming renewal.", "error")
        elif not row["owner_verified"] or row["approval_status"] != "approved" or not row["property_verified"]:
            flash("This property does not pass the partner and listing checks required for renewal.", "error")
        else:
            renewal_time = datetime.now(timezone.utc).replace(microsecond=0)
            current_expiry = None
            try:
                current_expiry = datetime.fromisoformat(row["expires_at"]) if row["expires_at"] else None
                if current_expiry and current_expiry.tzinfo is None:
                    current_expiry = current_expiry.replace(tzinfo=timezone.utc)
            except ValueError:
                current_expiry = None
            renewal_start = current_expiry if current_expiry and current_expiry > renewal_time else renewal_time
            renewed_until = (renewal_start + timedelta(days=listing_lifecycle_days())).replace(microsecond=0).isoformat()
            get_db().execute("UPDATE listings SET renewal_payment_status='paid',payment_reference=CASE WHEN payment_reference='' THEN ? ELSE payment_reference END,renewal_payment_reference=?,renewal_count=renewal_count+1,renewal_submitted_at='',expires_at=?,status='available',last_confirmed_at=?,archived_at='',updated_at=? WHERE id=?", (reference, reference, renewed_until, renewal_time.isoformat(), renewal_time.isoformat(), listing_id))
            audit("listing_renewal_payment_confirmed", "listing", listing_id, f"Renewed until {renewed_until}; reference={reference}")
            flash(f"Renewal confirmed. The property term now runs through {renewed_until[:10]}.", "success")
    elif action == "reject":
        get_db().execute("UPDATE listings SET approval_status='rejected',status='rejected',updated_at=? WHERE id=?", (now_iso(), listing_id))
        audit("listing_rejected", "listing", listing_id, request.form.get("reason", "")[:500])
        flash("Listing rejected and kept out of public search.", "success")
    elif action in {"pin", "unpin"}:
        rank = 1 if action == "pin" else 0
        get_db().execute("UPDATE listings SET admin_rank=?,updated_at=? WHERE id=?", (rank, now_iso(), listing_id))
        audit("admin_priority_changed", "listing", listing_id, "Private priority enabled" if rank else "Private priority removed")
        flash("Private listing priority updated.", "success")
    elif action == "mark_taken":
        get_db().execute("UPDATE listings SET status='occupied',updated_at=? WHERE id=?", (now_iso(), listing_id))
        audit("admin_marked_taken", "listing", listing_id)
        flash("Listing marked as taken.", "success")
    elif action == "reinstate":
        if row["payment_status"] == "paid" and row["approval_status"] == "approved" and row["property_verified"] and row["owner_verified"]:
            reinstated_at = now_iso()
            reinstated_expiry = (datetime.now(timezone.utc) + timedelta(days=listing_lifecycle_days())).replace(microsecond=0).isoformat()
            get_db().execute("UPDATE listings SET status='available',last_confirmed_at=?,expires_at=?,archived_at='',updated_at=? WHERE id=?", (reinstated_at, reinstated_expiry, reinstated_at, listing_id))
            audit("admin_reinstated_listing", "listing", listing_id, f"New term ends {reinstated_expiry}")
            flash("Listing reinstated by administrator.", "success")
        else:
            flash("This listing does not meet all publication checks and cannot be reinstated.", "error")
    elif action == "remove":
        get_db().execute("UPDATE listings SET status='removed',approval_status='rejected',updated_at=? WHERE id=?", (now_iso(), listing_id))
        audit("listing_removed", "listing", listing_id, request.form.get("reason", "")[:500])
        flash("Listing removed from public results. Its history has been retained.", "success")
    elif action in {"delete_permanently", "archive_listing"}:
        # Safety-first soft deletion: remove from public search, but preserve owner data,
        # uploaded property photos, enquiries, ratings and audit history for recovery.
        archived_at = now_iso()
        get_db().execute("UPDATE listings SET status='archived',approval_status='removed',archived_at=?,updated_at=? WHERE id=?", (archived_at, archived_at, listing_id))
        audit("listing_archived_not_hard_deleted", "listing", listing_id, f"Title={row['title'][:160]}; data retained for recovery")
        flash("Property archived and removed from public search. The listing record, photos, enquiries and ratings were retained for data safety.", "success")
    else:
        flash("Unknown listing action.", "error")
    return redirect(url_for("admin_listings"))


@app.route("/manage-admin/partners")
@admin_required
def admin_partners():
    rows = get_db().execute("SELECT u.*, (SELECT COUNT(*) FROM listings l WHERE l.owner_id=u.id) AS listing_count FROM users u WHERE u.role IN ('owner','agent','host','business') ORDER BY u.created_at DESC").fetchall()
    return render_template("admin_partners.html", partners=rows)


@app.post("/manage-admin/partners/<int:user_id>/action")
@admin_required
def admin_partner_action(user_id):
    user = get_db().execute("SELECT * FROM users WHERE id=? AND role IN ('owner','agent','host','business')", (user_id,)).fetchone()
    if not user: abort(404)
    action = request.form.get("action", "")
    if action == "verify":
        if not user["phone"]:
            flash("A working contact number is required before verification.", "error")
        else:
            get_db().execute("UPDATE users SET verified=1,suspended=0 WHERE id=?", (user_id,))
            audit("partner_contact_reviewed", "user", user_id, "Admin confirmed contact details and reviewed available account/listing evidence; no ID image required.")
            flash("Partner account verified after administrator review. Check each property separately before marking it as checked.", "success")
    elif action == "unverify":
        get_db().execute("UPDATE users SET verified=0 WHERE id=?", (user_id,))
        audit("partner_verification_revoked", "user", user_id)
        flash("Partner verification removed. Their listings no longer appear in public search.", "success")
    elif action == "suspend":
        get_db().execute("UPDATE users SET suspended=1 WHERE id=?", (user_id,))
        audit("partner_suspended", "user", user_id)
        flash("Partner suspended.", "success")
    elif action == "restore":
        get_db().execute("UPDATE users SET suspended=0 WHERE id=?", (user_id,))
        audit("partner_restored", "user", user_id)
        flash("Partner account restored.", "success")
    return redirect(url_for("admin_partners"))


@app.route("/manage-admin/documents/<path:filename>")
@admin_required
def admin_private_document(filename):
    allowed_names = set()
    for row in get_db().execute("SELECT identity_front,identity_back FROM users"):
        if row["identity_front"]: allowed_names.add(row["identity_front"])
        if row["identity_back"]: allowed_names.add(row["identity_back"])
    if filename not in allowed_names or Path(filename).name != filename:
        abort(404)
    response = send_from_directory(PRIVATE_DOC_DIR, filename, as_attachment=True, max_age=0)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    return response


@app.route("/manage-admin/interests")
@admin_required
def admin_interests():
    rows = get_db().execute("SELECT i.*,l.title AS listing_title,l.category,u.full_name AS partner_name FROM interests i JOIN listings l ON l.id=i.listing_id JOIN users u ON u.id=l.owner_id ORDER BY i.created_at DESC LIMIT 500").fetchall()
    return render_template("admin_interests.html", interests=rows)


@app.post("/manage-admin/interests/<int:interest_id>/action")
@admin_required
def admin_interest_action(interest_id):
    row = get_db().execute("SELECT * FROM interests WHERE id=?", (interest_id,)).fetchone()
    if not row: abort(404)
    status = request.form.get("status", "contacted")
    if status not in {"new", "contacted", "viewing", "closed", "spam"}: status = "contacted"
    get_db().execute("UPDATE interests SET status=? WHERE id=?", (status, interest_id))
    audit("interest_status_changed", "interest", interest_id, status)
    flash("Enquiry status updated.", "success")
    return redirect(url_for("admin_interests"))


@app.route("/manage-admin/reports")
@admin_required
def admin_reports():
    rows = get_db().execute("SELECT r.*,l.title AS listing_title,l.status AS listing_status,l.owner_id,l.location_name FROM reports r JOIN listings l ON l.id=r.listing_id ORDER BY CASE r.status WHEN 'open' THEN 0 ELSE 1 END,r.created_at DESC LIMIT 500").fetchall()
    return render_template("admin_reports.html", reports=rows)


@app.post("/manage-admin/reports/<int:report_id>/action")
@admin_required
def admin_report_action(report_id):
    row = get_db().execute("SELECT r.*,l.status AS listing_status,l.payment_status,l.approval_status,l.property_verified,l.latitude,l.longitude,l.owner_id FROM reports r JOIN listings l ON l.id=r.listing_id WHERE r.id=?", (report_id,)).fetchone()
    if not row: abort(404)
    action = request.form.get("action", "")
    if action == "confirm_taken":
        get_db().execute("UPDATE listings SET status='occupied',updated_at=? WHERE id=(SELECT listing_id FROM reports WHERE id=?)", (now_iso(), report_id))
        get_db().execute("UPDATE reports SET status='confirmed_taken',resolved_at=? WHERE id=?", (now_iso(), report_id))
        audit("report_confirmed_taken", "report", report_id)
        flash("Report confirmed. Property remains hidden as taken.", "success")
    elif action == "reinstate":
        owner = get_db().execute("SELECT verified,suspended FROM users WHERE id=?", (row["owner_id"],)).fetchone()
        if row["payment_status"] == "paid" and row["approval_status"] == "approved" and row["property_verified"] and owner and owner["verified"] and not owner["suspended"] and row["latitude"] is not None and row["longitude"] is not None:
            get_db().execute("UPDATE listings SET status='available',last_confirmed_at=?,updated_at=? WHERE id=(SELECT listing_id FROM reports WHERE id=?)", (now_iso(), now_iso(), report_id))
            get_db().execute("UPDATE reports SET status='dismissed',resolved_at=? WHERE id=?", (now_iso(), report_id))
            audit("report_dismissed_and_listing_reinstated", "report", report_id)
            flash("Report dismissed and listing reinstated by administrator.", "success")
        else:
            flash("Cannot reinstate: the listing no longer passes all checks. Review payment, partner and property verification first.", "error")
    elif action == "dismiss":
        get_db().execute("UPDATE reports SET status='dismissed',resolved_at=? WHERE id=?", (now_iso(), report_id))
        audit("report_dismissed", "report", report_id)
        flash("Report dismissed. The listing status was not changed automatically; check it separately.", "success")
    return redirect(url_for("admin_reports"))


@app.post("/manage-admin/analytics/visitors/<visitor_key>/remove")
@admin_required
def admin_remove_visitor_record(visitor_key):
    """Remove one visitor analytics record only; never delete the person's account or listings."""
    key = (visitor_key or "").strip()
    if not key or len(key) > 100 or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for ch in key):
        abort(400)
    conn = get_db()
    row = conn.execute(
        "SELECT visitor_key, role, user_id FROM visitor_sessions WHERE visitor_key=?", (key,)
    ).fetchone()
    if not row or row["role"] == "administrator":
        flash("That public visitor record was not found.", "warning")
        return redirect(url_for("admin_analytics"))
    # The account, submitted properties, and enquiries are deliberately untouched.
    conn.execute("DELETE FROM visitor_events WHERE visitor_key=?", (key,))
    conn.execute("DELETE FROM visitor_sessions WHERE visitor_key=?", (key,))
    audit("admin_removed_visitor_analytics_record", "visitor_session", key,
          "Removed analytics record only; user account and property records retained")
    flash("Visitor analytics record removed. Any account and property listings were kept.", "success")
    return redirect(url_for("admin_analytics"))


@app.route("/manage-admin/analytics")
@admin_required
def admin_analytics():
    conn = get_db()
    public_role_sql = "role NOT IN ('administrator','partner') AND last_path NOT LIKE '/manage-admin%'"
    sessions = conn.execute("""SELECT v.*,
        COALESCE(NULLIF(u.full_name,''),NULLIF(v.contact_name,'')) AS full_name,
        u.business_name,COALESCE(NULLIF(u.phone,''),NULLIF(v.contact_phone,'')) AS account_phone
        FROM visitor_sessions v LEFT JOIN users u ON v.user_id=u.id
        WHERE v.role NOT IN ('administrator','partner') AND v.last_path NOT LIKE '/manage-admin%'
        ORDER BY v.last_seen DESC LIMIT 250""").fetchall()
    top_pages = conn.execute("""SELECT e.path,COUNT(*) AS hits,COUNT(DISTINCT e.visitor_key) AS visitors
        FROM visitor_events e JOIN visitor_sessions v ON v.visitor_key=e.visitor_key
        WHERE e.event_type='page_view' AND v.traffic_class='human_candidate' AND v.engaged=1
          AND v.role NOT IN ('administrator','partner') AND e.path NOT LIKE '/manage-admin%'
        GROUP BY e.path ORDER BY hits DESC LIMIT 15""").fetchall()
    search_events = conn.execute("""SELECT e.details,e.created_at FROM visitor_events e
        JOIN visitor_sessions v ON v.visitor_key=e.visitor_key
        WHERE e.event_type='property_search' AND v.traffic_class='human_candidate' AND v.engaged=1
          AND v.role NOT IN ('administrator','partner')
          AND e.details NOT LIKE '%search_term_string%' AND e.details NOT LIKE '%{\"q\":\"\"%'
        ORDER BY e.created_at DESC,e.id DESC LIMIT 1500""").fetchall()
    popular_counter, failed_counter = Counter(), Counter()
    popular_meta, failed_meta = {}, {}
    for event in search_events:
        try:
            data = json.loads(event["details"] or "{}")
        except (TypeError, json.JSONDecodeError):
            continue
        raw_q = str(data.get("raw_q", "") or data.get("q", "")).strip()
        if "{search_term_string}" in raw_q.casefold() or "search_term_string" in raw_q.casefold():
            continue
        parts = [str(data.get(k, "")).strip() for k in ("q", "location", "category", "type") if str(data.get(k, "")).strip()]
        if not parts and not raw_q:
            continue
        query_label = " · ".join(parts) or raw_q or "Browse all places"
        normalized = re.sub(r"\s+", " ", query_label.casefold()).strip()
        popular_counter[normalized] += 1
        # Events are read newest-first; keep the first (latest) match count/date.
        if normalized not in popular_meta:
            popular_meta[normalized] = {"label": query_label, "latest": event["created_at"], "count": data.get("count", 0)}
        if bool(data.get("no_match")) or int(data.get("count", 0) or 0) == 0:
            failed_counter[normalized] += 1
            if normalized not in failed_meta:
                failed_meta[normalized] = {"label": query_label, "latest": event["created_at"]}
    popular_searches = [{"label": popular_meta[key]["label"], "searches": count,
                         "latest": popular_meta[key]["latest"], "last_count": popular_meta[key]["count"]}
                        for key, count in popular_counter.most_common(12)]
    failed_searches = [{"label": failed_meta[key]["label"], "searches": count,
                        "latest": failed_meta[key]["latest"]}
                       for key, count in failed_counter.most_common(12)]
    now = datetime.now(timezone.utc)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    active_after = (now - timedelta(minutes=15)).isoformat()
    candidate_filter = "traffic_class='human_candidate' AND role NOT IN ('administrator','partner') AND last_path NOT LIKE '/manage-admin%'"
    totals = {
        "sessions": conn.execute(f"SELECT COUNT(*) FROM visitor_sessions WHERE {candidate_filter}").fetchone()[0],
        "engaged": conn.execute(f"SELECT COUNT(*) FROM visitor_sessions WHERE {candidate_filter} AND engaged=1").fetchone()[0],
        "unengaged": conn.execute(f"SELECT COUNT(*) FROM visitor_sessions WHERE {candidate_filter} AND engaged=0").fetchone()[0],
        "known_crawlers": conn.execute("SELECT COUNT(*) FROM visitor_sessions WHERE traffic_class='known_crawler'").fetchone()[0],
        "ai_crawlers": conn.execute("SELECT COUNT(*) FROM visitor_sessions WHERE traffic_class='ai_crawler'").fetchone()[0],
        "suspected_automation": conn.execute("SELECT COUNT(*) FROM visitor_sessions WHERE traffic_class='suspected_automation'").fetchone()[0],
        "legacy_unknown": conn.execute("SELECT COUNT(*) FROM visitor_sessions WHERE traffic_class='legacy_unknown'").fetchone()[0],
        "returning": conn.execute(f"SELECT COUNT(*) FROM visitor_sessions WHERE {candidate_filter} AND engaged=1 AND visit_count>1").fetchone()[0],
        "shared": conn.execute(f"SELECT COUNT(*) FROM visitor_sessions WHERE {candidate_filter} AND location_shared=1").fetchone()[0],
        "today": conn.execute("""SELECT COUNT(DISTINCT v.visitor_key) FROM visitor_events e
            JOIN visitor_sessions v ON v.visitor_key=e.visitor_key
            WHERE e.event_type='page_view' AND v.traffic_class='human_candidate' AND v.engaged=1
              AND v.role NOT IN ('administrator','partner') AND e.created_at>=?""", (day_start,)).fetchone()[0],
        "active": conn.execute(f"SELECT COUNT(*) FROM visitor_sessions WHERE {candidate_filter} AND engaged=1 AND last_seen>=?", (active_after,)).fetchone()[0],
        "mobile": conn.execute(f"SELECT COUNT(*) FROM visitor_sessions WHERE {candidate_filter} AND engaged=1 AND (device LIKE '%phone%' OR device LIKE '%Mobile%' OR device LIKE '%iPhone%' OR device LIKE '%iPad%' OR device LIKE '%Android%')").fetchone()[0],
        "searches": conn.execute("""SELECT COUNT(*) FROM visitor_events e JOIN visitor_sessions v ON v.visitor_key=e.visitor_key
            WHERE e.event_type='property_search' AND v.traffic_class='human_candidate' AND v.engaged=1
              AND v.role NOT IN ('administrator','partner') AND e.details NOT LIKE '%search_term_string%'""").fetchone()[0],
        "no_results": sum(failed_counter.values()),
    }
    return render_template("admin_analytics.html", sessions=sessions, top_pages=top_pages,
                           popular_searches=popular_searches, failed_searches=failed_searches, totals=totals)


@app.post("/api/analytics/engagement")
def record_analytics_engagement():
    user = get_current_user()
    if user and user["role"] in {"admin", "owner", "agent", "host", "business"}:
        return jsonify({"ok": True, "counted": False}), 202
    key = current_visitor_key()
    row = get_db().execute("SELECT traffic_class,engaged,first_seen,role FROM visitor_sessions WHERE visitor_key=?", (key,)).fetchone()
    if not row or row["traffic_class"] != "human_candidate" or row["role"] in {"administrator", "partner"}:
        return jsonify({"ok": True, "counted": False}), 202
    try:
        started = datetime.fromisoformat(row["first_seen"])
        if started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return jsonify({"ok": True, "counted": False}), 202
    stamp = datetime.now(timezone.utc)
    if (stamp - started).total_seconds() < 1.8:
        return jsonify({"ok": True, "counted": False}), 202
    if not row["engaged"]:
        get_db().execute("UPDATE visitor_sessions SET engaged=1,engaged_at=? WHERE visitor_key=?", (stamp.replace(microsecond=0).isoformat(), key))
        referrer = request.referrer or ""
        try:
            engaged_path = urlparse(referrer).path or "/"
        except Exception:
            engaged_path = "/"
        if not engaged_path.startswith("/"):
            engaged_path = "/"
        log_event("engaged_page", engaged_path[:500], "interaction after 1.8 seconds")
    return jsonify({"ok": True, "counted": True}), 200

@app.post("/api/location")
def save_opt_in_location():
    payload = request.get_json(silent=True) or {}
    if payload.get("consent") is not True:
        return jsonify({"ok": False, "error": "Explicit location consent is required."}), 400
    try:
        lat, lon = float(payload.get("latitude")), float(payload.get("longitude"))
        if not (-90 <= lat <= 90 and -180 <= lon <= 180): raise ValueError()
    except (ValueError, TypeError):
        return jsonify({"ok": False, "error": "Coordinates were not valid."}), 400
    # Keep approximate neighborhood-level coordinates, not a precise movement history.
    lat = round(lat, 3); lon = round(lon, 3)
    key = current_visitor_key()
    user = get_current_user()
    conn = get_db()
    exists = conn.execute("SELECT visitor_key FROM visitor_sessions WHERE visitor_key=?", (key,)).fetchone()
    if exists:
        conn.execute("UPDATE visitor_sessions SET latitude_approx=?,longitude_approx=?,location_shared=1,user_id=?,last_seen=? WHERE visitor_key=?", (lat, lon, user["id"] if user else None, now_iso(), key))
    else:
        role = "partner" if user and user["role"] in {"owner", "agent", "host", "business"} else "house seeker" if user and user["role"] == "seeker" else "visitor"
        conn.execute("INSERT INTO visitor_sessions(visitor_key,user_id,role,first_seen,last_seen,last_path,device,page_views,latitude_approx,longitude_approx,location_shared) VALUES(?,?,?,?,?,?,?,?,?,?,1)", (key, user["id"] if user else None, role, now_iso(), now_iso(), request.referrer or "/", device_label(request.headers.get("User-Agent", "")), 0, lat, lon))
    conn.execute("INSERT INTO visitor_events(visitor_key,user_id,event_type,path,details,created_at) VALUES(?,?,?,?,?,?)", (key, user["id"] if user else None, "location_shared_with_consent", request.path, "Approximate coordinates rounded to 3 decimal places", now_iso()))
    return jsonify({"ok": True, "latitude": lat, "longitude": lon})


@app.route("/manage-admin/boost-requests")
@admin_required
def admin_boost_requests():
    rows = get_db().execute("""SELECT b.*,l.title AS listing_title,l.status AS listing_status,l.approval_status,l.payment_status AS listing_payment_status,l.property_verified,u.full_name AS owner_name,u.phone AS owner_phone
        FROM boost_requests b JOIN listings l ON l.id=b.listing_id JOIN users u ON u.id=b.owner_id
        ORDER BY CASE b.status WHEN 'pending' THEN 0 WHEN 'approved' THEN 1 ELSE 2 END, b.created_at DESC LIMIT 500""").fetchall()
    return render_template("admin_boost_requests.html", boost_requests=rows)


@app.post("/manage-admin/boost-requests/<int:request_id>/action")
@admin_required
def admin_boost_action(request_id):
    admin = get_current_user()
    boost = get_db().execute("SELECT b.*,l.status AS listing_status,l.approval_status,l.payment_status AS listing_payment_status,l.property_verified FROM boost_requests b JOIN listings l ON l.id=b.listing_id WHERE b.id=?", (request_id,)).fetchone()
    if not boost:
        abort(404)
    if boost["status"] != "pending":
        flash("This boost request was already reviewed.", "warning")
        return redirect(url_for("admin_boost_requests"))
    action = request.form.get("action", "").strip().lower()
    note = request.form.get("admin_note", "").strip()[:600]
    stamp = now_iso()
    if action == "approve":
        if not (boost["listing_status"] == "available" and boost["approval_status"] == "approved" and boost["listing_payment_status"] == "paid" and boost["property_verified"]):
            flash("Cannot activate a boost on a property that is not currently live, paid and approved.", "error")
            return redirect(url_for("admin_boost_requests"))
        tier = boost["tier"]
        duration_key = "boost_duration_days_vvip" if tier == "vvip" else "boost_duration_days_vip"
        try:
            days = max(1, min(365, int(setting(duration_key, DEFAULT_SETTINGS[duration_key]))))
        except (ValueError, TypeError):
            days = int(DEFAULT_SETTINGS[duration_key])
        active_until = (datetime.now(timezone.utc) + timedelta(days=days)).replace(microsecond=0).isoformat()
        get_db().execute("UPDATE listings SET boost_tier=?,featured_until=?,updated_at=? WHERE id=?", (tier, active_until, stamp, boost["listing_id"]))
        get_db().execute("UPDATE boost_requests SET status='approved',admin_note=?,updated_at=? WHERE id=?", (note or f"Payment manually reviewed by administrator {admin['id']}", stamp, request_id))
        audit("boost_activated", "listing", boost["listing_id"], f"{tier.upper()} visibility for {days} days; boost request {request_id}")
        flash(f"{tier.upper()} placement is active for {days} days. It will appear ahead of standard listings in supported search results.", "success")
    elif action == "reject":
        if not note:
            note = "Payment or boost request could not be approved. Contact support if you believe this is an error."
        get_db().execute("UPDATE boost_requests SET status='rejected',admin_note=?,updated_at=? WHERE id=?", (note, stamp, request_id))
        audit("boost_rejected", "listing", boost["listing_id"], f"Boost request {request_id}: {note}")
        flash("Boost request rejected. It was not activated.", "success")
    else:
        flash("Choose approve or reject.", "error")
    return redirect(url_for("admin_boost_requests"))


@app.route("/manage-admin/settings", methods=["GET", "POST"])
@admin_required
def admin_settings():
    if request.method == "POST":
        logo_file = request.files.get("logo_file")
        if logo_file and logo_file.filename:
            try:
                logo_name = save_upload(logo_file, BRANDING_DIR, ALLOWED_IMAGE_EXTENSIONS)
                old_logo = setting("site_logo", "")
                set_setting("site_logo", logo_name)
                if old_logo and old_logo != logo_name and Path(old_logo).name == old_logo:
                    (BRANDING_DIR / old_logo).unlink(missing_ok=True)
            except ValueError as exc:
                flash(str(exc), "error")
                return redirect(url_for("admin_settings"))
        promo_file = request.files.get("promo_image_file")
        if promo_file and promo_file.filename:
            try:
                promo_name = save_upload(promo_file, PROMO_DIR, ALLOWED_IMAGE_EXTENSIONS)
                old_promo = setting("promo_image", "")
                set_setting("promo_image", promo_name)
                if old_promo and old_promo != promo_name and Path(old_promo).name == old_promo:
                    (PROMO_DIR / old_promo).unlink(missing_ok=True)
            except ValueError as exc:
                flash(str(exc), "error")
                return redirect(url_for("admin_settings"))
        if request.form.get("remove_promo_image"):
            old_promo = setting("promo_image", "")
            set_setting("promo_image", "")
            if old_promo and Path(old_promo).name == old_promo:
                (PROMO_DIR / old_promo).unlink(missing_ok=True)
        allowed_keys = set(DEFAULT_SETTINGS.keys())
        for key in allowed_keys:
            if key.endswith("_enabled"):
                value = "1" if request.form.get(key) else "0"
            elif key in request.form:
                value = request.form.get(key, "").strip()
            else:
                continue
            if key in {"brand_primary", "brand_accent"} and not (len(value) == 7 and value.startswith("#") and all(c in "0123456789abcdefABCDEF" for c in value[1:])):
                flash(f"{key.replace('_',' ').title()} must be a valid hex color.", "error")
                return redirect(url_for("admin_settings"))
            if key == "public_theme" and value not in {"signature", "festive", "warm", "contrast"}:
                flash("Choose one of the available public themes.", "error")
                return redirect(url_for("admin_settings"))
            if key == "management_url" and value and not safe_external_url(value):
                flash("Management URL must begin with https:// or http:// and include a valid host.", "error")
                return redirect(url_for("admin_settings"))
            if key == "promo_link" and value and not safe_external_url(value):
                flash("Campaign destination must be a valid http:// or https:// URL.", "error")
                return redirect(url_for("admin_settings"))
            if key == "promo_link" and value and is_competitor_property_portal_url(value):
                flash("Use your own business destination for promotions, not a competing property marketplace.", "error")
                return redirect(url_for("admin_settings"))
            if key == "promo_video_url" and value and not safe_video_embed_url(value):
                flash("Video must be a public YouTube or Vimeo link.", "error")
                return redirect(url_for("admin_settings"))
            if key == "header_links" and value:
                for line_number, line in enumerate(value.splitlines(), 1):
                    if not line.strip():
                        continue
                    if "|" not in line:
                        flash(f"Header link line {line_number} must use Label | https://address format.", "error")
                        return redirect(url_for("admin_settings"))
                    label, target = line.split("|", 1)
                    if not label.strip() or len(label.strip()) > 55 or not safe_external_url(target.strip()):
                        flash(f"Header link line {line_number} needs a label (55 characters max) and a valid http:// or https:// URL.", "error")
                        return redirect(url_for("admin_settings"))
                    if is_competitor_property_portal_url(target.strip()):
                        flash(f"Header link line {line_number} cannot point to a competing property marketplace.", "error")
                        return redirect(url_for("admin_settings"))
            if key == "public_base_url" and value and not safe_external_url(value):
                flash("Public base URL must begin with https:// or http:// and include a valid host.", "error")
                return redirect(url_for("admin_settings"))
            if key.endswith("_url") and key.startswith("social_") and value and not safe_external_url(value):
                flash("Social profile links must be valid http:// or https:// URLs.", "error")
                return redirect(url_for("admin_settings"))
            if key.startswith("fee_"):
                try:
                    number = float(value)
                    if number < 0 or number > 100000000: raise ValueError()
                    value = str(round(number, 2))
                except ValueError:
                    flash(f"{key.replace('_',' ').title()} must be a non-negative number.", "error")
                    return redirect(url_for("admin_settings"))
            if key in {"listing_expiry_days", "boost_duration_days_vip", "boost_duration_days_vvip"}:
                try:
                    days = int(value)
                    if not 1 <= days <= 365: raise ValueError()
                    value = str(days)
                except ValueError:
                    flash(f"{key.replace('_',' ').title()} must be between 1 and 365 days.", "error")
                    return redirect(url_for("admin_settings"))
            if key in {"boost_fee_vip", "boost_fee_vvip"}:
                try:
                    amount = float(value)
                    if amount < 0 or amount > 100000000: raise ValueError()
                    value = str(round(amount, 2))
                except ValueError:
                    flash(f"{key.replace('_',' ').title()} must be a non-negative amount.", "error")
                    return redirect(url_for("admin_settings"))
            set_setting(key, value)
        new_password = request.form.get("new_admin_password", "")
        if new_password:
            if len(new_password) < 12:
                flash("New administrator password must be at least 12 characters.", "error")
                return redirect(url_for("admin_settings"))
            admin = get_current_user()
            get_db().execute("UPDATE users SET password_hash=? WHERE id=?", (generate_password_hash(new_password), admin["id"]))
            audit("admin_password_changed", "user", admin["id"])
        audit("settings_updated", "settings", "all", "Site name, brand, fees and configuration updated")
        flash("Settings saved. New fees apply to newly submitted listings; existing invoice amounts stay recorded on their listings.", "success")
        return redirect(url_for("admin_settings"))
    settings = all_settings()
    # When an old configuration contains competitor destinations, present the admin
    # with a cleaned form so saving the settings removes those shortcuts permanently.
    settings["promo_link"] = "" if is_competitor_property_portal_url(settings.get("promo_link", "")) else settings.get("promo_link", "")
    allowed_header_lines = []
    for line in settings.get("header_links", "").splitlines():
        if "|" not in line:
            continue
        _label, _target = line.split("|", 1)
        if not is_competitor_property_portal_url(_target.strip()):
            allowed_header_lines.append(line)
    settings["header_links"] = "\n".join(allowed_header_lines)
    return render_template("admin_settings.html", settings=settings)



@app.post("/manage-admin/backups/github")
@admin_required
def admin_github_backup():
    if setting("github_backup_enabled", "0") != "1":
        flash("Enable GitHub snapshots in Site & fees before using this action.", "warning")
        return redirect(url_for("admin_backups"))
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip().strip("/")
    key = os.environ.get("GITHUB_BACKUP_FERNET_KEY", "").strip()
    branch = os.environ.get("GITHUB_BACKUP_BRANCH", "main").strip() or "main"
    if not token or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo) or not key:
        flash("GitHub backup is not configured. Add GITHUB_TOKEN, GITHUB_REPOSITORY and GITHUB_BACKUP_FERNET_KEY in Render variables.", "error")
        return redirect(url_for("admin_backups"))
    try:
        from cryptography.fernet import Fernet
        from urllib.request import Request, urlopen
        from urllib.error import HTTPError, URLError
        fernet = Fernet(key.encode("ascii"))
        api_base = "https://api.github.com/repos/" + repo
        headers = {"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "PataMahali-Backup"}
        req = Request(api_base, headers=headers, method="GET")
        with urlopen(req, timeout=20) as response: repo_info = json.loads(response.read().decode("utf-8"))
        if not repo_info.get("private"):
            flash("Safety check blocked this upload: the target GitHub repository is not private.", "error")
            return redirect(url_for("admin_backups"))
        with tempfile.NamedTemporaryFile(prefix="pm-gh-", suffix=".sqlite3", delete=False) as handle: snap_path = Path(handle.name)
        try:
            create_db_snapshot(snap_path)
            encrypted = fernet.encrypt(snap_path.read_bytes())
        finally:
            snap_path.unlink(missing_ok=True)
        if len(encrypted) > 45 * 1024 * 1024:
            flash("Encrypted snapshot exceeds the safe GitHub single-file limit. Keep this backup local or use a dedicated object store.", "error")
            return redirect(url_for("admin_backups"))
        remote_path = "backups/patamahali/latest.sqlite3.fernet"
        contents_url = api_base + "/contents/" + remote_path
        payload = {"message": "Update encrypted PataMahali SQLite snapshot", "content": __import__("base64").b64encode(encrypted).decode("ascii"), "branch": branch}
        check_req = Request(contents_url + "?ref=" + quote_plus(branch), headers=headers, method="GET")
        try:
            with urlopen(check_req, timeout=20) as response: existing = json.loads(response.read().decode("utf-8"))
            if existing.get("sha"): payload["sha"] = existing["sha"]
        except HTTPError as exc:
            if exc.code != 404: raise
        put_headers = {**headers, "Content-Type": "application/json"}
        put_req = Request(contents_url, data=json.dumps(payload).encode("utf-8"), headers=put_headers, method="PUT")
        with urlopen(put_req, timeout=45) as response: result = json.loads(response.read().decode("utf-8"))
        audit("encrypted_github_backup_created", "backup", remote_path, "Private repo snapshot committed")
        flash("Encrypted SQLite snapshot committed to the configured private GitHub repository.", "success")
    except Exception as exc:
        print(f"GitHub backup failure: {type(exc).__name__}: {exc}")
        record_site_error(500, f"Encrypted GitHub backup failed: {type(exc).__name__}: {exc}")
        audit("github_backup_failed", "backup", repo or "unconfigured", type(exc).__name__)
        flash("GitHub backup failed. Open Site errors / server logs and verify the token, private repo, encryption key and branch. No live database was changed.", "error")
    return redirect(url_for("admin_backups"))

@app.route("/manage-admin/backups")
@admin_required
def admin_backups():
    files = sorted(BACKUP_DIR.glob("*.sqlite3"), key=lambda p: p.stat().st_mtime, reverse=True)
    backups = [{"name": p.name, "size": p.stat().st_size, "modified": datetime.fromtimestamp(p.stat().st_mtime).strftime("%d %b %Y %H:%M"), "url": url_for("admin_download_backup", filename=p.name)} for p in files[:50]]
    return render_template("admin_backups.html", backups=backups, db_size=DB_PATH.stat().st_size if DB_PATH.exists() else 0, settings=all_settings())


@app.post("/manage-admin/backups/create")
@admin_required
def admin_create_backup():
    filename = f"manual-{datetime.now().strftime('%Y%m%d-%H%M%S')}.sqlite3"
    path = create_db_snapshot(BACKUP_DIR / filename)
    audit("manual_database_backup_created", "backup", filename, f"{path.stat().st_size} bytes")
    flash(f"Database-only SQLite snapshot created: {filename}", "success")
    return redirect(url_for("admin_backups"))


@app.route("/manage-admin/backups/download-current")
@admin_required
def admin_download_current_backup():
    filename = f"patamahali-full-backup-{datetime.now().strftime('%Y%m%d-%H%M%S')}.sqlite3"
    path = create_db_snapshot(BACKUP_DIR / filename)
    audit("database_backup_downloaded", "backup", filename)
    return send_file(path, as_attachment=True, download_name=filename, mimetype="application/vnd.sqlite3", max_age=0)


@app.route("/manage-admin/backups/download-full")
@admin_required
def admin_download_full_backup():
    """Download a portable snapshot containing SQLite records and uploaded media."""
    handle = tempfile.NamedTemporaryFile(prefix="patamahali-full-", suffix=".zip", delete=False)
    path = Path(handle.name)
    handle.close()
    try:
        create_full_backup_archive(path)
        audit("full_backup_archive_downloaded", "backup", path.name, "SQLite database plus listing, branding, promotion and private documents")
        response = send_file(path, as_attachment=True, download_name=f"patamahali-full-recovery-{datetime.now().strftime('%Y%m%d-%H%M%S')}.zip", mimetype="application/zip", max_age=0)
        response.call_on_close(lambda: path.unlink(missing_ok=True))
        return response
    except Exception:
        path.unlink(missing_ok=True)
        raise


@app.route("/manage-admin/backups/<path:filename>")
@admin_required
def admin_download_backup(filename):
    if Path(filename).name != filename or not filename.endswith(".sqlite3"):
        abort(404)
    path = BACKUP_DIR / filename
    if not path.is_file(): abort(404)
    audit("backup_downloaded", "backup", filename)
    return send_file(path, as_attachment=True, download_name=filename, mimetype="application/vnd.sqlite3", max_age=0)


@app.post("/manage-admin/backups/restore")
@admin_required
def admin_restore_backup():
    file = request.files.get("backup_file")
    if not file or not file.filename:
        flash("Choose a SQLite backup file first.", "error")
        return redirect(url_for("admin_backups"))
    ext = Path(secure_filename(file.filename)).suffix.lower()
    if ext not in {".sqlite3", ".sqlite", ".db"}:
        flash("Choose a .sqlite3, .sqlite or .db file.", "error")
        return redirect(url_for("admin_backups"))
    temp_upload = BACKUP_DIR / f"restore-upload-{uuid.uuid4().hex}{ext}"
    try:
        file.save(temp_upload)
        if temp_upload.stat().st_size < 1024:
            raise ValueError("The file is too small to be a complete database.")
        test_conn = sqlite3.connect(f"file:{temp_upload}?mode=ro", uri=True)
        try:
            check = test_conn.execute("PRAGMA quick_check").fetchone()
            tables = {r[0] for r in test_conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            required = {"settings", "users", "listings", "interests", "visitor_sessions", "visitor_events", "reports", "audit_log", "auth_attempts"}
            if not check or check[0] != "ok" or not required.issubset(tables):
                raise ValueError("This file is not a valid backup for this site.")
        finally:
            test_conn.close()
        create_db_snapshot(BACKUP_DIR / f"before-restore-{datetime.now().strftime('%Y%m%d-%H%M%S')}.sqlite3")
        # Close this request's connection, then restore through SQLite's backup API.
        # This preserves SQLite journaling semantics better than replacing a live DB file.
        close_db()
        source_conn = sqlite3.connect(str(temp_upload), timeout=30)
        target_conn = connect_db(DB_PATH)
        try:
            source_conn.backup(target_conn)
            target_conn.commit()
            integrity = target_conn.execute("PRAGMA integrity_check").fetchone()
            if not integrity or integrity[0] != "ok":
                raise ValueError("Restored database failed the integrity check.")
        finally:
            source_conn.close()
            target_conn.close()
        refresh_current_user_cache()
        audit_conn = connect_db()
        try:
            admin_id = session.get("user_id")
            valid_admin = audit_conn.execute("SELECT id FROM users WHERE id=? AND role='admin'", (admin_id,)).fetchone() if admin_id else None
            actor_id = valid_admin["id"] if valid_admin else None
            audit_conn.execute("INSERT INTO audit_log(actor_id,action,target_type,target_id,details,created_at) VALUES(?,?,?,?,?,?)", (actor_id, "database_restored", "backup", secure_filename(file.filename), "Database replaced after SQLite integrity and schema validation", now_iso()))
            audit_conn.commit()
            if not valid_admin:
                session.clear()
                refresh_current_user_cache()
        finally:
            audit_conn.close()
        flash("Database restored from the selected backup. A safety backup of the previous database was created first.", "success")
    except Exception as exc:
        flash(f"Restore failed: {exc}", "error")
    finally:
        temp_upload.unlink(missing_ok=True)
    return redirect(url_for("admin_backups"))


@app.route("/media/<path:filename>")
def listing_media(filename):
    if Path(filename).name != filename or Path(filename).suffix.lower().lstrip(".") not in ALLOWED_IMAGE_EXTENSIONS:
        abort(404)
    row = get_db().execute("SELECT id,images,status,approval_status,payment_status,property_verified,is_sample FROM listings WHERE images LIKE ? LIMIT 1", (f"%{filename}%",)).fetchone()
    if not row:
        abort(404)
    owner = get_db().execute("SELECT verified,suspended FROM users WHERE id=(SELECT owner_id FROM listings WHERE id=?)", (row["id"],)).fetchone()
    # Photos for unapproved listings are visible only to the owning partner or admin.
    is_sample = bool("is_sample" in row.keys() and row["is_sample"])
    if not (row["status"] == "available" and row["approval_status"] == "approved" and row["payment_status"] == "paid" and not is_sample and not (owner and owner["suspended"]) and row["property_verified"] and owner and owner["verified"]):
        user = get_current_user()
        listing_owner = get_db().execute("SELECT owner_id FROM listings WHERE id=?", (row["id"],)).fetchone()
        if not user or (user["role"] != "admin" and user["id"] != listing_owner["owner_id"]):
            abort(404)
    response = send_from_directory(LISTING_UPLOAD_DIR, filename, max_age=86400)
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.route("/branding/<path:filename>")
def branding_media(filename):
    if Path(filename).name != filename or Path(filename).suffix.lower().lstrip(".") not in ALLOWED_IMAGE_EXTENSIONS:
        abort(404)
    if not (BRANDING_DIR / filename).is_file() or setting("site_logo", "") != filename:
        abort(404)
    response = send_from_directory(BRANDING_DIR, filename, max_age=86400)
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.route("/qr/platform.png")
def qr_platform():
    url = public_base() + "/"
    return qr_response(url, "platform")


@app.route("/qr/listing/<int:listing_id>.png")
def listing_qr(listing_id):
    row = get_db().execute("SELECT * FROM listings WHERE id=?", (listing_id,)).fetchone()
    if not row or not is_public_listing(row): abort(404)
    return qr_response(public_base() + url_for("listing_detail", listing_id=listing_id), f"listing-{listing_id}")


def qr_response(url: str, filename: str):
    from io import BytesIO
    qr = qrcode.QRCode(version=None, error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=8, border=3)
    qr.add_data(url); qr.make(fit=True)
    image = qr.make_image(fill_color="#6A1B35", back_color="#FFFFFF")
    out = BytesIO(); image.save(out, format="PNG"); out.seek(0)
    return send_file(out, mimetype="image/png", download_name=f"{filename}.png", max_age=3600)



@app.route("/partner/qr.png")
@partner_required
def partner_account_qr():
    user = get_current_user()
    if not user or user["suspended"]:
        flash("This account cannot publish a public QR right now.", "warning")
        return redirect(url_for("partner_dashboard"))
    return qr_response(public_base().rstrip("/") + url_for("partner_public_profile", user_id=user["id"]), f"partner-{user['id']}")

@app.route("/partners/<int:user_id>")
def partner_public_profile(user_id):
    partner = get_db().execute("SELECT id,full_name,business_name,role,created_at,verified FROM users WHERE id=? AND role IN ('owner','agent','host','business') AND suspended=0", (user_id,)).fetchone()
    if not partner: abort(404)
    listings = public_listings("l.owner_id=?", (user_id,), 100)
    return render_template("partner_public_profile.html", partner=partner, listings=listings)

@app.route("/promo-media/<path:filename>")
def promo_media(filename):
    if Path(filename).name != filename or setting("promo_image", "") != filename:
        abort(404)
    path = PROMO_DIR / filename
    if not path.is_file():
        abort(404)
    response = send_from_directory(PROMO_DIR, filename, max_age=86400)
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.route("/manifest.webmanifest")
def manifest():
    from flask import Response
    uploaded_logo = setting("site_logo", "")
    if uploaded_logo:
        logo_src = url_for("branding_media", filename=uploaded_logo)
        logo_type = "image/webp" if uploaded_logo.lower().endswith(".webp") else "image/png" if uploaded_logo.lower().endswith(".png") else "image/jpeg"
    else:
        logo_src, logo_type = url_for("static", filename="img/patamahali-avatar.png"), "image/png"
    body = {
        "name": setting("site_name", "PataMahali"),
        "short_name": setting("site_name", "PataMahali")[:12],
        "description": setting("site_description", "Verified property marketplace"),
        "start_url": "/", "scope": "/", "display": "standalone",
        "background_color": "#F7F5F0", "theme_color": "#242321",
        "icons": [{"src": logo_src, "sizes": "512x512" if logo_type == "image/png" else "any", "type": logo_type, "purpose": "any maskable"}],
    }
    return app.response_class(json.dumps(body), mimetype="application/manifest+json")


@app.route("/service-worker.js")
def service_worker():
    response = send_from_directory(BASE_DIR / "static" / "js", "service-worker.js", mimetype="application/javascript")
    response.headers["Service-Worker-Allowed"] = "/"
    response.headers["Cache-Control"] = "no-cache"
    return response


@app.route("/site-qr.png")
def site_qr():
    """Return a scannable QR code for the configured public website URL."""
    from io import BytesIO
    target = public_base().rstrip("/") + "/"
    qr = qrcode.QRCode(version=None, error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=8, border=4)
    qr.add_data(target)
    qr.make(fit=True)
    image = qr.make_image(fill_color="#6A1B35", back_color="#ffffff").convert("RGB")
    output = BytesIO()
    image.save(output, format="PNG", optimize=True)
    output.seek(0)
    response = send_file(output, mimetype="image/png", max_age=3600, download_name="patamahali-website-qr.png")
    response.headers["Cache-Control"] = "public, max-age=3600"
    return response


@app.route("/icon.svg")
def icon_svg():
    return send_from_directory(BASE_DIR / "static" / "img", "icon.svg", mimetype="image/svg+xml")


@app.route("/favicon.ico")
def favicon():
    """Keep common browser favicon requests from producing unnecessary 404 errors."""
    return redirect(url_for("icon_svg"), code=302)


@app.route("/robots.txt")
def robots_txt():
    base = public_base()
    # These paths require authentication. Disallowing discovery is not access
    # control; the Flask routes continue to enforce authentication independently.
    rules = [
        "User-agent: *", "Allow: /", "Disallow: /manage-admin/",
        f"Disallow: {ADMIN_ROOT}", "Disallow: /partner/", "Disallow: /login",
        "Disallow: /join", "Disallow: /logout", f"Sitemap: {base}/sitemap.xml", "",
    ]
    return app.response_class("\n".join(rules), mimetype="text/plain")


@app.route("/sitemap.xml")
def sitemap_xml():
    from xml.sax.saxutils import escape
    base = public_base()
    # Public product pages, the nine dedicated search-intent pages, and real
    # property/place pages backed by current listings only.
    locs = [base + "/", base + "/places", base + "/about", base + "/company", base + "/how-to-use", base + "/contact"]
    for slug, info in SEO_CATEGORY_PAGES.items():
        category = info["category"]
        if category in {"all", "student_accommodation"} or category in visible_categories():
            locs.append(base + "/" + slug)
    rows = public_listings(limit=10000)
    listing_lastmod, listing_images_by_url = {}, {}
    backed_county_categories, backed_constituency_categories, backed_area_categories = set(), set(), set()
    for row in rows:
        detail_url = base + url_for("listing_detail", listing_id=row["id"])
        changed = (row["updated_at"] or row["posted_at"] or "")[:10]
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", changed):
            listing_lastmod[detail_url] = changed
        try:
            photos = listing_images(row)
        except Exception:
            photos = []
        image_urls = []
        for filename in photos:
            name = Path(str(filename)).name
            if name and Path(name).suffix.lower().lstrip(".") in ALLOWED_IMAGE_EXTENSIONS:
                image_urls.append(base + url_for("listing_media", filename=name))
        if image_urls:
            listing_images_by_url[detail_url] = image_urls[:12]
        if row["category"] in {info["category"] for info in SEO_CATEGORY_PAGES.values()}:
            cat_slug = next((slug for slug, info in SEO_CATEGORY_PAGES.items() if info["category"] == row["category"] and slug not in {"real-estate-kenya", "student-accommodation-kenya"}), None)
            county_name = (row["county"] or "").strip()
            con_name = (row["constituency"] or "").strip()
            if cat_slug and county_name in COUNTY_CONSTITUENCIES:
                backed_county_categories.add((cat_slug, county_name))
                if con_name in COUNTY_CONSTITUENCIES[county_name]:
                    backed_constituency_categories.add((cat_slug, county_name, con_name))
                    exact_area = (row["local_area"] or row["ward"] or "").strip()
                    if exact_area:
                        backed_area_categories.add((cat_slug, county_name, con_name, exact_area))
    for cat_slug, county_name in sorted(backed_county_categories):
        locs.append(base + "/property-search/" + cat_slug + "/" + slugify(county_name))
    for cat_slug, county_name, con_name in sorted(backed_constituency_categories):
        locs.append(base + "/property-search/" + cat_slug + "/" + slugify(county_name) + "/" + slugify(con_name))
    for cat_slug, county_name, con_name, exact_area in sorted(backed_area_categories):
        locs.append(base + "/property-search/" + cat_slug + "/" + slugify(county_name) + "/" + slugify(con_name) + "/" + slugify(exact_area))
    # Imported source adverts are eligible only after the same publication gate
    # used by public search and detail routes; pending records never enter the sitemap.
    source_rows = get_db().execute("SELECT * FROM source_listings WHERE active=1 AND fresh_until>?", (now_iso(),)).fetchall()
    for source_row in source_rows:
        if not is_source_listing_public(source_row):
            continue
        detail_url = base + url_for("source_listing_detail", item_id=source_row["id"])
        changed = (source_row["updated_at"] or source_row["source_checked_at"] or "")[:10]
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", changed):
            listing_lastmod[detail_url] = changed
        try:
            source_gallery = json.loads(source_row["gallery_images"] or "[]")
        except (TypeError, ValueError):
            source_gallery = []
        image_urls = []
        for photo in source_gallery if isinstance(source_gallery, list) else []:
            name = Path(str(photo.get("file") or "")).name if isinstance(photo, dict) else ""
            if name and Path(name).suffix.lower().lstrip(".") in ALLOWED_IMAGE_EXTENSIONS and (SOURCE_LISTING_UPLOAD_DIR / name).is_file():
                image_urls.append(base + url_for("source_listing_media", filename=name))
        if image_urls:
            listing_images_by_url[detail_url] = image_urls[:12]
        if source_row["county"] in COUNTY_CONSTITUENCIES:
            cat_slug = next((slug for slug, info in SEO_CATEGORY_PAGES.items()
                             if info["category"] == source_row["category"]
                             and slug not in {"real-estate-kenya", "student-accommodation-kenya"}), None)
            if cat_slug:
                # Imported adverts may support a county/category landing route,
                # but must not invent constituency or ward pages.
                locs.append(base + "/property-search/" + cat_slug + "/" + slugify(source_row["county"]))
        locs.append(detail_url)
    for url in listing_lastmod:
        locs.append(url)
    locs = list(dict.fromkeys(locs))
    xml_urls = []
    for loc in locs:
        lastmod = listing_lastmod.get(loc)
        extra = f"<lastmod>{escape(lastmod)}</lastmod>" if lastmod else ""
        image_xml = "".join("<image:image><image:loc>" + escape(image_url) + "</image:loc></image:image>" for image_url in listing_images_by_url.get(loc, []))
        xml_urls.append(f"<url><loc>{escape(loc)}</loc>{extra}{image_xml}</url>")
    xml = ('<?xml version="1.0" encoding="UTF-8"?>\n'
           '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" '
           'xmlns:image="http://www.google.com/schemas/sitemap-image/1.1">' + "".join(xml_urls) + "</urlset>")
    return app.response_class(xml, mimetype="application/xml")


@app.route("/llms.txt")
def llms_txt():
    base = public_base()
    body = [
        "# PataMahali",
        "PataMahali is a Kenyan property discovery and accommodation marketplace operated by Toror Technology & Innovations Ltd.",
        "Tagline: Find a place. Make it yours.",
        "",
        "## Operator",
        "- Company: Toror Technology & Innovations Ltd (also written Toror Technology and Innovations Ltd; Toror TRT).",
        f"- Company profile: {base}/company",
        "- Official company website: https://trorinovationstech.co.ke/",
        "",
        "## What people can search for",
        "- Residential rentals: houses, rooms, bedsitters, studios, flats, apartments, maisonettes, townhouses and affordable homes.",
        "- Short stays: Airbnb-style accommodation, BnBs, hotels, guest houses, lodges, furnished apartments, serviced stays and holiday homes.",
        "- Sales: houses, apartments, buildings, land, plots and farms.",
        "- Commercial: shops, stalls, offices, showrooms and business premises.",
        "- Industrial: warehouses, godowns, storage units, yards and factory space.",
        "- Student housing: hostels, campus accommodation, student rooms and shared housing.",
        "- Coverage: Kenyan counties, constituencies and supported towns, estates and neighbourhoods.",
        "",
        "## Main public pages",
        f"- Home: {base}/",
        *[f"- {info['label']}: {base}/{slug}" for slug, info in SEO_CATEGORY_PAGES.items()],
        f"- County directory: {base}/places",
        "",
        "## Search language",
        "Visitors may use English, Swahili, Sheng, spelling variants and local property terms, including: houses for rent, rooms to let, nyumba za kupanga, nyumba za kukodisha, keja, bedsitter, Airbnb, Aibnb, BnB, malazi, nyumba za wageni, houses for sale, nyumba za kuuza, land for sale, viwanja, shops for rent, ofisi za kupanga, warehouses, godowns, maghala and mabweni.",
        "References to third-party accommodation or booking brands are search-intent vocabulary only; PataMahali does not claim affiliation with those providers.",
        "",
        "## Listing trust and safety",
        "- Public partner listings require platform approval, payment status, partner verification, property checks and a current listing term.",
        "- Separately imported adverts and photographs remain private until the administrator confirms permission to reuse the advert and photos, current availability, advertiser authority and location accuracy.",
        "- A PataMahali checked label describes the stated platform checks; it is not a guarantee of title or legal ownership. Buyers and tenants should independently verify documents and payment recipients.",
        "- Illustrative photography is not an individual property listing. PataMahali does not invent property availability or prices.",
        "",
        "## Contact and policies",
        f"- Website: {base}/",
        f"- Contact: {base}/contact",
        f"- Privacy: {base}/privacy",
        f"- Terms: {base}/terms",
        "",
    ]
    return app.response_class("\n".join(body), mimetype="text/plain")


def record_site_error(status_code, error):
    """Keep a concise private record of failures without copying submitted form data."""
    try:
        key = session.get("user_id")
        detail = (str(error or "Request failed") or "Request failed")[:900]
        get_db().execute(
            "INSERT INTO site_errors(status_code,method,path,endpoint,details,user_id,user_agent,created_at,status) VALUES(?,?,?,?,?,?,?,?, 'open')",
            (int(status_code), request.method[:12], request.path[:500], (request.endpoint or "")[:160], detail, key, request.headers.get("User-Agent", "")[:240], now_iso())
        )
    except Exception as logging_error:
        print(f"Could not persist site error: {logging_error}")

@app.route("/manage-admin/errors")
@admin_required
def admin_errors():
    status = request.args.get("status", "open")
    if status not in {"open", "resolved", "all"}: status = "open"
    clauses, params = [], []
    if status != "all": clauses.append("status=?"); params.append(status)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    conn = get_db()
    errors = conn.execute("SELECT * FROM site_errors" + where + " ORDER BY CASE status WHEN 'open' THEN 0 ELSE 1 END, id DESC LIMIT 500", tuple(params)).fetchall()
    counts = {"open": conn.execute("SELECT COUNT(*) FROM site_errors WHERE status='open'").fetchone()[0], "all": conn.execute("SELECT COUNT(*) FROM site_errors").fetchone()[0]}
    return render_template("admin_errors.html", errors=errors, status=status, counts=counts)

@app.post("/manage-admin/errors/<int:error_id>/resolve")
@admin_required
def admin_error_resolve(error_id):
    get_db().execute("UPDATE site_errors SET status='resolved',resolved_at=? WHERE id=?", (now_iso(), error_id))
    audit("site_error_resolved", "site_error", error_id)
    flash("Error marked as reviewed. The record is retained for your audit history.", "success")
    return redirect(url_for("admin_errors", status=request.args.get("status", "open")))

@app.errorhandler(413)
def too_large(_error):
    record_site_error(413, _error)
    return render_template("error.html", code=413, message="That upload is too large. Please reduce the file size and try again."), 413


@app.errorhandler(403)
def forbidden(error):
    record_site_error(403, error)
    return render_template("error.html", code=403, message=getattr(error, "description", "You do not have access to this page.")), 403


@app.errorhandler(404)
def not_found(_error):
    record_site_error(404, _error)
    return render_template("error.html", code=404, message="We could not find that page or the listing is not publicly available."), 404


@app.errorhandler(400)
def bad_request(error):
    record_site_error(400, error)
    return render_template("error.html", code=400, message=getattr(error, "description", "Please refresh and try again.")), 400


@app.errorhandler(500)
def server_error(error):
    record_site_error(500, error)
    # Log detail for owner/developer, keep internal exception data out of visitor pages.
    print(f"Internal server error: {error}")
    return render_template("error.html", code=500, message="Something went wrong. Please try again."), 500


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")), debug=False)
