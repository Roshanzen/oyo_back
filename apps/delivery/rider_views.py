from decimal import Decimal
from django.db.models import Q, Sum
from django.utils import timezone
from rest_framework import generics, status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.pagination import StandardResultsSetPagination
from apps.common.permissions import IsApprovedRider
from apps.delivery.models import (
    CODSettlement,
    CODSettlementStatus,
    DeliveryAssignment,
    DeliveryAssignmentStatus,
    DeliverySettings,
    RIDER_ACTIVE_WORKLOAD_STATUSES,
    RiderEarning,
)
from apps.delivery.serializers import (
    CODSettlementSerializer,
    DeliveryAgentDetailSerializer,
    DeliveryAssignmentDetailSerializer,
    DeliveryAssignmentListSerializer,
    RiderEarningSerializer,
)
from apps.delivery.services import (
    DeliveryLifecycleService,
    RiderFinanceService,
    RiderTelemetryService,
)
from apps.notifications.models import Notification


class RiderDashboardView(APIView):
    """Personal dashboard metrics for the authenticated approved Rider."""
    permission_classes = [IsApprovedRider]

    def get(self, request):
        agent = request.user.delivery_agent
        now = timezone.now()
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        week_start = today_start - timezone.timedelta(days=today_start.weekday())
        month_start = today_start.replace(day=1)

        completed_today = DeliveryAssignment.objects.filter(
            agent=agent,
            status=DeliveryAssignmentStatus.DELIVERED,
            completed_at__gte=today_start,
        ).count()
        pending_requests = DeliveryAssignment.objects.filter(
            agent=agent,
            status=DeliveryAssignmentStatus.ASSIGNED_TO_RIDER,
        ).count()
        active_deliveries = DeliveryAssignment.objects.filter(
            agent=agent,
            status__in=[
                DeliveryAssignmentStatus.RIDER_ACCEPTED,
                DeliveryAssignmentStatus.ARRIVED_AT_PICKUP,
                DeliveryAssignmentStatus.PICKED_UP,
                DeliveryAssignmentStatus.OUT_FOR_DELIVERY,
                DeliveryAssignmentStatus.ARRIVED_AT_CUSTOMER,
            ],
        ).count()

        earn_qs = RiderEarning.objects.filter(agent=agent)
        daily_earn = earn_qs.filter(created_at__gte=today_start).aggregate(s=Sum('net_earning'))['s'] or 0
        weekly_earn = earn_qs.filter(created_at__gte=week_start).aggregate(s=Sum('net_earning'))['s'] or 0
        monthly_earn = earn_qs.filter(created_at__gte=month_start).aggregate(s=Sum('net_earning'))['s'] or 0
        pending_earn = earn_qs.filter(status='PENDING').aggregate(s=Sum('net_earning'))['s'] or 0
        paid_earn = earn_qs.filter(status='PAID').aggregate(s=Sum('net_earning'))['s'] or 0

        cod_unsettled = DeliveryAssignment.objects.filter(
            agent=agent,
            payment_method='COD',
            status=DeliveryAssignmentStatus.DELIVERED,
            cod_collected=True,
            cod_settlement_item__isnull=True,
        ).aggregate(s=Sum('cod_amount'))['s'] or 0

        unread_notifications = Notification.objects.filter(recipient=request.user, is_read=False).count()
        cfg = DeliverySettings.get_active()

        active_list = DeliveryAssignment.objects.filter(
            agent=agent,
            status__in=RIDER_ACTIVE_WORKLOAD_STATUSES,
        ).select_related('parent_order', 'sub_order').order_by('-assigned_at')

        return Response({
            'success': True,
            'rider': DeliveryAgentDetailSerializer(agent).data,
            'stats': {
                'today_completed': completed_today,
                'pending_requests': pending_requests,
                'active_assignments': active_deliveries,
                'total_deliveries': agent.total_deliveries,
                'failed_deliveries': agent.failed_deliveries,
                'unread_notifications': unread_notifications,
            },
            'earnings': {
                'daily': float(daily_earn),
                'weekly': float(weekly_earn),
                'monthly': float(monthly_earn),
                'pending': float(pending_earn),
                'paid': float(paid_earn),
            },
            'cod_pending_settlement': float(cod_unsettled),
            'gps_update_interval_seconds': cfg.gps_update_interval_seconds,
            'active_assignments': DeliveryAssignmentListSerializer(active_list, many=True).data,
        })


