from rest_framework import serializers
from apps.orders.models import Order, VendorSubOrder, OrderItem, OrderStatusHistory, OrderStatus

class OrderItemSerializer(serializers.ModelSerializer):
    store_name = serializers.SerializerMethodField()

    class Meta:
        model = OrderItem
        fields = [
            'id', 'variant', 'product_name', 'product_title_snapshot', 'store_name_snapshot',
            'store_name', 'variant_sku', 'image_url', 'attributes_snapshot', 'unit_price', 'quantity',
            'total_price', 'tax_rate', 'tax_amount'
        ]
        read_only_fields = ['id']

    def get_store_name(self, obj):
        if obj.store_name_snapshot:
            return obj.store_name_snapshot
        if obj.store and obj.store.name:
            return obj.store.name
        if obj.sub_order and getattr(obj.sub_order, 'store_name_snapshot', ''):
            return obj.sub_order.store_name_snapshot
        return ''

    def to_representation(self, instance):
        ret = super().to_representation(instance)
        attrs = instance.attributes_snapshot or {}
        if not attrs and getattr(instance, 'variant', None):
            attrs = getattr(instance.variant, 'attributes', None) or {}
        ret['attributes_snapshot'] = attrs
        ret['attributes'] = attrs
        ret['color'] = attrs.get('color') or attrs.get('color_name') or attrs.get('Color') or ''
        ret['color_code'] = attrs.get('color_code') or attrs.get('color_value') or ''
        ret['size'] = attrs.get('size') or attrs.get('Size') or ''
        ret['weight'] = attrs.get('weight') or attrs.get('Weight') or (getattr(instance.variant, 'weight', '') if getattr(instance, 'variant', None) else '') or ''
        ret['variant_name'] = attrs.get('name') or ''
        ret['product_name'] = instance.product_title_snapshot or instance.product_name or ''
        img_url = getattr(instance, 'image_url', '') or ''
        if not img_url and getattr(instance, 'variant', None):
            v_img = getattr(instance.variant, 'image_url', '') or attrs.get('image_url') or ''
            if v_img:
                img_url = v_img
        if not img_url and getattr(instance, 'variant', None) and getattr(instance.variant, 'product', None):
            prod_imgs = list(instance.variant.product.images.all())
            first_img = next((img for img in prod_imgs if img.is_primary), None) or (prod_imgs[0] if prod_imgs else None)
            img_url = first_img.image_url if first_img else ''
        ret['image_url'] = img_url
        return ret


class OrderStatusHistorySerializer(serializers.ModelSerializer):
    changed_by_name = serializers.CharField(source='changed_by.full_name', read_only=True, default='System')

    class Meta:
        model = OrderStatusHistory
        fields = [
            'id', 'previous_status', 'new_status', 'remarks',
            'changed_by_name', 'created_at'
        ]
        read_only_fields = ['id', 'created_at']


class VendorSubOrderDetailSerializer(serializers.ModelSerializer):
    items = OrderItemSerializer(many=True, read_only=True)
    timeline = OrderStatusHistorySerializer(many=True, read_only=True)
    vendor_name = serializers.CharField(source='vendor.business_name', read_only=True)
    store_name = serializers.SerializerMethodField()
    shipping_destination = serializers.JSONField(source='parent_order.shipping_address_snapshot', read_only=True)

    class Meta:
        model = VendorSubOrder
        fields = [
            'id', 'sub_order_number', 'vendor_name', 'store_name', 'store_name_snapshot',
            'status', 'subtotal', 'delivery_fee', 'commission_rate',
            'commission_amount', 'vendor_net_amount',
            'tracking_number', 'delivery_provider', 'cancellation_reason',
            'shipping_destination', 'shipped_at', 'delivered_at',
            'items', 'timeline', 'created_at'
        ]
        read_only_fields = ['id', 'created_at']

    def get_store_name(self, obj):
        if obj.store and obj.store.name:
            return obj.store.name
        return obj.store_name_snapshot or (obj.vendor.business_name if obj.vendor else 'Local Store')


class VendorSubOrderListSerializer(serializers.ModelSerializer):
    vendor_name = serializers.CharField(source='vendor.business_name', read_only=True)
    store_name = serializers.SerializerMethodField()
    item_count = serializers.IntegerField(source='items.count', read_only=True)

    class Meta:
        model = VendorSubOrder
        fields = [
            'id', 'sub_order_number', 'vendor_name', 'store_name', 'store_name_snapshot',
            'status', 'subtotal', 'vendor_net_amount', 'item_count',
            'tracking_number', 'created_at'
        ]

    def get_store_name(self, obj):
        if obj.store and obj.store.name:
            return obj.store.name
        return obj.store_name_snapshot or (obj.vendor.business_name if obj.vendor else 'Local Store')


