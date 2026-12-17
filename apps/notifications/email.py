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
    3. store.contact_email
    Ignores synthetic @temp.oyopasal.np / @phone.oyopasal.com / .local placeholders.
    Returns None if no real email address is configured.
    """
    user = getattr(vendor, 'user', None) if vendor else None
    candidates = [
        getattr(store, 'notification_email', None) if store else None,
        getattr(user, 'email', None) if user else None,
        getattr(store, 'contact_email', None) if store else None,
    ]
    for candidate in candidates:
        if is_real_notification_email(candidate):
            return str(candidate).strip().lower()
    return None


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
        send_vendor_order_notification(order_id)
    except Exception as exc:
        logger.warning("Background vendor notification failed for order %s: %s", order_id, exc)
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
