import uuid
from decimal import Decimal
from django.conf import settings
from django.db import models
from django.utils import timezone
from apps.common.models import BaseModel, SoftDeletableModel
from apps.delivery.storage import private_delivery_storage
from apps.customers.models import NepalProvince


class DeliveryZone(BaseModel, SoftDeletableModel):
    """
    Logistics coverage zone with base shipping rates for Nepal districts and regions.
    """
    name = models.CharField(max_length=150, unique=True, db_index=True)
    code = models.CharField(max_length=50, unique=True)
    province = models.CharField(max_length=50, choices=NepalProvince.choices, blank=True)
    districts = models.JSONField(
        default=list,
        blank=True,
        help_text='List of district names covered e.g. ["Kathmandu", "Lalitpur", "Bhaktapur"]'
    )
    base_shipping_charge = models.DecimalField(max_digits=10, decimal_places=2, default=100.00)
    per_kg_charge = models.DecimalField(max_digits=10, decimal_places=2, default=50.00)
    estimated_delivery_days_min = models.PositiveSmallIntegerField(default=1)
    estimated_delivery_days_max = models.PositiveSmallIntegerField(default=3)
    is_active = models.BooleanField(default=True)

    class Meta:
        verbose_name = 'Delivery Zone'
        verbose_name_plural = 'Delivery Zones'
        ordering = ['name']

    def __str__(self):
        return f"{self.name} (NPR {self.base_shipping_charge})"


class DeliverySettings(BaseModel):
    """
    Platform-wide configurable delivery operations, commission, OTP, and telemetry settings.
    """
    singleton_key = models.CharField(max_length=32, unique=True, default='default')
    default_rider_base_fee = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('50.00'))
    rider_commission_percentage = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal('80.00'),
        help_text='Percentage of delivery fee paid to rider when delivery fee > 0'
    )
    per_km_bonus = models.DecimalField(max_digits=8, decimal_places=2, default=Decimal('10.00'))
    max_active_assignments_per_rider = models.PositiveSmallIntegerField(default=3)
    require_otp_for_delivery = models.BooleanField(default=True)
    require_photo_proof = models.BooleanField(default=False)
    otp_expiry_minutes = models.PositiveSmallIntegerField(default=30)
    gps_update_interval_seconds = models.PositiveSmallIntegerField(default=15)
    gps_stale_threshold_seconds = models.PositiveSmallIntegerField(default=180)
    delivery_delay_threshold_minutes = models.PositiveSmallIntegerField(default=45)
    cod_settlement_limit = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('25000.00'))
    auto_assign_enabled = models.BooleanField(default=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='updated_delivery_settings'
    )

    class Meta:
        verbose_name = 'Delivery Settings'
        verbose_name_plural = 'Delivery Settings'

    @classmethod
    def get_active(cls):
        obj, _ = cls.objects.get_or_create(singleton_key='default')
        return obj


class RiderApplicationStatus(models.TextChoices):
    PENDING = 'PENDING', 'Pending Review'
    UNDER_REVIEW = 'UNDER_REVIEW', 'Under Review'
    APPROVED = 'APPROVED', 'Approved'
    INVITATION_SENT = 'INVITATION_SENT', 'Invitation Sent'
    ACTIVE = 'ACTIVE', 'Activated'
    REJECTED = 'REJECTED', 'Rejected'


class VehicleType(models.TextChoices):
    ELECTRIC_SCOOTER = 'ELECTRIC_SCOOTER', 'Electric Scooter'
    MOTORCYCLE = 'MOTORCYCLE', 'Motorcycle'
    BICYCLE = 'BICYCLE', 'Bicycle / E-Bike'
    VAN = 'VAN', 'Delivery Van'


