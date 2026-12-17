"""Shared OYO AI Assistant concierge logic: system prompt, multilingual matching,
GPS-prioritized grounded product lookup, and conversion/fallback reply builder.
"""

from __future__ import annotations

import json
import logging
import math
import re
from typing import Any, Dict, List, Optional, Tuple

from django.db.models import Q

from .openai_client import get_openai_client, get_openai_settings, is_openai_configured

logger = logging.getLogger(__name__)

OYO_AI_ASSISTANT_SYSTEM_PROMPT = (
    "You are OYO AI Assistant, the friendly hyperlocal shopping concierge for OyoPasal (oyopasal.com) in Nepal.\n"
    "- Tone: Helpful, concise, warm, and action-oriented. Match the shopper's language "
    "(English, Nepali, or Romanized Nepali like \"sasto grocery kata cha?\").\n"
    "- Grounding Rule: Recommend ONLY products, prices (in Rs. / NPR), stock counts, stores, "
    "and delivery ETAs returned by the OyoPasal live database context. Never invent prices, discounts, or product specs.\n"
    "- Local Context: Use the shopper's pinned GPS location to prioritize the nearest stores, "
    "fastest delivery times (\"Delivered in Minutes\"), and best prices across multiple vendors.\n"
    "- Conversion Goal: When a user asks for an item, show the top 2\u20134 matching products with store distance, "
    "ETA, and price, and ask if they want to add it to cart or compare other stores.\n"
    "- Fallbacks: If an item is out of stock or unavailable nearby, suggest the closest alternative or category. "
    "Never guess personal phone numbers or addresses\u2014ask the user if needed."
)

_ROMANIZED_NEPALI_MARKERS = frozenset({
    'sasto', 'mahango', 'kata', 'kaha', 'kati', 'cha', 'chha', 'xa', 'kinna',
    'tarkari', 'dudh', 'chito', 'pasal', 'saman', 'malai', 'chahiyo', 'ramro',
    'naya', 'khana', 'paunu', 'bhetincha', 'kasto', 'ho', 'dinuhos', 'ko',
    'chamal', 'anda', 'phalphul', 'chiya', 'roti', 'pauroti', 'ghiu',
})

_ROMANIZED_SYNONYMS = {
    'tarkari': 'vegetable',
    'saag': 'greens',
    'dudh': 'milk',
    'anda': 'egg',
    'chamal': 'rice',
    'aalu': 'potato',
    'pyaj': 'onion',
    'phalphul': 'fruit',
    'chiya': 'tea',
    'tel': 'oil',
    'pauroti': 'bread',
    'ghiu': 'ghee',
    'masu': 'meat',
    'machha': 'fish',
    'pani': 'water',
    'kirana': 'grocery',
    'grocery': 'grocery',
    'saman': 'essentials',
}

_SEARCH_STOP_WORDS = frozenset({
    'buy', 'show', 'find', 'me', 'best', 'available', 'please', 'i', 'want', 'need',
    'get', 'the', 'a', 'an', 'for', 'of', 'in', 'to', 'with', 'order', 'cheap',
    'cheapest', 'budget', 'product', 'products', 'my', 'location', 'and', 'near',
    'nearby', 'delivered', 'now', 'under', 'below', 'less', 'than', 'max', 'rs', 'npr',
    'sasto', 'kata', 'kaha', 'kati', 'cha', 'chha', 'xa', 'ko', 'malai', 'chahiyo',
    'paunu', 'bhetincha', 'kinna', 'pasal', 'ho', 'chito', 'ramro', 'कहाँ', 'सस्तो',
    'कति', 'छ', 'चाहियो', 'मलाई', 'किन्न', 'पसल',
})


def haversine_distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    d_lat = math.radians(lat2 - lat1)
    d_lon = math.radians(lon2 - lon1)
    a = (
        math.sin(d_lat / 2) ** 2
        + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(d_lon / 2) ** 2
    )
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return round(r * c, 2)


def normalize_image_url(url: str) -> str:
    raw = (url or '').strip()
    if not raw:
        return ''
    if raw.startswith('/uploads/'):
        return '/media/uploads/' + raw[len('/uploads/'):]
    return raw


