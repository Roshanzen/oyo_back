import uuid
from decimal import Decimal
from django.db import transaction
from django.utils import timezone
from apps.orders.models import Order, OrderStatus, OrderStatusHistory
from apps.payments.models import (
    Payment,
    PaymentStatus,
    PaymentProvider,
    FinancialLedgerEntry,
    LedgerEntryType,
    DebitCredit
)
from apps.commissions.models import CommissionRecord, CommissionRule
from apps.payments.gateways import PaymentGatewayFactory

class PaymentProcessingService:
    @classmethod
    @transaction.atomic
    def initiate_order_payment(cls, order: Order, provider: str, return_url: str = 'http://localhost:3000/checkout/success') -> dict:
        """
        Initializes a payment session for an order, storing transaction references
        and returning provider parameters (e.g. form fields or checkout URLs).
        """
        transaction_ref = f"TXN-{timezone.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6].upper()}"
        idempotency_key = f"IDEM-{order.order_number}-{provider}"

        # Get or create payment record
        payment, created = Payment.objects.get_or_create(
            idempotency_key=idempotency_key,
            defaults={
                'order': order,
                'provider': provider,
                'status': PaymentStatus.INITIATED,
                'amount': order.grand_total,
                'currency': order.currency,
                'transaction_reference': transaction_ref,
            }
        )

        gateway = PaymentGatewayFactory.get_gateway(provider)
        init_payload = gateway.initiate(payment, return_url)
        if init_payload.get('pidx') and not payment.gateway_reference:
            payment.gateway_reference = str(init_payload['pidx'])
            payment.save(update_fields=['gateway_reference', 'updated_at'])

        fields = init_payload.get('fields') or {}
        return {
            'payment_id': str(payment.id),
            'order_id': str(order.id),
            'order_number': order.order_number,
            'method': provider,
            'provider': provider,
            'amount': float(payment.amount),
            'currency': payment.currency,
            'transaction_reference': payment.transaction_reference,
            'transaction_uuid': payment.transaction_reference,
            'product_code': fields.get('product_code', ''),
            'signature': fields.get('signature', ''),
            'action_url': init_payload.get('action_url'),
            'payment_url': init_payload.get('payment_url') or init_payload.get('action_url'),
            'pidx': init_payload.get('pidx'),
            'fields': fields,
            'gateway_error': init_payload.get('gateway_error'),
            'status': payment.status,
            'gateway_data': init_payload,
        }

    @classmethod
    def _release_order_reservations(cls, order: Order, reason: str = 'Payment failed/cancelled') -> int:
        from apps.inventory.models import StockReservation
        from apps.inventory.services import InventoryService

        reservation_ids = set(
            StockReservation.objects.filter(
                session_id=order.order_number,
                is_released=False,
                is_committed=False,
            ).values_list('id', flat=True)
        )
        for sub in order.suborders.all():
            for rid in sub.items.exclude(reservation_id__isnull=True).values_list('reservation_id', flat=True):
                reservation_ids.add(rid)

        released_count = 0
        for rid in reservation_ids:
            try:
                if InventoryService.release_reservation(rid):
                    released_count += 1
            except Exception:
                continue
        return released_count

    @classmethod
    def _commit_order_reservations(cls, order: Order) -> int:
        from apps.inventory.models import StockReservation
        from apps.inventory.services import InventoryService

        reservation_ids = set(
            StockReservation.objects.filter(
                session_id=order.order_number,
                is_released=False,
                is_committed=False,
            ).values_list('id', flat=True)
        )
        for sub in order.suborders.all():
            for rid in sub.items.exclude(reservation_id__isnull=True).values_list('reservation_id', flat=True):
                reservation_ids.add(rid)

        committed = 0
        for rid in reservation_ids:
            try:
                if InventoryService.commit_reservation(rid, reference_id=order.order_number, user=order.customer):
                    committed += 1
            except Exception:
                continue
        return committed

    @classmethod
    @transaction.atomic
    def cancel_order_payment(cls, transaction_reference: str = '', order: Order = None, reason: str = 'Cancelled by user') -> Payment:
        if transaction_reference:
            payment = Payment.objects.select_for_update().get(transaction_reference=transaction_reference)
        elif order is not None:
            payment = Payment.objects.select_for_update().filter(order=order).order_by('-created_at').first()
            if not payment:
                payment = Payment.objects.create(
                    order=order,
                    provider=order.payment_method or PaymentProvider.ESEWA,
                    status=PaymentStatus.FAILED,
                    amount=order.grand_total,
                    currency=order.currency,
                    transaction_reference=f"CXL-{order.order_number}",
                    idempotency_key=f"CXL-{order.order_number}",
                )
        else:
            raise Payment.DoesNotExist()

        if payment.status == PaymentStatus.SUCCESS:
            return payment

        payment.status = PaymentStatus.FAILED
        payment.gateway_payload = {'cancelled': True, 'reason': reason}
        payment.save(update_fields=['status', 'gateway_payload', 'updated_at'])

        target_order = payment.order
        if target_order.payment_status != 'PAID':
            target_order.status = OrderStatus.CANCELLED
            target_order.payment_status = 'FAILED'
            target_order.save(update_fields=['status', 'payment_status', 'updated_at'])
            target_order.suborders.update(status=OrderStatus.CANCELLED)
            cls._release_order_reservations(target_order, reason=reason)

        return payment

    @classmethod
    @transaction.atomic
    def verify_order_payment(cls, transaction_reference: str, callback_data: dict) -> Payment:
        """
        Server-side payment verification.
        Applies idempotency protection, records commission ledgers,
        and generates auditable financial entries.
        """
        payment = Payment.objects.select_for_update().get(transaction_reference=transaction_reference)

        # Idempotency guard: If already confirmed, return without duplicate ledger credits
        if payment.status == PaymentStatus.SUCCESS:
            return payment

        gateway = PaymentGatewayFactory.get_gateway(payment.provider)
        verification_result = gateway.verify(payment, callback_data)

        if not verification_result.get('is_valid', False):
            payment.status = PaymentStatus.FAILED
            payment.gateway_payload = callback_data
            payment.save(update_fields=['status', 'gateway_payload', 'updated_at'])
            order = payment.order
            if order.payment_status != 'PAID':
                order.status = OrderStatus.CANCELLED
                order.payment_status = 'FAILED'
                order.save(update_fields=['status', 'payment_status', 'updated_at'])
                order.suborders.update(status=OrderStatus.CANCELLED)
                cls._release_order_reservations(order, reason=verification_result.get('error', 'Verification failed'))
            return payment

        verified_amount = verification_result.get('amount_verified')
        if verified_amount is not None and Decimal(str(verified_amount)) != payment.amount:
            payment.status = PaymentStatus.FAILED
            payment.gateway_payload = callback_data
            payment.save(update_fields=['status', 'gateway_payload', 'updated_at'])
            order = payment.order
            if order.payment_status != 'PAID':
                order.status = OrderStatus.CANCELLED
                order.payment_status = 'FAILED'
                order.save(update_fields=['status', 'payment_status', 'updated_at'])
                order.suborders.update(status=OrderStatus.CANCELLED)
                cls._release_order_reservations(order, reason='Verified amount mismatch')
            return payment

        # Commit held stock reservations cleanly upon verified online payment
        cls._commit_order_reservations(payment.order)

        # Mark Payment Success
        payment.status = PaymentStatus.SUCCESS
        payment.gateway_reference = verification_result.get('gateway_reference', '')
        payment.gateway_payload = callback_data
        payment.verified_at = timezone.now()
        payment.save(update_fields=['status', 'gateway_reference', 'gateway_payload', 'verified_at', 'updated_at'])

        # Update Parent Order
        order = payment.order
        order.payment_status = 'PAID'
        order.payment_method = payment.provider
        if order.status in [OrderStatus.PENDING_PAYMENT, OrderStatus.PAYMENT_PROCESSING]:
            order.status = OrderStatus.CONFIRMED
        order.save(update_fields=['payment_status', 'payment_method', 'status', 'updated_at'])

        # Create Ledger Entry for Customer Inflow
        FinancialLedgerEntry.objects.create(
            entry_type=LedgerEntryType.CUSTOMER_PAYMENT,
            direction=DebitCredit.DEBIT,
            amount=payment.amount,
            order=order,
            reference_id=payment.transaction_reference,
            description=f"Customer inflow received via {payment.provider} for Order {order.order_number}"
        )

        # Process SubOrders, Commissions, and Vendor Payables
        for sub_order in order.suborders.all():
            if sub_order.status in [OrderStatus.PENDING_PAYMENT, OrderStatus.PAYMENT_PROCESSING]:
                sub_order.status = OrderStatus.CONFIRMED
                sub_order.save(update_fields=['status', 'updated_at'])

            # Create or update CommissionRecord
            commission_rec, _ = CommissionRecord.objects.get_or_create(
                sub_order=sub_order,
                defaults={
                    'gross_amount': sub_order.subtotal,
                    'commission_rate': sub_order.commission_rate,
                    'commission_amount': sub_order.commission_amount,
                    'net_vendor_earning': sub_order.vendor_net_amount,
                    'is_settled': False
                }
            )

            # Ledger: Vendor Payable (Credit to vendor)
            FinancialLedgerEntry.objects.create(
                entry_type=LedgerEntryType.VENDOR_PAYABLE,
                direction=DebitCredit.CREDIT,
                amount=sub_order.vendor_net_amount,
                order=order,
                sub_order=sub_order,
                vendor=sub_order.vendor,
                reference_id=sub_order.sub_order_number,
                description=f"Net earnings payable to {sub_order.vendor.business_name}"
            )

            # Ledger: Platform Commission (Credit to platform)
            FinancialLedgerEntry.objects.create(
                entry_type=LedgerEntryType.PLATFORM_COMMISSION,
                direction=DebitCredit.CREDIT,
                amount=sub_order.commission_amount,
                order=order,
                sub_order=sub_order,
                reference_id=sub_order.sub_order_number,
                description=f"Platform commission on SubOrder {sub_order.sub_order_number}"
            )

        # Ledger: Tax Collected
        if order.tax_total > 0:
            FinancialLedgerEntry.objects.create(
                entry_type=LedgerEntryType.TAX,
                direction=DebitCredit.CREDIT,
                amount=order.tax_total,
                order=order,
                reference_id=order.order_number,
                description=f"VAT / Tax collected on Order {order.order_number}"
            )

        # Order timeline
        OrderStatusHistory.objects.create(
            order=order,
            previous_status='UNPAID',
            new_status='PAID',
            remarks=f"Payment verified successfully via {payment.provider}. Ref: {payment.gateway_reference}"
        )

        # Trigger automated vendor email notifications upon confirmed payment
        try:
            from apps.notifications.email import schedule_vendor_order_notification
            schedule_vendor_order_notification(order)
        except Exception as notif_err:
            import logging
            logging.getLogger('apps.notifications.vendor').warning("Vendor notification dispatch error on payment verification: %s", notif_err)

        return payment