class RiderApplication(BaseModel):
    """
    Rider onboarding application submitted publicly before admin KYC review and activation.
    """
    application_number = models.CharField(max_length=40, unique=True, db_index=True)
    applicant_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='rider_applications'
    )
    full_name = models.CharField(max_length=150)
    email = models.EmailField(db_index=True)
    phone = models.CharField(max_length=30, db_index=True)
    address = models.CharField(max_length=255)
    district = models.CharField(max_length=100, blank=True, default='Kathmandu')
    vehicle_type = models.CharField(max_length=30, choices=VehicleType.choices, default=VehicleType.ELECTRIC_SCOOTER)
    vehicle_number = models.CharField(max_length=60)
    license_number = models.CharField(max_length=80)
    national_id_number = models.CharField(max_length=80, blank=True)
    status = models.CharField(
        max_length=25,
        choices=RiderApplicationStatus.choices,
        default=RiderApplicationStatus.PENDING,
        db_index=True
    )
    rejection_reason = models.TextField(blank=True)
    admin_notes = models.TextField(blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reviewed_rider_applications'
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'Rider Application'
        verbose_name_plural = 'Rider Applications'
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.application_number} - {self.full_name} ({self.status})"


class RiderInvitation(BaseModel):
    """
    Time-limited, hashed one-time activation token sent to approved riders.
    """
    application = models.ForeignKey(
        RiderApplication,
        on_delete=models.CASCADE,
        related_name='invitations'
    )
    email = models.EmailField(db_index=True)
    token_hash = models.CharField(max_length=128, unique=True, db_index=True)
    expires_at = models.DateTimeField()
    is_used = models.BooleanField(default=False, db_index=True)
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    def is_valid(self) -> bool:
        return not self.is_used and timezone.now() < self.expires_at


class RiderVerificationStatus(models.TextChoices):
    PENDING = 'PENDING', 'Pending'
    APPROVED = 'APPROVED', 'Approved'
    REJECTED = 'REJECTED', 'Rejected'
    SUSPENDED = 'SUSPENDED', 'Suspended'


class RiderAccountStatus(models.TextChoices):
    ACTIVE = 'ACTIVE', 'Active'
    INACTIVE = 'INACTIVE', 'Inactive'
    SUSPENDED = 'SUSPENDED', 'Suspended'


class RiderAvailabilityStatus(models.TextChoices):
    OFFLINE = 'OFFLINE', 'Offline'
    AVAILABLE = 'AVAILABLE', 'Available'
    BUSY = 'BUSY', 'Busy'


class DeliveryAgent(BaseModel, SoftDeletableModel):
    """
    Approved delivery rider profile linked 1-to-1 with an authenticated User account.
    """
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='delivery_agent'
    )
    application = models.OneToOneField(
        RiderApplication,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='delivery_agent'
    )
    rider_code = models.CharField(max_length=32, unique=True, db_index=True)
    full_name = models.CharField(max_length=150)
    phone = models.CharField(max_length=30, db_index=True)
    email = models.EmailField(db_index=True)
    address = models.CharField(max_length=255, blank=True)
    district = models.CharField(max_length=100, blank=True, default='Kathmandu')
    profile_photo = models.FileField(
        upload_to='protected_rider_docs/photos/',
        storage=private_delivery_storage,
        null=True,
        blank=True,
    )

    vehicle_type = models.CharField(max_length=30, choices=VehicleType.choices, default=VehicleType.ELECTRIC_SCOOTER)
    vehicle_number = models.CharField(max_length=60)
    license_number = models.CharField(max_length=80, blank=True)
    national_id_number = models.CharField(max_length=80, blank=True)

    verification_status = models.CharField(
        max_length=20,
        choices=RiderVerificationStatus.choices,
        default=RiderVerificationStatus.PENDING,
        db_index=True
    )
    account_status = models.CharField(
        max_length=20,
        choices=RiderAccountStatus.choices,
        default=RiderAccountStatus.ACTIVE,
        db_index=True
    )
    availability_status = models.CharField(
        max_length=20,
        choices=RiderAvailabilityStatus.choices,
        default=RiderAvailabilityStatus.OFFLINE,
        db_index=True
    )
    is_online = models.BooleanField(default=False, db_index=True)
    location_sharing_enabled = models.BooleanField(default=True)

    current_lat = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    current_lng = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    last_location_at = models.DateTimeField(null=True, blank=True, db_index=True)

    max_active_assignments = models.PositiveSmallIntegerField(default=3)
    service_zones = models.ManyToManyField(DeliveryZone, blank=True, related_name='riders')

    total_deliveries = models.PositiveIntegerField(default=0)
    failed_deliveries = models.PositiveIntegerField(default=0)
    rating = models.DecimalField(max_digits=3, decimal_places=2, default=Decimal('5.00'))

    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='approved_riders'
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    suspended_reason = models.TextField(blank=True)

    class Meta:
        verbose_name = 'Delivery Rider'
        verbose_name_plural = 'Delivery Riders'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['verification_status', 'account_status', 'is_online']),
            models.Index(fields=['availability_status', 'is_online']),
        ]

    def __str__(self):
        return f"{self.rider_code} - {self.full_name} ({self.availability_status})"


