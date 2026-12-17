import re
from decimal import Decimal
from apps.ai.concierge_service import (
    detect_shopper_language,
    generate_concierge_reply,
    normalize_image_url as _normalize_image,
    query_grounded_offers,
)


def parse_price_limit(text):
    m = re.search(r'(under|below|less than|max|upto|up to)\s*(\d+)', text.lower())
    if m:
        return Decimal(m.group(2))
    if any(k in text.lower() for k in ['budget', 'cheap', 'cheapest', 'under', 'below', 'sasto', 'सस्तो']):
        nums = re.findall(r'\d+', text)
        if nums:
            return Decimal(nums[0])
    return None


def handle_chat(user, message, location=None):
    text = (message or '').strip()
    low = text.lower()
    shopper_lang = detect_shopper_language(text)

    # Order tracking (authenticated customer only — never guess addresses/phones)
    if any(k in low for k in ['track', 'order status', 'my order']) or re.search(r'ORD-\w+', text, re.I):
        if not user or not getattr(user, 'is_authenticated', False):
            msg = (
                'अर्डर ट्र्याक गर्न कृपया साइन इन गर्नुहोस्।'
                if shopper_lang == 'ne'
                else 'Please sign in so I can look up your order status securely.'
            )
            return {'type': 'text', 'message': msg, 'products': [], 'quick_replies': ['Sign in', 'Find products']}
        from apps.orders.models import Order
        order = None
        m = re.search(r'ORD-[\w-]+', text, re.I)
        if m:
            order = Order.objects.filter(customer=user, order_number__iexact=m.group(0)).first()
        if not order:
            order = (
                Order.objects.filter(customer=user).exclude(status__in=['DELIVERED', 'CANCELLED']).order_by('-created_at').first()
                or Order.objects.filter(customer=user).order_by('-created_at').first()
            )
        if not order:
            return {'type': 'text', 'message': 'No orders found on your account yet.', 'products': [], 'quick_replies': ['Find products']}
        return {
            'type': 'order',
            'message': f"Order {order.order_number}: {order.status}",
            'order': {
                'id': str(order.id),
                'order_number': order.order_number,
                'status': order.status,
                'total': float(order.grand_total) if hasattr(order, 'grand_total') else 0,
                'tracking_url': f"/orders/{order.id}",
            },
            'products': [],
            'quick_replies': ['Track Live Order', 'Find products'],
        }

    loc = location if isinstance(location, dict) else {}
    raw_lat = loc.get('latitude') if loc.get('latitude') is not None else loc.get('lat')
    raw_lng = loc.get('longitude') if loc.get('longitude') is not None else loc.get('lng')
    has_gps = raw_lat is not None and raw_lng is not None
    u_lat = float(raw_lat) if has_gps else None
    u_lng = float(raw_lng) if has_gps else None
    area_name = str(loc.get('area') or loc.get('street') or '').strip()

    price_limit = parse_price_limit(text)
    is_budget = any(k in low for k in ['cheap', 'cheapest', 'budget', 'under', 'below', 'sasto', 'सस्तो']) or price_limit is not None
    is_premium = any(k in low for k in ['expensive', 'premium', 'luxury', 'mahango', 'महँगो'])
    price_sort = 'cheapest' if is_budget else ('premium' if is_premium else 'nearest_best')

    grounding = query_grounded_offers(
        query=text,
        u_lat=u_lat,
        u_lng=u_lng,
        area_name=area_name,
        price_sort=price_sort,
        max_price=float(price_limit) if price_limit is not None else None,
        limit=4,
    )
    reply = generate_concierge_reply(
        user_message=text,
        shopper_lang=shopper_lang,
        area_name=area_name,
        has_gps=has_gps,
        grounding=grounding,
        is_order_intent=False,
    )
    return {
        'type': 'products' if grounding['offers'] else 'text',
        'message': reply,
        'products': grounding['offers'],
        'quick_replies': ['Add to Cart', 'Compare Stores', 'Track Order'],
    }