class RiderProfileView(APIView):
    """Get or update the authenticated rider's personal profile settings."""
    permission_classes = [IsApprovedRider]

    def get(self, request):
        agent = request.user.delivery_agent
        return Response({'success': True, 'rider': DeliveryAgentDetailSerializer(agent).data})

    def patch(self, request):
        agent = request.user.delivery_agent
        if 'location_sharing_enabled' in request.data:
            agent.location_sharing_enabled = bool(request.data['location_sharing_enabled'])
        if 'address' in request.data and str(request.data['address']).strip():
            agent.address = str(request.data['address']).strip()
        agent.save()
        return Response({'success': True, 'rider': DeliveryAgentDetailSerializer(agent).data})


class RiderAvailabilityView(APIView):
    """Toggle rider online/offline and availability status."""
    permission_classes = [IsApprovedRider]

    def post(self, request):
        return self._update(request)

    def patch(self, request):
        return self._update(request)

    def _update(self, request):
        agent = request.user.delivery_agent
        try:
            updated = RiderTelemetryService.set_availability(
                agent=agent,
                is_online=request.data.get('is_online'),
                availability_status=request.data.get('availability_status'),
                location_sharing_enabled=request.data.get('location_sharing_enabled'),
            )
            return Response({
                'success': True,
                'is_online': updated.is_online,
                'availability_status': updated.availability_status,
                'location_sharing_enabled': updated.location_sharing_enabled,
            })
        except ValueError as exc:
            return Response({'success': False, 'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)


class RiderLocationUpdateView(APIView):
    """Securely ingest real device GPS coordinates from the authenticated rider."""
    permission_classes = [IsApprovedRider]

    def post(self, request):
        agent = request.user.delivery_agent
        lat = request.data.get('lat') if request.data.get('lat') is not None else request.data.get('latitude')
        lng = request.data.get('lng') if request.data.get('lng') is not None else request.data.get('longitude')
        try:
            res = RiderTelemetryService.record_location(
                agent=agent,
                latitude=lat,
                longitude=lng,
                speed_kmh=request.data.get('speed_kmh', 0),
                heading=request.data.get('heading'),
                accuracy_meters=request.data.get('accuracy_meters'),
                assignment_id=request.data.get('assignment_id'),
            )
            return Response({'success': True, **res})
        except ValueError as exc:
            return Response({'success': False, 'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)


class RiderAssignmentListView(generics.ListAPIView):
    """List assignments strictly belonging to the authenticated rider."""
    permission_classes = [IsApprovedRider]
    serializer_class = DeliveryAssignmentListSerializer
    pagination_class = StandardResultsSetPagination

    def get_queryset(self):
        agent = self.request.user.delivery_agent
        qs = DeliveryAssignment.objects.filter(agent=agent).select_related(
            'parent_order', 'sub_order'
        ).order_by('-assigned_at', '-created_at')

        scope = (self.request.query_params.get('scope') or '').strip().lower()
        if scope == 'pending':
            qs = qs.filter(status=DeliveryAssignmentStatus.ASSIGNED_TO_RIDER)
        elif scope == 'active':
            qs = qs.filter(status__in=RIDER_ACTIVE_WORKLOAD_STATUSES)
        elif scope == 'history':
            qs = qs.filter(
                status__in=[
                    DeliveryAssignmentStatus.DELIVERED,
                    DeliveryAssignmentStatus.DELIVERY_FAILED,
                    DeliveryAssignmentStatus.RETURN_TO_VENDOR,
                    DeliveryAssignmentStatus.CANCELLED,
                ]
            )
        st = (self.request.query_params.get('status') or '').strip().upper()
        if st and st != 'ALL':
            qs = qs.filter(status=st)
        return qs


class RiderAssignmentDetailView(APIView):
    """Retrieve single assignment detail, strictly enforcing object-level rider ownership."""
    permission_classes = [IsApprovedRider]

    def get(self, request, id):
        agent = request.user.delivery_agent
        asg = (
            DeliveryAssignment.objects.select_related('parent_order', 'sub_order', 'agent')
            .prefetch_related('status_history', 'attempts', 'sub_order__items')
            .filter(id=id)
            .first()
        )
        if not asg:
            return Response({'success': False, 'detail': 'Assignment not found.'}, status=status.HTTP_404_NOT_FOUND)
        if asg.agent_id != agent.id:
            return Response({'success': False, 'detail': 'You do not have permission to view another rider’s assignment.'}, status=status.HTTP_403_FORBIDDEN)
        return Response({'success': True, 'assignment': DeliveryAssignmentDetailSerializer(asg).data})


class BaseRiderAssignmentActionView(APIView):
    permission_classes = [IsApprovedRider]

    def handle_error(self, exc):
        if isinstance(exc, PermissionError):
            return Response({'success': False, 'detail': str(exc)}, status=status.HTTP_403_FORBIDDEN)
        return Response({'success': False, 'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)


class RiderAcceptAssignmentView(BaseRiderAssignmentActionView):
    def post(self, request, id):
        try:
            asg = DeliveryLifecycleService.accept_assignment(id, request.user.delivery_agent, request.user)
            return Response({'success': True, 'assignment': DeliveryAssignmentDetailSerializer(asg).data})
        except (PermissionError, ValueError) as exc:
            return self.handle_error(exc)


class RiderRejectAssignmentView(BaseRiderAssignmentActionView):
    def post(self, request, id):
        try:
            asg = DeliveryLifecycleService.reject_assignment(
                id, request.user.delivery_agent, request.user, request.data.get('reason', '')
            )
            return Response({'success': True, 'assignment': DeliveryAssignmentDetailSerializer(asg).data})
        except (PermissionError, ValueError) as exc:
            return self.handle_error(exc)


class RiderArrivedPickupView(BaseRiderAssignmentActionView):
    def post(self, request, id):
        try:
            asg = DeliveryLifecycleService.mark_arrived_at_pickup(
                id,
                request.user.delivery_agent,
                request.user,
                lat=request.data.get('lat'),
                lng=request.data.get('lng'),
            )
            return Response({'success': True, 'assignment': DeliveryAssignmentDetailSerializer(asg).data})
        except (PermissionError, ValueError) as exc:
            return self.handle_error(exc)


class RiderPickupView(BaseRiderAssignmentActionView):
    def post(self, request, id):
        try:
            asg = DeliveryLifecycleService.confirm_pickup(
                id,
                request.user.delivery_agent,
                request.user,
                lat=request.data.get('lat'),
                lng=request.data.get('lng'),
            )
            return Response({'success': True, 'assignment': DeliveryAssignmentDetailSerializer(asg).data})
        except (PermissionError, ValueError) as exc:
            return self.handle_error(exc)


class RiderStartDeliveryView(BaseRiderAssignmentActionView):
    def post(self, request, id):
        try:
            asg = DeliveryLifecycleService.start_delivery(
                id,
                request.user.delivery_agent,
                request.user,
                lat=request.data.get('lat'),
                lng=request.data.get('lng'),
            )
            return Response({'success': True, 'assignment': DeliveryAssignmentDetailSerializer(asg).data})
        except (PermissionError, ValueError) as exc:
            return self.handle_error(exc)


class RiderArrivedCustomerView(BaseRiderAssignmentActionView):
    def post(self, request, id):
        try:
            asg = DeliveryLifecycleService.mark_arrived_at_customer(
                id,
                request.user.delivery_agent,
                request.user,
                lat=request.data.get('lat'),
                lng=request.data.get('lng'),
            )
            return Response({'success': True, 'assignment': DeliveryAssignmentDetailSerializer(asg).data})
        except (PermissionError, ValueError) as exc:
            return self.handle_error(exc)


class RiderResendOTPView(BaseRiderAssignmentActionView):
    def post(self, request, id):
        try:
            res = DeliveryLifecycleService.resend_otp(id, request.user.delivery_agent, request.user)
            return Response({'success': True, **res})
        except (PermissionError, ValueError) as exc:
            return self.handle_error(exc)


class RiderCompleteDeliveryView(BaseRiderAssignmentActionView):
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def post(self, request, id):
        cod_flag = request.data.get('cod_collected', True)
        if isinstance(cod_flag, str):
            cod_flag = cod_flag.lower() in ['true', '1', 'yes']
        try:
            asg = DeliveryLifecycleService.complete_delivery(
                assignment_id=id,
                agent=request.user.delivery_agent,
                user=request.user,
                otp_code=request.data.get('otp_code', ''),
                recipient_name=request.data.get('recipient_name', ''),
                notes=request.data.get('notes', ''),
                photo_file=request.FILES.get('photo'),
                lat=request.data.get('lat'),
                lng=request.data.get('lng'),
                cod_collected=bool(cod_flag),
            )
            return Response({'success': True, 'assignment': DeliveryAssignmentDetailSerializer(asg).data})
        except (PermissionError, ValueError) as exc:
            return self.handle_error(exc)


class RiderFailedDeliveryView(BaseRiderAssignmentActionView):
    def post(self, request, id):
        rtv = request.data.get('return_to_vendor', False)
        if isinstance(rtv, str):
            rtv = rtv.lower() in ['true', '1', 'yes']
        try:
            asg = DeliveryLifecycleService.report_failed_delivery(
                assignment_id=id,
                agent=request.user.delivery_agent,
                user=request.user,
                failure_reason=request.data.get('failure_reason', ''),
                explanation=request.data.get('explanation', ''),
                return_to_vendor=bool(rtv),
                lat=request.data.get('lat'),
                lng=request.data.get('lng'),
            )
            return Response({'success': True, 'assignment': DeliveryAssignmentDetailSerializer(asg).data})
        except (PermissionError, ValueError) as exc:
            return self.handle_error(exc)


class RiderEarningsListView(APIView):
    """List personal delivery commission earnings for the authenticated rider."""
    permission_classes = [IsApprovedRider]

    def get(self, request):
        agent = request.user.delivery_agent
        qs = RiderEarning.objects.filter(agent=agent).select_related('assignment', 'assignment__parent_order').order_by('-created_at')
        now = timezone.now()
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        week_start = today_start - timezone.timedelta(days=today_start.weekday())
        month_start = today_start.replace(day=1)

        return Response({
            'success': True,
            'summary': {
                'completed_deliveries': agent.total_deliveries,
                'daily': float(qs.filter(created_at__gte=today_start).aggregate(s=Sum('net_earning'))['s'] or 0),
                'weekly': float(qs.filter(created_at__gte=week_start).aggregate(s=Sum('net_earning'))['s'] or 0),
                'monthly': float(qs.filter(created_at__gte=month_start).aggregate(s=Sum('net_earning'))['s'] or 0),
                'pending': float(qs.filter(status='PENDING').aggregate(s=Sum('net_earning'))['s'] or 0),
                'paid': float(qs.filter(status='PAID').aggregate(s=Sum('net_earning'))['s'] or 0),
            },
            'results': RiderEarningSerializer(qs[:100], many=True).data,
        })


class RiderCODSettlementListCreateView(APIView):
    """
    View COD summary (collected, unsettled, pending verification, verified settlements)
    and submit new COD settlement batches.
    """
    permission_classes = [IsApprovedRider]

    def get(self, request):
        agent = request.user.delivery_agent
        unsettled = DeliveryAssignment.objects.filter(
            agent=agent,
            payment_method='COD',
            status=DeliveryAssignmentStatus.DELIVERED,
            cod_collected=True,
            cod_settlement_item__isnull=True,
        ).select_related('parent_order', 'sub_order').order_by('-completed_at')

        settlements = CODSettlement.objects.filter(agent=agent).prefetch_related(
            'items', 'items__assignment', 'items__assignment__parent_order'
        ).order_by('-submitted_at')

        total_collected = DeliveryAssignment.objects.filter(
            agent=agent, payment_method='COD', status=DeliveryAssignmentStatus.DELIVERED, cod_collected=True
        ).aggregate(s=Sum('cod_amount'))['s'] or 0
        total_verified = settlements.filter(status=CODSettlementStatus.VERIFIED).aggregate(s=Sum('total_cod_amount'))['s'] or 0
        total_pending_verif = settlements.filter(status=CODSettlementStatus.PENDING).aggregate(s=Sum('total_cod_amount'))['s'] or 0
        unsettled_amt = unsettled.aggregate(s=Sum('cod_amount'))['s'] or 0

        return Response({
            'success': True,
            'summary': {
                'total_cod_collected': float(total_collected),
                'unsettled_cod': float(unsettled_amt),
                'pending_verification': float(total_pending_verif),
                'verified_settled': float(total_verified),
            },
            'unsettled_assignments': DeliveryAssignmentListSerializer(unsettled, many=True).data,
            'settlements': CODSettlementSerializer(settlements[:50], many=True).data,
        })

    def post(self, request):
        agent = request.user.delivery_agent
        assignment_ids = request.data.get('assignment_ids') or []
        settlement = RiderFinanceService.submit_cod_settlement(
            agent=agent,
            assignment_ids=assignment_ids,
            user=request.user,
            remarks=request.data.get('remarks', ''),
        )
        return Response({
            'success': True,
            'message': f"COD settlement {settlement.settlement_reference} submitted for verification.",
            'settlement': CODSettlementSerializer(settlement).data,
        }, status=status.HTTP_201_CREATED)
