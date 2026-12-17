from rest_framework import generics, status, filters
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated, AllowAny
from drf_spectacular.utils import extend_schema
from apps.common.permissions import IsSuperAdmin, IsFinanceAdmin
from apps.orders.models import Order
from apps.payments.models import Payment, PaymentStatus, FinancialLedgerEntry
from apps.payments.serializers import (
    PaymentSerializer,
    InitiatePaymentSerializer,
    VerifyPaymentSerializer,
    FinancialLedgerEntrySerializer
)
from apps.payments.services import PaymentProcessingService

class PaymentInitiateView(APIView):
    """Initiate payment session with Nepal payment gateway (eSewa, Khalti, or COD)."""
    permission_classes = [IsAuthenticated]

    @extend_schema(
        summary="Initiate Order Payment",
        request=InitiatePaymentSerializer,
        responses={200: dict}
    )
    def post(self, request):
        serializer = InitiatePaymentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            order = Order.objects.get(id=serializer.validated_data['order_id'], customer=request.user)
        except Order.DoesNotExist:
            return Response({
                'success': False,
                'error': {'code': 'NOT_FOUND', 'message': 'Order not found.'}
            }, status=status.HTTP_404_NOT_FOUND)

        result = PaymentProcessingService.initiate_order_payment(
            order=order,
            provider=serializer.validated_data['provider'],
            return_url=serializer.validated_data.get('return_url', 'http://localhost:3000/checkout/success')
        )

        return Response({
            'success': True,
            'message': f"Payment session initialized for {serializer.validated_data['provider']}",
            'data': result,
            **result,
        })


class PaymentVerifyView(APIView):
    """
    Verify payment callback from eSewa, Khalti, or manual verification.
    Applies idempotency protection and updates financial ledger.
    """
    permission_classes = [IsAuthenticated]

    @extend_schema(
        summary="Verify Payment Callback",
        request=VerifyPaymentSerializer,
        responses={200: PaymentSerializer}
    )
    def post(self, request):
        serializer = VerifyPaymentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        ref = serializer.validated_data['transaction_reference']
        data = serializer.validated_data.get('callback_data', {})

        try:
            payment = Payment.objects.get(transaction_reference=ref)
        except Payment.DoesNotExist:
            return Response({
                'success': False,
                'error': {'code': 'NOT_FOUND', 'message': 'Payment transaction reference not found.'}
            }, status=status.HTTP_404_NOT_FOUND)

        if payment.order.customer_id != request.user.id and not (request.user.is_staff or getattr(request.user, 'role', '') in ['SUPER_ADMIN', 'ADMIN']):
            return Response({
                'success': False,
                'error': {'code': 'FORBIDDEN', 'message': 'You do not have permission to verify this payment.'}
            }, status=status.HTTP_403_FORBIDDEN)

        try:
            payment = PaymentProcessingService.verify_order_payment(
                transaction_reference=ref,
                callback_data=data
            )
            is_success = payment.status == PaymentStatus.SUCCESS
            if not is_success:
                return Response({
                    'success': False,
                    'payment_status': payment.status,
                    'transaction_reference': payment.transaction_reference,
                    'order_id': str(payment.order_id),
                    'order_number': payment.order.order_number,
                    'message': 'Payment verification failed or was cancelled. Held inventory reservations have been released.',
                    'data': PaymentSerializer(payment).data,
                }, status=status.HTTP_400_BAD_REQUEST)
            return Response({
                'success': True,
                'payment_status': payment.status,
                'transaction_reference': payment.transaction_reference,
                'order_id': str(payment.order_id),
                'order_number': payment.order.order_number,
                'message': 'Payment verified and confirmed successfully.',
                'data': PaymentSerializer(payment).data
            })
        except Payment.DoesNotExist:
            return Response({
                'success': False,
                'error': {'code': 'NOT_FOUND', 'message': 'Payment transaction reference not found.'}
            }, status=status.HTTP_404_NOT_FOUND)


class PaymentCancelView(APIView):
    """Cancel an unverified gateway payment session and release held StockReservation rows."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        ref = str(request.data.get('transaction_reference') or request.data.get('transaction_uuid') or '').strip()
        order_id = str(request.data.get('order_id') or '').strip()
        reason = str(request.data.get('reason') or 'Cancelled by customer').strip()

        order_obj = None
        if order_id:
            order_obj = Order.objects.filter(id=order_id, customer=request.user).first()
            if not order_obj:
                return Response({'success': False, 'message': 'Order not found.'}, status=status.HTTP_404_NOT_FOUND)

        if ref:
            payment = Payment.objects.filter(transaction_reference=ref).select_related('order').first()
            if not payment:
                return Response({'success': False, 'message': 'Payment transaction not found.'}, status=status.HTTP_404_NOT_FOUND)
            if payment.order.customer_id != request.user.id:
                return Response({'success': False, 'message': 'Forbidden.'}, status=status.HTTP_403_FORBIDDEN)

        try:
            payment = PaymentProcessingService.cancel_order_payment(
                transaction_reference=ref,
                order=order_obj,
                reason=reason,
            )
            return Response({
                'success': True,
                'payment_status': payment.status,
                'order_status': payment.order.status,
                'message': 'Payment cancelled and reserved stock released.',
            })
        except Payment.DoesNotExist:
            return Response({'success': False, 'message': 'Payment transaction not found.'}, status=status.HTTP_404_NOT_FOUND)


class AdminLedgerListView(generics.ListAPIView):
    """Auditable double-entry platform ledger view for Finance Admins."""
    serializer_class = FinancialLedgerEntrySerializer
    permission_classes = [IsSuperAdmin | IsFinanceAdmin]
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ['reference_id', 'description', 'vendor__business_name']
    ordering_fields = ['created_at', 'amount']

    def get_queryset(self):
        return FinancialLedgerEntry.objects.all().select_related('order', 'sub_order', 'vendor')

    @extend_schema(summary="List Financial Ledger Entries (Admin)")
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