class RiderDocumentType(models.TextChoices):
    IDENTITY = 'IDENTITY', 'Identity Document (Citizenship / NID)'
    DRIVING_LICENSE = 'DRIVING_LICENSE', 'Driving License'
    VEHICLE_REGISTRATION = 'VEHICLE_REGISTRATION', 'Vehicle Registration (Bluebook)'
    PROFILE_PHOTO = 'PROFILE_PHOTO', 'Profile Photograph'


class DocumentVerificationStatus(models.TextChoices):
    PENDING = 'PENDING', 'Pending Verification'
    VERIFIED = 'VERIFIED', 'Verified'
    REJECTED = 'REJECTED', 'Rejected'


class RiderDocument(BaseModel):
    """
    Protected KYC & vehicle documents for rider applications and approved riders.
    Never served as public URLs; accessed via permission-checked download endpoint.
    """
    application = models.ForeignKey(
        RiderApplication,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='documents'
    )
    agent = models.ForeignKey(
        DeliveryAgent,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='documents'
    )
    document_type = models.CharField(max_length=30, choices=RiderDocumentType.choices, db_index=True)
    document_number = models.CharField(max_length=100, blank=True)
    file = models.FileField(upload_to='protected_rider_docs/kyc/', storage=private_delivery_storage)
    original_filename = models.CharField(max_length=255, blank=True)
    mime_type = models.CharField(max_length=120, blank=True)
    verification_status = models.CharField(
        max_length=20,
        choices=DocumentVerificationStatus.choices,
        default=DocumentVerificationStatus.PENDING,
        db_index=True
    )
    rejection_note = models.TextField(blank=True)
    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='verified_rider_documents'
    )
    verified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'Rider Document'
        verbose_name_plural = 'Rider Documents'
        ordering = ['-created_at']


class DeliveryAssignmentStatus(models.TextChoices):
    PENDING_ASSIGNMENT = 'PENDING_ASSIGNMENT', 'Pending Assignment'
    ASSIGNED_TO_RIDER = 'ASSIGNED_TO_RIDER', 'Assigned to Rider'
    RIDER_ACCEPTED = 'RIDER_ACCEPTED', 'Rider Accepted'
    ARRIVED_AT_PICKUP = 'ARRIVED_AT_PICKUP', 'Arrived at Pickup'
    PICKED_UP = 'PICKED_UP', 'Picked Up'
    OUT_FOR_DELIVERY = 'OUT_FOR_DELIVERY', 'Out for Delivery'
    ARRIVED_AT_CUSTOMER = 'ARRIVED_AT_CUSTOMER', 'Arrived at Customer'
    DELIVERED = 'DELIVERED', 'Delivered'
    DELIVERY_FAILED = 'DELIVERY_FAILED', 'Delivery Failed'
    RETURN_TO_VENDOR = 'RETURN_TO_VENDOR', 'Return to Vendor'
    CANCELLED = 'CANCELLED', 'Cancelled'


