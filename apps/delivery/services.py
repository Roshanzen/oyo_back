import hashlib
import logging
import math
import secrets
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.db.models import Avg, Count, F, Q, Sum
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.accounts.models import UserRole
from apps.audit.models import AuditAction, AuditLog
from apps.delivery.models import (
    ACTIVE_ASSIGNMENT_STATUSES,
    CODSettlement,
    CODSettlementItem,
    CODSettlementStatus,
    DeliveryAgent,
    DeliveryAssignment,
    DeliveryAssignmentStatus,
    DeliveryAttempt,
    DeliveryOTP,
    DeliveryProof,
    DeliverySettings,
    DeliveryStatusHistory,
    DeliveryZone,
    DocumentVerificationStatus,
    FailureReasonCode,
    RIDER_ACTIVE_WORKLOAD_STATUSES,
    RiderAccountStatus,
    RiderApplication,
    RiderApplicationStatus,
    RiderAvailabilityStatus,
    RiderDocument,
    RiderDocumentType,
    RiderEarning,
    RiderEarningStatus,
    RiderInvitation,
    RiderLocation,
    RiderVerificationStatus,
    VehicleType,
)
from apps.notifications.models import NotificationType
from apps.notifications.services import NotificationService
from apps.orders.models import OrderStatus, VendorSubOrder
from apps.payments.models import DebitCredit, FinancialLedgerEntry, LedgerEntryType, Payment, PaymentProvider, PaymentStatus

User = get_user_model()
logger = logging.getLogger('apps.delivery')


def haversine_km(lat1, lon1, lat2, lon2) -> float:
    """Computes great-circle distance between two GPS coordinates in kilometers."""
    if lat1 is None or lon1 is None or lat2 is None or lon2 is None:
        return 0.0
    try:
        f_lat1, f_lon1 = float(lat1), float(lon1)
        f_lat2, f_lon2 = float(lat2), float(lon2)
    except (ValueError, TypeError):
        return 0.0
    radius = 6371.0
    dlat = math.radians(f_lat2 - f_lat1)
    dlon = math.radians(f_lon2 - f_lon1)
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(math.radians(f_lat1)) * math.cos(math.radians(f_lat2)) * math.sin(dlon / 2) ** 2
    )
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return round(radius * c, 2)


def _safe_send_email(to_email: str, subject: str, message: str) -> None:
    if not to_email:
        return
    try:
        send_mail(
            subject=subject,
            message=message,
            from_email=getattr(settings, 'DEFAULT_FROM_EMAIL', 'notifications@oyopasal.com'),
            recipient_list=[to_email],
            fail_silently=True,
        )
    except Exception as exc:
        logger.warning("Delivery email dispatch warning for %s: %s", to_email, exc)


def _notify_admins(title: str, message: str, action_url: str = '/admin/fleet', metadata: dict = None):
    admins = User.objects.filter(
        Q(is_superuser=True) | Q(role__in=['SUPER_ADMIN', 'ADMIN', 'OPERATIONS_ADMIN']),
        is_active=True,
    ).distinct()
    for admin in admins:
        try:
            NotificationService.send(
                recipient=admin,
                title=title,
                message=message,
                notification_type=NotificationType.DELIVERY,
                action_url=action_url,
                metadata=metadata or {},
            )
        except Exception as exc:
            logger.warning("Failed notifying admin %s: %s", admin.email, exc)


def _log_audit(actor, action: str, target_model: str, target_id, description: str, delta: dict = None):
    try:
        AuditLog.objects.create(
            user=actor if (actor and getattr(actor, 'is_authenticated', False)) else None,
            user_email=getattr(actor, 'email', '') if actor else '',
            action=action,
            target_model=target_model,
            target_id=str(target_id),
            description=description,
            delta_changes=delta or {},
        )
    except Exception as exc:
        logger.warning("AuditLog creation failed for %s(%s): %s", target_model, target_id, exc)


def _format_snapshot_address(snap: dict) -> str:
    if not snap:
        return ''
    parts = [
        snap.get('tole_street') or snap.get('street') or '',
        snap.get('ward_number') and f"Ward {snap.get('ward_number')}" or '',
        snap.get('municipality') or snap.get('area') or '',
        snap.get('district') or snap.get('city') or '',
    ]
    return ', '.join([str(p).strip() for p in parts if str(p).strip()])


def _generate_code(prefix: str) -> str:
    return f"{prefix}-{timezone.now().strftime('%Y%m%d')}-{secrets.token_hex(3).upper()}"