def normalize_status_to_step_index(raw_status):
    """
    Normalizes order/suborder status string to milestone sequence index (0 to 5):
    1. Order Placed (0)
    2. Store Confirmed (1)
    3. Packing Items (2)
    4. Ready for Pickup (3)
    5. Out for Delivery (4)
    6. Delivered (5)
    """
    if not raw_status:
        return 0
    s = str(raw_status).strip().upper().replace(' ', '_').replace('-', '_')
    if s in ['DELIVERED', 'COMPLETED']:
        return 5
    if s in ['OUT_FOR_DELIVERY', 'SHIPPED', 'DISPATCHED', 'EN_ROUTE']:
        return 4
    if s in ['READY_FOR_DISPATCH', 'READY_FOR_PICKUP', 'READY_FOR_RIDER_PICKUP']:
        return 3
    if s in ['PACKED', 'PACKED_BY_VENDOR', 'PACKING', 'PROCESSING']:
        return 2
    if s in ['CONFIRMED', 'CONFIRMED_BY_VENDOR', 'ACCEPTED']:
        return 1
    return 0  # PENDING, PLACED, ORDER_PLACED, PENDING_PAYMENT


def build_milestones_for_status(status_str, timeline_entries=None, created_at=None, shipped_at=None, delivered_at=None):
    """
    Constructs the 6 live delivery milestones with accurate status synchronization,
    highlighting the current milestone, and attaching real backend timestamps without fabrication.
    """
    cur_idx = normalize_status_to_step_index(status_str)

    milestone_definitions = [
        ('ORDER_PLACED', 'Order Placed', 'Your order was successfully placed and recorded in OyoPasal.'),
        ('CONFIRMED', 'Store Confirmed', 'Vendor verified inventory and accepted your order.'),
        ('PACKING', 'Packing Items', 'Fresh goods are being gathered and carefully packaged.'),
        ('READY_FOR_PICKUP', 'Ready for Pickup', 'Bag sealed with tamper-proof tag, assigned to rider.'),
        ('OUT_FOR_DELIVERY', 'Out for Delivery', 'Rider has picked up package and is en route to you.'),
        ('DELIVERED', 'Delivered', 'Order handed over successfully at your doorstep.')
    ]

    timestamps = {}
    if created_at:
        timestamps[0] = created_at.strftime('%I:%M %p')

    if timeline_entries:
        for entry in timeline_entries:
            st = getattr(entry, 'new_status', '')
            idx = normalize_status_to_step_index(st)
            ts = getattr(entry, 'created_at', None)
            if idx > 0 and ts and idx not in timestamps:
                timestamps[idx] = ts.strftime('%I:%M %p')

    if shipped_at and 4 not in timestamps:
        timestamps[4] = shipped_at.strftime('%I:%M %p')
    if delivered_at and 5 not in timestamps:
        timestamps[5] = delivered_at.strftime('%I:%M %p')

    steps = []
    for i, (key, title, desc) in enumerate(milestone_definitions):
        is_done = i <= cur_idx
        is_current = (i == cur_idx)
        ts = timestamps.get(i, '') if is_done else ''
        steps.append({
            'key': key,
            'title': title,
            'description': desc,
            'done': is_done,
            'current': is_current,
            'timestamp': ts
        })
    return steps


