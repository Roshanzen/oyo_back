import re
from decimal import Decimal
from django.db.models import Q, Min

STOP_WORDS = {'buy','show','find','me','best','available','please','i','want','need','get','the','a','an','for','of','in','to','with'}

def _normalize_image(url):
    if not url:
        return ''
    if url.startswith('/uploads/'):
        return '/media/uploads/' + url[len('/uploads/'):]
    return url

def _product_to_dict(p):
    variant = p.variants.filter(is_active=True).order_by('selling_price').first()
    price = float(variant.selling_price) if variant else 0
    compare = float(variant.regular_price) if variant else 0
    image = ''
    img = p.images.first() if hasattr(p, 'images') else None
    if img:
        image = _normalize_image(getattr(img, 'image_url', '') or '')
    return {
        'id': str(p.id),
        'name': p.name,
        'store': {'name': p.store.name} if getattr(p, 'store', None) else None,
        'store_name': p.store.name if getattr(p, 'store', None) else '',
        'price': price,
        'compare_at_price': compare,
        'rating': getattr(p, 'rating', 0) or 0,
        'distance_km': getattr(p, 'distance_km', 0) or 0,
        'eta_mins': getattr(p, 'eta_mins', 0) or 0,
        'image_url': image,
    }

def parse_price_limit(text):
    m = re.search(r'(under|below|less than|max|upto|up to)\s*(\d+)', text.lower())
    if m:
        return Decimal(m.group(2))
    m = re.search(r'(\d+)\s*(rs|npr|rupees)?', text.lower())
    # only if budget keyword present
    if any(k in text.lower() for k in ['budget','cheap','cheapest','under','below']):
        # find any number
        nums = re.findall(r'\d+', text)
        if nums:
            return Decimal(nums[0])
    return None

def handle_chat(user, message, location=None):
    text = (message or '').strip()
    low = text.lower()
    # Order tracking
    if any(k in low for k in ['track','order','status']) or re.search(r'ORD-\w+', text, re.I):
        if not user or not getattr(user, 'is_authenticated', False):
            return {'type': 'text', 'message': 'Please sign in to track your orders.', 'products': [], 'quick_replies': ['Sign in', 'Find products']}
        from apps.orders.models import Order
        order = None
        m = re.search(r'ORD-[\w-]+', text, re.I)
        if m:
            order = Order.objects.filter(customer=user, order_number__iexact=m.group(0)).first()
        if not order:
            order = Order.objects.filter(customer=user).exclude(status__in=['DELIVERED','CANCELLED']).order_by('-created_at').first() or Order.objects.filter(customer=user).order_by('-created_at').first()
        if not order:
            return {'type': 'text', 'message': 'No orders found.', 'products': [], 'quick_replies': ['Find products']}
        return {
            'type': 'order',
            'message': f"Order {order.order_number}: {order.status}",
            'order': {
                'id': str(order.id),
                'order_number': order.order_number,
                'status': order.status,
                'total': float(order.grand_total) if hasattr(order,'grand_total') else 0,
                'tracking_url': f"/orders/{order.id}",
            },
            'products': [],
            'quick_replies': ['Track Live Order', 'Find products'],
        }

    # Budget/cheapest
    price_limit = parse_price_limit(text)
    is_budget = any(k in low for k in ['cheap','cheapest','budget','under','below']) or price_limit is not None
    if is_budget:
        from apps.catalogue.models import Product
        qs = Product.objects.filter(status='APPROVED', is_deleted=False) if hasattr(Product,'is_deleted') else Product.objects.filter(status='APPROVED')
        qs = qs.filter(is_active=True) if hasattr(Product,'is_active') else qs
        # store active
        qs = qs.filter(store__is_active=True)
        if price_limit is not None:
            # need variant price filter; filter via variants
            qs = qs.filter(variants__selling_price__lte=price_limit, variants__is_active=True).distinct()
        qs = qs.annotate(min_price=Min('variants__selling_price')).order_by('min_price')[:8]
        products = [_product_to_dict(p) for p in qs]
        if not products:
            # fallback featured
            qs2 = Product.objects.filter(status='APPROVED').filter(store__is_active=True).order_by('-is_featured','-created_at')[:8]
            products = [_product_to_dict(p) for p in qs2]
        return {'type': 'products', 'message': 'Here are some options.', 'products': products, 'quick_replies': ['Find Products', 'Track Order']}

    # Product/store search
    keywords = [w for w in re.findall(r'\w+', low) if w not in STOP_WORDS and len(w) > 2]
    if keywords:
        from apps.catalogue.models import Product
        q = Q()
        for kw in keywords:
            q |= Q(name__icontains=kw) | Q(category__name__icontains=kw) | Q(tags__icontains=kw) | Q(store__name__icontains=kw)
        qs = Product.objects.filter(status='APPROVED')
        qs = qs.filter(store__is_active=True)
        qs = qs.filter(q).distinct()[:12]
        # stock filter best-effort
        products = [_product_to_dict(p) for p in qs]
        if not products:
            qs2 = Product.objects.filter(status='APPROVED', store__is_active=True).order_by('-is_featured','-created_at')[:8]
            products = [_product_to_dict(p) for p in qs2]
            return {'type': 'products', 'message': 'No exact match, showing featured items.', 'products': products, 'quick_replies': ['Find Products', 'Track Order']}
        return {'type': 'products', 'message': f"Found {len(products)} products.", 'products': products, 'quick_replies': ['Find Products', 'Track Order']}

    # Fallback
    from apps.catalogue.models import Product
    qs = Product.objects.filter(status='APPROVED', store__is_active=True).order_by('-is_featured','-created_at')[:8]
    products = [_product_to_dict(p) for p in qs]
    return {'type': 'products', 'message': 'How can I help?', 'products': products, 'quick_replies': ['Find Products', 'Track Order', 'Cheapest items']}