class RiderOnboardingService:
    """
    End-to-end secure rider onboarding, KYC document verification, invitation, and activation.
    Never grants rider privileges before explicit admin approval, and never stores plaintext passwords.
    """

    @staticmethod
    def submit_application(data: dict, files: dict = None, applicant_user=None) -> RiderApplication:
        email = (data.get('email') or '').strip().lower()
        phone = (data.get('phone') or '').strip()
        full_name = (data.get('full_name') or '').strip()
        address = (data.get('address') or '').strip()
        vehicle_number = (data.get('vehicle_number') or '').strip().upper()
        license_number = (data.get('license_number') or '').strip()

        if not email or '@' not in email:
            raise ValidationError({'email': 'A valid email address is required.'})
        if not phone or len(phone) < 7:
            raise ValidationError({'phone': 'A valid mobile phone number is required.'})
        if not full_name:
            raise ValidationError({'full_name': 'Full name is required.'})
        if not address:
            raise ValidationError({'address': 'Residential address is required.'})
        if not vehicle_number:
            raise ValidationError({'vehicle_number': 'Vehicle registration number is required.'})
        if not license_number:
            raise ValidationError({'license_number': 'Driving license number is required.'})

        vehicle_type = (data.get('vehicle_type') or VehicleType.ELECTRIC_SCOOTER).strip().upper()
        if vehicle_type not in VehicleType.values:
            vehicle_type = VehicleType.ELECTRIC_SCOOTER

        existing_user = User.objects.filter(email__iexact=email).first()
        if existing_user:
            if hasattr(existing_user, 'delivery_agent'):
                raise ValidationError({
                    'detail': 'An approved or active rider profile already exists for this email. Please sign in at /rider.',
                    'code': 'RIDER_ALREADY_EXISTS',
                })
            if existing_user.role in [UserRole.CUSTOMER, UserRole.VENDOR, UserRole.VENDOR_OWNER, UserRole.VENDOR_STAFF] or hasattr(existing_user, 'vendor_profile'):
                raise ValidationError({
                    'detail': 'This email belongs to a Customer or Vendor account. Please apply with a separate dedicated rider email.',
                    'code': 'ROLE_SEPARATION_REQUIRED',
                })

        if DeliveryAgent.objects.filter(phone=phone).exists():
            raise ValidationError({'phone': 'This phone number is already registered with an active rider.'})

        pending_dup = RiderApplication.objects.filter(
            Q(email__iexact=email) | Q(phone=phone),
            status__in=[
                RiderApplicationStatus.PENDING,
                RiderApplicationStatus.UNDER_REVIEW,
                RiderApplicationStatus.APPROVED,
                RiderApplicationStatus.INVITATION_SENT,
            ],
        ).first()
        if pending_dup:
            raise ValidationError({
                'detail': f'An active rider application ({pending_dup.application_number}) already exists for this email or phone.',
                'code': 'DUPLICATE_RIDER_APPLICATION',
                'application_number': pending_dup.application_number,
            })

        app_num = f"RDR-APP-{timezone.now().year}-{secrets.token_hex(3).upper()}"
        while RiderApplication.objects.filter(application_number=app_num).exists():
            app_num = f"RDR-APP-{timezone.now().year}-{secrets.token_hex(3).upper()}"

        with transaction.atomic():
            application = RiderApplication.objects.create(
                application_number=app_num,
                applicant_user=applicant_user if (applicant_user and applicant_user.email.lower() == email) else None,
                full_name=full_name,
                email=email,
                phone=phone,
                address=address,
                district=(data.get('district') or 'Kathmandu').strip(),
                vehicle_type=vehicle_type,
                vehicle_number=vehicle_number,
                license_number=license_number,
                national_id_number=(data.get('national_id_number') or '').strip(),
                status=RiderApplicationStatus.PENDING,
            )

            doc_field_map = {
                'identity_document': RiderDocumentType.IDENTITY,
                'driving_license': RiderDocumentType.DRIVING_LICENSE,
                'vehicle_registration': RiderDocumentType.VEHICLE_REGISTRATION,
                'profile_photo': RiderDocumentType.PROFILE_PHOTO,
            }
            if files:
                for field_key, doc_type in doc_field_map.items():
                    uploaded = files.get(field_key)
                    if uploaded:
                        RiderDocument.objects.create(
                            application=application,
                            document_type=doc_type,
                            document_number=license_number if doc_type == RiderDocumentType.DRIVING_LICENSE else (application.national_id_number if doc_type == RiderDocumentType.IDENTITY else vehicle_number),
                            file=uploaded,
                            original_filename=getattr(uploaded, 'name', '')[:255],
                            mime_type=getattr(uploaded, 'content_type', '')[:120],
                            verification_status=DocumentVerificationStatus.PENDING,
                        )

            _notify_admins(
                title=f"New Rider Application: {full_name}",
                message=f"Application {app_num} submitted for {vehicle_type} ({vehicle_number}). Ready for KYC review.",
                action_url='/admin/fleet?section=applications',
                metadata={'application_id': str(application.id), 'application_number': app_num},
            )
            _log_audit(
                applicant_user,
                AuditAction.CREATE,
                'RiderApplication',
                application.id,
                f"Submitted rider application {app_num} for {email}",
            )

        _safe_send_email(
            email,
            f"OyoPasal Rider Application Received ({app_num})",
            (
                f"Hello {full_name},\n\n"
                f"Your delivery rider application ({app_num}) has been received and is pending KYC verification by our Fleet Operations team.\n"
                f"You can track your application at {getattr(settings, 'FRONTEND_URL', 'http://127.0.0.1:3000')}/rider/track.\n\n"
                f"OyoPasal Fleet Operations"
            ),
        )
        return application

    @staticmethod
    def track_application(application_number: str, email: str) -> dict:
        app_num = (application_number or '').strip().upper()
        em = (email or '').strip().lower()
        app = RiderApplication.objects.filter(application_number__iexact=app_num, email__iexact=em).first()
        if not app:
            raise ValidationError({'detail': 'No rider application matches that reference number and email.'})
        return {
            'application_number': app.application_number,
            'full_name': app.full_name,
            'email': app.email,
            'vehicle_type': app.vehicle_type,
            'vehicle_number': app.vehicle_number,
            'status': app.status,
            'rejection_reason': app.rejection_reason if app.status == RiderApplicationStatus.REJECTED else '',
            'created_at': app.created_at,
            'reviewed_at': app.reviewed_at,
        }

    @staticmethod
    @transaction.atomic
    def verify_document(doc_id, admin_user, verification_status: str, note: str = '') -> RiderDocument:
        doc = RiderDocument.objects.select_for_update().get(id=doc_id)
        norm = str(verification_status or '').strip().upper()
        if norm not in [DocumentVerificationStatus.VERIFIED, DocumentVerificationStatus.REJECTED, DocumentVerificationStatus.PENDING]:
            raise ValueError('Invalid document verification status.')
        doc.verification_status = norm
        doc.rejection_note = note.strip() if norm == DocumentVerificationStatus.REJECTED else ''
        doc.verified_by = admin_user
        doc.verified_at = timezone.now()
        doc.save(update_fields=['verification_status', 'rejection_note', 'verified_by', 'verified_at', 'updated_at'])
        _log_audit(
            admin_user,
            AuditAction.KYC_VERIFICATION,
            'RiderDocument',
            doc.id,
            f"Document {doc.document_type} marked {norm}",
            {'status': norm, 'note': doc.rejection_note},
        )
        return doc

    @staticmethod
    @transaction.atomic
    def approve_application_and_invite(app_id, admin_user, notes: str = '') -> dict:
        application = RiderApplication.objects.select_for_update().get(id=app_id)
        if application.status == RiderApplicationStatus.REJECTED:
            raise ValueError('Rejected applications cannot be approved without resubmission.')

        email = application.email.strip().lower()
        user = User.objects.filter(email__iexact=email).first()
        if user and (user.role in [UserRole.CUSTOMER, UserRole.VENDOR, UserRole.VENDOR_OWNER, UserRole.VENDOR_STAFF] or hasattr(user, 'vendor_profile')):
            raise ValueError('Email belongs to a Customer/Vendor account; rider accounts must remain separate.')

        if not user:
            parts = application.full_name.strip().split(' ', 1)
            user = User.objects.create_user(
                email=email,
                password=None,
                phone_number=application.phone,
                first_name=parts[0],
                last_name=parts[1] if len(parts) > 1 else '',
                role=UserRole.DELIVERY_RIDER,
                is_active=True,
                is_verified=True,
            )
        else:
            user.role = UserRole.DELIVERY_RIDER
            user.is_active = True
            user.save(update_fields=['role', 'is_active'])

        application.applicant_user = user
        application.admin_notes = notes.strip()
        application.reviewed_by = admin_user
        application.reviewed_at = timezone.now()

        agent = DeliveryAgent.all_objects.filter(user=user).first()
        if not agent:
            seq = DeliveryAgent.all_objects.count() + 1
            rider_code = f"OYO-RDR-{seq:04d}"
            while DeliveryAgent.all_objects.filter(rider_code=rider_code).exists():
                seq += 1
                rider_code = f"OYO-RDR-{seq:04d}"
            agent = DeliveryAgent.objects.create(
                user=user,
                application=application,
                rider_code=rider_code,
                full_name=application.full_name,
                phone=application.phone,
                email=email,
                address=application.address,
                district=application.district,
                vehicle_type=application.vehicle_type,
                vehicle_number=application.vehicle_number,
                license_number=application.license_number,
                national_id_number=application.national_id_number,
                verification_status=RiderVerificationStatus.APPROVED,
                account_status=RiderAccountStatus.ACTIVE,
                availability_status=RiderAvailabilityStatus.OFFLINE,
                is_online=False,
                approved_by=admin_user,
                approved_at=timezone.now(),
            )
        else:
            agent.is_deleted = False
            agent.deleted_at = None
            agent.application = application
            agent.verification_status = RiderVerificationStatus.APPROVED
            agent.account_status = RiderAccountStatus.ACTIVE
            agent.approved_by = admin_user
            agent.approved_at = timezone.now()
            agent.save()

        # Link KYC documents & verify profile photo if uploaded
        photo_doc = application.documents.filter(document_type=RiderDocumentType.PROFILE_PHOTO).first()
        if photo_doc and photo_doc.file and not agent.profile_photo:
            agent.profile_photo = photo_doc.file
            agent.save(update_fields=['profile_photo'])
        application.documents.filter(agent__isnull=True).update(agent=agent)

        # Invalidate older unused invitations and create fresh hashed one-time token
        RiderInvitation.objects.filter(application=application, is_used=False).update(is_used=True)
        raw_token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(raw_token.encode('utf-8')).hexdigest()
        RiderInvitation.objects.create(
            application=application,
            email=email,
            token_hash=token_hash,
            expires_at=timezone.now() + timedelta(hours=72),
        )

        application.status = RiderApplicationStatus.INVITATION_SENT if not user.has_usable_password() else RiderApplicationStatus.ACTIVE
        application.save()

        frontend_url = getattr(settings, 'FRONTEND_URL', 'http://127.0.0.1:3000').rstrip('/')
        activation_url = f"{frontend_url}/rider/activate?token={raw_token}"
        _safe_send_email(
            email,
            f"OyoPasal Rider Application Approved ({application.application_number})",
            (
                f"Congratulations {application.full_name}!\n\n"
                f"Your rider application ({application.application_number}) has been approved.\n"
                f"Your Rider ID is {agent.rider_code}.\n"
                f"Please activate your account and set your secure password here:\n{activation_url}\n\n"
                f"This link expires in 72 hours.\nOyoPasal Fleet Operations"
            ),
        )
        _log_audit(
            admin_user,
            AuditAction.KYC_VERIFICATION,
            'RiderApplication',
            application.id,
            f"Approved rider application {application.application_number} -> {agent.rider_code}",
        )
        return {
            'application': application,
            'agent': agent,
            'activation_url': activation_url if settings.DEBUG else '',
        }

    @staticmethod
    @transaction.atomic
    def reject_application(app_id, admin_user, reason: str) -> RiderApplication:
        clean_reason = (reason or '').strip()
        if not clean_reason:
            raise ValidationError({'reason': 'A rejection reason is required.'})
        application = RiderApplication.objects.select_for_update().get(id=app_id)
        application.status = RiderApplicationStatus.REJECTED
        application.rejection_reason = clean_reason
        application.reviewed_by = admin_user
        application.reviewed_at = timezone.now()
        application.save()
        _safe_send_email(
            application.email,
            f"OyoPasal Rider Application Update ({application.application_number})",
            f"Hello {application.full_name},\n\nYour rider application ({application.application_number}) was not approved.\nReason: {clean_reason}\n",
        )
        _log_audit(
            admin_user,
            AuditAction.KYC_VERIFICATION,
            'RiderApplication',
            application.id,
            f"Rejected rider application {application.application_number}: {clean_reason}",
        )
        return application

    @staticmethod
    def verify_invitation_token(raw_token: str) -> RiderInvitation:
        token_hash = hashlib.sha256((raw_token or '').strip().encode('utf-8')).hexdigest()
        inv = RiderInvitation.objects.select_related('application').filter(token_hash=token_hash).first()
        if not inv or not inv.is_valid():
            raise ValidationError({'detail': 'Invalid or expired rider activation link.'})
        return inv

    @staticmethod
    @transaction.atomic
    def activate_rider_account(raw_token: str, password: str) -> DeliveryAgent:
        inv = RiderOnboardingService.verify_invitation_token(raw_token)
        application = inv.application
        user = application.applicant_user or User.objects.filter(email__iexact=application.email).first()
        if not user:
            raise ValidationError({'detail': 'Associated user record not found.'})

        try:
            validate_password(password, user=user)
        except DjangoValidationError as exc:
            raise ValidationError({'password': list(exc.messages)})

        user.set_password(password)
        user.is_active = True
        user.is_verified = True
        user.role = UserRole.DELIVERY_RIDER
        user.save()

        inv.is_used = True
        inv.used_at = timezone.now()
        inv.save(update_fields=['is_used', 'used_at'])

        application.status = RiderApplicationStatus.ACTIVE
        application.save(update_fields=['status', 'updated_at'])

        agent = DeliveryAgent.objects.get(user=user)
        agent.verification_status = RiderVerificationStatus.APPROVED
        agent.account_status = RiderAccountStatus.ACTIVE
        agent.save(update_fields=['verification_status', 'account_status', 'updated_at'])

        _log_audit(user, AuditAction.UPDATE, 'DeliveryAgent', agent.id, f"Rider {agent.rider_code} activated account")
        return agent

    @staticmethod
    @transaction.atomic
    def update_rider_status(agent_id, admin_user, action: str, reason: str = '') -> DeliveryAgent:
        agent = DeliveryAgent.objects.select_for_update().select_related('user').get(id=agent_id)
        act = (action or '').strip().upper()
        if act == 'APPROVE':
            agent.verification_status = RiderVerificationStatus.APPROVED
            agent.account_status = RiderAccountStatus.ACTIVE
            agent.approved_by = admin_user
            agent.approved_at = timezone.now()
            agent.suspended_reason = ''
        elif act == 'ACTIVATE':
            agent.account_status = RiderAccountStatus.ACTIVE
            if agent.verification_status == RiderVerificationStatus.SUSPENDED:
                agent.verification_status = RiderVerificationStatus.APPROVED
            agent.suspended_reason = ''
            agent.user.is_active = True
            agent.user.save(update_fields=['is_active'])
        elif act == 'SUSPEND':
            agent.account_status = RiderAccountStatus.SUSPENDED
            agent.verification_status = RiderVerificationStatus.SUSPENDED
            agent.is_online = False
            agent.availability_status = RiderAvailabilityStatus.OFFLINE
            agent.suspended_reason = (reason or 'Suspended by Fleet Administration').strip()
        elif act == 'DEACTIVATE':
            agent.account_status = RiderAccountStatus.INACTIVE
            agent.is_online = False
            agent.availability_status = RiderAvailabilityStatus.OFFLINE
        elif act == 'REJECT':
            agent.verification_status = RiderVerificationStatus.REJECTED
            agent.account_status = RiderAccountStatus.INACTIVE
            agent.is_online = False
            agent.availability_status = RiderAvailabilityStatus.OFFLINE
            agent.suspended_reason = (reason or 'Verification rejected').strip()
        else:
            raise ValueError(f"Unsupported rider action: {action}")

        agent.save()
        NotificationService.send(
            recipient=agent.user,
            title=f"Rider Account Update: {act.title()}",
            message=f"Your rider profile status has been updated to {agent.account_status} ({agent.verification_status}). {reason}".strip(),
            notification_type=NotificationType.DELIVERY,
            action_url='/rider',
        )
        _log_audit(
            admin_user,
            AuditAction.KYC_VERIFICATION,
            'DeliveryAgent',
            agent.id,
            f"Admin action {act} on rider {agent.rider_code}",
            {'action': act, 'reason': reason},
        )
        return agent


