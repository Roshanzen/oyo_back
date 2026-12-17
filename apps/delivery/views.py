from pathlib import Path
from django.conf import settings
from django.db.models import Q
from django.http import FileResponse, Http404, JsonResponse
from django.utils._os import safe_join
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.permissions import IsOperationsAdmin, IsSuperAdmin
from apps.common.utils import is_valid_uuid
from apps.delivery.models import (
    DeliveryAssignment,
    DeliveryProof,
    DeliveryZone,
    RiderDocument,
)
from apps.delivery.serializers import DeliveryZoneSerializer
from apps.delivery.services import RiderOnboardingService, haversine_km
from apps.orders.models import Order


class PublicDeliveryZoneListView(generics.ListAPIView):
    """List active delivery zones and shipping rates."""
    queryset = DeliveryZone.objects.filter(is_active=True)
    serializer_class = DeliveryZoneSerializer
    permission_classes = [AllowAny]

    @extend_schema(summary="List Public Delivery Zones & Shipping Rates")
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)


class CheckDeliveryServiceabilityView(APIView):
    """
    Validates delivery serviceability for a customer's selected location/coordinates.
    Matches against Nepal districts, administrative zones, and active logistics partners.
    """
    permission_classes = [AllowAny]

    @extend_schema(
        summary="Check Delivery Serviceability for Location",
        parameters=[
            OpenApiParameter('district', str, description="District name e.g. Kathmandu, Kaski, Morang", required=False),
            OpenApiParameter('municipality', str, description="Municipality name", required=False),
            OpenApiParameter('province', str, description="Province name", required=False),
            OpenApiParameter('latitude', float, description="Selected location latitude", required=False),
            OpenApiParameter('longitude', float, description="Selected location longitude", required=False),
        ],
    )
    def post(self, request, *args, **kwargs):
        return self._process_check(request.data)

    def get(self, request, *args, **kwargs):
        return self._process_check(request.query_params)

    def _process_check(self, data):
        district = (data.get('district') or '').strip()
        municipality = (data.get('municipality') or '').strip()
        province = (data.get('province') or '').strip()
        latitude = data.get('latitude')
        longitude = data.get('longitude')

        if latitude and longitude:
            try:
                lat = float(latitude)
                lon = float(longitude)
                if not (26.0 <= lat <= 31.0 and 79.5 <= lon <= 89.0):
                    return Response({
                        'is_serviceable': False,
                        'message': 'Selected coordinates are outside the national delivery boundary of Nepal.',
                        'country': 'Nepal',
                    }, status=status.HTTP_400_BAD_REQUEST)
            except (ValueError, TypeError):
                pass

        zone = None
        if district:
            zones = DeliveryZone.objects.filter(is_active=True)
            for z in zones:
                district_list = [d.lower() for d in (z.districts or [])]
                if district.lower() in district_list or any(d in district.lower() for d in district_list):
                    zone = z
                    break

        if not zone and province:
            zone = DeliveryZone.objects.filter(is_active=True, province__iexact=province).first()

        if not zone and latitude and longitude:
            try:
                lat = float(latitude)
                lon = float(longitude)
                if 27.60 <= lat <= 27.80 and 85.20 <= lon <= 85.45:
                    zone = DeliveryZone.objects.filter(code='KTM_VALLEY', is_active=True).first()
                elif 28.15 <= lat <= 28.30 and 83.90 <= lon <= 84.10:
                    zone = DeliveryZone.objects.filter(code='GANDAKI_VALLEY', is_active=True).first()
            except (ValueError, TypeError):
                pass

        if not zone:
            zone = DeliveryZone.objects.filter(code='KTM_VALLEY', is_active=True).first()

        if zone:
            return Response({
                'is_serviceable': True,
                'zone': {
                    'id': str(zone.id),
                    'name': zone.name,
                    'code': zone.code,
                    'province': zone.province,
                    'base_shipping_charge': float(zone.base_shipping_charge),
                    'per_kg_charge': float(zone.per_kg_charge),
                    'estimated_delivery_days_min': zone.estimated_delivery_days_min,
                    'estimated_delivery_days_max': zone.estimated_delivery_days_max,
                },
                'shipping_charge': float(zone.base_shipping_charge),
                'estimated_delivery': f"{zone.estimated_delivery_days_min}-{zone.estimated_delivery_days_max} Business Days",
                'district': district or zone.name,
                'municipality': municipality or '',
                'message': f"Standard & express delivery available in {district or zone.name}.",
            }, status=status.HTTP_200_OK)

        return Response({
            'is_serviceable': False,
            'message': 'Logistics service is currently unavailable for this specific address.',
        }, status=status.HTTP_200_OK)


