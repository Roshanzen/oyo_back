import math
import uuid
from decimal import Decimal
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status, permissions
from drf_spectacular.utils import extend_schema

from apps.catalogue.models import Product, Category, ProductVariant
from apps.vendors.models import VendorProfile
from apps.orders.models import Order, OrderStatus, VendorSubOrder, OrderItem, OrderStatusHistory
from apps.orders.serializers import OrderDetailSerializer
from apps.customers.models import CustomerProfile, Address
from apps.delivery.models import DeliveryZone
from apps.ai.concierge_service import (
    detect_shopper_language,
    generate_concierge_reply,
    haversine_distance_km as haversine_distance,
    query_grounded_offers,
)


class ChatConciergeView(APIView):
    """
    OYO AI Assistant — Hyperlocal Shopping Concierge.
    Provides grounded product recommendations (top 2-4), GPS distance/ETA sorting,
    multilingual support (English, Nepali, Romanized Nepali), and 1-tap direct checkout preparation.
    """
    permission_classes = [permissions.AllowAny]

    @extend_schema(
        summary="AI Concierge: Conversational Shopping Assistant",
        description="Processes user queries, location, and intent to recommend grounded offers and prepare orders."
    )
    def post(self, request, *args, **kwargs):
        data = request.data
        messages = data.get('messages', [])
        user_loc = data.get('userLocation') or {}
        language = data.get('language', 'en')

        last_user_msg = ""
        for m in reversed(messages):
            if m.get('role') == 'user':
                last_user_msg = str(m.get('content', '') or '').strip()
                break

        query = last_user_msg.lower()
        shopper_lang = detect_shopper_language(last_user_msg, fallback_lang=language)

        # Detect intent and price preference (English, Nepali & Romanized Nepali)
        is_cheap = any(w in query for w in ['cheap', 'cheapest', 'budget', 'affordable', 'low price', 'lowest', 'inexpensive', 'sasto', 'सस्तो'])
        is_premium = any(w in query for w in ['expensive', 'premium', 'luxury', 'high end', 'mahango', 'महँगो'])
        is_order_intent = any(w in query for w in ['order', 'buy', 'purchase', 'deliver', 'send', 'get', 'checkout', '⚡', 'kinna', 'किन', 'अर्डर'])

        raw_lat = user_loc.get('latitude')
        raw_lng = user_loc.get('longitude')
        has_gps = raw_lat is not None and raw_lng is not None
        u_lat = float(raw_lat) if has_gps else None
        u_lng = float(raw_lng) if has_gps else None
        area_name = (user_loc.get('area') or user_loc.get('street') or '').strip()
        city_name = (user_loc.get('city') or '').strip()

        price_sort = 'cheapest' if is_cheap else ('premium' if is_premium else 'nearest_best')
        grounding = query_grounded_offers(
            query=last_user_msg,
            u_lat=u_lat,
            u_lng=u_lng,
            area_name=area_name,
            price_sort=price_sort,
            limit=4,
        )
        recommended_offers = grounding['offers']

        # Build order preview if order intent detected and we have grounded in-stock offers
        order_preview = None
        requires_auth_auto_order = False

        if is_order_intent and recommended_offers and not grounding.get('used_fallback'):
            top_item = recommended_offers[0]
            unit_price = top_item['price']
            qty = 1
            subtotal = unit_price * qty

            is_authenticated = request.user.is_authenticated
            requires_auth_auto_order = not is_authenticated

            order_preview = {
                "items": [{
                    "product_id": top_item['product_id'],
                    "name": top_item['name'],
                    "unit": top_item['unit'],
                    "quantity": qty,
                    "unit_price": unit_price,
                    "line_total": subtotal,
                    "stock": top_item['stock'],
                    "image_url": top_item['image_url'],
                    "vendor_id": top_item['vendor_id'],
                    "vendor_name": top_item['vendor_name'],
                    "distance_km": top_item['distance_km'],
                    "eta_mins": top_item['eta_mins']
                }],
                "assigned_address": {
                    "id": user_loc.get('addressId'),
                    "title": "Pinned Delivery Location" if area_name else "Delivery Location",
                    "street": (user_loc.get('street') or area_name or ''),
                    "area": area_name,
                    "city": city_name,
                    "lat": u_lat,
                    "lng": u_lng
                },
                "payment_method": "CASH_ON_DELIVERY",
                "delivery_option": "EXPRESS_12_MINS",
                "coupon_code": None,
                "subtotal": subtotal,
                "delivery_fee": 0.0,
                "free_delivery_threshold": 0.0,
                "handling_fee": 0.0,
                "discount": 0.0,
                "total_amount": subtotal,
                "estimated_mins": top_item['eta_mins'],
                "requires_auth": requires_auth_auto_order
            }

        reply = generate_concierge_reply(
            user_message=last_user_msg,
            shopper_lang=shopper_lang,
            area_name=area_name,
            has_gps=has_gps,
            grounding=grounding,
            is_order_intent=is_order_intent,
        )

        total_prod_count = Product.objects.filter(status='APPROVED', is_deleted=False).count()
        total_vendor_count = VendorProfile.objects.filter(status='APPROVED').count()

        payload = {
            "reply": reply,
            "recommendedOffers": recommended_offers,
            "orderPreview": order_preview,
            "placedOrder": None,
            "requiresAuthForAutoOrder": requires_auth_auto_order,
            "cartUpdated": False,
            "assignedLocation": {
                "title": "Pinned Delivery Location" if area_name else "Delivery Location",
                "area": area_name,
                "street": (user_loc.get('street') or area_name or ''),
                "city": city_name,
                "lat": u_lat,
                "lng": u_lng
            },
            "catalogStats": {
                "totalProducts": total_prod_count,
                "totalVendors": total_vendor_count
            }
        }

        return Response(payload, status=status.HTTP_200_OK)