ACTIVE_ASSIGNMENT_STATUSES = {
    DeliveryAssignmentStatus.PENDING_ASSIGNMENT,
    DeliveryAssignmentStatus.ASSIGNED_TO_RIDER,
    DeliveryAssignmentStatus.RIDER_ACCEPTED,
    DeliveryAssignmentStatus.ARRIVED_AT_PICKUP,
    DeliveryAssignmentStatus.PICKED_UP,
    DeliveryAssignmentStatus.OUT_FOR_DELIVERY,
    DeliveryAssignmentStatus.ARRIVED_AT_CUSTOMER,
}

RIDER_ACTIVE_WORKLOAD_STATUSES = {
    DeliveryAssignmentStatus.ASSIGNED_TO_RIDER,
    DeliveryAssignmentStatus.RIDER_ACCEPTED,
    DeliveryAssignmentStatus.ARRIVED_AT_PICKUP,
    DeliveryAssignmentStatus.PICKED_UP,
    DeliveryAssignmentStatus.OUT_FOR_DELIVERY,
    DeliveryAssignmentStatus.ARRIVED_AT_CUSTOMER,
}


class DeliveryAssignment(BaseModel):
    """
    Sub-order-level delivery dispatch assignment supporting multi-vendor split-order logistics.
    `active_sub_order` provides a MySQL-8-safe OneToOne uniqueness guard preventing
    concurrent duplicate active assignments for the same VendorSubOrder.
    """
    assignment_number = models.CharField(max_length=50, unique=True, db_index=True)
    parent_order = models.ForeignKey(
        'orders.Order',
        on_delete=models.CASCADE,
        related_name='delivery_assignments'
    )
    sub_order = models.ForeignKey(
        'orders.VendorSubOrder',
        on_delete=models.CASCADE,
        related_name='delivery_assignments'
    )
    active_sub_order = models.OneToOneField(
        'orders.VendorSubOrder',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='active_delivery_assignment',
        help_text='Non-null only while assignment is active; prevents duplicate active assignments in MySQL 8'
    )
    agent = models.ForeignKey(
        DeliveryAgent,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='assignments'
    )
    status = models.CharField(
        max_length=30,
        choices=DeliveryAssignmentStatus.choices,
        default=DeliveryAssignmentStatus.PENDING_ASSIGNMENT,
        db_index=True
    )

    # Pickup & Dropoff Snapshots
    pickup_store_name = models.CharField(max_length=255, blank=True)
    pickup_address = models.CharField(max_length=500, blank=True)
    pickup_lat = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    pickup_lng = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)

    recipient_name = models.CharField(max_length=150, blank=True)
    recipient_phone = models.CharField(max_length=40, blank=True)
    dropoff_address = models.CharField(max_length=500, blank=True)
    dropoff_lat = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    dropoff_lng = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    delivery_instructions = models.TextField(blank=True)

    # COD & Fee Snapshot
    payment_method = models.CharField(max_length=40, default='COD')
    cod_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    cod_collected = models.BooleanField(default=False, db_index=True)
    cod_collected_at = models.DateTimeField(null=True, blank=True)
    delivery_fee = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    rider_earning_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    otp_required = models.BooleanField(default=True)

    # Latest telemetry snapshot on assignment
    current_lat = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    current_lng = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    current_speed_kmh = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal('0.00'))
    eta_minutes = models.PositiveIntegerField(null=True, blank=True)

    # Audit & Lifecycle timestamps
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='assigned_deliveries'
    )
    assigned_at = models.DateTimeField(null=True, blank=True)
    accepted_at = models.DateTimeField(null=True, blank=True)
    arrived_pickup_at = models.DateTimeField(null=True, blank=True)
    picked_up_at = models.DateTimeField(null=True, blank=True)
    out_for_delivery_at = models.DateTimeField(null=True, blank=True)
    arrived_customer_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True, db_index=True)
    failed_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)

    cancellation_reason = models.TextField(blank=True)
    rejection_reason = models.TextField(blank=True)
    failure_reason = models.TextField(blank=True)
    retry_count = models.PositiveSmallIntegerField(default=0)

    class Meta:
        verbose_name = 'Delivery Assignment'
        verbose_name_plural = 'Delivery Assignments'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['status', 'created_at']),
            models.Index(fields=['agent', 'status']),
            models.Index(fields=['parent_order', 'status']),
        ]

    def __str__(self):
        return f"{self.assignment_number} [{self.status}]"

    def save(self, *args, **kwargs):
        if self.status in ACTIVE_ASSIGNMENT_STATUSES:
            if self.active_sub_order_id is None and self.sub_order_id is not None:
                self.active_sub_order_id = self.sub_order_id
        else:
            self.active_sub_order = None
        super().save(*args, **kwargs)