class DeliveryDispatchService:
    """
    Handles sub-order delivery queue creation, manual assignment, distance-ranked auto-assignment,
    reassignment, and cancellation with database locks and duplicate prevention.
    """

    @staticmethod
    @transaction.atomic
    def ensure_assignment_for_suborder(sub_order: VendorSubOrder) -> DeliveryAssignment:
        existing = DeliveryAssignment.objects.filter(active_sub_order=sub_order).first()
        if existing:
            return existing

        # Also check if already delivered in past
        delivered_existing = DeliveryAssignment.objects.filter(
            sub_order=sub_order,
            status=DeliveryAssignmentStatus.DELIVERED,
        ).first()
        if delivered_existing:
            return delivered_existing

        parent = sub_order.parent_order
        store = sub_order.store
        vendor = sub_order.vendor
        snap = parent.shipping_address_snapshot or {}

        pickup_lat = getattr(store, 'latitude', None) if store else getattr(vendor, 'latitude', None)
        pickup_lng = getattr(store, 'longitude', None) if store else getattr(vendor, 'longitude', None)
        pickup_addr = (
            (store.address or store.area_ward) if store else (getattr(vendor, 'business_address', '') or '')
        )
        store_name = sub_order.store_name_snapshot or (store.name if store else (vendor.business_name if vendor else 'Partner Store'))

        dropoff_lat = snap.get('latitude') or snap.get('lat')
        dropoff_lng = snap.get('longitude') or snap.get('lng')

        cfg = DeliverySettings.get_active()
        is_cod = str(parent.payment_method or '').upper() in ['COD', 'CASH_ON_DELIVERY', 'CASH']
        cod_amt = (Decimal(str(sub_order.subtotal or 0)) + Decimal(str(sub_order.delivery_fee or 0))) if is_cod else Decimal('0.00')

        assign_num = _generate_code('DLV')
        while DeliveryAssignment.objects.filter(assignment_number=assign_num).exists():
            assign_num = _generate_code('DLV')

        try:
            assignment = DeliveryAssignment.objects.create(
                assignment_number=assign_num,
                parent_order=parent,
                sub_order=sub_order,
                active_sub_order=sub_order,
                status=DeliveryAssignmentStatus.PENDING_ASSIGNMENT,
                pickup_store_name=store_name,
                pickup_address=pickup_addr,
                pickup_lat=Decimal(str(pickup_lat)) if pickup_lat is not None else None,
                pickup_lng=Decimal(str(pickup_lng)) if pickup_lng is not None else None,
                recipient_name=snap.get('recipient_name') or getattr(parent.customer, 'full_name', '') or 'Customer',
                recipient_phone=snap.get('recipient_phone') or getattr(parent.customer, 'phone_number', '') or '',
                dropoff_address=_format_snapshot_address(snap),
                dropoff_lat=Decimal(str(dropoff_lat)) if dropoff_lat is not None else None,
                dropoff_lng=Decimal(str(dropoff_lng)) if dropoff_lng is not None else None,
                delivery_instructions=parent.customer_notes or snap.get('landmark', ''),
                payment_method='COD' if is_cod else str(parent.payment_method or 'ONLINE'),
                cod_amount=cod_amt,
                delivery_fee=Decimal(str(sub_order.delivery_fee or 0)),
                otp_required=cfg.require_otp_for_delivery,
            )
        except IntegrityError:
            # Concurrent creation handled gracefully via active_sub_order UNIQUE constraint
            return DeliveryAssignment.objects.get(active_sub_order=sub_order)

        DeliveryStatusHistory.objects.create(
            assignment=assignment,
            previous_status='CREATED',
            new_status=DeliveryAssignmentStatus.PENDING_ASSIGNMENT,
            remarks=f"Queued for dispatch from {store_name} ({sub_order.sub_order_number})",
        )
        _notify_admins(
            title=f"Order Ready for Dispatch: {sub_order.sub_order_number}",
            message=f"{store_name} order ({assign_num}) is awaiting rider assignment.",
            action_url='/admin/fleet?section=dispatch',
            metadata={'assignment_id': str(assignment.id), 'sub_order_id': str(sub_order.id)},
        )
        return assignment

    @staticmethod
    def list_eligible_riders(assignment: DeliveryAssignment = None) -> list:
        agents = (
            DeliveryAgent.objects.filter(
                verification_status=RiderVerificationStatus.APPROVED,
                account_status=RiderAccountStatus.ACTIVE,
            )
            .annotate(
                active_count=Count(
                    'assignments',
                    filter=Q(assignments__status__in=RIDER_ACTIVE_WORKLOAD_STATUSES),
                )
            )
            .prefetch_related('service_zones')
        )
        results = []
        for ag in agents:
            dist = None
            if (
                assignment
                and assignment.pickup_lat is not None
                and assignment.pickup_lng is not None
                and ag.current_lat is not None
                and ag.current_lng is not None
            ):
                dist = haversine_km(ag.current_lat, ag.current_lng, assignment.pickup_lat, assignment.pickup_lng)

            results.append({
                'agent': ag,
                'active_count': ag.active_count,
                'has_capacity': ag.active_count < ag.max_active_assignments,
                'distance_km': dist,
            })

        # Sort: online + available + has capacity first, then nearest real GPS distance, then lowest workload
        results.sort(
            key=lambda x: (
                0 if (x['agent'].is_online and x['agent'].availability_status == RiderAvailabilityStatus.AVAILABLE) else (1 if x['agent'].is_online else 2),
                0 if x['has_capacity'] else 1,
                x['distance_km'] if x['distance_km'] is not None else 999999.0,
                x['active_count'],
            )
        )
        return results

    @staticmethod
    def _resolve_target_assignment(target_id) -> DeliveryAssignment:
        assignment = DeliveryAssignment.objects.filter(id=target_id).select_related('sub_order', 'parent_order', 'agent').first()
        if assignment:
            return assignment
        sub_order = VendorSubOrder.objects.select_for_update().filter(id=target_id).first()
        if sub_order:
            return DeliveryDispatchService.ensure_assignment_for_suborder(sub_order)
        raise ValueError('Delivery assignment or sub-order not found.')

    @staticmethod
    @transaction.atomic
    def assign_rider(target_id, agent_id, admin_user, remarks: str = '', is_reassign: bool = False) -> DeliveryAssignment:
        assignment = DeliveryDispatchService._resolve_target_assignment(target_id)
        assignment = DeliveryAssignment.objects.select_for_update().select_related('sub_order', 'parent_order', 'agent').get(id=assignment.id)

        if assignment.status in [DeliveryAssignmentStatus.DELIVERED, DeliveryAssignmentStatus.CANCELLED, DeliveryAssignmentStatus.RETURN_TO_VENDOR]:
            raise ValueError(f"Cannot assign rider to a {assignment.status} delivery.")

        if assignment.status == DeliveryAssignmentStatus.OUT_FOR_DELIVERY and not is_reassign:
            raise ValueError("Delivery is already out for delivery. Use explicit reassignment if required.")

        agent = DeliveryAgent.objects.select_for_update().select_related('user').get(id=agent_id)
        if agent.verification_status != RiderVerificationStatus.APPROVED or agent.account_status != RiderAccountStatus.ACTIVE:
            raise ValueError(f"Rider {agent.full_name} is not approved and active.")

        if assignment.agent_id == agent.id and assignment.status in RIDER_ACTIVE_WORKLOAD_STATUSES:
            raise ValueError(f"Delivery {assignment.assignment_number} is already assigned to {agent.full_name}.")

        active_workload = DeliveryAssignment.objects.filter(
            agent=agent,
            status__in=RIDER_ACTIVE_WORKLOAD_STATUSES,
        ).exclude(id=assignment.id).count()
        if active_workload >= agent.max_active_assignments:
            raise ValueError(f"Rider {agent.full_name} has reached maximum active workload ({agent.max_active_assignments}).")

        previous_agent = assignment.agent
        previous_status = assignment.status

        assignment.agent = agent
        assignment.status = DeliveryAssignmentStatus.ASSIGNED_TO_RIDER
        assignment.assigned_by = admin_user
        assignment.assigned_at = timezone.now()
        assignment.accepted_at = None
        assignment.rejection_reason = ''
        assignment.active_sub_order = assignment.sub_order
        assignment.save()

        # Sync SubOrder tracking metadata without violating order state rules
        sub = assignment.sub_order
        sub.delivery_provider = f"OyoPasal Fleet ({agent.rider_code})"
        sub.tracking_number = assignment.assignment_number
        sub.save(update_fields=['delivery_provider', 'tracking_number', 'updated_at'])

        # Update rider availability to BUSY if at capacity
        if active_workload + 1 >= agent.max_active_assignments:
            agent.availability_status = RiderAvailabilityStatus.BUSY
            agent.save(update_fields=['availability_status', 'updated_at'])

        DeliveryStatusHistory.objects.create(
            assignment=assignment,
            previous_status=previous_status,
            new_status=DeliveryAssignmentStatus.ASSIGNED_TO_RIDER,
            actor=admin_user,
            remarks=remarks or (f"Reassigned to {agent.full_name}" if is_reassign else f"Assigned to {agent.full_name}"),
        )

        if previous_agent and previous_agent.id != agent.id:
            NotificationService.send(
                recipient=previous_agent.user,
                title=f"Delivery Reassigned: {assignment.assignment_number}",
                message=f"Assignment {assignment.assignment_number} has been reassigned by Fleet Dispatch.",
                notification_type=NotificationType.DELIVERY,
                action_url='/rider',
            )
            DeliveryDispatchService._recompute_agent_availability(previous_agent)

        NotificationService.send(
            recipient=agent.user,
            title=f"New Delivery Assigned: {assignment.assignment_number}",
            message=f"Pickup at {assignment.pickup_store_name}. Dropoff: {assignment.dropoff_address}.",
            notification_type=NotificationType.DELIVERY,
            action_url='/rider?tab=assignments',
            metadata={'assignment_id': str(assignment.id), 'assignment_number': assignment.assignment_number},
        )
        if sub.vendor and sub.vendor.user:
            NotificationService.send(
                recipient=sub.vendor.user,
                title=f"Rider Assigned: {sub.sub_order_number}",
                message=f"Rider {agent.full_name} ({agent.vehicle_number}) is assigned to pick up {sub.sub_order_number}.",
                notification_type=NotificationType.DELIVERY,
                action_url='/seller?tab=orders',
            )
        if assignment.parent_order and assignment.parent_order.customer:
            NotificationService.send(
                recipient=assignment.parent_order.customer,
                title=f"Rider Assigned to Order {assignment.parent_order.order_number}",
                message=f"Delivery partner {agent.full_name} ({agent.vehicle_type}) has been assigned for your package from {assignment.pickup_store_name}.",
                notification_type=NotificationType.DELIVERY,
                action_url=f"/orders/{assignment.parent_order.id}",
            )

        _log_audit(
            admin_user,
            AuditAction.UPDATE,
            'DeliveryAssignment',
            assignment.id,
            f"{'Reassigned' if is_reassign else 'Assigned'} {assignment.assignment_number} to rider {agent.rider_code}",
        )
        return assignment

    @staticmethod
    @transaction.atomic
    def auto_assign_rider(target_id, admin_user) -> DeliveryAssignment:
        cfg = DeliverySettings.get_active()
        if not cfg.auto_assign_enabled:
            raise ValueError('Automatic rider assignment is currently disabled in Delivery Settings.')

        assignment = DeliveryDispatchService._resolve_target_assignment(target_id)
        eligible = DeliveryDispatchService.list_eligible_riders(assignment)
        dropoff_text = (assignment.dropoff_address or '').lower()

        best = None
        for cand in eligible:
            ag = cand['agent']
            if not ag.is_online or ag.availability_status != RiderAvailabilityStatus.AVAILABLE:
                continue
            if not cand['has_capacity']:
                continue
            zones = list(ag.service_zones.filter(is_active=True))
            if zones and dropoff_text:
                zone_match = any(
                    any(d.lower() in dropoff_text for d in (z.districts or [])) or (z.name.lower() in dropoff_text)
                    for z in zones
                )
                if not zone_match:
                    continue
            best = ag
            break

        if not best:
            # Fallback to any online available rider with capacity regardless of zone filter
            for cand in eligible:
                ag = cand['agent']
                if ag.is_online and ag.availability_status == RiderAvailabilityStatus.AVAILABLE and cand['has_capacity']:
                    best = ag
                    break

        if not best:
            raise ValueError('No online available riders with spare capacity found for automatic assignment.')

        return DeliveryDispatchService.assign_rider(
            target_id=assignment.id,
            agent_id=best.id,
            admin_user=admin_user,
            remarks=f"Auto-assigned to nearest available rider {best.full_name} ({best.rider_code})",
        )

    @staticmethod
    @transaction.atomic
    def cancel_assignment(assignment_id, admin_user, reason: str) -> DeliveryAssignment:
        clean_reason = (reason or '').strip()
        if not clean_reason:
            raise ValidationError({'reason': 'A cancellation reason is mandatory.'})

        assignment = DeliveryAssignment.objects.select_for_update().select_related('agent', 'sub_order', 'parent_order').get(id=assignment_id)
        if assignment.status in [DeliveryAssignmentStatus.DELIVERED, DeliveryAssignmentStatus.CANCELLED]:
            raise ValueError(f"Assignment is already {assignment.status}.")

        prev_status = assignment.status
        prev_agent = assignment.agent
        assignment.status = DeliveryAssignmentStatus.CANCELLED
        assignment.active_sub_order = None
        assignment.cancelled_at = timezone.now()
        assignment.cancellation_reason = clean_reason
        assignment.save()

        DeliveryStatusHistory.objects.create(
            assignment=assignment,
            previous_status=prev_status,
            new_status=DeliveryAssignmentStatus.CANCELLED,
            actor=admin_user,
            remarks=f"Assignment cancelled: {clean_reason}",
        )

        if prev_agent:
            DeliveryDispatchService._recompute_agent_availability(prev_agent)
            NotificationService.send(
                recipient=prev_agent.user,
                title=f"Assignment Cancelled: {assignment.assignment_number}",
                message=f"Delivery {assignment.assignment_number} was cancelled by administration. Reason: {clean_reason}",
                notification_type=NotificationType.DELIVERY,
                action_url='/rider',
            )

        _log_audit(
            admin_user,
            AuditAction.UPDATE,
            'DeliveryAssignment',
            assignment.id,
            f"Cancelled delivery assignment {assignment.assignment_number}: {clean_reason}",
        )
        return assignment

    @staticmethod
    def _recompute_agent_availability(agent: DeliveryAgent):
        if not agent.is_online or agent.account_status != RiderAccountStatus.ACTIVE:
            agent.availability_status = RiderAvailabilityStatus.OFFLINE
            agent.save(update_fields=['availability_status', 'updated_at'])
            return
        active_cnt = DeliveryAssignment.objects.filter(
            agent=agent,
            status__in=RIDER_ACTIVE_WORKLOAD_STATUSES,
        ).count()
        new_avail = RiderAvailabilityStatus.BUSY if active_cnt >= agent.max_active_assignments else RiderAvailabilityStatus.AVAILABLE
        if agent.availability_status != new_avail:
            agent.availability_status = new_avail
            agent.save(update_fields=['availability_status', 'updated_at'])