def build_order_items_by_vendor(instance, restrict_vendor=None):
    """
    Build items_by_vendor array matching the React frontend Order contract.
    Groups items by their fulfilling vendor/store and attaches product images, variant details & pricing.
    """
    items_by_vendor = []
    suborders = getattr(instance, 'suborders', None)
    if not suborders:
        return items_by_vendor

    qs = suborders.select_related('vendor', 'store').prefetch_related(
        'items', 'items__variant', 'items__variant__product', 'items__variant__product__images', 'timeline'
    )
    if restrict_vendor is not None:
        qs = qs.filter(vendor=restrict_vendor)

    for sub in qs.all():
        v = getattr(sub, 'vendor', None)
        st = getattr(sub, 'store', None)
        v_items = []
        for item in sub.items.all():
            variant = getattr(item, 'variant', None)
            prod = getattr(variant, 'product', None) if variant else None
            attrs = getattr(item, 'attributes_snapshot', None) or (getattr(variant, 'attributes', None) if variant else None) or {}
            img_url = getattr(item, 'image_url', '') or ''
            if not img_url and variant:
                img_url = getattr(variant, 'image_url', '') or attrs.get('image_url') or ''
            if not img_url and prod and hasattr(prod, 'images'):
                prod_imgs = list(prod.images.all())
                first_img = next((img for img in prod_imgs if img.is_primary), None) or (prod_imgs[0] if prod_imgs else None)
                img_url = first_img.image_url if first_img else ''
            unit_str = getattr(prod, 'unit', 'piece') or 'piece' if prod else 'piece'
            u_price = float(item.unit_price or 0.0)
            t_price = float(item.total_price or (u_price * item.quantity))
            v_items.append({
                'id': str(item.id),
                'product_id': str(prod.id) if prod else '',
                'product_slug': getattr(prod, 'slug', '') if prod else '',
                'variant_id': str(variant.id) if variant else '',
                'variant_sku': getattr(item, 'variant_sku', '') or (getattr(variant, 'sku', '') if variant else ''),
                'variant_name': attrs.get('name') or '',
                'attributes': attrs,
                'color': attrs.get('color') or attrs.get('color_name') or attrs.get('Color') or '',
                'size': attrs.get('size') or attrs.get('Size') or '',
                'weight': attrs.get('weight') or attrs.get('Weight') or (getattr(variant, 'weight', '') if variant else '') or '',
                'product_name': item.product_title_snapshot or item.product_name,
                'unit': unit_str,
                'quantity': item.quantity,
                'unit_price': u_price,
                'total': t_price,
                'image_url': img_url
            })
        st_lat = float(st.latitude) if (st and getattr(st, 'latitude', None) is not None) else (
            float(v.latitude) if (v and getattr(v, 'latitude', None) is not None) else None
        )
        st_lng = float(st.longitude) if (st and getattr(st, 'longitude', None) is not None) else (
            float(v.longitude) if (v and getattr(v, 'longitude', None) is not None) else None
        )
        vendor_area = (st.address if st and st.address else getattr(v, 'city', '')) if v else ''
        sub_timeline = list(sub.timeline.all()) if hasattr(sub, 'timeline') else []
        items_by_vendor.append({
            'vendor': {
                'id': str(v.id) if v else (str(st.id) if st else ''),
                'name': v.business_name if v else (st.name if st else 'Local Store'),
                'lat': st_lat,
                'lng': st_lng,
                'area': vendor_area,
            },
            'fulfillment_status': sub.status,
            'fulfillment_id': str(sub.id),
            'sub_order_number': sub.sub_order_number,
            'items': v_items,
            'vendor_delivery_fee': float(sub.delivery_fee or 0.0),
            'tracking_updates': build_milestones_for_status(
                status_str=sub.status,
                timeline_entries=sub_timeline,
                created_at=sub.created_at,
                shipped_at=sub.shipped_at,
                delivered_at=sub.delivered_at
            )
        })
    return items_by_vendor


