import csv
from datetime import datetime
from decimal import Decimal
from django.db.models import Avg, Count, Q, Sum
from django.http import HttpResponse
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework import generics, status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.pagination import StandardResultsSetPagination
from apps.common.permissions import IsFinanceOrSuperAdmin, IsPlatformAdmin
from apps.common.utils import is_valid_uuid
from apps.delivery.models import (
    ACTIVE_ASSIGNMENT_STATUSES,
    CODSettlement,
    CODSettlementStatus,
    DeliveryAgent,
    DeliveryAssignment,
    DeliveryAssignmentStatus,
    DeliverySettings,
    RIDER_ACTIVE_WORKLOAD_STATUSES,
    RiderAccountStatus,
    RiderApplication,
    RiderApplicationStatus,
    RiderAvailabilityStatus,
    RiderDocument,
    RiderEarning,
    RiderLocation,
    RiderVerificationStatus,
)
from apps.delivery.serializers import (
    CODSettlementSerializer,
    DeliveryAgentDetailSerializer,
    DeliveryAgentListSerializer,
    DeliveryAssignmentDetailSerializer,
    DeliveryAssignmentListSerializer,
    DeliverySettingsSerializer,
    RiderApplicationDetailSerializer,
    RiderApplicationListSerializer,
    RiderDocumentSerializer,
    RiderEarningSerializer,
    RiderLocationSerializer,
)
from apps.delivery.services import (
    DeliveryDashboardAnalyticsService,
    DeliveryDispatchService,
    RiderFinanceService,
    RiderOnboardingService,
)
from apps.orders.models import OrderStatus, VendorSubOrder


class AdminDeliveryDashboardView(APIView):
    """Real-time Fleet & Delivery Admin Dashboard KPIs, performance metrics, and operational alerts."""
    permission_classes = [IsPlatformAdmin]

    def get(self, request):
        data = DeliveryDashboardAnalyticsService.get_admin_dashboard()
        return Response({'success': True, 'data': data})


class AdminRiderApplicationListView(generics.ListAPIView):
    """Paginated list of rider onboarding applications with status and search filtering."""
    permission_classes = [IsPlatformAdmin]
    serializer_class = RiderApplicationListSerializer
    pagination_class = StandardResultsSetPagination

    def get_queryset(self):
        qs = RiderApplication.objects.all().order_by('-created_at')
        st = self.request.query_params.get('status')
        if st and st.upper() != 'ALL':
            qs = qs.filter(status=st.upper())
        search = (self.request.query_params.get('search') or '').strip()
        if search:
            qs = qs.filter(
                Q(application_number__icontains=search)
                | Q(full_name__icontains=search)
                | Q(email__icontains=search)
                | Q(phone__icontains=search)
                | Q(vehicle_number__icontains=search)
            )
        return qs


class AdminRiderApplicationDetailView(generics.RetrieveAPIView):
    """Detailed view of a rider application including protected document download URLs."""
    permission_classes = [IsPlatformAdmin]
    serializer_class = RiderApplicationDetailSerializer
    queryset = RiderApplication.objects.prefetch_related('documents').all()
    lookup_field = 'id'