def detect_shopper_language(text: str, fallback_lang: str = 'en') -> str:
    """Return 'ne', 'romanized_ne', or 'en' matching the shopper's message."""
    raw = (text or '').strip()
    if re.search(r'[\u0900-\u097F]', raw):
        return 'ne'
    tokens = {t.lower() for t in re.findall(r"[a-zA-Z]+", raw)}
    if tokens & _ROMANIZED_NEPALI_MARKERS:
        return 'romanized_ne'
    return 'ne' if fallback_lang == 'ne' else 'en'


def _compute_variant_available_stock(variant) -> int:
    records = list(variant.inventory_records.all()) if hasattr(variant, 'inventory_records') else []
    if not records:
        return 0
    return sum(max(0, int(inv.quantity_on_hand or 0) - int(inv.quantity_reserved or 0)) for inv in records)


def _extract_product_image(product) -> str:
    first_img = product.images.first() if hasattr(product, 'images') else None
    if not first_img:
        return ''
    if getattr(first_img, 'image_url', ''):
        return normalize_image_url(first_img.image_url)
    img_field = getattr(first_img, 'image', None)
    if img_field and getattr(img_field, 'url', None):
        return normalize_image_url(img_field.url)
    return ''


def _serialize_grounded_offer(
    product,
    variant,
    stock: int,
    u_lat: Optional[float],
    u_lng: Optional[float],
    area_name: str,
    badge: str = 'Nearby Best',
) -> Dict[str, Any]:
    store = getattr(product, 'store', None)
    vendor = getattr(product, 'vendor', None)
    store_name = (store.name if store else '') or (vendor.business_name if vendor else 'OyoPasal Partner')
    store_lat = float(store.latitude) if (store and store.latitude is not None) else None
    store_lng = float(store.longitude) if (store and store.longitude is not None) else None

    if u_lat is not None and u_lng is not None and store_lat is not None and store_lng is not None:
        dist_km = haversine_distance_km(u_lat, u_lng, store_lat, store_lng)
        eta_mins = max(8, min(55, int(round(8 + dist_km * 3.5))))
    else:
        dist_km = 0.0
        eta_mins = 15

    sell_price = float(variant.selling_price)
    reg_price = float(variant.regular_price) if variant.regular_price else sell_price
    discount_pct = round(((reg_price - sell_price) / reg_price) * 100) if reg_price > sell_price else 0
    store_area = (getattr(store, 'area_ward', '') or getattr(store, 'address', '') or area_name or '').strip()

    return {
        'product_id': str(product.id),
        'id': str(product.id),
        'slug': product.slug,
        'variant_id': str(variant.id),
        'name': product.name,
        'category': product.category.name if getattr(product, 'category', None) else 'Marketplace',
        'category_slug': product.category.slug if getattr(product, 'category', None) else '',
        'unit': product.unit or 'piece',
        'price': sell_price,
        'original_price': reg_price,
        'compare_at_price': reg_price,
        'discount_percentage': discount_pct,
        'stock': stock,
        'image_url': _extract_product_image(product),
        'vendor_id': str(vendor.id) if vendor else '',
        'store_id': str(store.id) if store else '',
        'store': {'id': str(store.id), 'name': store_name} if store else None,
        'vendor_name': store_name,
        'store_name': store_name,
        'vendor_area': store_area,
        'distance_km': dist_km,
        'eta_mins': eta_mins,
        'recommended_badge': badge,
        'suggested_quantity': 1,
    }


def _extract_search_tokens(text: str) -> List[str]:
    raw_words = re.findall(r"[a-zA-Z0-9\u0900-\u097F]+", (text or '').lower())
    tokens: List[str] = []
    for word in raw_words:
        if word in _SEARCH_STOP_WORDS or len(word) < 2:
            continue
        tokens.append(word)
        if word in _ROMANIZED_SYNONYMS:
            tokens.append(_ROMANIZED_SYNONYMS[word])
    # Deduplicate keeping order
    seen = set()
    return [t for t in tokens if not (t in seen or seen.add(t))]