class RiderTelemetryService:
    """
    Real device GPS validation, storage, throttling, and availability transitions.
    Never creates fake coordinates or simulates movement.
    """

    @staticmethod
    def validate_coordinates(lat, lng):
        try:
            f_lat = float(lat)
            f_lng = float(lng)
        except (TypeError, ValueError):
            raise ValidationError({'coordinates': 'Valid numeric latitude and longitude are required.'})
        if not (math.isfinite(f_lat) and math.isfinite(f_lng)):
            raise ValidationError({'coordinates': 'Coordinates must be finite numbers.'})
        if not (-90.0 <= f_lat <= 90.0 and -180.0 <= f_lng <= 180.0):
            raise ValidationError({'coordinates': 'Coordinates out of valid geographic bounds.'})
        if abs(f_lat) < 0.0001 and abs(f_lng) < 0.0001:
            raise ValidationError({'coordinates': 'Invalid (0, 0) coordinates rejected.'})
        return Decimal(f"{f_lat:.7f}"), Decimal(f"{f_lng:.7f}")

    @staticmethod
    @transaction.atomic
    def record_location(
        agent: DeliveryAgent,
        latitude,
        longitude,
        speed_kmh=0,
        heading=None,
        accuracy_meters=None,
        assignment_id=None,
    ) -> dict:
        if agent.verification_status != RiderVerificationStatus.APPROVED or agent.account_status != RiderAccountStatus.ACTIVE:
            raise ValueError('Only approved active riders can transmit GPS telemetry.')
        if not agent.is_online:
            raise ValueError('Rider is offline. Go online before transmitting GPS coordinates.')
        if not agent.location_sharing_enabled:
            raise ValueError('Location sharing is disabled in rider profile settings.')

        lat_dec, lng_dec = RiderTelemetryService.validate_coordinates(latitude, longitude)
        now = timezone.now()

        # Throttle high-frequency GPS bursts (< 3s apart)
        if agent.last_location_at and (now - agent.last_location_at).total_seconds() < 3:
            return {
                'throttled': True,
                'lat': float(agent.current_lat or lat_dec),
                'lng': float(agent.current_lng or lng_dec),
                'recorded_at': agent.last_location_at.isoformat(),
            }

        try:
            speed_dec = Decimal(f"{max(0.0, float(speed_kmh or 0)):.2f}")
        except (TypeError, ValueError):
            speed_dec = Decimal('0.00')

        heading_dec = None
        if heading is not None and heading != '':
            try:
                heading_dec = Decimal(f"{float(heading):.2f}")
            except (TypeError, ValueError):
                heading_dec = None

        acc_dec = None
        if accuracy_meters is not None and accuracy_meters != '':
            try:
                acc_dec = Decimal(f"{max(0.0, float(accuracy_meters)):.2f}")
            except (TypeError, ValueError):
                acc_dec = None

        target_assignment = None
        if assignment_id:
            target_assignment = DeliveryAssignment.objects.filter(id=assignment_id, agent=agent).first()
            if not target_assignment:
                raise ValidationError({'assignment_id': 'Assignment not found for this rider.'})

        loc = RiderLocation.objects.create(
            agent=agent,
            assignment=target_assignment,
            latitude=lat_dec,
            longitude=lng_dec,
            speed_kmh=speed_dec,
            heading=heading_dec,
            accuracy_meters=acc_dec,
            recorded_at=now,
        )

        agent.current_lat = lat_dec
        agent.current_lng = lng_dec
        agent.last_location_at = now
        agent.save(update_fields=['current_lat', 'current_lng', 'last_location_at', 'updated_at'])

        # Update active delivery assignments with live coordinates & dynamic Haversine ETA
        active_assignments = DeliveryAssignment.objects.filter(
            agent=agent,
            status__in=[
                DeliveryAssignmentStatus.RIDER_ACCEPTED,
                DeliveryAssignmentStatus.ARRIVED_AT_PICKUP,
                DeliveryAssignmentStatus.PICKED_UP,
                DeliveryAssignmentStatus.OUT_FOR_DELIVERY,
                DeliveryAssignmentStatus.ARRIVED_AT_CUSTOMER,
            ],
        )
        eff_speed = max(float(speed_dec), 18.0)
        for asg in active_assignments:
            asg.current_lat = lat_dec
            asg.current_lng = lng_dec
            asg.current_speed_kmh = speed_dec
            if asg.dropoff_lat is not None and asg.dropoff_lng is not None:
                rem_km = haversine_km(lat_dec, lng_dec, asg.dropoff_lat, asg.dropoff_lng)
                asg.eta_minutes = max(1, round((rem_km / eff_speed) * 60))
            asg.save(update_fields=['current_lat', 'current_lng', 'current_speed_kmh', 'eta_minutes', 'updated_at'])

        return {
            'throttled': False,
            'location_id': str(loc.id),
            'lat': float(lat_dec),
            'lng': float(lng_dec),
            'speed_kmh': float(speed_dec),
            'recorded_at': now.isoformat(),
        }

    @staticmethod
    @transaction.atomic
    def set_availability(
        agent: DeliveryAgent,
        is_online: bool = None,
        availability_status: str = None,
        location_sharing_enabled: bool = None,
    ) -> DeliveryAgent:
        if agent.verification_status != RiderVerificationStatus.APPROVED or agent.account_status != RiderAccountStatus.ACTIVE:
            raise ValueError('Suspended or unapproved riders cannot change availability.')

        if location_sharing_enabled is not None:
            agent.location_sharing_enabled = bool(location_sharing_enabled)

        if availability_status is not None:
            norm = str(availability_status).strip().upper()
            if norm not in RiderAvailabilityStatus.values:
                raise ValidationError({'availability_status': 'Invalid availability status.'})
            if norm == RiderAvailabilityStatus.OFFLINE:
                agent.is_online = False
                agent.availability_status = RiderAvailabilityStatus.OFFLINE
            else:
                agent.is_online = True
                agent.availability_status = norm

        if is_online is not None:
            agent.is_online = bool(is_online)
            if not agent.is_online:
                agent.availability_status = RiderAvailabilityStatus.OFFLINE
            elif agent.availability_status == RiderAvailabilityStatus.OFFLINE:
                active_cnt = DeliveryAssignment.objects.filter(
                    agent=agent,
                    status__in=RIDER_ACTIVE_WORKLOAD_STATUSES,
                ).count()
                agent.availability_status = (
                    RiderAvailabilityStatus.BUSY
                    if active_cnt >= agent.max_active_assignments
                    else RiderAvailabilityStatus.AVAILABLE
                )

        agent.save()

        # Alert Admin if rider went offline during an active delivery
        if not agent.is_online:
            active_in_transit = DeliveryAssignment.objects.filter(
                agent=agent,
                status__in=[
                    DeliveryAssignmentStatus.PICKED_UP,
                    DeliveryAssignmentStatus.OUT_FOR_DELIVERY,
                    DeliveryAssignmentStatus.ARRIVED_AT_CUSTOMER,
                ],
            )
            if active_in_transit.exists():
                _notify_admins(
                    title=f"Operational Alert: Rider {agent.full_name} Offline During Active Delivery",
                    message=f"Rider {agent.rider_code} went OFFLINE while holding {active_in_transit.count()} active delivery assignment(s).",
                    action_url='/admin/fleet?section=live-tracking',
                    metadata={'agent_id': str(agent.id)},
                )

        return agent