class AdminRiderApplicationApproveView(APIView):
    """Approve rider application and issue secure one-time activation invitation."""
    permission_classes = [IsPlatformAdmin]

    def post(self, request, id):
        try:
            result = RiderOnboardingService.approve_application_and_invite(
                app_id=id,
                admin_user=request.user,
                notes=request.data.get('notes', ''),
            )
            return Response({
                'success': True,
                'message': f"Application approved. Activation invitation sent to {result['application'].email}.",
                'application': RiderApplicationDetailSerializer(result['application']).data,
                'rider': DeliveryAgentDetailSerializer(result['agent']).data,
                'activation_url': result.get('activation_url', ''),
            })
        except RiderApplication.DoesNotExist:
            return Response({'success': False, 'detail': 'Rider application not found.'}, status=status.HTTP_404_NOT_FOUND)
        except ValueError as exc:
            return Response({'success': False, 'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)


class AdminRiderApplicationRejectView(APIView):
    """Reject a rider onboarding application with mandatory reason."""
    permission_classes = [IsPlatformAdmin]

    def post(self, request, id):
        try:
            app = RiderOnboardingService.reject_application(
                app_id=id,
                admin_user=request.user,
                reason=request.data.get('reason', ''),
            )
            return Response({
                'success': True,
                'message': 'Rider application rejected.',
                'application': RiderApplicationDetailSerializer(app).data,
            })
        except RiderApplication.DoesNotExist:
            return Response({'success': False, 'detail': 'Rider application not found.'}, status=status.HTTP_404_NOT_FOUND)


class AdminRiderDocumentVerifyView(APIView):
    """Verify or reject a rider KYC document."""
    permission_classes = [IsPlatformAdmin]

    def post(self, request, id):
        try:
            doc = RiderOnboardingService.verify_document(
                doc_id=id,
                admin_user=request.user,
                verification_status=request.data.get('verification_status', 'VERIFIED'),
                note=request.data.get('rejection_note', ''),
            )
            return Response({'success': True, 'document': RiderDocumentSerializer(doc).data})
        except RiderDocument.DoesNotExist:
            return Response({'success': False, 'detail': 'Document not found.'}, status=status.HTTP_404_NOT_FOUND)
        except ValueError as exc:
            return Response({'success': False, 'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)


class AdminRiderListView(generics.ListAPIView):
    """Paginated rider fleet directory with status, online, and search filters."""
    permission_classes = [IsPlatformAdmin]
    serializer_class = DeliveryAgentListSerializer
    pagination_class = StandardResultsSetPagination

    def get_queryset(self):
        qs = (
            DeliveryAgent.objects.all()
            .annotate(
                active_count=Count(
                    'assignments',
                    filter=Q(assignments__status__in=RIDER_ACTIVE_WORKLOAD_STATUSES),
                )
            )
            .prefetch_related('service_zones')
            .order_by('-created_at')
        )
        search = (self.request.query_params.get('search') or '').strip()
        if search:
            qs = qs.filter(
                Q(full_name__icontains=search)
                | Q(phone__icontains=search)
                | Q(rider_code__icontains=search)
                | Q(email__icontains=search)
                | Q(vehicle_number__icontains=search)
            )
        status_filter = (self.request.query_params.get('status') or '').strip().upper()
        if status_filter == 'ONLINE':
            qs = qs.filter(is_online=True, account_status=RiderAccountStatus.ACTIVE)
        elif status_filter == 'OFFLINE':
            qs = qs.filter(is_online=False)
        elif status_filter == 'AVAILABLE':
            qs = qs.filter(is_online=True, availability_status=RiderAvailabilityStatus.AVAILABLE, account_status=RiderAccountStatus.ACTIVE)
        elif status_filter == 'BUSY':
            qs = qs.filter(is_online=True, availability_status=RiderAvailabilityStatus.BUSY)
        elif status_filter in [RiderAccountStatus.ACTIVE, RiderAccountStatus.INACTIVE, RiderAccountStatus.SUSPENDED]:
            qs = qs.filter(account_status=status_filter)

        verif = (self.request.query_params.get('verification_status') or '').strip().upper()
        if verif and verif in RiderVerificationStatus.values:
            qs = qs.filter(verification_status=verif)
        return qs


class AdminRiderDetailView(APIView):
    """Retrieve full rider profile, delivery history, performance, current assignment, or update limits/zones."""
    permission_classes = [IsPlatformAdmin]

    def get(self, request, id):
        agent = DeliveryAgent.objects.prefetch_related('documents', 'service_zones').filter(id=id).first()
        if not agent:
            return Response({'success': False, 'detail': 'Rider not found.'}, status=status.HTTP_404_NOT_FOUND)

        recent_deliveries = DeliveryAssignment.objects.filter(agent=agent).select_related(
            'parent_order', 'sub_order'
        ).order_by('-created_at')[:25]
        active_deliveries = DeliveryAssignment.objects.filter(
            agent=agent,
            status__in=RIDER_ACTIVE_WORKLOAD_STATUSES,
        ).select_related('parent_order', 'sub_order')
        recent_earnings = RiderEarning.objects.filter(agent=agent).select_related('assignment', 'assignment__parent_order')[:20]

        completed_count = DeliveryAssignment.objects.filter(agent=agent, status=DeliveryAssignmentStatus.DELIVERED).count()
        total_assigned = DeliveryAssignment.objects.filter(agent=agent).count()
        completion_rate = round((completed_count / total_assigned) * 100, 1) if total_assigned > 0 else 100.0

        return Response({
            'success': True,
            'rider': DeliveryAgentDetailSerializer(agent).data,
            'performance': {
                'total_assigned': total_assigned,
                'completed_deliveries': completed_count,
                'failed_deliveries': agent.failed_deliveries,
                'completion_rate': completion_rate,
            },
            'active_assignments': DeliveryAssignmentListSerializer(active_deliveries, many=True).data,
            'delivery_history': DeliveryAssignmentListSerializer(recent_deliveries, many=True).data,
            'earnings_history': RiderEarningSerializer(recent_earnings, many=True).data,
        })

    def patch(self, request, id):
        agent = DeliveryAgent.objects.filter(id=id).first()
        if not agent:
            return Response({'success': False, 'detail': 'Rider not found.'}, status=status.HTTP_404_NOT_FOUND)
        if 'max_active_assignments' in request.data:
            agent.max_active_assignments = max(1, min(10, int(request.data['max_active_assignments'])))
        if 'service_zone_ids' in request.data and isinstance(request.data['service_zone_ids'], list):
            agent.service_zones.set(request.data['service_zone_ids'])
        if 'verification_status' in request.data:
            v_status = str(request.data['verification_status']).upper()
            if v_status not in RiderVerificationStatus.values:
                return Response({'success': False, 'detail': 'Invalid verification_status.'}, status=status.HTTP_400_BAD_REQUEST)
            agent.verification_status = v_status
        if 'availability_status' in request.data:
            a_status = str(request.data['availability_status']).upper()
            if a_status not in RiderAvailabilityStatus.values:
                return Response({'success': False, 'detail': 'Invalid availability_status.'}, status=status.HTTP_400_BAD_REQUEST)
            agent.availability_status = a_status
            agent.is_online = a_status != RiderAvailabilityStatus.OFFLINE
        agent.save()
        return Response({'success': True, 'rider': DeliveryAgentDetailSerializer(agent).data})


class AdminOrderAssignRiderView(APIView):
    """POST /api/v1/admin/orders/<order_id>/assign-rider/ — Dispatch a rider for a parent order."""
    permission_classes = [IsPlatformAdmin]

    def post(self, request, order_id):
        from apps.orders.models import Order
        agent_id = request.data.get('agent_id') or request.data.get('rider_id')
        sub_order_id = request.data.get('sub_order_id')
        if not agent_id:
            return Response(
                {'success': False, 'detail': 'agent_id (or rider_id) is required.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if is_valid_uuid(order_id):
            order = Order.objects.filter(id=order_id).first()
        else:
            order = Order.objects.filter(order_number=order_id).first()
        if not order:
            return Response({'success': False, 'detail': 'Order not found.'}, status=status.HTTP_404_NOT_FOUND)

        subs = order.suborders.all()
        if sub_order_id:
            subs = subs.filter(id=sub_order_id)
        target_sub = (
            subs.exclude(status__in=[OrderStatus.DELIVERED, OrderStatus.CANCELLED, OrderStatus.REFUNDED]).first()
            or subs.first()
        )
        if not target_sub:
            return Response({'success': False, 'detail': 'No sub-orders found for this order.'}, status=status.HTTP_404_NOT_FOUND)

        try:
            asg = DeliveryDispatchService.assign_rider(
                target_id=str(target_sub.id),
                agent_id=agent_id,
                admin_user=request.user,
                remarks=request.data.get('remarks', ''),
            )
            return Response(
                {
                    'success': True,
                    'message': 'Rider assigned successfully.',
                    'assignment': DeliveryAssignmentDetailSerializer(asg).data,
                },
                status=status.HTTP_200_OK,
            )
        except (ValueError, DeliveryAgent.DoesNotExist) as exc:
            return Response({'success': False, 'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)


class AdminRiderStatusActionView(APIView):
    """Execute administrative action (approve/reject/suspend/activate/deactivate) on a rider."""
    permission_classes = [IsPlatformAdmin]
    action_name = ''

    def post(self, request, id):
        act = self.action_name or request.data.get('action', '')
        try:
            agent = RiderOnboardingService.update_rider_status(
                agent_id=id,
                admin_user=request.user,
                action=act,
                reason=request.data.get('reason', ''),
            )
            return Response({'success': True, 'rider': DeliveryAgentDetailSerializer(agent).data})
        except DeliveryAgent.DoesNotExist:
            return Response({'success': False, 'detail': 'Rider not found.'}, status=status.HTTP_404_NOT_FOUND)
        except ValueError as exc:
            return Response({'success': False, 'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)


class AdminDeliveryAssignmentListCreateView(generics.ListCreateAPIView):
    """
    List all delivery assignments (with status/search/rider filters & pagination),
    OR assign a rider to an eligible sub-order/assignment.
    """
    permission_classes = [IsPlatformAdmin]
    serializer_class = DeliveryAssignmentListSerializer
    pagination_class = StandardResultsSetPagination

    def get_queryset(self):
        # Ensure packed / ready_for_dispatch suborders appear in delivery list
        unqueued = VendorSubOrder.objects.filter(
            status__in=[OrderStatus.PACKED, OrderStatus.READY_FOR_DISPATCH],
            active_delivery_assignment__isnull=True,
        ).exclude(
            delivery_assignments__status=DeliveryAssignmentStatus.DELIVERED
        ).select_related('parent_order', 'store', 'vendor')[:30]
        for sub in unqueued:
            DeliveryDispatchService.ensure_assignment_for_suborder(sub)

        qs = DeliveryAssignment.objects.select_related(
            'parent_order', 'sub_order', 'agent'
        ).order_by('-created_at')

        st = (self.request.query_params.get('status') or '').strip().upper()
        if st == 'ACTIVE':
            qs = qs.filter(status__in=RIDER_ACTIVE_WORKLOAD_STATUSES)
        elif st == 'PENDING':
            qs = qs.filter(status=DeliveryAssignmentStatus.PENDING_ASSIGNMENT)
        elif st == 'FAILED':
            qs = qs.filter(status__in=[DeliveryAssignmentStatus.DELIVERY_FAILED, DeliveryAssignmentStatus.RETURN_TO_VENDOR])
        elif st and st != 'ALL' and st in DeliveryAssignmentStatus.values:
            qs = qs.filter(status=st)

        rider_id = self.request.query_params.get('rider_id')
        if rider_id:
            qs = qs.filter(agent_id=rider_id)

        search = (self.request.query_params.get('search') or '').strip()
        if search:
            qs = qs.filter(
                Q(assignment_number__icontains=search)
                | Q(parent_order__order_number__icontains=search)
                | Q(sub_order__sub_order_number__icontains=search)
                | Q(pickup_store_name__icontains=search)
                | Q(recipient_name__icontains=search)
                | Q(agent__full_name__icontains=search)
            )
        return qs

    def post(self, request, *args, **kwargs):
        target_id = request.data.get('assignment_id') or request.data.get('sub_order_id')
        agent_id = request.data.get('rider_id') or request.data.get('agent_id')
        if not target_id or not agent_id:
            return Response(
                {'success': False, 'detail': 'assignment_id (or sub_order_id) and rider_id are required.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            asg = DeliveryDispatchService.assign_rider(
                target_id=target_id,
                agent_id=agent_id,
                admin_user=request.user,
                remarks=request.data.get('remarks', ''),
            )
            return Response(
                {'success': True, 'assignment': DeliveryAssignmentDetailSerializer(asg).data},
                status=status.HTTP_201_CREATED,
            )
        except (ValueError, DeliveryAgent.DoesNotExist) as exc:
            return Response({'success': False, 'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)


class AdminDeliveryDispatchQueueView(APIView):
    """
    Returns sub-orders/assignments eligible for dispatch along with ranked eligible riders
    including real distance to pickup when rider coordinates exist.
    """
    permission_classes = [IsPlatformAdmin]

    def get(self, request):
        # Queue any packed or ready suborders
        ready_subs = VendorSubOrder.objects.filter(
            status__in=[OrderStatus.CONFIRMED, OrderStatus.PROCESSING, OrderStatus.PACKED, OrderStatus.READY_FOR_DISPATCH],
            active_delivery_assignment__isnull=True,
        ).exclude(
            delivery_assignments__status=DeliveryAssignmentStatus.DELIVERED
        ).select_related('parent_order', 'store', 'vendor')[:50]
        for sub in ready_subs:
            if sub.status in [OrderStatus.PACKED, OrderStatus.READY_FOR_DISPATCH]:
                DeliveryDispatchService.ensure_assignment_for_suborder(sub)

        queue_assignments = DeliveryAssignment.objects.filter(
            status__in=[
                DeliveryAssignmentStatus.PENDING_ASSIGNMENT,
                DeliveryAssignmentStatus.ASSIGNED_TO_RIDER,
                DeliveryAssignmentStatus.DELIVERY_FAILED,
            ]
        ).select_related('parent_order', 'sub_order', 'agent').order_by('-created_at')

        # Also return confirmed suborders still being prepared by vendors so admin has full visibility
        prep_suborders = VendorSubOrder.objects.filter(
            status__in=[OrderStatus.CONFIRMED, OrderStatus.PROCESSING],
            active_delivery_assignment__isnull=True,
        ).select_related('parent_order', 'store', 'vendor').order_by('-created_at')[:30]

        eligible = DeliveryDispatchService.list_eligible_riders()
        riders_payload = [
            {
                **DeliveryAgentListSerializer(item['agent']).data,
                'active_count': item['active_count'],
                'has_capacity': item['has_capacity'],
            }
            for item in eligible
        ]

        return Response({
            'success': True,
            'queue': DeliveryAssignmentListSerializer(queue_assignments, many=True).data,
            'preparing_suborders': [
                {
                    'sub_order_id': str(s.id),
                    'sub_order_number': s.sub_order_number,
                    'order_number': s.parent_order.order_number,
                    'status': s.status,
                    'store_name': s.store_name_snapshot or (s.store.name if s.store else s.vendor.business_name),
                    'order_value': float(s.subtotal),
                    'payment_method': s.parent_order.payment_method,
                    'created_at': s.created_at.isoformat(),
                }
                for s in prep_suborders
            ],
            'eligible_riders': riders_payload,
        })


class AdminDeliveryAssignmentDetailView(APIView):
    """Retrieve assignment detail + ranked eligible riders with real distance from pickup."""
    permission_classes = [IsPlatformAdmin]

    def get(self, request, id):
        asg = (
            DeliveryAssignment.objects.select_related('parent_order', 'sub_order', 'agent')
            .prefetch_related('status_history', 'attempts', 'sub_order__items')
            .filter(id=id)
            .first()
        )
        if not asg:
            return Response({'success': False, 'detail': 'Assignment not found.'}, status=status.HTTP_404_NOT_FOUND)

        eligible = DeliveryDispatchService.list_eligible_riders(asg)
        eligible_payload = [
            {
                **DeliveryAgentListSerializer(item['agent']).data,
                'active_count': item['active_count'],
                'has_capacity': item['has_capacity'],
                'distance_km': item['distance_km'],
            }
            for item in eligible
        ]
        return Response({
            'success': True,
            'assignment': DeliveryAssignmentDetailSerializer(asg).data,
            'eligible_riders': eligible_payload,
        })


class AdminDeliveryAutoAssignView(APIView):
    permission_classes = [IsPlatformAdmin]

    def post(self, request, id):
        try:
            asg = DeliveryDispatchService.auto_assign_rider(id, request.user)
            return Response({'success': True, 'assignment': DeliveryAssignmentDetailSerializer(asg).data})
        except ValueError as exc:
            return Response({'success': False, 'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)


class AdminDeliveryReassignView(APIView):
    permission_classes = [IsPlatformAdmin]

    def post(self, request, id):
        agent_id = request.data.get('rider_id') or request.data.get('agent_id')
        if not agent_id:
            return Response({'success': False, 'detail': 'rider_id is required.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            asg = DeliveryDispatchService.assign_rider(
                target_id=id,
                agent_id=agent_id,
                admin_user=request.user,
                remarks=request.data.get('remarks', 'Reassigned by Dispatch Admin'),
                is_reassign=True,
            )
            return Response({'success': True, 'assignment': DeliveryAssignmentDetailSerializer(asg).data})
        except (ValueError, DeliveryAgent.DoesNotExist) as exc:
            return Response({'success': False, 'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)


class AdminDeliveryCancelView(APIView):
    permission_classes = [IsPlatformAdmin]

    def post(self, request, id):
        try:
            asg = DeliveryDispatchService.cancel_assignment(
                assignment_id=id,
                admin_user=request.user,
                reason=request.data.get('reason', ''),
            )
            return Response({'success': True, 'assignment': DeliveryAssignmentDetailSerializer(asg).data})
        except DeliveryAssignment.DoesNotExist:
            return Response({'success': False, 'detail': 'Assignment not found.'}, status=status.HTTP_404_NOT_FOUND)
        except ValueError as exc:
            return Response({'success': False, 'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)


class AdminFleetLocationsView(APIView):
    """
    Live GPS locations of actual online/active riders + active assignment pickup/dropoff coords.
    Never fabricates coordinates; marks stale coordinates explicitly.
    """
    permission_classes = [IsPlatformAdmin]

    def get(self, request):
        cfg = DeliverySettings.get_active()
        now = timezone.now()
        agents = DeliveryAgent.objects.filter(
            verification_status=RiderVerificationStatus.APPROVED,
            account_status=RiderAccountStatus.ACTIVE,
        ).order_by('-is_online', '-last_location_at')

        riders_data = []
        for ag in agents:
            active_asg = (
                DeliveryAssignment.objects.filter(agent=ag, status__in=RIDER_ACTIVE_WORKLOAD_STATUSES)
                .select_related('parent_order', 'sub_order')
                .order_by('-assigned_at')
                .first()
            )
            is_stale = (
                not ag.last_location_at
                or (now - ag.last_location_at).total_seconds() > cfg.gps_stale_threshold_seconds
            )
            trail = []
            if active_asg:
                trail_qs = RiderLocation.objects.filter(assignment=active_asg).order_by('-recorded_at')[:30]
                trail = [
                    {
                        'lat': float(loc.latitude),
                        'lng': float(loc.longitude),
                        'speed_kmh': float(loc.speed_kmh),
                        'recorded_at': loc.recorded_at.isoformat(),
                    }
                    for loc in reversed(list(trail_qs))
                ]

            riders_data.append({
                'id': str(ag.id),
                'rider_code': ag.rider_code,
                'full_name': ag.full_name,
                'phone': ag.phone,
                'vehicle_type': ag.vehicle_type,
                'vehicle_number': ag.vehicle_number,
                'is_online': ag.is_online,
                'availability_status': ag.availability_status,
                'location_sharing_enabled': ag.location_sharing_enabled,
                'current_lat': float(ag.current_lat) if (ag.current_lat is not None and ag.location_sharing_enabled) else None,
                'current_lng': float(ag.current_lng) if (ag.current_lng is not None and ag.location_sharing_enabled) else None,
                'last_location_at': ag.last_location_at.isoformat() if ag.last_location_at else None,
                'is_gps_stale': is_stale,
                'active_assignment': DeliveryAssignmentListSerializer(active_asg).data if active_asg else None,
                'route_trail': trail,
            })

        return Response({
            'success': True,
            'gps_update_interval_seconds': cfg.gps_update_interval_seconds,
            'gps_stale_threshold_seconds': cfg.gps_stale_threshold_seconds,
            'riders': riders_data,
        })


class AdminRiderEarningsListView(generics.ListAPIView):
    """List rider earnings for financial payout governance."""
    permission_classes = [IsFinanceOrSuperAdmin | IsPlatformAdmin]
    serializer_class = RiderEarningSerializer
    pagination_class = StandardResultsSetPagination

    def get_queryset(self):
        qs = RiderEarning.objects.select_related('agent', 'assignment', 'assignment__parent_order').order_by('-created_at')
        st = (self.request.query_params.get('status') or '').strip().upper()
        if st and st != 'ALL':
            qs = qs.filter(status=st)
        rider_id = self.request.query_params.get('rider_id')
        if rider_id:
            qs = qs.filter(agent_id=rider_id)
        return qs


class AdminRiderEarningPayView(APIView):
    permission_classes = [IsFinanceOrSuperAdmin]

    def post(self, request, id):
        try:
            earning = RiderFinanceService.mark_earning_paid(
                earning_id=id,
                admin_user=request.user,
                payout_reference=request.data.get('payout_reference', ''),
                remarks=request.data.get('remarks', ''),
            )
            return Response({'success': True, 'earning': RiderEarningSerializer(earning).data})
        except RiderEarning.DoesNotExist:
            return Response({'success': False, 'detail': 'Earning record not found.'}, status=status.HTTP_404_NOT_FOUND)


class AdminCODSettlementListView(generics.ListAPIView):
    """List COD cash settlements submitted by riders."""
    permission_classes = [IsFinanceOrSuperAdmin | IsPlatformAdmin]
    serializer_class = CODSettlementSerializer
    pagination_class = StandardResultsSetPagination

    def get_queryset(self):
        qs = CODSettlement.objects.select_related('agent', 'verified_by').prefetch_related(
            'items', 'items__assignment', 'items__assignment__parent_order'
        ).order_by('-submitted_at')
        st = (self.request.query_params.get('status') or '').strip().upper()
        if st and st != 'ALL':
            qs = qs.filter(status=st)
        rider_id = self.request.query_params.get('rider_id')
        if rider_id:
            qs = qs.filter(agent_id=rider_id)
        return qs


class AdminCODSettlementVerifyView(APIView):
    permission_classes = [IsFinanceOrSuperAdmin]
    approve_action = True

    def post(self, request, id):
        try:
            settlement = RiderFinanceService.verify_cod_settlement(
                settlement_id=id,
                admin_user=request.user,
                approve=self.approve_action,
                remarks=request.data.get('remarks', ''),
            )
            return Response({'success': True, 'settlement': CODSettlementSerializer(settlement).data})
        except CODSettlement.DoesNotExist:
            return Response({'success': False, 'detail': 'COD settlement not found.'}, status=status.HTTP_404_NOT_FOUND)
        except ValueError as exc:
            return Response({'success': False, 'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)


class AdminDeliveryReportsView(APIView):
    """
    Comprehensive delivery, rider performance, COD collection, and earnings analytics & CSV export.
    """
    permission_classes = [IsPlatformAdmin]

    def get(self, request):
        date_from = parse_date(request.query_params.get('from', '') or '')
        date_to = parse_date(request.query_params.get('to', '') or '')
        rider_id = request.query_params.get('rider_id')
        status_filter = (request.query_params.get('status') or '').strip().upper()
        export_fmt = (request.query_params.get('export') or '').strip().lower()

        qs = DeliveryAssignment.objects.select_related('parent_order', 'sub_order', 'agent').order_by('-created_at')
        if date_from:
            qs = qs.filter(created_at__date__gte=date_from)
        if date_to:
            qs = qs.filter(created_at__date__lte=date_to)
        if rider_id:
            qs = qs.filter(agent_id=rider_id)
        if status_filter and status_filter != 'ALL':
            qs = qs.filter(status=status_filter)

        if export_fmt == 'csv':
            response = HttpResponse(content_type='text/csv')
            response['Content-Disposition'] = 'attachment; filename="oyopasal-delivery-report.csv"'
            writer = csv.writer(response)
            writer.writerow([
                'Assignment Number', 'Order Number', 'Sub-Order', 'Store', 'Customer',
                'Rider Code', 'Rider Name', 'Status', 'Payment Method', 'COD Amount',
                'COD Collected', 'Rider Earning', 'Assigned At', 'Completed At',
            ])
            for a in qs[:2000]:
                writer.writerow([
                    a.assignment_number,
                    a.parent_order.order_number if a.parent_order else '',
                    a.sub_order.sub_order_number if a.sub_order else '',
                    a.pickup_store_name,
                    a.recipient_name,
                    a.agent.rider_code if a.agent else '',
                    a.agent.full_name if a.agent else 'Unassigned',
                    a.status,
                    a.payment_method,
                    f"{a.cod_amount:.2f}",
                    'YES' if a.cod_collected else 'NO',
                    f"{a.rider_earning_amount:.2f}",
                    a.assigned_at.isoformat() if a.assigned_at else '',
                    a.completed_at.isoformat() if a.completed_at else '',
                ])
            return response

        total = qs.count()
        completed = qs.filter(status=DeliveryAssignmentStatus.DELIVERED).count()
        failed = qs.filter(status__in=[DeliveryAssignmentStatus.DELIVERY_FAILED, DeliveryAssignmentStatus.RETURN_TO_VENDOR]).count()
        cancelled = qs.filter(status=DeliveryAssignmentStatus.CANCELLED).count()
        cod_collected_total = qs.filter(payment_method='COD', cod_collected=True).aggregate(s=Sum('cod_amount'))['s'] or 0
        cod_settled_total = qs.filter(
            payment_method='COD',
            cod_settlement_item__settlement__status=CODSettlementStatus.VERIFIED,
        ).aggregate(s=Sum('cod_amount'))['s'] or 0
        earnings_total = RiderEarning.objects.filter(assignment__in=qs).aggregate(s=Sum('net_earning'))['s'] or 0

        completed_items = list(qs.filter(status=DeliveryAssignmentStatus.DELIVERED, completed_at__isnull=False)[:200])
        durations = [
            max(0.0, (x.completed_at - (x.assigned_at or x.created_at)).total_seconds() / 60.0)
            for x in completed_items
        ]
        avg_duration = round(sum(durations) / len(durations), 1) if durations else 0.0

        cfg = DeliverySettings.get_active()
        delayed_count = qs.filter(
            status__in=RIDER_ACTIVE_WORKLOAD_STATUSES,
            created_at__lt=timezone.now() - timezone.timedelta(minutes=cfg.delivery_delay_threshold_minutes),
        ).count()

        # Per-rider breakdown
        rider_perf = []
        for ag in DeliveryAgent.objects.all().order_by('-total_deliveries')[:50]:
            ag_qs = qs.filter(agent=ag)
            ag_total = ag_qs.count()
            ag_done = ag_qs.filter(status=DeliveryAssignmentStatus.DELIVERED).count()
            ag_fail = ag_qs.filter(status__in=[DeliveryAssignmentStatus.DELIVERY_FAILED, DeliveryAssignmentStatus.RETURN_TO_VENDOR]).count()
            ag_earn = RiderEarning.objects.filter(assignment__in=ag_qs).aggregate(s=Sum('net_earning'))['s'] or 0
            ag_cod = ag_qs.filter(payment_method='COD', cod_collected=True).aggregate(s=Sum('cod_amount'))['s'] or 0
            rider_perf.append({
                'id': str(ag.id),
                'rider_code': ag.rider_code,
                'full_name': ag.full_name,
                'availability_status': ag.availability_status,
                'is_online': ag.is_online,
                'total_assignments': ag_total,
                'completed_deliveries': ag_done,
                'failed_deliveries': ag_fail,
                'success_rate': round((ag_done / ag_total) * 100, 1) if ag_total > 0 else 0.0,
                'earnings_total': float(ag_earn),
                'cod_collected': float(ag_cod),
                'rating': float(ag.rating),
            })

        return Response({
            'success': True,
            'summary': {
                'total_deliveries': total,
                'completed_deliveries': completed,
                'failed_deliveries': failed,
                'cancelled_deliveries': cancelled,
                'delayed_deliveries': delayed_count,
                'avg_delivery_minutes': avg_duration,
                'cod_collected_total': float(cod_collected_total),
                'cod_verified_settled_total': float(cod_settled_total),
                'cod_pending_total': float(Decimal(str(cod_collected_total)) - Decimal(str(cod_settled_total))),
                'rider_earnings_total': float(earnings_total),
            },
            'rider_performance': rider_perf,
            'recent_deliveries': DeliveryAssignmentListSerializer(qs[:50], many=True).data,
        })


class AdminDeliverySettingsView(APIView):
    """Get or update platform-wide delivery commission rules, OTP policy, and GPS thresholds."""
    permission_classes = [IsPlatformAdmin]

    def get(self, request):
        cfg = DeliverySettings.get_active()
        return Response({'success': True, 'settings': DeliverySettingsSerializer(cfg).data})

    def patch(self, request):
        cfg = DeliverySettings.get_active()
        serializer = DeliverySettingsSerializer(cfg, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save(updated_by=request.user)
        return Response({'success': True, 'settings': serializer.data})