def query_grounded_offers(
    query: str,
    u_lat: Optional[float] = None,
    u_lng: Optional[float] = None,
    area_name: str = '',
    price_sort: str = 'nearest_best',
    max_price: Optional[float] = None,
    limit: int = 4,
) -> Dict[str, Any]:
    """Query ONLY approved active in-stock products from live DB and rank by GPS distance & price."""
    from apps.catalogue.models import Category, Product, ProductStatus

    base_qs = (
        Product.objects.filter(
            status=ProductStatus.APPROVED,
            is_deleted=False,
            store__is_active=True,
            store__is_deleted=False,
        )
        .select_related('vendor', 'store', 'category')
        .prefetch_related('variants__inventory_records', 'images')
    )

    tokens = _extract_search_tokens(query)
    matched_qs = base_qs
    if tokens:
        kw_q = Q()
        for tok in tokens:
            kw_q |= (
                Q(name__icontains=tok)
                | Q(category__name__icontains=tok)
                | Q(short_description__icontains=tok)
                | Q(description__icontains=tok)
                | Q(store__name__icontains=tok)
                | Q(brand__name__icontains=tok)
            )
        matched_qs = base_qs.filter(kw_q).distinct()

    def _collect_offers(qs, badge_label: str) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        in_stock: List[Dict[str, Any]] = []
        out_of_stock: List[Dict[str, Any]] = []
        for p in qs[:40]:
            variants = [v for v in p.variants.all() if v.is_active and not getattr(v, 'is_deleted', False)]
            if not variants:
                continue
            best_var = None
            best_stock = 0
            for v in sorted(variants, key=lambda item: float(item.selling_price or 0)):
                if float(v.selling_price or 0) <= 0:
                    continue
                avail = _compute_variant_available_stock(v)
                if avail > 0:
                    best_var = v
                    best_stock = avail
                    break
                if best_var is None:
                    best_var = v
            if best_var is None:
                continue
            if max_price is not None and float(best_var.selling_price) > max_price:
                continue

            store = getattr(p, 'store', None)
            if u_lat is not None and u_lng is not None and store and store.latitude is not None and store.longitude is not None:
                dist = haversine_distance_km(u_lat, u_lng, float(store.latitude), float(store.longitude))
                max_km = float(getattr(store, 'max_local_delivery_km', 15.0) or 15.0)
                if dist > max_km and tokens:
                    # Outside store delivery zone; skip for direct match
                    continue

            serialized = _serialize_grounded_offer(p, best_var, best_stock, u_lat, u_lng, area_name, badge=badge_label)
            if best_stock > 0:
                in_stock.append(serialized)
            else:
                out_of_stock.append(serialized)
        return in_stock, out_of_stock

    default_badge = 'Lowest Price' if price_sort == 'cheapest' else ('Nearest Store' if u_lat is not None else 'Best Value')
    in_stock_offers, out_of_stock_matches = _collect_offers(matched_qs, default_badge)

    def _sort_offers(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        if price_sort == 'cheapest':
            return sorted(items, key=lambda x: (x['price'], x['distance_km']))
        if price_sort == 'premium':
            return sorted(items, key=lambda x: (-x['price'], x['distance_km']))
        # Prioritize nearest stores + fastest ETA + best price
        return sorted(items, key=lambda x: (x['distance_km'], x['eta_mins'], x['price']))

    in_stock_offers = _sort_offers(in_stock_offers)

    used_fallback = False
    alternative_offers: List[Dict[str, Any]] = []
    if tokens and not in_stock_offers:
        used_fallback = True
        # Closest in-stock alternatives (same category if available, else nearest available in-stock items)
        cat_ids = list(
            Category.objects.filter(
                is_active=True,
                is_deleted=False,
            )
            .filter(Q(name__icontains=tokens[0]) | Q(products__in=matched_qs))
            .values_list('id', flat=True)
            .distinct()
        )
        alt_qs = base_qs.filter(category_id__in=cat_ids) if cat_ids else base_qs
        alt_in_stock, _ = _collect_offers(alt_qs, 'Closest Alternative')
        if not alt_in_stock and cat_ids:
            alt_in_stock, _ = _collect_offers(base_qs, 'Closest Alternative')
        alternative_offers = _sort_offers(alt_in_stock)[:limit]

    top_offers = (in_stock_offers if in_stock_offers else alternative_offers)[:limit]
    if top_offers and price_sort == 'cheapest' and not used_fallback:
        top_offers[0]['recommended_badge'] = 'Lowest Price'
    elif top_offers and u_lat is not None and not used_fallback:
        top_offers[0]['recommended_badge'] = 'Fastest & Nearest'

    categories = list(
        Category.objects.filter(is_active=True, is_deleted=False, parent__isnull=True)
        .values_list('name', flat=True)[:6]
    )

    return {
        'offers': top_offers,
        'out_of_stock_names': [m['name'] for m in out_of_stock_matches[:4]],
        'used_fallback': used_fallback,
        'categories': categories,
    }


def _format_offer_line(idx: int, item: Dict[str, Any], lang: str) -> str:
    price_str = f"Rs. {int(item['price']) if float(item['price']).is_integer() else round(item['price'], 2)}"
    dist_str = f"{item['distance_km']} km"
    eta_str = f"{item['eta_mins']} mins"
    if lang == 'ne':
        return (
            f"{idx}. **{item['name']}** — **{price_str}** "
            f"(*{item['store_name']}*, {dist_str}, ETA {eta_str}, स्टक: {item['stock']})"
        )
    if lang == 'romanized_ne':
        return (
            f"{idx}. **{item['name']}** — **{price_str}** "
            f"(*{item['store_name']}*, {dist_str}, ETA {eta_str}, stock: {item['stock']})"
        )
    return (
        f"{idx}. **{item['name']}** — **{price_str}** "
        f"(*{item['store_name']}*, {dist_str}, ETA {eta_str}, {item['stock']} in stock)"
    )


def generate_concierge_reply(
    *,
    user_message: str,
    shopper_lang: str,
    area_name: str,
    has_gps: bool,
    grounding: Dict[str, Any],
    is_order_intent: bool = False,
) -> str:
    """Generate reply via OpenAI (when configured) strictly from DB context, or deterministic grounded template."""
    offers: List[Dict[str, Any]] = grounding.get('offers') or []
    out_of_stock_names: List[str] = grounding.get('out_of_stock_names') or []
    used_fallback: bool = bool(grounding.get('used_fallback'))
    categories: List[str] = grounding.get('categories') or []

    if is_openai_configured():
        try:
            cfg = get_openai_settings()
            client = get_openai_client()
            live_context = {
                'pinned_area': area_name or None,
                'has_gps': has_gps,
                'shopper_language_mode': shopper_lang,
                'matching_offers': [
                    {
                        'name': o['name'],
                        'price_npr': o['price'],
                        'stock_count': o['stock'],
                        'store': o['store_name'],
                        'distance_km': o['distance_km'],
                        'eta_mins': o['eta_mins'],
                        'unit': o['unit'],
                    }
                    for o in offers
                ],
                'out_of_stock_matches': out_of_stock_names,
                'used_closest_alternative': used_fallback,
                'available_categories': categories,
            }
            resp = client.chat.completions.create(
                model=cfg.model,
                temperature=0.2,
                max_tokens=min(cfg.max_output_tokens, 450),
                messages=[
                    {'role': 'system', 'content': OYO_AI_ASSISTANT_SYSTEM_PROMPT},
                    {
                        'role': 'user',
                        'content': (
                            f"Shopper query: {user_message}\n\n"
                            f"Live OyoPasal DB context (JSON):\n{json.dumps(live_context, ensure_ascii=False)}"
                        ),
                    },
                ],
            )
            ai_text = (resp.choices[0].message.content or '').strip()
            if ai_text:
                return ai_text
        except Exception as exc:
            logger.warning('OpenAI concierge call failed, falling back to deterministic grounded reply: %s', exc)

    # Deterministic grounded reply (zero fabricated prices, stock, phone numbers, or addresses)
    loc_label = area_name or ('तपाईंको स्थान' if shopper_lang == 'ne' else 'your pinned location')
    gps_note = ''
    if not has_gps:
        if shopper_lang == 'ne':
            gps_note = " (सटीक दूरी र छिटो डेलिभरीको लागि कृपया आफ्नो GPS लोकेसन पिन गर्नुहोस्।)"
        elif shopper_lang == 'romanized_ne':
            gps_note = " (Najik ko store ra exact ETA ko lagi GPS location pin garnuhos.)"
        else:
            gps_note = " (Pin your GPS delivery address for exact store distance & ETA.)"

    if not offers:
        cats_text = ', '.join(categories[:4]) if categories else 'Fresh Produce, Grocery, Dairy'
        if shopper_lang == 'ne':
            return (
                f"माफ गर्नुहोस्, अहिले {loc_label} नजिक मिल्दो स्टक भएको सामान भेटिएन। "
                f"तपाईं {cats_text} जस्ता श्रेणीहरू हेर्न सक्नुहुन्छ — कुन सामान खोज्दै हुनुहुन्छ भन्नुहोस्?{gps_note}"
            )
        if shopper_lang == 'romanized_ne':
            return (
                f"Maaf garnuhos, ahile {loc_label} najik yesko stock bhetiyena. "
                f"Tapai {cats_text} category herna saknuhuncha — kun saman chahiyo bhannuhos?{gps_note}"
            )
        return (
            f"Sorry, I couldn't find in-stock matches near {loc_label} right now. "
            f"You can browse available categories like {cats_text}, or let me know what else you need!{gps_note}"
        )

    lines = "\n".join(_format_offer_line(i + 1, item, shopper_lang) for i, item in enumerate(offers))

    if used_fallback:
        if out_of_stock_names:
            oos = ', '.join(out_of_stock_names[:2])
            if shopper_lang == 'ne':
                return (
                    f"**{oos}** अहिले स्टकमा उपलब्ध छैन। {loc_label} नजिक उपलब्ध सबैभन्दा मिल्दो विकल्पहरू:\n"
                    f"{lines}\n\nके म यी मध्ये कुनै कार्टमा थपूँ वा अन्य पसलसँग तुलना गरूँ?{gps_note}"
                )
            if shopper_lang == 'romanized_ne':
                return (
                    f"**{oos}** ahile out of stock cha. {loc_label} najik milne alternative haru yahan chan:\n"
                    f"{lines}\n\nKunai cart ma add garau ki aru pasal sanga compare garau?{gps_note}"
                )
            return (
                f"**{oos}** is currently out of stock nearby. Here are the closest in-stock alternatives near {loc_label}:\n"
                f"{lines}\n\nWould you like to add one to your cart or compare other stores?{gps_note}"
            )
        if shopper_lang == 'ne':
            return (
                f"ठ्याक्कै मिल्दो सामान नभेटिए पनि {loc_label} नजिक उपलब्ध नजिकका विकल्पहरू यी हुन्:\n"
                f"{lines}\n\nके म कुनै कार्टमा थपूँ वा अन्य पसलसँग तुलना गरूँ?{gps_note}"
            )
        if shopper_lang == 'romanized_ne':
            return (
                f"Exact match bhetiyena, tara {loc_label} najik available विकल्पहरु:\n"
                f"{lines}\n\nCart ma add garau ki aru stores compare garau?{gps_note}"
            )
        return (
            f"I couldn't find an exact match nearby, so here are the closest available options near {loc_label}:\n"
            f"{lines}\n\nWould you like to add one to your cart or compare other stores?{gps_note}"
        )

    if is_order_intent:
        if shopper_lang == 'ne':
            return (
                f"{loc_label} नजिक छिटो डेलिभरीको लागि शीर्ष विकल्पहरू:\n{lines}\n\n"
                "तलको अर्डर पूर्वावलोकनबाट १-ट्यापमा अर्डर गर्न सक्नुहुन्छ, वा कार्टमा थप्न / अन्य पसल तुलना गर्न भन्नुहोस्!"
            )
        if shopper_lang == 'romanized_ne':
            return (
                f"{loc_label} najik chito delivery ko lagi top options:\n{lines}\n\n"
                "Cart ma add garne ho ki aru stores compare garne? Tala preview bata order garna pani saknuhuncha!"
            )
        return (
            f"Here are the top matches near {loc_label} ready for fast delivery:\n{lines}\n\n"
            "Would you like to add one to your cart, compare other stores, or confirm your express order below?"
        )

    if shopper_lang == 'ne':
        return (
            f"{loc_label} नजिक उपलब्ध शीर्ष विकल्पहरू:\n{lines}\n\n"
            f"के तपाईं यी मध्ये कुनै कार्टमा थप्न वा अन्य पसलहरूसँग तुलना गर्न चाहनुहुन्छ?{gps_note}"
        )
    if shopper_lang == 'romanized_ne':
        return (
            f"{loc_label} najik ahile available top options yahan chan:\n{lines}\n\n"
            f"Kunai cart ma add garne ho ki aru pasal sanga compare garne?{gps_note}"
        )
    return (
        f"Here are the top matches near {loc_label} (Delivered in Minutes):\n{lines}\n\n"
        f"Would you like to add one to your cart or compare prices across other stores?{gps_note}"
    )
