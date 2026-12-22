"""Kenyan property-search language normalisation for PataMahali.

This module translates common English, Swahili, Sheng and frequent spelling
variants into marketplace categories. It does not claim to understand every
Kenyan language or every possible spelling.
"""
from __future__ import annotations

import re
import unicodedata


def normalize_text(value: str) -> str:
    value = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode("ascii")
    value = value.casefold().replace("&", " and ")
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return re.sub(r"\s+", " ", value).strip()


# Phrases are sorted longest-first before matching so a specific intent wins
# over a shorter phrase contained inside it.
INTENT_PHRASES: dict[str, tuple[str, ...]] = {
    "student_accommodation": (
        "student accommodation", "student housing", "campus accommodation",
        "campus housing", "hostel rooms", "student rooms", "hostels",
        "mabweni", "dormitory", "dormitories",
    ),
    "short_stay": (
        "airbnb", "air bnb", "aibnb", "air bnb", "arbnb", "aribnb",
        "airbnd", "abnb", "bnb", "bed and breakfast", "short stay",
        "short stays", "short let", "short lets", "daily apartment",
        "daily apartments", "nightly rental", "nightly rentals",
        "holiday home", "holiday homes", "vacation rental", "vacation rentals",
        "furnished accommodation", "serviced apartment", "serviced apartments",
        "homestay", "homestays", "hotel", "hotels", "guest house",
        "guest houses", "guesthouse", "guesthouses", "lodge", "lodges",
        "motel", "motels", "resort", "resorts", "staycation", "staycations",
        "booking com", "booking", "agoda", "vrbo", "expedia", "hotels com",
        "trivago", "malazi", "hoteli", "nyumba za wageni",
        "nyumba za kulala wageni", "sehemu ya kukaa", "sehemu za kulala",
        "makazi ya muda", "nyumba za likizo", "kukaa kwa siku", "kukaa usiku",
    ),
    "land_sale": (
        "land for sale", "plot for sale", "plots for sale", "residential plot",
        "residential plots", "agricultural land", "farm for sale", "farms for sale",
        "commercial plot", "commercial plots", "land parcel", "land parcels",
        "acreage", "kiwanja", "viwanja", "shamba", "mashamba", "ardhi",
    ),
    "property_sale": (
        "house for sale", "houses for sale", "home for sale", "homes for sale",
        "apartment for sale", "apartments for sale", "property for sale",
        "real estate for sale", "buy a house", "buy property", "townhouse for sale",
        "townhouses for sale", "villa for sale", "villas for sale",
        "investment property", "nyumba za kuuza", "nyumba za kuuzwa",
        "nyumba ya kuuzwa", "nyumba za kununua", "kununua nyumba", "kuuza nyumba",
        "kuuza mali", "majengo ya kuuza",
    ),
    "commercial": (
        "shop for rent", "shops for rent", "office for rent", "offices for rent",
        "commercial property", "retail space", "business premises", "shop to let",
        "shops to let", "stall", "stalls", "showroom", "showrooms",
        "restaurant space", "duka", "maduka", "duka la kupanga", "kibanda",
        "vibanda", "biashara", "ofisi", "ofisi za kupanga", "nafasi za biashara",
    ),
    "industrial": (
        "warehouse", "warehouses", "godown", "godowns", "storage facility",
        "storage facilities", "industrial property", "industrial properties",
        "factory space", "logistics facility", "logistics facilities",
        "industrial yard", "industrial yards", "ghala", "maghala",
        "ghala la kupanga", "maghala ya kupanga",
    ),
    "residential": (
        "house for rent", "houses for rent", "home for rent", "homes for rent",
        "property to rent", "houses to let", "house to let", "rooms to let",
        "room to let", "flat for rent", "flats for rent", "apartment for rent",
        "apartments for rent", "bedsitter", "bedsitters", "single room",
        "single rooms", "studio", "studios", "furnished apartment",
        "furnished apartments", "maisonette", "maisonettes", "townhouse",
        "townhouses", "long term rental", "long term rentals", "monthly rental",
        "monthly rentals", "cheap house", "cheap houses", "affordable house",
        "affordable houses", "nyumba za kupanga", "nyumba ya kupanga",
        "nyumba za kukodisha", "nyumba za kukodi", "nyumba za kupangisha",
        "kukodisha nyumba", "kupangisha", "chumba cha kupanga",
        "vyumba vya kupanga", "vyumba vya kukodisha", "keja", "keja za kupanga",
        "house ya kupanga", "bedsitter ya kupanga", "nyumba za bei nafuu",
    ),
    "general": (
        "real estate listings", "property marketplace", "property portal",
        "property website", "property finder", "real estate", "realestate",
        "property", "properties", "housing in kenya", "homes in kenya",
        "property in kenya", "mali isiyohamishika", "nyumba na ardhi",
    ),
}