class OrderDetailSerializer(serializers.ModelSerializer):
    suborders = VendorSubOrderDetailSerializer(many=True, read_only=True)
    timeline = OrderStatusHistorySerializer(many=True, read_only=True)
    customer_email = serializers.CharField(source='customer.email', read_only=True)

    class Meta:
        model = Order
        fields = [
            'id', 'order_number', 'customer_email', 'delivery_phone', 'alternate_phone',
            'delivery_option', 'scheduled_date', 'scheduled_time_slot', 'status',
            'subtotal', 'discount_total', 'delivery_total', 'tax_total',
            'grand_total', 'currency', 'payment_method', 'payment_status',
            'shipping_address_snapshot', 'customer_notes',
            'suborders', 'timeline', 'created_at'
        ]
        read_only_fields = ['id', 'created_at']

    def to_representation(self, instance):
        ret = super().to_representation(instance)
        snap = instance.shipping_address_snapshot or {}
        lat_val = snap.get('latitude') if snap.get('latitude') is not None else snap.get('lat')
        lng_val = snap.get('longitude') if snap.get('longitude') is not None else snap.get('lng')

        city_val = snap.get('city') or snap.get('district') or ''
        area_val = snap.get('area') or snap.get('municipality') or snap.get('tole_street') or ''
        street_val = snap.get('street') or snap.get('tole_street') or ''

        # Structured delivery_address
        resolved_phone = (
            getattr(instance, 'delivery_phone', '')
            or snap.get('recipient_phone')
            or snap.get('phone')
            or (getattr(instance.customer, 'phone_number', '') if getattr(instance, 'customer', None) else '')
            or ''
        )
        ret['delivery_phone'] = resolved_phone
        ret['customer_phone'] = resolved_phone
        ret['delivery_address'] = {
            'id': str(snap.get('id', 'addr-order')),
            'title': snap.get('title', 'Delivery Address'),
            'recipient_name': snap.get('recipient_name', 'Customer'),
            'phone': resolved_phone,
            'street': street_val,
            'area': area_val,
            'city': city_val,
            'district': snap.get('district') or city_val,
            'country': snap.get('country') or 'Nepal',
            'landmark': snap.get('landmark', ''),
            'is_default': True,
            'lat': float(lat_val) if lat_val is not None else 0.0,
            'lng': float(lng_val) if lng_val is not None else 0.0,
        }

        # Determine tenant restriction when vendor inspects an order
        request = self.context.get('request')
        req_user = getattr(request, 'user', None)
        is_admin_user = bool(
            req_user
            and (
                getattr(req_user, 'is_staff', False)
                or str(getattr(req_user, 'role', '')).upper() in ['ADMIN', 'SUPER_ADMIN', 'OPERATIONS_ADMIN']
            )
        )
        restrict_vendor = None
        if req_user and not is_admin_user and instance.customer_id != getattr(req_user, 'id', None):
            if hasattr(req_user, 'vendor_profile'):
                restrict_vendor = req_user.vendor_profile
                if isinstance(ret.get('suborders'), list):
                    ret['suborders'] = [
                        s for s in ret['suborders']
                        if instance.suborders.filter(id=s.get('id'), vendor=restrict_vendor).exists()
                    ]

        # Build items_by_vendor matching frontend Order interface
        ret['items_by_vendor'] = build_order_items_by_vendor(instance, restrict_vendor=restrict_vendor)

        # Collect timeline entries and timestamps across order and suborders
        order_timeline = list(instance.timeline.all()) if hasattr(instance, 'timeline') else []
        suborders = list(instance.suborders.all()) if hasattr(instance, 'suborders') else []
        if restrict_vendor is not None:
            suborders = [s for s in suborders if s.vendor_id == restrict_vendor.id]
        for s in suborders:
            if hasattr(s, 'timeline'):
                order_timeline.extend(list(s.timeline.all()))

        # Determine effective parent status (if any suborder has advanced, reflect it)
        effective_status = instance.status
        if suborders:
            max_sub_idx = max(normalize_status_to_step_index(s.status) for s in suborders)
            parent_idx = normalize_status_to_step_index(instance.status)
            if max_sub_idx > parent_idx:
                status_keys = ['ORDER_PLACED', 'CONFIRMED', 'PACKED', 'READY_FOR_DISPATCH', 'OUT_FOR_DELIVERY', 'DELIVERED']
                effective_status = status_keys[max_sub_idx]

        shipped_at = next((s.shipped_at for s in suborders if getattr(s, 'shipped_at', None)), None)
        delivered_at = next((s.delivered_at for s in suborders if getattr(s, 'delivered_at', None)), None)

        ret['tracking_updates'] = build_milestones_for_status(
            status_str=effective_status,
            timeline_entries=order_timeline,
            created_at=instance.created_at,
            shipped_at=shipped_at,
            delivered_at=delivered_at
        )

        delivery_fee_val = float(instance.delivery_total or 0)
        if delivery_fee_val == 0.0 and suborders:
            delivery_fee_val = round(sum(float(getattr(s, 'delivery_fee', 0) or 0) for s in suborders), 2)
        tax_total_val = float(getattr(instance, 'tax_total', 0) or 0)

        ret['total_amount'] = float(instance.grand_total or 0)
        ret['grand_total'] = float(instance.grand_total or 0)
        ret['subtotal'] = float(instance.subtotal or 0)
        ret['delivery_fee'] = delivery_fee_val
        ret['delivery_total'] = delivery_fee_val
        ret['tax_total'] = tax_total_val
        ret['handling_fee'] = 0.0
        ret['coupon_discount'] = float(instance.discount_total or 0)
        ret['estimated_delivery_mins'] = 12
        ret['delivery_option'] = getattr(instance, 'delivery_option', '') or 'EXPRESS_12_MINS'
        ret['scheduled_date'] = instance.scheduled_date.isoformat() if getattr(instance, 'scheduled_date', None) else None
        ret['scheduled_time_slot'] = getattr(instance, 'scheduled_time_slot', '') or ''
        ret['alternate_phone'] = getattr(instance, 'alternate_phone', '') or ''
        return ret



