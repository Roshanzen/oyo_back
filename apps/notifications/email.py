import logging
import threading
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import close_old_connections, transaction

logger = logging.getLogger('apps.notifications.vendor')

SYNTHETIC_EMAIL_DOMAINS = (
    '@temp.oyopasal.np',
    '@phone.oyopasal.com',
    '@seller.oyopasal.local',
    '@oyopasal.local',
)


def is_real_notification_email(raw_email: str | None) -> bool:
    """
    Returns True only when raw_email is a syntactically valid, non-synthetic email address.
    Synthetic seller/phone placeholder addresses (.local, @temp.oyopasal.np, @phone.oyopasal.com) are ignored.
    """
    cleaned = str(raw_email or '').strip().lower()
    if not cleaned or '@' not in cleaned:
        return False
    if cleaned.endswith('.local') or any(cleaned.endswith(dom) for dom in SYNTHETIC_EMAIL_DOMAINS):
        return False
    try:
        validate_email(cleaned)
        return True
    except ValidationError:
        return False


def resolve_vendor_notification_email(store, vendor) -> str | None:
    """
    Resolves the best real email address for vendor order alerts:
    1. store.notification_email
    2. vendor.user.email
    3. vendor.recovery_email
    4. store.contact_email
    Ignores synthetic @temp.oyopasal.np / @phone.oyopasal.com / .local placeholders.
    Returns None if no real email address is configured.
    """
    user = getattr(vendor, 'user', None) if vendor else None
    candidates = [
        getattr(store, 'notification_email', None) if store else None,
        getattr(user, 'email', None) if user else None,
        getattr(vendor, 'recovery_email', None) if vendor else None,
        getattr(store, 'contact_email', None) if store else None,
    ]
    for candidate in candidates:
        if is_real_notification_email(candidate):
            return str(candidate).strip().lower()
    return None


def resolve_customer_notification_email(order) -> str | None:
    """Resolves a valid non-synthetic customer email for order confirmation receipts."""
    snap = getattr(order, 'shipping_address_snapshot', None)
    snap_email = snap.get('email') if isinstance(snap, dict) else None
    customer = getattr(order, 'customer', None)
    candidates = [
        getattr(customer, 'email', None) if customer else None,
        snap_email,
    ]
    for candidate in candidates:
        if is_real_notification_email(candidate):
            return str(candidate).strip().lower()
    return None