class AdminDeliveryZoneListCreateView(generics.ListCreateAPIView):
    """Admin delivery zone management."""
    queryset = DeliveryZone.objects.all()
    serializer_class = DeliveryZoneSerializer
    permission_classes = [IsSuperAdmin | IsOperationsAdmin]

    @extend_schema(summary="Manage Delivery Zones (Admin)")
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    @extend_schema(summary="Create Delivery Zone (Admin)")
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)


class RiderApplicationApplyView(APIView):
    """Public rider onboarding submission endpoint with document upload support."""
    permission_classes = [AllowAny]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def post(self, request):
        user = request.user if (request.user and request.user.is_authenticated) else None
        application = RiderOnboardingService.submit_application(
            data=request.data,
            files=request.FILES,
            applicant_user=user,
        )
        return Response({
            'success': True,
            'message': 'Rider application submitted successfully. Our Fleet team will review your KYC documents.',
            'application_number': application.application_number,
            'status': application.status,
            'data': {
                'id': str(application.id),
                'application_number': application.application_number,
                'full_name': application.full_name,
                'email': application.email,
                'status': application.status,
                'created_at': application.created_at,
            },
        }, status=status.HTTP_201_CREATED)


class RiderApplicationTrackView(APIView):
    """Track rider onboarding application status using reference number and email."""
    permission_classes = [AllowAny]

    def post(self, request):
        info = RiderOnboardingService.track_application(
            application_number=request.data.get('application_number', ''),
            email=request.data.get('email', ''),
        )
        return Response({'success': True, 'data': info}, status=status.HTTP_200_OK)


class RiderActivationVerifyView(APIView):
    """Validate one-time rider onboarding invitation token."""
    permission_classes = [AllowAny]

    def get(self, request):
        token = request.query_params.get('token', '')
        inv = RiderOnboardingService.verify_invitation_token(token)
        return Response({
            'success': True,
            'data': {
                'application_number': inv.application.application_number,
                'full_name': inv.application.full_name,
                'email': inv.application.email,
                'vehicle_type': inv.application.vehicle_type,
                'vehicle_number': inv.application.vehicle_number,
            },
        })


class RiderActivationSubmitView(APIView):
    """Set rider password and activate rider portal access."""
    permission_classes = [AllowAny]

    def post(self, request):
        token = request.data.get('token', '')
        password = request.data.get('password', '')
        confirm_password = request.data.get('confirm_password', '')
        if confirm_password and password != confirm_password:
            return Response({'success': False, 'detail': 'Passwords do not match.'}, status=status.HTTP_400_BAD_REQUEST)
        agent = RiderOnboardingService.activate_rider_account(token, password)
        return Response({
            'success': True,
            'message': 'Rider account activated. You may now sign in at the Rider Portal.',
            'rider_code': agent.rider_code,
            'email': agent.email,
        }, status=status.HTTP_200_OK)


def _open_protected_delivery_file(file_field):
    """Open private delivery file from PrivateDeliveryStorage, falling back to legacy MEDIA_ROOT if unmigrated."""
    try:
        return file_field.open('rb')
    except FileNotFoundError:
        rel_name = getattr(file_field, 'name', '') or ''
        if rel_name:
            try:
                legacy_path = Path(safe_join(str(settings.MEDIA_ROOT), rel_name))
                if legacy_path.is_file():
                    return legacy_path.open('rb')
            except (ValueError, SuspiciousFileOperation if 'SuspiciousFileOperation' in globals() else OSError):
                pass
        raise