class DeliveryLifecycleService:
    """
    Authorized rider delivery transitions, OTP verification, delivery proof,
    failed delivery attempts, customer/vendor synchronization, and rider earnings creation.
    """

    @staticmethod
    def _get_rider_assignment(assignment_id, agent: DeliveryAgent) -> DeliveryAssignment:
        asg = (
            DeliveryAssignment.objects.select_for_update()
            .select_related('sub_order', 'sub_order__vendor', 'sub_order__vendor__user', 'parent_order', 'parent_order__customer')
            .filter(id=assignment_id)
            .first()
        )
        if not asg:
            raise ValidationError({'detail': 'Delivery assignment not found.'})
        if asg.agent_id != agent.id:
            raise PermissionError('You are not authorized to access or update another rider’s assignment.')
        return asg

    @staticmethod
    def _record_history(asg: DeliveryAssignment, prev_status: str, new_status: str, user, remarks: str = '', lat=None, lng=None):
        lat_dec, lng_dec = None, None
        if lat is not None and lng is not None:
            try:
                lat_dec, lng_dec = RiderTelemetryService.validate_coordinates(lat, lng)
            except Exception:
                pass
        DeliveryStatusHistory.objects.create(
            assignment=asg,
            previous_status=prev_status,
            new_status=new_status,
            actor=user,
            remarks=remarks,
            latitude=lat_dec,
            longitude=lng_dec,
        )

    @staticmethod
    @transaction.atomic
    def accept_assignment(assignment_id, agent: DeliveryAgent, user) -> DeliveryAssignment:
        asg = DeliveryLifecycleService._get_rider_assignment(assignment_id, agent)
        if asg.status == DeliveryAssignmentStatus.RIDER_ACCEPTED:
            return asg
        if asg.status != DeliveryAssignmentStatus.ASSIGNED_TO_RIDER:
            raise ValueError(f"Assignment cannot be accepted from state {asg.status}.")

        prev = asg.status
        asg.status = DeliveryAssignmentStatus.RIDER_ACCEPTED
        asg.accepted_at = timezone.now()
        asg.save(update_fields=['status', 'accepted_at', 'updated_at'])

        DeliveryLifecycleService._record_history(asg, prev, asg.status, user, f"Accepted by {agent.full_name}")
        _log_audit(user, AuditAction.UPDATE, 'DeliveryAssignment', asg.id, f"Rider {agent.rider_code} accepted {asg.assignment_number}")
        return asg

    @staticmethod
    @transaction.atomic
    def reject_assignment(assignment_id, agent: DeliveryAgent, user, reason: str) -> DeliveryAssignment:
        clean_reason = (reason or '').strip()
        if not clean_reason:
            raise ValidationError({'reason': 'Rejection reason is required.'})

        asg = DeliveryLifecycleService._get_rider_assignment(assignment_id, agent)
        if asg.status not in [DeliveryAssignmentStatus.ASSIGNED_TO_RIDER, DeliveryAssignmentStatus.RIDER_ACCEPTED]:
            raise ValueError(f"Assignment cannot be rejected after pickup ({asg.status}).")

        prev = asg.status
        asg.status = DeliveryAssignmentStatus.PENDING_ASSIGNMENT
        asg.agent = None
        asg.assigned_at = None
        asg.accepted_at = None
        asg.rejection_reason = clean_reason
        asg.save()

        DeliveryDispatchService._recompute_agent_availability(agent)
        DeliveryLifecycleService._record_history(asg, prev, asg.status, user, f"Rejected by {agent.full_name}: {clean_reason}")

        _notify_admins(
            title=f"Rider Rejected Assignment: {asg.assignment_number}",
            message=f"{agent.full_name} ({agent.rider_code}) rejected {asg.assignment_number}. Reason: {clean_reason}",
            action_url='/admin/fleet?section=dispatch',
            metadata={'assignment_id': str(asg.id), 'reason': clean_reason},
        )
        _log_audit(user, AuditAction.UPDATE, 'DeliveryAssignment', asg.id, f"Rider {agent.rider_code} rejected {asg.assignment_number}: {clean_reason}")
        return asg

    @staticmethod
    @transaction.atomic
    def mark_arrived_at_pickup(assignment_id, agent: DeliveryAgent, user, lat=None, lng=None) -> DeliveryAssignment:
        asg = DeliveryLifecycleService._get_rider_assignment(assignment_id, agent)
        if asg.status == DeliveryAssignmentStatus.ARRIVED_AT_PICKUP:
            return asg
        if asg.status not in [DeliveryAssignmentStatus.ASSIGNED_TO_RIDER, DeliveryAssignmentStatus.RIDER_ACCEPTED]:
            raise ValueError(f"Cannot mark arrived at pickup from state {asg.status}.")

        prev = asg.status
        asg.status = DeliveryAssignmentStatus.ARRIVED_AT_PICKUP
        if not asg.accepted_at:
            asg.accepted_at = timezone.now()
        asg.arrived_pickup_at = timezone.now()
        asg.save()

        DeliveryLifecycleService._record_history(asg, prev, asg.status, user, f"Rider arrived at {asg.pickup_store_name}", lat, lng)
        if asg.sub_order.vendor and asg.sub_order.vendor.user:
            NotificationService.send(
                recipient=asg.sub_order.vendor.user,
                title=f"Rider Arrived at Store: {asg.sub_order.sub_order_number}",
                message=f"Rider {agent.full_name} has arrived at {asg.pickup_store_name} to collect {asg.sub_order.sub_order_number}.",
                notification_type=NotificationType.DELIVERY,
                action_url='/seller?tab=orders',
            )
        return asg

    @staticmethod
    @transaction.atomic
    def confirm_pickup(assignment_id, agent: DeliveryAgent, user, lat=None, lng=None) -> DeliveryAssignment:
        asg = DeliveryLifecycleService._get_rider_assignment(assignment_id, agent)
        if asg.status == DeliveryAssignmentStatus.PICKED_UP:
            return asg
        if asg.status not in [
            DeliveryAssignmentStatus.ASSIGNED_TO_RIDER,
            DeliveryAssignmentStatus.RIDER_ACCEPTED,
            DeliveryAssignmentStatus.ARRIVED_AT_PICKUP,
        ]:
            raise ValueError(f"Cannot confirm pickup from state {asg.status}.")

        prev = asg.status
        now = timezone.now()
        asg.status = DeliveryAssignmentStatus.PICKED_UP
        if not asg.accepted_at:
            asg.accepted_at = now
        if not asg.arrived_pickup_at:
            asg.arrived_pickup_at = now
        asg.picked_up_at = now
        asg.save()

        # Sync existing VendorSubOrder via OrderService
        from apps.orders.services import OrderService
        if asg.sub_order.status in [OrderStatus.CONFIRMED, OrderStatus.PROCESSING, OrderStatus.PACKED, OrderStatus.READY_FOR_DISPATCH]:
            OrderService.transition_suborder(
                sub_order_id=asg.sub_order_id,
                new_status=OrderStatus.SHIPPED,
                user=user,
                remarks=f"Picked up by rider {agent.full_name} ({agent.rider_code})",
                tracking_number=asg.assignment_number,
                delivery_provider=f"OyoPasal Fleet ({agent.rider_code})",
            )

        DeliveryLifecycleService._record_history(asg, prev, asg.status, user, f"Package picked up from {asg.pickup_store_name}", lat, lng)
        if asg.sub_order.vendor and asg.sub_order.vendor.user:
            NotificationService.send(
                recipient=asg.sub_order.vendor.user,
                title=f"Order Picked Up: {asg.sub_order.sub_order_number}",
                message=f"Rider {agent.full_name} picked up {asg.sub_order.sub_order_number}.",
                notification_type=NotificationType.DELIVERY,
                action_url='/seller?tab=orders',
            )
        if asg.parent_order.customer:
            NotificationService.send(
                recipient=asg.parent_order.customer,
                title=f"Order Picked Up: {asg.parent_order.order_number}",
                message=f"Your items from {asg.pickup_store_name} have been picked up by rider {agent.full_name}.",
                notification_type=NotificationType.DELIVERY,
                action_url=f"/orders/{asg.parent_order.id}",
            )
        return asg

    @staticmethod
    def _issue_otp_for_assignment(asg: DeliveryAssignment) -> str:
        cfg = DeliverySettings.get_active()
        # Invalidate older unverified OTPs
        DeliveryOTP.objects.filter(assignment=asg, is_used=False).update(is_used=True)
        otp_code = f"{secrets.randbelow(900000) + 100000}"
        DeliveryOTP.objects.create(
            assignment=asg,
            otp_hash=make_password(otp_code),
            sent_to=asg.parent_order.customer.email if asg.parent_order and asg.parent_order.customer else asg.recipient_phone,
            expires_at=timezone.now() + timedelta(minutes=max(5, cfg.otp_expiry_minutes)),
        )
        if asg.parent_order and asg.parent_order.customer:
            cust = asg.parent_order.customer
            NotificationService.send(
                recipient=cust,
                title=f"Delivery Verification OTP: {otp_code}",
                message=f"Share OTP {otp_code} with your OyoPasal rider ({asg.assignment_number}) upon receiving your order {asg.parent_order.order_number}. Valid for {cfg.otp_expiry_minutes} minutes.",
                notification_type=NotificationType.DELIVERY,
                action_url=f"/orders/{asg.parent_order.id}",
                metadata={'assignment_id': str(asg.id), 'otp_code': otp_code},
            )
            _safe_send_email(
                cust.email,
                f"OyoPasal Delivery Verification OTP ({asg.parent_order.order_number})",
                f"Hello {asg.recipient_name},\n\nYour single-use delivery verification OTP is: {otp_code}\nPlease provide this code to your rider at doorstep delivery.\n\nOyoPasal",
            )
        return otp_code

    @staticmethod
    @transaction.atomic
    def start_delivery(assignment_id, agent: DeliveryAgent, user, lat=None, lng=None) -> DeliveryAssignment:
        asg = DeliveryLifecycleService._get_rider_assignment(assignment_id, agent)
        if asg.status == DeliveryAssignmentStatus.OUT_FOR_DELIVERY:
            return asg
        if asg.status not in [
            DeliveryAssignmentStatus.PICKED_UP,
            DeliveryAssignmentStatus.ARRIVED_AT_PICKUP,
        ]:
            raise ValueError(f"Cannot start delivery from state {asg.status}. Confirm pickup first.")

        prev = asg.status
        now = timezone.now()
        asg.status = DeliveryAssignmentStatus.OUT_FOR_DELIVERY
        if not asg.picked_up_at:
            asg.picked_up_at = now
        asg.out_for_delivery_at = now
        asg.save()

        from apps.orders.services import OrderService
        if asg.sub_order.status != OrderStatus.OUT_FOR_DELIVERY:
            OrderService.transition_suborder(
                sub_order_id=asg.sub_order_id,
                new_status=OrderStatus.OUT_FOR_DELIVERY,
                user=user,
                remarks=f"Out for delivery with rider {agent.full_name}",
                tracking_number=asg.assignment_number,
                delivery_provider=f"OyoPasal Fleet ({agent.rider_code})",
            )

        if asg.otp_required and not DeliveryOTP.objects.filter(assignment=asg, is_used=False, expires_at__gt=now).exists():
            DeliveryLifecycleService._issue_otp_for_assignment(asg)

        DeliveryLifecycleService._record_history(asg, prev, asg.status, user, "Rider started delivery route to customer", lat, lng)
        if asg.parent_order.customer:
            NotificationService.send(
                recipient=asg.parent_order.customer,
                title=f"Order Out for Delivery: {asg.parent_order.order_number}",
                message=f"Rider {agent.full_name} is on the way to deliver your order from {asg.pickup_store_name}.",
                notification_type=NotificationType.DELIVERY,
                action_url=f"/orders/{asg.parent_order.id}",
            )
        return asg

    @staticmethod
    @transaction.atomic
    def mark_arrived_at_customer(assignment_id, agent: DeliveryAgent, user, lat=None, lng=None) -> DeliveryAssignment:
        asg = DeliveryLifecycleService._get_rider_assignment(assignment_id, agent)
        if asg.status == DeliveryAssignmentStatus.ARRIVED_AT_CUSTOMER:
            return asg
        if asg.status != DeliveryAssignmentStatus.OUT_FOR_DELIVERY:
            raise ValueError(f"Cannot mark arrived at customer from state {asg.status}.")

        prev = asg.status
        now = timezone.now()
        asg.status = DeliveryAssignmentStatus.ARRIVED_AT_CUSTOMER
        asg.arrived_customer_at = now
        asg.save()

        if asg.otp_required and not DeliveryOTP.objects.filter(assignment=asg, is_used=False, expires_at__gt=now).exists():
            DeliveryLifecycleService._issue_otp_for_assignment(asg)

        DeliveryLifecycleService._record_history(asg, prev, asg.status, user, "Rider arrived at customer destination", lat, lng)
        if asg.parent_order.customer:
            NotificationService.send(
                recipient=asg.parent_order.customer,
                title=f"Rider Arrived: {asg.parent_order.order_number}",
                message=f"Your rider {agent.full_name} has arrived at your delivery address.",
                notification_type=NotificationType.DELIVERY,
                action_url=f"/orders/{asg.parent_order.id}",
            )
        return asg

    @staticmethod
    @transaction.atomic
    def resend_otp(assignment_id, agent: DeliveryAgent, user) -> dict:
        asg = DeliveryLifecycleService._get_rider_assignment(assignment_id, agent)
        if asg.status not in [DeliveryAssignmentStatus.OUT_FOR_DELIVERY, DeliveryAssignmentStatus.ARRIVED_AT_CUSTOMER]:
            raise ValueError('OTP can only be sent while order is out for delivery or arrived at customer.')
        DeliveryLifecycleService._issue_otp_for_assignment(asg)
        return {'sent': True, 'assignment_id': str(asg.id)}

    @staticmethod
    @transaction.atomic
    def complete_delivery(
        assignment_id,
        agent: DeliveryAgent,
        user,
        otp_code: str = '',
        recipient_name: str = '',
        notes: str = '',
        photo_file=None,
        lat=None,
        lng=None,
        cod_collected: bool = True,
    ) -> DeliveryAssignment:
        asg = DeliveryLifecycleService._get_rider_assignment(assignment_id, agent)
        if asg.status == DeliveryAssignmentStatus.DELIVERED:
            return asg
        if asg.status not in [DeliveryAssignmentStatus.OUT_FOR_DELIVERY, DeliveryAssignmentStatus.ARRIVED_AT_CUSTOMER]:
            raise ValueError(f"Order must be Out for Delivery or Arrived at Customer before completing ({asg.status}).")

        cfg = DeliverySettings.get_active()
        now = timezone.now()
        verified_by_otp = False

        # Validate OTP verification requirement
        if asg.otp_required or cfg.require_otp_for_delivery:
            clean_otp = str(otp_code or '').strip()
            if not clean_otp:
                raise ValidationError({'otp_code': 'Customer delivery OTP is required to confirm completion.'})

            otp_rec = DeliveryOTP.objects.select_for_update().filter(
                assignment=asg,
                is_used=False,
            ).order_by('-created_at').first()

            if not otp_rec:
                raise ValidationError({'otp_code': 'No active OTP found. Please resend OTP to customer.'})
            if otp_rec.expires_at < now:
                raise ValidationError({'otp_code': 'OTP has expired. Please resend a new OTP to customer.'})
            if otp_rec.attempts >= otp_rec.max_attempts:
                raise ValidationError({'otp_code': 'Maximum OTP attempts exceeded. Please resend a new OTP.'})

            if not check_password(clean_otp, otp_rec.otp_hash):
                otp_rec.attempts += 1
                otp_rec.save(update_fields=['attempts', 'updated_at'])
                remaining = max(0, otp_rec.max_attempts - otp_rec.attempts)
                raise ValidationError({'otp_code': f'Invalid OTP code. {remaining} attempt(s) remaining.'})

            otp_rec.attempts += 1
            otp_rec.is_verified = True
            otp_rec.verified_at = now
            otp_rec.is_used = True
            otp_rec.save(update_fields=['attempts', 'is_verified', 'verified_at', 'is_used', 'updated_at'])
            verified_by_otp = True

        if cfg.require_photo_proof and not photo_file:
            raise ValidationError({'photo': 'Delivery proof photograph is required by platform policy.'})

        if asg.payment_method == 'COD' and asg.cod_amount > 0 and not cod_collected:
            raise ValidationError({'cod_collected': 'Cash on Delivery collection confirmation is required.'})

        lat_dec, lng_dec = None, None
        if lat is not None and lng is not None:
            try:
                lat_dec, lng_dec = RiderTelemetryService.validate_coordinates(lat, lng)
            except Exception:
                pass

        DeliveryProof.objects.update_or_create(
            assignment=asg,
            defaults={
                'verified_by_otp': verified_by_otp,
                'photo': photo_file,
                'recipient_name': (recipient_name or asg.recipient_name or '').strip(),
                'notes': (notes or 'Handed over at doorstep').strip(),
                'latitude': lat_dec,
                'longitude': lng_dec,
                'captured_by': user,
            },
        )

        prev = asg.status
        asg.status = DeliveryAssignmentStatus.DELIVERED
        asg.completed_at = now
        asg.active_sub_order = None
        if asg.payment_method == 'COD':
            asg.cod_collected = True
            asg.cod_collected_at = now

        # Compute rider earning from configurable DeliverySettings rules (NEVER hardcoded!)
        gross_fee = Decimal(str(asg.delivery_fee or 0))
        pct_earning = round(gross_fee * (cfg.rider_commission_percentage / Decimal('100.00')), 2) if gross_fee > 0 else Decimal('0.00')
        base_payout = cfg.default_rider_base_fee
        net_earning = max(base_payout, pct_earning)
        asg.rider_earning_amount = net_earning
        asg.save()

        # Create RiderEarning record (idempotent 1-to-1)
        RiderEarning.objects.get_or_create(
            assignment=asg,
            defaults={
                'agent': agent,
                'gross_delivery_fee': gross_fee,
                'base_payout': base_payout,
                'commission_rate_applied': cfg.rider_commission_percentage,
                'commission_amount': pct_earning,
                'net_earning': net_earning,
                'status': RiderEarningStatus.PENDING,
                'remarks': f"Delivery earning for {asg.assignment_number} ({asg.sub_order.sub_order_number})",
            },
        )

        # Synchronize VendorSubOrder -> DELIVERED (auto-syncs parent Order via OrderService)
        from apps.orders.services import OrderService
        OrderService.transition_suborder(
            sub_order_id=asg.sub_order_id,
            new_status=OrderStatus.DELIVERED,
            user=user,
            remarks=f"Delivered by rider {agent.full_name} ({asg.assignment_number})",
            tracking_number=asg.assignment_number,
            delivery_provider=f"OyoPasal Fleet ({agent.rider_code})",
        )

        # If parent order is COD and all suborders are delivered, mark parent payment_status PAID
        parent = asg.parent_order
        parent.refresh_from_db()
        if asg.payment_method == 'COD' and parent.status == OrderStatus.DELIVERED and parent.payment_status != 'PAID':
            parent.payment_status = 'PAID'
            parent.save(update_fields=['payment_status', 'updated_at'])
            Payment.objects.get_or_create(
                idempotency_key=f"cod-dlv-{parent.id}",
                defaults={
                    'order': parent,
                    'provider': PaymentProvider.COD,
                    'status': PaymentStatus.SUCCESS,
                    'amount': parent.grand_total,
                    'transaction_reference': f"COD-{parent.order_number}",
                    'verified_at': now,
                },
            )

        agent.total_deliveries += 1
        agent.save(update_fields=['total_deliveries', 'updated_at'])
        DeliveryDispatchService._recompute_agent_availability(agent)

        DeliveryLifecycleService._record_history(
            asg,
            prev,
            DeliveryAssignmentStatus.DELIVERED,
            user,
            f"Delivery completed. Verified OTP={verified_by_otp}. COD Collected={asg.cod_collected}",
            lat,
            lng,
        )

        if parent.customer:
            NotificationService.send(
                recipient=parent.customer,
                title=f"Order Delivered: {parent.order_number}",
                message=f"Your package from {asg.pickup_store_name} has been delivered by {agent.full_name}.",
                notification_type=NotificationType.DELIVERY,
                action_url=f"/orders/{parent.id}",
            )
        if asg.sub_order.vendor and asg.sub_order.vendor.user:
            NotificationService.send(
                recipient=asg.sub_order.vendor.user,
                title=f"Fulfillment Delivered: {asg.sub_order.sub_order_number}",
                message=f"Sub-order {asg.sub_order.sub_order_number} was delivered to the customer.",
                notification_type=NotificationType.ORDER,
                action_url='/seller?tab=orders',
            )
        _log_audit(user, AuditAction.UPDATE, 'DeliveryAssignment', asg.id, f"Completed delivery {asg.assignment_number} by {agent.rider_code}")
        return asg

    @staticmethod
    @transaction.atomic
    def report_failed_delivery(
        assignment_id,
        agent: DeliveryAgent,
        user,
        failure_reason: str,
        explanation: str = '',
        return_to_vendor: bool = False,
        lat=None,
        lng=None,
    ) -> DeliveryAssignment:
        reason_code = str(failure_reason or '').strip().upper()
        if reason_code not in FailureReasonCode.values:
            raise ValidationError({'failure_reason': f"Invalid failure reason. Choose one of: {', '.join(FailureReasonCode.values)}"})

        if reason_code == FailureReasonCode.OTHER and not (explanation or '').strip():
            raise ValidationError({'explanation': 'Detailed explanation is required when selecting Other Reason.'})

        asg = DeliveryLifecycleService._get_rider_assignment(assignment_id, agent)
        if asg.status in [DeliveryAssignmentStatus.DELIVERED, DeliveryAssignmentStatus.CANCELLED]:
            raise ValueError(f"Cannot fail delivery in status {asg.status}.")

        prev = asg.status
        now = timezone.now()
        asg.retry_count += 1
        asg.failure_reason = f"{reason_code}: {(explanation or '').strip()}".strip(': ')
        asg.failed_at = now
        asg.status = DeliveryAssignmentStatus.RETURN_TO_VENDOR if return_to_vendor else DeliveryAssignmentStatus.DELIVERY_FAILED
        if return_to_vendor:
            asg.active_sub_order = None
        asg.save()

        lat_dec, lng_dec = None, None
        if lat is not None and lng is not None:
            try:
                lat_dec, lng_dec = RiderTelemetryService.validate_coordinates(lat, lng)
            except Exception:
                pass

        DeliveryAttempt.objects.create(
            assignment=asg,
            agent=agent,
            attempt_number=asg.retry_count,
            failure_reason=reason_code,
            explanation=(explanation or '').strip(),
            return_to_vendor=return_to_vendor,
            latitude=lat_dec,
            longitude=lng_dec,
            attempted_at=now,
        )

        agent.failed_deliveries += 1
        agent.save(update_fields=['failed_deliveries', 'updated_at'])
        DeliveryDispatchService._recompute_agent_availability(agent)

        DeliveryLifecycleService._record_history(
            asg,
            prev,
            asg.status,
            user,
            f"Delivery attempt #{asg.retry_count} failed ({reason_code}). {explanation}",
            lat,
            lng,
        )

        _notify_admins(
            title=f"Delivery Failed Alert: {asg.assignment_number}",
            message=f"Rider {agent.full_name} reported {reason_code} for {asg.sub_order.sub_order_number}.",
            action_url='/admin/fleet?section=failed-deliveries',
            metadata={'assignment_id': str(asg.id), 'reason': reason_code},
        )
        if asg.parent_order.customer:
            NotificationService.send(
                recipient=asg.parent_order.customer,
                title=f"Delivery Attempt Unsuccessful: {asg.parent_order.order_number}",
                message=f"Our rider could not complete delivery ({reason_code.replace('_', ' ').title()}). Fleet support will follow up.",
                notification_type=NotificationType.DELIVERY,
                action_url=f"/orders/{asg.parent_order.id}",
            )
        _log_audit(user, AuditAction.UPDATE, 'DeliveryAssignment', asg.id, f"Delivery failed {asg.assignment_number}: {reason_code}")
        return asg


