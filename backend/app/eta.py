"""Deterministic delivery ETA estimate.

eta_minutes = max(prep minutes in the cart) + travel minutes
travel minutes = ceil(distance_km * ROAD_FACTOR / SPEED_KMH * 60)

Assumptions (documented in ARCHITECTURE.md):
- Road distance is 1.3 times the straight-line distance.
- Average rider speed is 20 km/h.
- If the user has no saved address, a default distance is assumed.
- If the saved address is more than MAX_DELIVERY_KM from the restaurant, its
  coordinates are treated as unreliable and the default distance is used.
This is an estimate, never a delivery guarantee.
"""
from __future__ import annotations

import math

ROAD_FACTOR = 1.3
SPEED_KMH = 20.0
DEFAULT_DISTANCE_KM = 3.0
MAX_DELIVERY_KM = 30.0
EARTH_RADIUS_KM = 6371.0088


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = p2 - p1
    dlmb = math.radians(lng2 - lng1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlmb / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(a))


def travel_minutes(distance_km: float) -> int:
    if distance_km < 0:
        raise ValueError("distance must not be negative")
    return math.ceil(distance_km * ROAD_FACTOR / SPEED_KMH * 60)


def eta_minutes(prep_minutes: int, distance_km: float | None) -> int:
    if prep_minutes < 0:
        raise ValueError("prep minutes must not be negative")
    if distance_km is None or distance_km > MAX_DELIVERY_KM:
        distance = DEFAULT_DISTANCE_KM
    else:
        distance = distance_km
    return prep_minutes + travel_minutes(distance)


def eta_for_cart(prep_minutes_list: list[int], distance_km: float | None) -> int:
    """A cart is ready when its slowest dish is ready."""
    if not prep_minutes_list:
        raise ValueError("cart has no dishes")
    return eta_minutes(max(prep_minutes_list), distance_km)