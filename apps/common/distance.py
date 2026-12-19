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
    a = max(0.0, min(1.0, a))
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
    return r * c


def _safe_coord_float(val: Any, min_bound: float, max_bound: float) -> Optional[float]:
    if val is None or val == '':
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num) or num < min_bound or num > max_bound:
        return None
    return num


def compute_road_distance_and_eta(
    cust_lat: Optional[float],
    cust_lng: Optional[float],
    store_lat: Optional[float],
    store_lng: Optional[float],
) -> Optional[Dict[str, Any]]:
    """Compute road-adjusted distance (km) and delivery ETA (mins) from customer & store coords."""
    c_lat = _safe_coord_float(cust_lat, -90.0, 90.0)
    c_lng = _safe_coord_float(cust_lng, -180.0, 180.0)
    s_lat = _safe_coord_float(store_lat, -90.0, 90.0)
    s_lng = _safe_coord_float(store_lng, -180.0, 180.0)
    if c_lat is None or c_lng is None or s_lat is None or s_lng is None:
        return None
    raw_km = calculate_haversine_km(c_lat, c_lng, s_lat, s_lng)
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
    if not request:
        return None, None
    params = getattr(request, 'query_params', None)
    if params is None:
        params = getattr(request, 'GET', None)
    if not params:
        return None, None
    lat = _safe_coord_float(params.get('lat'), -90.0, 90.0)
    lng = _safe_coord_float(params.get('lng'), -180.0, 180.0)
    if lat is None or lng is None:
        return None, None
    return lat, lng