CATEGORY_FOR_INTENT = {
    "residential": "residential",
    "short_stay": "short_stay",
    "land_sale": "land_sale",
    "property_sale": "property_sale",
    "commercial": "commercial",
    "industrial": "industrial",
    "general": "all",
    # There is no dedicated hostel category in the existing DB. Student
    # accommodation searches span residential and short-stay records.
    "student_accommodation": "student_accommodation",
}


def _phrase_pattern(phrase: str) -> re.Pattern[str]:
    return re.compile(r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])")


_NORMALIZED_PHRASES = {
    intent: tuple(sorted({normalize_text(p) for p in phrases}, key=len, reverse=True))
    for intent, phrases in INTENT_PHRASES.items()
}


def interpret_search(query: str) -> dict:
    """Return intent, category and residual terms without guessing a location."""
    normalized = normalize_text(query)
    matches: list[tuple[int, str, str]] = []
    for intent, phrases in _NORMALIZED_PHRASES.items():
        for phrase in phrases:
            if _phrase_pattern(phrase).search(normalized):
                matches.append((len(phrase), intent, phrase))
    if not matches:
        return {"intent": "", "category": "", "cleaned_query": str(query or "").strip(), "matched_terms": []}

    # Specific intents outrank generic matches. Where two specific intents occur,
    # choose the longer phrase, preserving deterministic order for equal lengths.
    priority = {"student_accommodation": 7, "short_stay": 6, "land_sale": 5,
                "property_sale": 4, "commercial": 3, "industrial": 2,
                "residential": 1, "general": 0}
    matches.sort(key=lambda item: (priority[item[1]], item[0]), reverse=True)
    chosen_intent = matches[0][1]

    # Remove all phrases belonging to the chosen intent; remove country filler
    # words too, so e.g. "property in Kenya" becomes an unfiltered discovery query.
    cleaned = normalized
    for phrase in _NORMALIZED_PHRASES[chosen_intent]:
        cleaned = _phrase_pattern(phrase).sub(" ", cleaned)
    cleaned = re.sub(r"\b(?:in|across|around|near|kenya)\b", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return {
        "intent": chosen_intent,
        "category": CATEGORY_FOR_INTENT[chosen_intent],
        "cleaned_query": cleaned,
        "matched_terms": list(dict.fromkeys(item[2] for item in matches if item[1] == chosen_intent)),
    }


# A small deterministic acceptance set, deliberately including common misspellings
# and locally used phrases. This is not a claim of exhaustive Kenyan-language coverage.
SEARCH_EXAMPLES = (
    ("houses for rent", "residential"), ("house to let", "residential"),
    ("rooms to let", "residential"), ("bedsitters", "residential"),
    ("single rooms", "residential"), ("studio apartments", "residential"),
    ("nyumba za kupanga", "residential"), ("nyumba ya kupanga", "residential"),
    ("nyumba za kukodisha", "residential"), ("nyumba za kukodi", "residential"),
    ("nyumba za kupangisha", "residential"), ("kukodisha nyumba", "residential"),
    ("kupangisha", "residential"), ("chumba cha kupanga", "residential"),
    ("vyumba vya kupanga", "residential"), ("vyumba vya kukodisha", "residential"),
    ("keja", "residential"), ("keja za kupanga", "residential"),
    ("house ya kupanga", "residential"), ("bedsitter ya kupanga", "residential"),
    ("nyumba za bei nafuu", "residential"), ("cheap houses", "residential"),
    ("affordable houses", "residential"), ("Airbnb", "short_stay"),
    ("Air BnB", "short_stay"), ("Aibnb", "short_stay"),
    ("ArbNB", "short_stay"), ("Aribnb", "short_stay"),
    ("ABNB", "short_stay"), ("BnB", "short_stay"), ("bed and breakfast", "short_stay"),
    ("short stays", "short_stay"), ("short lets", "short_stay"),
    ("daily apartments", "short_stay"), ("nightly rentals", "short_stay"),
    ("holiday homes", "short_stay"), ("vacation rentals", "short_stay"),
    ("furnished accommodation", "short_stay"), ("serviced apartments", "short_stay"),
    ("homestays", "short_stay"), ("hotels", "short_stay"),
    ("guest houses", "short_stay"), ("lodges", "short_stay"),
    ("booking.com", "short_stay"), ("Agoda", "short_stay"),
    ("Expedia", "short_stay"), ("Hotels.com", "short_stay"),
    ("Trivago", "short_stay"), ("malazi", "short_stay"), ("nyumba za wageni", "short_stay"),
    ("houses for sale", "property_sale"), ("property for sale", "property_sale"),
    ("kununua nyumba", "property_sale"), ("land for sale", "land_sale"),
    ("viwanja", "land_sale"), ("shops for rent", "commercial"),
    ("ofisi za kupanga", "commercial"), ("warehouses", "industrial"),
    ("maghala ya kupanga", "industrial"), ("student accommodation", "student_accommodation"),
    ("hostel rooms", "student_accommodation"), ("mabweni", "student_accommodation"),
    ("real estate", "general"), ("mali isiyohamishika", "general"),
)