class DirectChatOrderView(APIView):
    """
    Executes a 1-tap direct checkout order from the AI Shopping Concierge.
    """
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(
        summary="AI Concierge: 1-Tap Direct Checkout Order",
        description="Creates an immediate order from the AI Concierge with items, delivery address, and payment method."
    )
    def post(self, request, *args, **kwargs):
        user = request.user
        data = request.data
        items = data.get('items', [])

        if not items:
            return Response({"detail": "Items are required to place an order."}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            subtotal = Decimal('0.00')
            order_items_data = []

            for item in items:
                p_id = item.get('product_id')
                qty = int(item.get('quantity', 1))
                try:
                    product = Product.objects.select_related('vendor').prefetch_related('variants').get(id=p_id)
                except Product.DoesNotExist:
                    continue

                variant = product.variants.filter(is_active=True).first() or product.variants.first()
                if not variant or not variant.selling_price or variant.selling_price <= 0:
                    continue
                unit_price = variant.selling_price

                line_total = unit_price * qty
                subtotal += line_total
                order_items_data.append((product, variant, qty, unit_price, line_total))

            if not order_items_data:
                return Response({"detail": "No valid products found to order."}, status=status.HTTP_400_BAD_REQUEST)

            delivery_fee = Decimal('0.00')
            total_amount = subtotal

            # Get or create customer profile
            profile, _ = CustomerProfile.objects.get_or_create(user=user)

            # Get user address
            user_address = Address.objects.filter(customer=profile).first()

            order_number = f"ORD-{int(timezone.now().timestamp())}-{uuid.uuid4().hex[:6].upper()}"

            order = Order.objects.create(
                order_number=order_number,
                customer=user,
                subtotal=subtotal,
                discount_total=Decimal('0.00'),
                delivery_total=delivery_fee,
                tax_total=Decimal('0.00'),
                grand_total=total_amount,
                currency='NPR',
                status=OrderStatus.CONFIRMED,
                payment_method='COD',
                payment_status='UNPAID',
                shipping_address_snapshot={
                    "area": data.get('delivery_address', {}).get('area') or 'Kathmandu',
                    "street": data.get('delivery_address', {}).get('street') or 'New Baneshwor',
                    "city": data.get('delivery_address', {}).get('city') or 'Kathmandu'
                },
                customer_notes=data.get('notes', 'Placed via AI Concierge')
            )

            # Group items by vendor
            vendor_groups = {}
            for product, variant, qty, unit_price, line_total in order_items_data:
                vendor = product.vendor
                if vendor not in vendor_groups:
                    vendor_groups[vendor] = []
                vendor_groups[vendor].append((product, variant, qty, unit_price, line_total))

            for vendor, v_items in vendor_groups.items():
                v_subtotal = sum(lt for _, _, _, _, lt in v_items)
                commission_rate = getattr(vendor, 'commission_rate', Decimal('10.00'))
                commission = (v_subtotal * commission_rate) / Decimal('100.00')
                payout = v_subtotal - commission

                first_product = v_items[0][0]
                store = getattr(first_product, 'store', None)
                st_name = store.name if store else (vendor.business_name if vendor else '')

                sub_order = VendorSubOrder.objects.create(
                    parent_order=order,
                    sub_order_number=f"{order_number}-{vendor.slug if vendor else 'v'}",
                    vendor=vendor,
                    store=store,
                    store_name_snapshot=st_name,
                    subtotal=v_subtotal,
                    delivery_fee=Decimal('0.00'),
                    commission_rate=commission_rate,
                    commission_amount=commission,
                    vendor_net_amount=payout,
                    status=OrderStatus.CONFIRMED
                )

                for product, variant, qty, unit_price, line_total in v_items:
                    OrderItem.objects.create(
                        sub_order=sub_order,
                        store=store,
                        variant=variant,
                        product_name=product.name,
                        product_title_snapshot=product.name,
                        store_name_snapshot=st_name,
                        variant_sku=variant.sku if variant else product.base_sku,
                        unit_price=unit_price,
                        quantity=qty,
                        total_price=line_total
                    )

            OrderStatusHistory.objects.create(
                order=order,
                previous_status=OrderStatus.PENDING_PAYMENT,
                new_status=OrderStatus.CONFIRMED,
                remarks="Order placed via AI Shopping Concierge",
                changed_by=user
            )

            serializer = OrderDetailSerializer(order)
            return Response({"success": True, "order": serializer.data}, status=status.HTTP_201_CREATED)