class RiderFinanceService:
    """
    Handles Rider Earnings payouts and COD Cash Reconciliation strictly separately.
    """

    @staticmethod
    @transaction.atomic
    def submit_cod_settlement(agent: DeliveryAgent, assignment_ids: list, user, remarks: str = '') -> CODSettlement:
        if not assignment_ids:
            raise ValidationError({'assignment_ids': 'Select at least one COD delivery to settle.'})

        assignments = list(
            DeliveryAssignment.objects.select_for_update()
            .filter(id__in=assignment_ids, agent=agent)
            .order_by('created_at')
        )
        if len(assignments) != len(set(str(x) for x in assignment_ids)):
            raise ValidationError({'assignment_ids': 'One or more assignments were not found for your account.'})

        total = Decimal('0.00')
        for asg in assignments:
            if asg.payment_method != 'COD' or asg.cod_amount <= 0:
                raise ValidationError({'assignment_ids': f'{asg.assignment_number} is not a COD delivery.'})
            if asg.status != DeliveryAssignmentStatus.DELIVERED or not asg.cod_collected:
                raise ValidationError({'assignment_ids': f'{asg.assignment_number} has not been delivered with COD collected.'})
            if hasattr(asg, 'cod_settlement_item'):
                raise ValidationError({'assignment_ids': f'{asg.assignment_number} is already included in a COD settlement.'})
            total += Decimal(str(asg.cod_amount))

        ref = _generate_code('COD-SET')
        while CODSettlement.objects.filter(settlement_reference=ref).exists():
            ref = _generate_code('COD-SET')

        settlement = CODSettlement.objects.create(
            settlement_reference=ref,
            agent=agent,
            submitted_by=user,
            status=CODSettlementStatus.PENDING,
            total_cod_amount=total,
            remarks=(remarks or '').strip(),
        )
        for asg in assignments:
            CODSettlementItem.objects.create(
                settlement=settlement,
                assignment=asg,
                amount=asg.cod_amount,
            )

        _notify_admins(
            title=f"COD Settlement Submitted: {ref}",
            message=f"Rider {agent.full_name} ({agent.rider_code}) submitted NPR {total:.2f} across {len(assignments)} COD deliveries.",
            action_url='/admin/fleet?section=cod',
            metadata={'settlement_id': str(settlement.id), 'reference': ref},
        )
        _log_audit(user, AuditAction.CREATE, 'CODSettlement', settlement.id, f"Submitted COD settlement {ref} for NPR {total}")
        return settlement

    @staticmethod
    @transaction.atomic
    def verify_cod_settlement(settlement_id, admin_user, approve: bool = True, remarks: str = '') -> CODSettlement:
        settlement = CODSettlement.objects.select_for_update().select_related('agent', 'agent__user').get(id=settlement_id)
        if settlement.status != CODSettlementStatus.PENDING:
            raise ValueError(f"COD settlement is already {settlement.status}.")

        now = timezone.now()
        settlement.verified_by = admin_user
        settlement.verified_at = now
        if remarks:
            settlement.remarks = remarks.strip()

        if approve:
            settlement.status = CODSettlementStatus.VERIFIED
            settlement.save()
            FinancialLedgerEntry.objects.create(
                entry_type=LedgerEntryType.CUSTOMER_PAYMENT,
                direction=DebitCredit.CREDIT,
                amount=settlement.total_cod_amount,
                reference_id=settlement.settlement_reference,
                description=f"Verified COD cash remittance from rider {settlement.agent.rider_code}",
            )
            NotificationService.send(
                recipient=settlement.agent.user,
                title=f"COD Settlement Verified: {settlement.settlement_reference}",
                message=f"Your COD cash submission of NPR {settlement.total_cod_amount:.2f} has been verified.",
                notification_type=NotificationType.SETTLEMENT,
                action_url='/rider?tab=cod',
            )
        else:
            settlement.status = CODSettlementStatus.REJECTED
            settlement.save()
            # Release linked assignments so rider can resubmit accurately
            settlement.items.all().delete()
            NotificationService.send(
                recipient=settlement.agent.user,
                title=f"COD Settlement Rejected: {settlement.settlement_reference}",
                message=f"Your COD submission ({settlement.settlement_reference}) was rejected. {remarks}".strip(),
                notification_type=NotificationType.SETTLEMENT,
                action_url='/rider?tab=cod',
            )

        _log_audit(
            admin_user,
            AuditAction.SETTLEMENT_APPROVAL,
            'CODSettlement',
            settlement.id,
            f"{'Verified' if approve else 'Rejected'} COD settlement {settlement.settlement_reference}",
        )
        return settlement

    @staticmethod
    @transaction.atomic
    def mark_earning_paid(earning_id, admin_user, payout_reference: str = '', remarks: str = '') -> RiderEarning:
        earning = RiderEarning.objects.select_for_update().select_related('agent', 'agent__user').get(id=earning_id)
        if earning.status == RiderEarningStatus.PAID:
            return earning
        now = timezone.now()
        earning.status = RiderEarningStatus.PAID
        earning.payout_reference = (payout_reference or _generate_code('RDR-PAY')).strip()
        earning.paid_at = now
        earning.paid_by = admin_user
        if remarks:
            earning.remarks = remarks.strip()
        earning.save()

        NotificationService.send(
            recipient=earning.agent.user,
            title=f"Delivery Earning Paid: NPR {earning.net_earning:.2f}",
            message=f"Payout {earning.payout_reference} processed for assignment {earning.assignment.assignment_number}.",
            notification_type=NotificationType.SETTLEMENT,
            action_url='/rider?tab=earnings',
        )
        _log_audit(
            admin_user,
            AuditAction.SETTLEMENT_APPROVAL,
            'RiderEarning',
            earning.id,
            f"Paid rider earning {earning.id} (NPR {earning.net_earning}) ref {earning.payout_reference}",
        )
        return earning