def send_customer_order_confirmation(order) -> dict:
    """
    Sends a non-blocking HTML + plain-text order confirmation email from DEFAULT_FROM_EMAIL
    to the customer's email address (when valid/non-synthetic).
    """
    from django.core.mail import EmailMultiAlternatives
    from django.template.loader import render_to_string
    from django.utils import timezone
    from django.utils.html import escape
    from apps.orders.models import Order

    try:
        if not isinstance(order, Order):
            order = (
                Order.objects.select_related('customer')
                .prefetch_related('suborders', 'suborders__items')
                .get(id=order)
            )
    except Exception as exc:
        logger.warning("Cannot send customer order confirmation: Order %s lookup failed: %s", order, exc)
        return {'success': False, 'error': str(exc)}

    recipient_email = resolve_customer_notification_email(order)
    if not recipient_email:
        return {'success': False, 'skipped': True, 'reason': 'No real customer email configured'}

    snap = order.shipping_address_snapshot if isinstance(order.shipping_address_snapshot, dict) else {}
    customer = order.customer
    cust_name = (
        snap.get('recipient_name')
        or getattr(customer, 'full_name', '')
        or 'Customer'
    )
    addr_parts = [
        snap.get('tole_street') or snap.get('street', ''),
        snap.get('municipality') or snap.get('area', ''),
        snap.get('district') or snap.get('city', ''),
        snap.get('province', ''),
    ]
    delivery_address = ", ".join([str(p).strip() for p in addr_parts if str(p).strip()]) or 'Customer Delivery Location'

    items_data = []
    for sub in order.suborders.all():
        for it in sub.items.all():
            items_data.append({
                'product_name': escape(it.product_name),
                'quantity': it.quantity,
                'total_price': f"{it.total_price:.2f}",
            })

    frontend_url = getattr(settings, 'FRONTEND_URL', 'http://localhost:3000').rstrip('/')
    order_date_formatted = (
        timezone.localtime(order.created_at).strftime("%d %b %Y, %I:%M %p")
        if order.created_at
        else timezone.now().strftime("%d %b %Y, %I:%M %p")
    )
    context = {
        'customer_name': escape(cust_name),
        'order_number': order.order_number,
        'order_date': order_date_formatted,
        'payment_method': order.payment_method,
        'delivery_address': escape(delivery_address),
        'delivery_phone': escape(getattr(order, 'delivery_phone', '') or ''),
        'items': items_data,
        'subtotal': f"{order.subtotal:.2f}",
        'discount_total': f"{getattr(order, 'discount_total', 0) or 0:.2f}",
        'grand_total': f"{order.grand_total:.2f}",
        'order_tracking_url': f"{frontend_url}/orders/{order.id}",
    }

    subject = f"Order Confirmed #{order.order_number} — OyoPasal"
    sender = getattr(settings, 'DEFAULT_FROM_EMAIL', 'OyoPasal <support@oyopasal.com>')
    try:
        html_body = render_to_string('emails/customer_order_confirmation.html', context)
        text_body = render_to_string('emails/customer_order_confirmation.txt', context)
        msg = EmailMultiAlternatives(
            subject=subject,
            body=text_body,
            from_email=sender,
            to=[recipient_email],
        )
        msg.attach_alternative(html_body, 'text/html')
        msg.send(fail_silently=False)
        logger.info("Sent customer order confirmation email for %s to %s", order.order_number, recipient_email)
        return {'success': True, 'recipient_email': recipient_email, 'status': 'SENT'}
    except Exception as exc:
        logger.warning("Customer order confirmation email failed for %s (%s): %s", order.order_number, recipient_email, exc)
        return {'success': False, 'recipient_email': recipient_email, 'error': str(exc)}


def send_vendor_order_notification(order, force_resend: bool = False) -> list[dict]:
    """
    Dispatches isolated HTML + plain-text order alert emails to each vendor in the order.
    Never raises an exception when no real email exists or when SMTP delivery fails.
    """
    from apps.notifications.vendor_notifications import VendorOrderNotificationService

    order_id_or_obj = getattr(order, 'id', order)
    return VendorOrderNotificationService.notify_vendors_for_order(
        order_id_or_obj,
        force_resend=force_resend,
    )


def _run_background_vendor_notification(order_id: str):
    try:
        close_old_connections()
        try:
            send_vendor_order_notification(order_id)
        except Exception as exc:
            logger.warning("Background vendor notification failed for order %s: %s", order_id, exc)
        try:
            send_customer_order_confirmation(order_id)
        except Exception as exc:
            logger.warning("Background customer confirmation email failed for order %s: %s", order_id, exc)
    finally:
        close_old_connections()


def schedule_vendor_order_notification(order) -> None:
    """
    Queues send_vendor_order_notification(order) inside transaction.on_commit.
    Uses a background thread when NOTIFICATION_ASYNC_THREAD is True (local dev), or executes
    synchronously on commit under Passenger/WSGI workers where daemon threads may be terminated early.
    """
    order_id = str(getattr(order, 'id', order))
    use_thread = getattr(settings, 'NOTIFICATION_ASYNC_THREAD', True)

    def _enqueue():
        if use_thread:
            worker = threading.Thread(
                target=_run_background_vendor_notification,
                args=(order_id,),
                daemon=True,
                name=f"vendor-notif-{order_id[:8]}",
            )
            worker.start()
        else:
            _run_background_vendor_notification(order_id)

    try:
        transaction.on_commit(_enqueue)
    except Exception as exc:
        logger.warning("Failed to schedule vendor notification on commit for order %s: %s", order_id, exc)