class OrderListSerializer(serializers.ModelSerializer):
    suborder_count = serializers.IntegerField(source='suborders.count', read_only=True)

    class Meta:
        model = Order
        fields = [
            'id', 'order_number', 'status', 'grand_total',
            'currency', 'payment_method', 'payment_status',
            'suborder_count', 'created_at'
        ]

    def to_representation(self, instance):
        ret = super().to_representation(instance)
        ret['total_amount'] = float(instance.grand_total or 0)
        ret['subtotal'] = float(instance.subtotal or 0)
        ret['delivery_fee'] = 0.0
        ret['tax_total'] = 0.0
        ret['handling_fee'] = 0.0
        ret['coupon_discount'] = float(instance.discount_total or 0)
        ret['estimated_delivery_mins'] = 12
        snap = instance.shipping_address_snapshot or {}
        lat_val = snap.get('latitude') or snap.get('lat')
        lng_val = snap.get('longitude') or snap.get('lng')
        resolved_phone = (
            getattr(instance, 'delivery_phone', '')
            or snap.get('recipient_phone')
            or snap.get('phone')
            or (getattr(instance.customer, 'phone_number', '') if getattr(instance, 'customer', None) else '')
            or ''
        )
        ret['delivery_phone'] = resolved_phone
        ret['customer_phone'] = resolved_phone
        ret['delivery_address'] = {
            'id': str(snap.get('id', 'addr-order')),
            'title': snap.get('title', 'Delivery Address'),
            'recipient_name': snap.get('recipient_name', 'Customer'),
            'phone': resolved_phone,
            'street': snap.get('tole_street') or snap.get('street', ''),
            'area': snap.get('municipality') or snap.get('area') or snap.get('district') or '',
            'city': snap.get('district') or snap.get('city') or '',
            'landmark': snap.get('landmark', ''),
            'is_default': True,
            'lat': float(lat_val) if lat_val is not None else 27.7172,
            'lng': float(lng_val) if lng_val is not None else 85.3240,
        }
        ret['items_by_vendor'] = build_order_items_by_vendor(instance)
        return ret


class AdminOrderListSerializer(OrderListSerializer):
    """
    Extended order serializer for Super Admin console: adds customer identity,
    vendor/store sub-order summaries, and consolidated delivery status while preserving
    items_by_vendor and multi-vendor split-order structure.
    """
    def to_representation(self, instance):
        ret = super().to_representation(instance)
        cust = getattr(instance, 'customer', None)
        snap = instance.shipping_address_snapshot or {}
        full_name = ''
        if cust:
            full_name = f"{cust.first_name or ''} {cust.last_name or ''}".strip() or cust.email
        ret['customer'] = {
            'id': str(cust.id) if cust else None,
            'full_name': full_name or snap.get('recipient_name', 'Customer'),
            'email': cust.email if cust else '',
            'phone': (cust.phone_number if cust and cust.phone_number else snap.get('recipient_phone') or snap.get('phone') or ''),
        }

        suborders = list(instance.suborders.all()) if hasattr(instance, 'suborders') else []
        ret['vendors'] = [
            {
                'vendor_id': str(sub.vendor_id),
                'vendor_name': sub.vendor.business_name if getattr(sub, 'vendor', None) else '',
                'store_name': (
                    sub.store.name if getattr(sub, 'store', None)
                    else (sub.store_name_snapshot or (sub.vendor.business_name if getattr(sub, 'vendor', None) else 'Local Store'))
                ),
                'sub_order_id': str(sub.id),
                'sub_order_number': sub.sub_order_number,
                'status': sub.status,
                'subtotal': float(sub.subtotal or 0),
            }
            for sub in suborders
        ]

        # Derive delivery_status from active delivery assignment if present, otherwise suborder/order status
        assignments = list(instance.delivery_assignments.all()) if hasattr(instance, 'delivery_assignments') else []
        delivery_status = instance.status
        if assignments:
            latest_asg = sorted(assignments, key=lambda a: a.created_at, reverse=True)[0]
            delivery_status = latest_asg.status
        elif suborders:
            delivery_status = suborders[0].status if len(suborders) == 1 else max(
                suborders,
                key=lambda s: normalize_status_to_step_index(s.status)
            ).status
        ret['delivery_status'] = delivery_status
        return ret


