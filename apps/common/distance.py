"""Shared hyperlocal Haversine distance and urban road-factor ETA helpers."""

from __future__ import annotations

import math
from typing import Any, Dict, Optional, Tuple

ROAD_ROUTING_MULTIPLIER = 1.32
BASE_PREP_MINS = 10
AVG_RIDER_SPEED_KMH = 22.0
ETA_WINDOW_SPREAD_MINS = 8


def calculate_haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Compute straight-line great-circle distance in km between two lat/lng points."""
    r = 6371.0
    d_lat = math.radians(lat2 - lat1)
    d_lng = math.radians(lng2 - lng1)
    a = (
        math.sin(d_lat / 2) ** 2
        + math.cos(math.radians(lat1))
        * math.cos(math.radians(lat2))
        * math.sin(d_lng / 2) ** 2
    )
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return r * c


def compute_road_distance_and_eta(
    cust_lat: Optional[float],
    cust_lng: Optional[float],
    store_lat: Optional[float],
    store_lng: Optional[float],
) -> Optional[Dict[str, Any]]:
    """Compute road-adjusted distance (km) and delivery ETA (mins) from customer & store coords."""
    if cust_lat is None or cust_lng is None or store_lat is None or store_lng is None:
        return None
    raw_km = calculate_haversine_km(float(cust_lat), float(cust_lng), float(store_lat), float(store_lng))
    road_km_exact = raw_km * ROAD_ROUTING_MULTIPLIER
    transit_mins = math.ceil((road_km_exact / AVG_RIDER_SPEED_KMH) * 60)
    min_mins = max(12, BASE_PREP_MINS + transit_mins)
    max_mins = min_mins + ETA_WINDOW_SPREAD_MINS
    return {
        'raw_km': round(raw_km, 2),
        'distance_km': round(road_km_exact, 2),
        'estimated_minutes': min_mins,
        'max_eta_minutes': max_mins,
        'delivery_time': f"{min_mins}\u2013{max_mins} mins",
    }


def order_queryset_by_coords(queryset, coord_rows, cust_lat: Optional[float], cust_lng: Optional[float]):
    """Sort a Django QuerySet nearest-first using `(pk, lat, lng)` tuples while preserving QuerySet semantics."""
    if cust_lat is None or cust_lng is None:
        return queryset
    from django.db.models import Case, When, IntegerField

    best_dist_by_pk = {}
    for pk, st_lat, st_lng in coord_rows:
        info = compute_road_distance_and_eta(cust_lat, cust_lng, st_lat, st_lng)
        dist = info['distance_km'] if info is not None else 999999.0
        prev = best_dist_by_pk.get(pk)
        if prev is None or dist < prev:
            best_dist_by_pk[pk] = dist

    if not best_dist_by_pk:
        return queryset

    ordered_pks = [pk for pk, _ in sorted(best_dist_by_pk.items(), key=lambda item: item[1])]
    preserved = Case(
        *[When(pk=pk, then=pos) for pos, pk in enumerate(ordered_pks)],
        default=len(ordered_pks),
        output_field=IntegerField(),
    )
    return queryset.order_by(preserved)


def parse_request_coords(request) -> Tuple[Optional[float], Optional[float]]:
    """Extract numeric (lat, lng) from DRF/Django request query params if both valid."""
    if not request or not hasattr(request, 'query_params'):
        return None, None
    raw_lat = request.query_params.get('lat')
    raw_lng = request.query_params.get('lng')
    if raw_lat in (None, '') or raw_lng in (None, ''):
        return None, None
    try:
        lat = float(raw_lat)
        lng = float(raw_lng)
        if not (math.isfinite(lat) and math.isfinite(lng)):
            return None, None
        return lat, lng
    except (TypeError, ValueError):
        return None, None