class RiderLocation(BaseModel):
    """
    Time-series GPS coordinate trail transmitted by a rider's actual device.
    """
    agent = models.ForeignKey(
        DeliveryAgent,
        on_delete=models.CASCADE,
        related_name='locations'
    )
    assignment = models.ForeignKey(
        DeliveryAssignment,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='locations'
    )
    latitude = models.DecimalField(max_digits=10, decimal_places=7)
    longitude = models.DecimalField(max_digits=10, decimal_places=7)
    speed_kmh = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal('0.00'))
    heading = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    accuracy_meters = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    recorded_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ['-recorded_at']
        indexes = [
            models.Index(fields=['agent', '-recorded_at']),
            models.Index(fields=['assignment', '-recorded_at']),
        ]


class DeliveryStatusHistory(BaseModel):
    """
    Immutable status transition audit trail for every DeliveryAssignment.
    """
    assignment = models.ForeignKey(
        DeliveryAssignment,
        on_delete=models.CASCADE,
        related_name='status_history'
    )
    previous_status = models.CharField(max_length=35)
    new_status = models.CharField(max_length=35)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True
    )
    remarks = models.TextField(blank=True)
    latitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    longitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)

    class Meta:
        ordering = ['-created_at']


class DeliveryOTP(BaseModel):
    """
    Time-limited, hashed, single-use OTP verification record for doorstep delivery completion.
    """
    assignment = models.ForeignKey(
        DeliveryAssignment,
        on_delete=models.CASCADE,
        related_name='otps'
    )
    otp_hash = models.CharField(max_length=128)
    sent_to = models.CharField(max_length=150, blank=True)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    max_attempts = models.PositiveSmallIntegerField(default=5)
    is_verified = models.BooleanField(default=False)
    verified_at = models.DateTimeField(null=True, blank=True)
    is_used = models.BooleanField(default=False)

    class Meta:
        ordering = ['-created_at']


class DeliveryProof(BaseModel):
    """
    Secure delivery proof record capturing verification mode, optional photo, and GPS coordinates.
    """
    assignment = models.OneToOneField(
        DeliveryAssignment,
        on_delete=models.CASCADE,
        related_name='proof'
    )
    verified_by_otp = models.BooleanField(default=False)
    photo = models.FileField(
        upload_to='protected_delivery_proofs/',
        storage=private_delivery_storage,
        null=True,
        blank=True,
    )
    recipient_name = models.CharField(max_length=150, blank=True)
    notes = models.TextField(blank=True)
    latitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    longitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    captured_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True
    )