class CheckoutRequestSerializer(serializers.Serializer):
    address_id = serializers.CharField(required=False, allow_null=True, help_text="ID of customer saved Address")
    shipping_address = serializers.DictField(required=False, allow_null=True, help_text="Inline address dict if address_id not supplied")
    delivery_address = serializers.DictField(required=False, allow_null=True, help_text="Frontend alias for shipping_address")
    delivery_phone = serializers.CharField(required=False, allow_blank=True, max_length=20, help_text="Customer delivery mobile phone number")
    alternate_phone = serializers.CharField(required=False, allow_blank=True, max_length=20, help_text="Alternate contact number for order delivery")
    phone_number = serializers.CharField(required=False, allow_blank=True, max_length=20, help_text="Alias for delivery_phone")
    phone = serializers.CharField(required=False, allow_blank=True, max_length=20, help_text="Alias for delivery_phone")
    payment_method = serializers.CharField(default='COD')
    delivery_option = serializers.CharField(required=False, allow_blank=True)
    scheduled_date = serializers.DateField(required=False, allow_null=True)
    scheduled_time_slot = serializers.CharField(required=False, allow_blank=True, max_length=60)
    notes = serializers.CharField(required=False, allow_blank=True)
    customer_notes = serializers.CharField(required=False, allow_blank=True)
    coupon_code = serializers.CharField(required=False, allow_blank=True, allow_null=True)

    def validate(self, attrs):
        from django.utils import timezone
        from apps.common.phone_utils import normalize_nepal_delivery_phone

        # Map alternate frontend names
        if 'delivery_address' in attrs and not attrs.get('shipping_address'):
            attrs['shipping_address'] = attrs['delivery_address']
        if 'notes' in attrs and not attrs.get('customer_notes'):
            attrs['customer_notes'] = attrs['notes']

        raw_alt = (attrs.get('alternate_phone') or '').strip()
        if raw_alt:
            norm_alt = normalize_nepal_delivery_phone(raw_alt)
            if not norm_alt:
                raise serializers.ValidationError({
                    'alternate_phone': 'Please enter a valid 10-digit Nepal alternate contact number.'
                })
            attrs['alternate_phone'] = norm_alt
        else:
            attrs['alternate_phone'] = ''

        sched_date = attrs.get('scheduled_date')
        if sched_date is not None and sched_date < timezone.localdate():
            raise serializers.ValidationError({
                'scheduled_date': 'Scheduled delivery date cannot be in the past.'
            })

        deliv_opt = (attrs.get('delivery_option') or 'EXPRESS_12_MINS').upper()
        if deliv_opt == 'SCHEDULED_DELIVERY':
            if not sched_date or not (attrs.get('scheduled_time_slot') or '').strip():
                raise serializers.ValidationError({
                    'scheduled_time_slot': 'Please select both a delivery date and time slot for scheduled delivery.'
                })

        pm = (attrs.get('payment_method') or 'COD').upper()
        if pm in ['CASH_ON_DELIVERY', 'COD']:
            attrs['payment_method'] = 'COD'
        elif pm in ['ESEWA', 'KHALTI', 'FONEPAY', 'BANK_TRANSFER']:
            attrs['payment_method'] = pm
        else:
            attrs['payment_method'] = 'COD'

        # If address_id is not a valid UUID (e.g. 'addr-map-...'), treat as inline shipping_address
        addr_id = attrs.get('address_id')
        if addr_id:
            import uuid
            try:
                uuid.UUID(str(addr_id))
            except ValueError:
                attrs['address_id'] = None

        if not attrs.get('address_id') and not attrs.get('shipping_address'):
            raise serializers.ValidationError("Either a valid address_id or shipping_address must be provided.")
        return attrs


class SubOrderTransitionSerializer(serializers.Serializer):
    new_status = serializers.ChoiceField(choices=OrderStatus.choices)
    remarks = serializers.CharField(required=False, allow_blank=True)
    tracking_number = serializers.CharField(required=False, allow_blank=True)
    delivery_provider = serializers.CharField(required=False, allow_blank=True)

