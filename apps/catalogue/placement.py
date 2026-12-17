"""Shared helpers for storefront section placement flags and Hot Deals discount validation."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple


CANONICAL_SECTION_TO_FLAG = {
    'nearby': 'show_in_nearby',
    'trending': 'is_trending',
    'new_arrivals': 'is_new_arrival',
    'fresh_arrivals': 'is_new_arrival',
    'hot_deals': 'is_hot_deal',
    'top_deals': 'is_hot_deal',
}


def parse_bool_flag(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    return str(val).strip().lower() in {'true', '1', 'yes', 'on'}


def build_sections_from_flags(
    *,
    show_in_nearby: bool,
    is_trending: bool,
    is_new_arrival: bool,
    is_hot_deal: bool,
    extra_sections: Optional[List[str]] = None,
) -> List[str]:
    """Build normalized section list containing both canonical keys and legacy aliases."""
    out: List[str] = []
    if show_in_nearby:
        out.append('nearby')
    if is_trending:
        out.extend(['trending', 'best_sellers'])
    if is_new_arrival:
        out.extend(['new_arrivals', 'fresh_arrivals'])
    if is_hot_deal:
        out.extend(['hot_deals', 'top_deals'])
    for item in (extra_sections or []):
        s = str(item or '').strip()
        if s and s not in out and s not in {'nearby', 'trending', 'best_sellers', 'new_arrivals', 'fresh_arrivals', 'hot_deals', 'top_deals'}:
            out.append(s)
    return out


def extract_canonical_sections(product) -> List[str]:
    """Return canonical UI keys enabled for a product."""
    keys: List[str] = []
    if getattr(product, 'show_in_nearby', True):
        keys.append('nearby')
    if getattr(product, 'is_trending', False):
        keys.append('trending')
    if getattr(product, 'is_new_arrival', True):
        keys.append('new_arrivals')
    if getattr(product, 'is_hot_deal', False):
        keys.append('hot_deals')
    return keys


def resolve_placement_flags(
    data: Dict[str, Any],
    *,
    instance=None,
) -> Dict[str, Any]:
    """
    Resolve explicit boolean placement flags and/or storefront_sections/sections list
    without mutating unspecified defaults on create or existing flags on partial update.
    """
    is_create = instance is None
    result: Dict[str, Any] = {
        'show_in_nearby': True if is_create else bool(getattr(instance, 'show_in_nearby', True)),
        'is_trending': False if is_create else bool(getattr(instance, 'is_trending', False)),
        'is_new_arrival': True if is_create else bool(getattr(instance, 'is_new_arrival', True)),
        'is_hot_deal': False if is_create else bool(getattr(instance, 'is_hot_deal', False)),
    }

    sections_input = data.get('storefront_sections')
    if sections_input is None:
        sections_input = data.get('sections')

    if isinstance(sections_input, str):
        import json
        try:
            sections_input = json.loads(sections_input)
        except (ValueError, TypeError):
            sections_input = [s.strip() for s in sections_input.split(',') if s.strip()]

    has_sections_list = isinstance(sections_input, list) and (
        'storefront_sections' in data or 'sections' in data
    )
    if has_sections_list:
        normalized_set = {str(s).strip().lower() for s in sections_input if s}
        # Only override all 4 booleans from sections list if storefront_sections was sent
        # OR explicit non-empty sections were provided without individual boolean flags.
        if 'storefront_sections' in data or any(k in normalized_set for k in CANONICAL_SECTION_TO_FLAG):
            result['show_in_nearby'] = 'nearby' in normalized_set
            result['is_trending'] = ('trending' in normalized_set) or ('best_sellers' in normalized_set)
            result['is_new_arrival'] = ('new_arrivals' in normalized_set) or ('fresh_arrivals' in normalized_set)
            result['is_hot_deal'] = ('hot_deals' in normalized_set) or ('top_deals' in normalized_set)

    # Explicit boolean fields take highest precedence
    for field_name in ('show_in_nearby', 'is_trending', 'is_new_arrival', 'is_hot_deal'):
        if field_name in data and data[field_name] is not None and data[field_name] != '':
            result[field_name] = parse_bool_flag(data[field_name])

    extra = [str(s) for s in sections_input] if isinstance(sections_input, list) else list(getattr(instance, 'sections', []) or [])
    result['sections'] = build_sections_from_flags(
        show_in_nearby=result['show_in_nearby'],
        is_trending=result['is_trending'],
        is_new_arrival=result['is_new_arrival'],
        is_hot_deal=result['is_hot_deal'],
        extra_sections=extra,
    )
    result['is_featured'] = bool(result['is_trending'] or result['is_hot_deal'] or (getattr(instance, 'is_featured', False) if instance else False))
    return result


def has_valid_hot_deal_discount(
    *,
    selling_price: Optional[Decimal] = None,
    regular_price: Optional[Decimal] = None,
    variants: Optional[List[Dict[str, Any]]] = None,
    instance=None,
) -> Tuple[bool, str]:
    """Ensure Hot Deals items have a genuine discounted/selling price < regular price."""
    if selling_price is not None and regular_price is not None:
        if selling_price > 0 and regular_price > selling_price:
            return True, ''
        return False, 'Hot Deals items require a sale/discounted price lower than the regular price.'

    if variants:
        for v in variants:
            try:
                sp = Decimal(str(v.get('selling_price', v.get('price', 0)) or 0))
                rp = Decimal(str(v.get('regular_price', v.get('original_price', sp)) or 0))
                if sp > 0 and rp > sp:
                    return True, ''
            except Exception:
                continue
        return False, 'Hot Deals items require at least one variant with selling price lower than regular price.'

    if instance is not None:
        active_vars = [v for v in instance.variants.all() if getattr(v, 'is_active', True)]
        if any(v.regular_price and v.selling_price and v.regular_price > v.selling_price for v in active_vars):
            return True, ''

    return False, 'Hot Deals items require a sale/discounted price lower than the regular price.'