class FailureReasonCode(models.TextChoices):
    CUSTOMER_UNAVAILABLE = 'CUSTOMER_UNAVAILABLE', 'Customer Unavailable'
    INCORRECT_ADDRESS = 'INCORRECT_ADDRESS', 'Incorrect Delivery Address'
    CUSTOMER_UNREACHABLE = 'CUSTOMER_UNREACHABLE', 'Customer Unreachable'
    LOCATION_INACCESSIBLE = 'LOCATION_INACCESSIBLE', 'Delivery Location Inaccessible'
    OTHER = 'OTHER', 'Other Reason'


class DeliveryAttempt(BaseModel):
    """
    Tracks failed delivery attempts and retry/return-to-vendor decisions.
    """
    assignment = models.ForeignKey(
        DeliveryAssignment,
        on_delete=models.CASCADE,
        related_name='attempts'
    )
    agent = models.ForeignKey(
        DeliveryAgent,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='delivery_attempts'
    )
    attempt_number = models.PositiveSmallIntegerField(default=1)
    failure_reason = models.CharField(max_length=40, choices=FailureReasonCode.choices)
    explanation = models.TextField(blank=True)
    return_to_vendor = models.BooleanField(default=False)
    latitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    longitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    attempted_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-attempted_at']


class RiderEarningStatus(models.TextChoices):
    PENDING = 'PENDING', 'Pending Payout'
    APPROVED = 'APPROVED', 'Approved'
    PAID = 'PAID', 'Paid'


class RiderEarning(BaseModel):
    """
    Rider delivery earnings record computed from configurable DeliverySettings commission rules.
    Strictly separated from COD collections.
    """
    assignment = models.OneToOneField(
        DeliveryAssignment,
        on_delete=models.CASCADE,
        related_name='earning_record'
    )
    agent = models.ForeignKey(
        DeliveryAgent,
        on_delete=models.PROTECT,
        related_name='earnings'
    )
    gross_delivery_fee = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    base_payout = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    commission_rate_applied = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('80.00'))
    commission_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    net_earning = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    status = models.CharField(
        max_length=20,
        choices=RiderEarningStatus.choices,
        default=RiderEarningStatus.PENDING,
        db_index=True
    )
    payout_reference = models.CharField(max_length=120, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    paid_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='paid_rider_earnings'
    )
    remarks = models.TextField(blank=True)

    class Meta:
        ordering = ['-created_at']


class CODSettlementStatus(models.TextChoices):
    PENDING = 'PENDING', 'Pending Verification'
    VERIFIED = 'VERIFIED', 'Verified & Settled'
    REJECTED = 'REJECTED', 'Rejected'


class CODSettlement(BaseModel):
    """
    Cash-on-Delivery cash reconciliation batch submitted by a rider and verified by admin.
    Strictly distinct from RiderEarning.
    """
    settlement_reference = models.CharField(max_length=60, unique=True, db_index=True)
    agent = models.ForeignKey(
        DeliveryAgent,
        on_delete=models.PROTECT,
        related_name='cod_settlements'
    )
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='submitted_cod_settlements'
    )
    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='verified_cod_settlements'
    )
    status = models.CharField(
        max_length=20,
        choices=CODSettlementStatus.choices,
        default=CODSettlementStatus.PENDING,
        db_index=True
    )
    total_cod_amount = models.DecimalField(max_digits=12, decimal_places=2)
    submitted_at = models.DateTimeField(default=timezone.now)
    verified_at = models.DateTimeField(null=True, blank=True)
    remarks = models.TextField(blank=True)

    class Meta:
        ordering = ['-created_at']


class CODSettlementItem(BaseModel):
    """
    Links a COD-collected DeliveryAssignment 1-to-1 to a CODSettlement batch
    to guarantee at database level that no COD order can be settled twice.
    """
    settlement = models.ForeignKey(
        CODSettlement,
        on_delete=models.CASCADE,
        related_name='items'
    )
    assignment = models.OneToOneField(
        DeliveryAssignment,
        on_delete=models.PROTECT,
        related_name='cod_settlement_item'
    )
    amount = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        ordering = ['-created_at']