class DeliveryDashboardAnalyticsService:
    """
    Computes strictly real database KPIs, operational alerts, performance timings, and report queries.
    """

    @staticmethod
    def get_admin_dashboard() -> dict:
        now = timezone.now()
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        cfg = DeliverySettings.get_active()

        # Ensure packed / ready_for_dispatch suborders without an assignment appear in queue
        unqueued_suborders = VendorSubOrder.objects.filter(
            status__in=[OrderStatus.PACKED, OrderStatus.READY_FOR_DISPATCH],
            active_delivery_assignment__isnull=True,
        ).exclude(
            delivery_assignments__status=DeliveryAssignmentStatus.DELIVERED
        ).select_related('parent_order', 'store', 'vendor')[:50]
        for sub in unqueued_suborders:
            DeliveryDispatchService.ensure_assignment_for_suborder(sub)

        total_riders = DeliveryAgent.objects.count()
        online_riders = DeliveryAgent.objects.filter(is_online=True, account_status=RiderAccountStatus.ACTIVE).count()
        offline_riders = DeliveryAgent.objects.filter(is_online=False).count()
        available_riders = DeliveryAgent.objects.filter(
            is_online=True,
            verification_status=RiderVerificationStatus.APPROVED,
            account_status=RiderAccountStatus.ACTIVE,
            availability_status=RiderAvailabilityStatus.AVAILABLE,
        ).count()
        busy_riders = DeliveryAgent.objects.filter(
            is_online=True,
            availability_status=RiderAvailabilityStatus.BUSY,
        ).count()

        pending_apps = RiderApplication.objects.filter(
            status__in=[RiderApplicationStatus.PENDING, RiderApplicationStatus.UNDER_REVIEW]
        ).count()

        pending_assignments = DeliveryAssignment.objects.filter(
            status=DeliveryAssignmentStatus.PENDING_ASSIGNMENT
        ).count()
        active_deliveries = DeliveryAssignment.objects.filter(
            status__in=[
                DeliveryAssignmentStatus.ASSIGNED_TO_RIDER,
                DeliveryAssignmentStatus.RIDER_ACCEPTED,
                DeliveryAssignmentStatus.ARRIVED_AT_PICKUP,
                DeliveryAssignmentStatus.PICKED_UP,
                DeliveryAssignmentStatus.OUT_FOR_DELIVERY,
                DeliveryAssignmentStatus.ARRIVED_AT_CUSTOMER,
            ]
        ).count()
        completed_today = DeliveryAssignment.objects.filter(
            status=DeliveryAssignmentStatus.DELIVERED,
            completed_at__gte=today_start,
        ).count()
        failed_deliveries = DeliveryAssignment.objects.filter(
            status__in=[DeliveryAssignmentStatus.DELIVERY_FAILED, DeliveryAssignmentStatus.RETURN_TO_VENDOR]
        ).count()
        cancelled_deliveries = DeliveryAssignment.objects.filter(
            status=DeliveryAssignmentStatus.CANCELLED
        ).count()

        total_finished = DeliveryAssignment.objects.filter(
            status__in=[
                DeliveryAssignmentStatus.DELIVERED,
                DeliveryAssignmentStatus.DELIVERY_FAILED,
                DeliveryAssignmentStatus.RETURN_TO_VENDOR,
            ]
        ).count()
        total_successful = DeliveryAssignment.objects.filter(status=DeliveryAssignmentStatus.DELIVERED).count()
        failed_rate = round((failed_deliveries / total_finished) * 100, 1) if total_finished > 0 else 0.0

        # Real completion time & wait time averages in minutes
        completed_qs = DeliveryAssignment.objects.filter(
            status=DeliveryAssignmentStatus.DELIVERED,
            completed_at__isnull=False,
        ).order_by('-completed_at')[:200]
        comp_mins = []
        wait_mins = []
        for asg in completed_qs:
            start_ref = asg.assigned_at or asg.created_at
            if asg.completed_at and start_ref:
                comp_mins.append(max(0.0, (asg.completed_at - start_ref).total_seconds() / 60.0))
            if asg.assigned_at and asg.created_at:
                wait_mins.append(max(0.0, (asg.assigned_at - asg.created_at).total_seconds() / 60.0))

        avg_completion_mins = round(sum(comp_mins) / len(comp_mins), 1) if comp_mins else 0.0
        avg_wait_mins = round(sum(wait_mins) / len(wait_mins), 1) if wait_mins else 0.0

        # Operational alerts from live DB state
        delay_cutoff = now - timedelta(minutes=cfg.delivery_delay_threshold_minutes)
        awaiting_assignment_qs = DeliveryAssignment.objects.filter(
            status=DeliveryAssignmentStatus.PENDING_ASSIGNMENT
        ).select_related('parent_order', 'sub_order')
        offline_active_qs = DeliveryAssignment.objects.filter(
            status__in=[
                DeliveryAssignmentStatus.PICKED_UP,
                DeliveryAssignmentStatus.OUT_FOR_DELIVERY,
                DeliveryAssignmentStatus.ARRIVED_AT_CUSTOMER,
            ],
            agent__is_online=False,
        ).select_related('agent', 'parent_order')
        delayed_qs = DeliveryAssignment.objects.filter(
            status__in=RIDER_ACTIVE_WORKLOAD_STATUSES,
            created_at__lt=delay_cutoff,
        ).select_related('agent', 'parent_order')
        unassigned_ready_qs = DeliveryAssignment.objects.filter(
            status=DeliveryAssignmentStatus.PENDING_ASSIGNMENT,
            sub_order__status=OrderStatus.READY_FOR_DISPATCH,
        ).select_related('sub_order', 'parent_order')

        alerts = []
        for asg in unassigned_ready_qs[:5]:
            alerts.append({
                'type': 'UNASSIGNED_READY_PICKUP',
                'severity': 'high',
                'title': f"Ready for Pickup Awaiting Rider: {asg.sub_order.sub_order_number}",
                'detail': f"{asg.pickup_store_name} → {asg.dropoff_address}",
                'assignment_id': str(asg.id),
                'section': 'dispatch',
            })
        for asg in offline_active_qs[:5]:
            alerts.append({
                'type': 'RIDER_OFFLINE_ACTIVE',
                'severity': 'critical',
                'title': f"Rider Offline During Active Delivery: {asg.agent.full_name if asg.agent else 'Rider'}",
                'detail': f"Order {asg.parent_order.order_number} ({asg.status})",
                'assignment_id': str(asg.id),
                'section': 'live-tracking',
            })
        for asg in delayed_qs[:5]:
            alerts.append({
                'type': 'DELAYED_DELIVERY',
                'severity': 'warning',
                'title': f"Delayed Delivery (>{cfg.delivery_delay_threshold_minutes}m): {asg.assignment_number}",
                'detail': f"Status: {asg.status} · Rider: {asg.agent.full_name if asg.agent else 'Unassigned'}",
                'assignment_id': str(asg.id),
                'section': 'active-deliveries',
            })

        recent_activity = []
        recent_qs = DeliveryAssignment.objects.select_related(
            'parent_order', 'parent_order__customer', 'sub_order', 'agent'
        ).order_by('-updated_at')[:12]
        for asg in recent_qs:
            recent_activity.append({
                'id': str(asg.id),
                'assignment_number': asg.assignment_number,
                'order_number': asg.parent_order.order_number if asg.parent_order else '',
                'sub_order_number': asg.sub_order.sub_order_number if asg.sub_order else '',
                'customer': asg.recipient_name or (asg.parent_order.customer.full_name if asg.parent_order and asg.parent_order.customer else 'Customer'),
                'vendor_store': asg.pickup_store_name,
                'rider_name': asg.agent.full_name if asg.agent else 'Unassigned',
                'rider_code': asg.agent.rider_code if asg.agent else '',
                'status': asg.status,
                'assigned_at': asg.assigned_at.isoformat() if asg.assigned_at else None,
                'updated_at': asg.updated_at.isoformat() if asg.updated_at else None,
            })

        return {
            'kpis': {
                'total_registered_riders': total_riders,
                'online_riders': online_riders,
                'offline_riders': offline_riders,
                'available_riders': available_riders,
                'busy_riders': busy_riders,
                'pending_rider_applications': pending_apps,
                'pending_delivery_assignments': pending_assignments,
                'active_deliveries': active_deliveries,
                'completed_deliveries_today': completed_today,
                'failed_deliveries': failed_deliveries,
                'cancelled_deliveries': cancelled_deliveries,
            },
            'performance': {
                'total_deliveries_today': DeliveryAssignment.objects.filter(created_at__gte=today_start).count(),
                'successful_deliveries': total_successful,
                'failed_delivery_rate': failed_rate,
                'avg_completion_minutes': avg_completion_mins,
                'avg_assignment_wait_minutes': avg_wait_mins,
                'rider_availability_pct': round((available_riders / total_riders) * 100, 1) if total_riders > 0 else 0.0,
            },
            'alert_counts': {
                'awaiting_assignment': awaiting_assignment_qs.count(),
                'offline_during_active': offline_active_qs.count(),
                'delayed_deliveries': delayed_qs.count(),
                'failed_deliveries': failed_deliveries,
                'unassigned_ready_pickup': unassigned_ready_qs.count(),
            },
            'alerts': alerts,
            'recent_activity': recent_activity,
        }
