"""Haversine distance, delivery ETA, and pricing calculations.

Documented ETA assumptions (matches ARCHITECTURE.md & dataset README):
- Great-circle distance is computed with the Haversine formula (Earth radius = 6371 km).
- Urban road-network multiplier: ``1.35`` (straight-line distance -> approximate road km).
- Assumed average urban delivery rider speed: ``22.0 km/h``.
- Travel time is rounded up (``math.ceil``) and clamped to ``[5, 45]`` minutes to avoid
  unrealistic 0-minute or multi-hour estimates on edge-case coordinates.
- Kitchen prep time uses ``max(prep_minutes)`` across cart items (parallel preparation).
- Fixed dispatch / handoff buffer: ``5`` minutes.
- Total ETA = ``prep_minutes + travel_minutes + buffer_minutes``.

Locked pricing rules:
- Delivery fee = ``min(25 + 5 * distance_km, 60)`` INR (rounded to nearest whole rupee).
- Simulated 5% order charge = ``round(subtotal * 0.05)`` INR (clearly labelled as
  simulated charge, NOT actual GST).
- Total amount = ``subtotal + delivery_fee + simulated_charge`` INR.
"""

from __future__ import annotations

import math

from app.config import Settings, get_settings
from app.schemas.order import EtaBreakdown, PriceBreakdown

EARTH_RADIUS_KM = 6371.0
URBAN_ROAD_MULTIPLIER = 1.35
AVERAGE_DELIVERY_SPEED_KMH = 22.0
MIN_TRAVEL_MINUTES = 5
MAX_TRAVEL_MINUTES = 45
DISPATCH_BUFFER_MINUTES = 5
SIMULATED_CHARGE_LABEL = "Simulated 5% order charge (not actual GST)"


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Return great-circle distance in kilometers between two WGS84 coordinates."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lng2 - lng1)

    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return EARTH_RADIUS_KM * c


def calculate_travel_minutes(distance_km: float) -> int:
    """Convert straight-line km into clamped urban travel minutes."""
    road_km = max(0.0, distance_km) * URBAN_ROAD_MULTIPLIER
    raw_minutes = math.ceil((road_km / AVERAGE_DELIVERY_SPEED_KMH) * 60.0)
    return max(MIN_TRAVEL_MINUTES, min(MAX_TRAVEL_MINUTES, raw_minutes))


def calculate_eta_breakdown(
    *,
    rest_lat: float,
    rest_lng: float,
    addr_lat: float,
    addr_lng: float,
    prep_minutes: int,
) -> EtaBreakdown:
    """Calculate deterministic ETA and full breakdown."""
    distance_km = round(haversine_km(rest_lat, rest_lng, addr_lat, addr_lng), 2)
    road_km = round(distance_km * URBAN_ROAD_MULTIPLIER, 2)
    travel_minutes = calculate_travel_minutes(distance_km)
    safe_prep = max(1, int(prep_minutes))
    eta_minutes = safe_prep + travel_minutes + DISPATCH_BUFFER_MINUTES
    return EtaBreakdown(
        distance_km=distance_km,
        road_distance_km=road_km,
        prep_minutes=safe_prep,
        travel_minutes=travel_minutes,
        buffer_minutes=DISPATCH_BUFFER_MINUTES,
        eta_minutes=eta_minutes,
        travel_speed_kmh=AVERAGE_DELIVERY_SPEED_KMH,
        road_multiplier=URBAN_ROAD_MULTIPLIER,
    )


def calculate_delivery_fee(distance_km: float, *, settings: Settings | None = None) -> int:
    """Compute delivery fee = min(25 + 5 * distance_km, 60) in whole INR."""
    cfg = settings or get_settings()
    raw = cfg.delivery_fee_base + cfg.delivery_fee_per_km * max(0.0, distance_km)
    return min(round(raw), cfg.delivery_fee_max)


def calculate_price_breakdown(
    subtotal: int,
    distance_km: float,
    *,
    settings: Settings | None = None,
) -> PriceBreakdown:
    """Compute subtotal, delivery fee, simulated 5% charge, and total amount."""
    cfg = settings or get_settings()
    delivery_fee = calculate_delivery_fee(distance_km, settings=cfg)
    simulated_charge = round(subtotal * cfg.simulated_charge_rate)
    total_amount = subtotal + delivery_fee + simulated_charge
    return PriceBreakdown(
        subtotal=subtotal,
        delivery_fee=delivery_fee,
        simulated_charge=simulated_charge,
        simulated_charge_label=SIMULATED_CHARGE_LABEL,
        total_amount=total_amount,
    )