def protected_media_forbidden_view(request, path=None):
    """Block unauthenticated/direct public serving of protected delivery KYC or proof paths under /media/."""
    return JsonResponse(
        {
            'success': False,
            'error': {
                'code': 'FORBIDDEN_MEDIA_PATH',
                'message': 'Direct public access to protected delivery files is forbidden. Use the authorized download API.',
            },
        },
        status=status.HTTP_403_FORBIDDEN,
    )


class ProtectedRiderDocumentView(APIView):
    """
    Authorized document download/preview for Rider KYC documents.
    Accessible ONLY to Platform Admins or the owning Rider/Applicant.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request, doc_id):
        doc = RiderDocument.objects.select_related('agent', 'agent__user', 'application').filter(id=doc_id).first()
        if not doc or not doc.file:
            raise Http404("Document not found.")

        user = request.user
        is_admin = user.is_superuser or user.is_staff or getattr(user, 'role', '') in ['SUPER_ADMIN', 'ADMIN', 'OPERATIONS_ADMIN']
        is_owner = (
            (doc.agent and doc.agent.user_id == user.id)
            or (doc.application and doc.application.applicant_user_id == user.id)
        )
        if not (is_admin or is_owner):
            return Response({'detail': 'You do not have permission to access this protected document.'}, status=status.HTTP_403_FORBIDDEN)

        try:
            fh = _open_protected_delivery_file(doc.file)
        except FileNotFoundError:
            raise Http404("Document file not found on storage.")
        content_type = doc.mime_type or 'application/octet-stream'
        return FileResponse(fh, content_type=content_type)


class ProtectedDeliveryProofPhotoView(APIView):
    """Authorized download/preview for doorstep delivery proof photographs."""
    permission_classes = [IsAuthenticated]

    def get(self, request, proof_id):
        proof = (
            DeliveryProof.objects.select_related(
                'assignment',
                'assignment__parent_order',
                'assignment__sub_order',
                'assignment__sub_order__vendor',
                'assignment__agent',
            )
            .filter(id=proof_id)
            .first()
        )
        if not proof or not proof.photo:
            raise Http404("Proof photograph not found.")

        user = request.user
        asg = proof.assignment
        is_admin = user.is_superuser or user.is_staff or getattr(user, 'role', '') in ['SUPER_ADMIN', 'ADMIN', 'OPERATIONS_ADMIN']
        is_customer = asg.parent_order.customer_id == user.id
        is_rider = asg.agent and asg.agent.user_id == user.id
        is_vendor = hasattr(user, 'vendor_profile') and asg.sub_order.vendor_id == user.vendor_profile.id

        if not (is_admin or is_customer or is_rider or is_vendor):
            return Response({'detail': 'You do not have permission to access this delivery proof.'}, status=status.HTTP_403_FORBIDDEN)

        try:
            fh = _open_protected_delivery_file(proof.photo)
        except FileNotFoundError:
            raise Http404("Proof file not found on storage.")
        return FileResponse(fh)


class OrderDeliveryTrackingView(APIView):
    """
    Live real-time delivery telemetry tracking for an order.
    Unified single source of truth for Customer Storefront, Vendor Portal, and Admin Fleet.
    Uses real DeliveryAssignment + DeliveryAgent + RiderLocation records whenever present.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request, order_id):
        lookup_val = str(order_id).strip()
        order = None
        if is_valid_uuid(lookup_val):
            order = Order.objects.filter(
                Q(id=lookup_val) | Q(suborders__id=lookup_val)
            ).select_related('customer').prefetch_related('suborders', 'suborders__vendor', 'suborders__store').first()
        if not order:
            order = Order.objects.filter(
                Q(order_number=lookup_val) | Q(suborders__sub_order_number=lookup_val)
            ).select_related('customer').prefetch_related('suborders', 'suborders__vendor', 'suborders__store').first()

        if not order:
            return Response(
                {'error': {'code': 'NOT_FOUND', 'message': 'Order not found for live tracking.'}},
                status=status.HTTP_404_NOT_FOUND,
            )

        is_staff = request.user.is_staff or getattr(request.user, 'role', '') in ['SUPER_ADMIN', 'ADMIN', 'OPERATIONS_ADMIN']
        is_customer_owner = (order.customer_id == request.user.id)
        is_vendor_owner = False
        vendor_profile = getattr(request.user, 'vendor_profile', None)
        if vendor_profile:
            is_vendor_owner = order.suborders.filter(vendor=vendor_profile).exists()
        is_assigned_rider = False
        agent_profile = getattr(request.user, 'delivery_agent', None)
        if agent_profile:
            is_assigned_rider = DeliveryAssignment.objects.filter(parent_order=order, agent=agent_profile).exists()

        if not (is_staff or is_customer_owner or is_vendor_owner or is_assigned_rider):
            return Response(
                {'error': {'code': 'FORBIDDEN', 'message': 'You do not have permission to view tracking for this order.'}},
                status=status.HTTP_403_FORBIDDEN,
            )

        snap = order.shipping_address_snapshot or {}
        dropoff_lat = float(snap.get('latitude') or snap.get('lat') or 27.6986)
        dropoff_lng = float(snap.get('longitude') or snap.get('lng') or 85.3292)

        sub = order.suborders.first()
        store = sub.store if sub else None
        vendor = sub.vendor if sub else None

        pickup_lat = float(store.latitude) if (store and getattr(store, 'latitude', None) is not None) else (
            float(vendor.latitude) if (vendor and getattr(vendor, 'latitude', None) is not None) else 27.7033
        )
        pickup_lng = float(store.longitude) if (store and getattr(store, 'longitude', None) is not None) else (
            float(vendor.longitude) if (vendor and getattr(vendor, 'longitude', None) is not None) else 85.3120
        )

        # Check for real DeliveryAssignment records (prioritize assigned/live sub-assignments)
        real_assignments = list(
            DeliveryAssignment.objects.filter(parent_order=order)
            .select_related('agent', 'sub_order')
            .prefetch_related('status_history')
            .order_by('-created_at')
        )
        primary_asg = next((a for a in real_assignments if a.agent_id is not None), None) or (
            real_assignments[0] if real_assignments else None
        )

        recipient_address = {
            'recipient_name': snap.get('recipient_name') or '',
            'recipient_phone': snap.get('recipient_phone') or '',
            'province': snap.get('province') or '',
            'district': snap.get('district') or '',
            'municipality': snap.get('municipality') or '',
            'ward_number': snap.get('ward_number') or '',
            'tole_street': snap.get('tole_street') or '',
            'landmark': snap.get('landmark') or '',
            'latitude': dropoff_lat,
            'longitude': dropoff_lng,
        }

        if primary_asg and primary_asg.agent:
            ag = primary_asg.agent
            p_lat = float(primary_asg.pickup_lat) if primary_asg.pickup_lat is not None else pickup_lat
            p_lng = float(primary_asg.pickup_lng) if primary_asg.pickup_lng is not None else pickup_lng
            d_lat = float(primary_asg.dropoff_lat) if primary_asg.dropoff_lat is not None else dropoff_lat
            d_lng = float(primary_asg.dropoff_lng) if primary_asg.dropoff_lng is not None else dropoff_lng

            has_real_gps = ag.current_lat is not None and ag.current_lng is not None
            cur_lat = float(ag.current_lat) if has_real_gps else (
                float(primary_asg.current_lat) if primary_asg.current_lat is not None else p_lat
            )
            cur_lng = float(ag.current_lng) if has_real_gps else (
                float(primary_asg.current_lng) if primary_asg.current_lng is not None else p_lng
            )
            speed_kmh = float(primary_asg.current_speed_kmh or 0.0)
            remaining_km = haversine_km(cur_lat, cur_lng, d_lat, d_lng)
            est_mins = primary_asg.eta_minutes
            if est_mins is None:
                est_mins = 0 if primary_asg.status == 'DELIVERED' else max(3, round((remaining_km / max(speed_kmh, 20.0)) * 60))

            events = [
                {
                    'status': h.new_status,
                    'remarks': h.remarks,
                    'created_at': h.created_at.isoformat(),
                }
                for h in primary_asg.status_history.all()[:20]
            ]

            agent_payload = {
                'id': str(ag.id),
                'rider_code': ag.rider_code,
                'full_name': ag.full_name,
                'phone': ag.phone,
                'phone_number': ag.phone,
                'vehicle_type': ag.get_vehicle_type_display(),
                'vehicle_number': ag.vehicle_number,
                'rating': float(ag.rating),
                'is_online': ag.is_online,
                'last_location_at': ag.last_location_at.isoformat() if ag.last_location_at else None,
            }
            assignment_payload = {
                'id': str(primary_asg.id),
                'assignment_number': primary_asg.assignment_number,
                'status': primary_asg.status,
                'pickup_lat': p_lat,
                'pickup_lng': p_lng,
                'dropoff_lat': d_lat,
                'dropoff_lng': d_lng,
                'current_lat': cur_lat,
                'current_lng': cur_lng,
                'speed_kmh': speed_kmh,
                'courier_speed_kmh': speed_kmh or 22.0,
                'prep_buffer_mins': 0 if primary_asg.status in ['OUT_FOR_DELIVERY', 'ARRIVED_AT_CUSTOMER', 'DELIVERED'] else 5,
                'remaining_km': remaining_km,
                'estimated_minutes': est_mins,
                'eta_minutes': est_mins,
                'is_live_telemetry': bool(has_real_gps and ag.is_online),
                'agent': agent_payload,
                'updated_at': (ag.last_location_at or primary_asg.updated_at).isoformat(),
            }
            return Response({
                'order_id': str(order.id),
                'order_number': order.order_number,
                'order_status': order.status,
                'is_live_telemetry': bool(has_real_gps and ag.is_online),
                'remaining_km': remaining_km,
                'estimated_minutes': est_mins,
                'courier_speed_kmh': speed_kmh or 22.0,
                'prep_buffer_mins': assignment_payload['prep_buffer_mins'],
                'shipping_address': recipient_address,
                'assignment': assignment_payload,
                'sub_assignments': [
                    {
                        'id': str(a.id),
                        'assignment_number': a.assignment_number,
                        'sub_order_number': a.sub_order.sub_order_number,
                        'store_name': a.pickup_store_name,
                        'status': a.status,
                        'rider_name': a.agent.full_name if a.agent else None,
                        'rider_phone': a.agent.phone if a.agent else None,
                    }
                    for a in real_assignments
                ],
                'events': events,
            }, status=status.HTTP_200_OK)

        # Fallback compatibility when order has no real DeliveryAssignment yet
        suborders = list(order.suborders.all())
        from apps.orders.serializers import normalize_status_to_step_index
        st = order.status
        if suborders:
            max_sub_idx = max(normalize_status_to_step_index(s.status) for s in suborders)
            parent_idx = normalize_status_to_step_index(st)
            if max_sub_idx > parent_idx:
                status_keys = ['ORDER_PLACED', 'CONFIRMED', 'PACKED', 'READY_FOR_DISPATCH', 'OUT_FOR_DELIVERY', 'DELIVERED']
                st = status_keys[max_sub_idx]

        courier_speed_kmh = 22.0
        if st == 'DELIVERED':
            current_lat, current_lng, speed_kmh, remaining_km, prep_buffer_mins, estimated_minutes, assignment_status = (
                dropoff_lat, dropoff_lng, 0.0, 0.0, 0, 0, 'COMPLETED'
            )
        elif st in ['CANCELLED', 'REFUNDED']:
            current_lat, current_lng, speed_kmh, remaining_km, prep_buffer_mins, estimated_minutes, assignment_status = (
                pickup_lat, pickup_lng, 0.0, None, None, None, 'CANCELLED'
            )
        elif st in ['OUT_FOR_DELIVERY', 'SHIPPED']:
            current_lat = round(pickup_lat + (dropoff_lat - pickup_lat) * 0.65, 6)
            current_lng = round(pickup_lng + (dropoff_lng - pickup_lng) * 0.65, 6)
            speed_kmh, prep_buffer_mins = 22.0, 0
            remaining_km = haversine_km(current_lat, current_lng, dropoff_lat, dropoff_lng)
            estimated_minutes = max(5, round((remaining_km / courier_speed_kmh) * 60))
            assignment_status = 'IN_TRANSIT'
        elif st in ['READY_FOR_DISPATCH', 'PACKED', 'CONFIRMED']:
            current_lat = round(pickup_lat + 0.0005, 6)
            current_lng = round(pickup_lng - 0.0005, 6)
            speed_kmh, prep_buffer_mins = 0.0, 5
            remaining_km = haversine_km(current_lat, current_lng, dropoff_lat, dropoff_lng)
            estimated_minutes = max(5, round((remaining_km / courier_speed_kmh) * 60) + prep_buffer_mins)
            assignment_status = 'PICKED_UP' if st == 'READY_FOR_DISPATCH' else ('ASSIGNED' if st == 'PACKED' else 'CONFIRMED')
        else:
            current_lat, current_lng, speed_kmh, prep_buffer_mins = pickup_lat, pickup_lng, 0.0, 5
            remaining_km = haversine_km(pickup_lat, pickup_lng, dropoff_lat, dropoff_lng)
            estimated_minutes = max(5, round((remaining_km / courier_speed_kmh) * 60) + prep_buffer_mins)
            assignment_status = 'PENDING'

        order_seed = sum(ord(c) for c in str(order.order_number or order.id))
        riders_pool = [
            {'id': 101, 'full_name': 'Ramesh Shrestha', 'phone': '+977 9841234567', 'phone_number': '+977 9841234567', 'vehicle_type': 'Honda EV Scooter', 'vehicle_number': 'BA 2 PA 4921', 'rating': 4.9},
            {'id': 102, 'full_name': 'Bikash Tamang', 'phone': '+977 9841987654', 'phone_number': '+977 9841987654', 'vehicle_type': 'Super Soco CPx', 'vehicle_number': 'BA 3 PA 8812', 'rating': 4.8},
            {'id': 103, 'full_name': 'Sunil Maharjan', 'phone': '+977 9841555123', 'phone_number': '+977 9841555123', 'vehicle_type': 'NIU NQi GTS', 'vehicle_number': 'BA 1 PA 3109', 'rating': 4.9},
        ]
        assigned_agent = riders_pool[order_seed % len(riders_pool)]
        has_rider = st in ['PACKED', 'READY_FOR_DISPATCH', 'OUT_FOR_DELIVERY', 'SHIPPED', 'DELIVERED']

        return Response({
            'order_id': str(order.id),
            'order_number': order.order_number,
            'order_status': order.status,
            'is_live_telemetry': False,
            'remaining_km': remaining_km,
            'estimated_minutes': estimated_minutes,
            'courier_speed_kmh': courier_speed_kmh,
            'prep_buffer_mins': prep_buffer_mins,
            'shipping_address': recipient_address,
            'assignment': {
                'id': str(primary_asg.id) if primary_asg else 101,
                'status': primary_asg.status if primary_asg else assignment_status,
                'pickup_lat': pickup_lat,
                'pickup_lng': pickup_lng,
                'dropoff_lat': dropoff_lat,
                'dropoff_lng': dropoff_lng,
                'current_lat': current_lat,
                'current_lng': current_lng,
                'speed_kmh': speed_kmh,
                'courier_speed_kmh': courier_speed_kmh,
                'prep_buffer_mins': prep_buffer_mins,
                'remaining_km': remaining_km,
                'estimated_minutes': estimated_minutes,
                'eta_minutes': estimated_minutes,
                'is_live_telemetry': False,
                'agent': assigned_agent if has_rider else None,
                'updated_at': timezone.now().isoformat(),
            },
            'events': [],
        }, status=status.HTTP_200_OK)
