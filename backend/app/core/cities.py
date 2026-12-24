"""Dataset city names, aliases, and centroid coordinates for default addresses."""

from __future__ import annotations

# Centroids computed from the 20 restaurants per city in dataset/restaurants.json.
CITY_CENTROIDS: dict[str, tuple[float, float]] = {
    "Bengaluru": (12.96801, 77.58710),
    "Chennai": (13.06893, 80.27467),
    "Delhi": (28.62248, 77.21457),
    "Hyderabad": (17.38923, 78.48036),
    "Mumbai": (19.05897, 72.87822),
    "Pune": (18.51159, 73.87447),
}

CITY_ALIASES: dict[str, str] = {
    "bengaluru": "Bengaluru",
    "bangalore": "Bengaluru",
    "chennai": "Chennai",
    "madras": "Chennai",
    "delhi": "Delhi",
    "new delhi": "Delhi",
    "hyderabad": "Hyderabad",
    "mumbai": "Mumbai",
    "bombay": "Mumbai",
    "pune": "Pune",
}


def normalize_city(city: str) -> str:
    """Normalize common city aliases and casing while preserving custom names."""
    cleaned = " ".join(city.strip().split())
    if not cleaned:
        raise ValueError("City cannot be empty.")
    return CITY_ALIASES.get(cleaned.lower(), cleaned)


def get_city_centroid(city: str) -> tuple[float, float]:
    """Return representative (lat, lng) for a city (defaults to Bengaluru centroid)."""
    normalized = normalize_city(city)
    return CITY_CENTROIDS.get(normalized, CITY_CENTROIDS["Bengaluru"])
