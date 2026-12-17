import re
from rest_framework import serializers
from apps.vendors.models import (
    SellerApplication,
    SellerApplicationStatus,
    SellerApplicationAudit,
    VendorInvitation,
)


class SellerApplicationCreateSerializer(serializers.ModelSerializer):
    email = serializers.EmailField(required=False, allow_blank=True)
    username = serializers.CharField(required=False, allow_blank=True, max_length=64)
    password = serializers.CharField(required=False, allow_blank=True, write_only=True, min_length=6)
    confirm_password = serializers.CharField(required=False, allow_blank=True, write_only=True)
    registration_doc_url = serializers.CharField(required=False, allow_blank=True, max_length=500)
    pan_vat_doc_url = serializers.CharField(required=False, allow_blank=True, max_length=500)
    logo_url = serializers.CharField(required=False, allow_blank=True, max_length=500)
    latitude = serializers.DecimalField(max_digits=10, decimal_places=7, required=False, allow_null=True)
    longitude = serializers.DecimalField(max_digits=10, decimal_places=7, required=False, allow_null=True)

    class Meta:
        model = SellerApplication
        fields = [
            'full_name',
            'username',
            'email',
            'password',
            'confirm_password',
            'phone',
            'alt_phone',
            'business_name',
            'business_category',
            'business_description',
            'business_contact_phone',
            'business_contact_email',
            'registration_number',
            'pan_vat_number',
            'province',
            'district',
            'municipality',
            'ward_number',
            'complete_address',
            'postal_code',
            'latitude',
            'longitude',
            'registration_doc_url',
            'pan_vat_doc_url',
            'logo_url',
            'supporting_docs',
            'declaration_confirmed',
        ]

    def validate_username(self, value):
        cleaned = (value or '').strip().lower()
        if cleaned and not re.match(r'^[a-zA-Z0-9_.-]{3,30}$', cleaned):
            raise serializers.ValidationError(
                'Username must be 3-30 characters and contain only letters, numbers, dots, hyphens, or underscores.'
            )
        return cleaned

    def validate_email(self, value):
        return (value or '').strip().lower()

    def validate_declaration_confirmed(self, value):
        if not value:
            raise serializers.ValidationError("You must confirm that submitted information is accurate and agree to seller terms.")
        return value

    def validate_latitude(self, value):
        if value is not None and (value < -90 or value > 90):
            raise serializers.ValidationError('Latitude must be between -90 and 90.')
        return value

    def validate_longitude(self, value):
        if value is not None and (value < -180 or value > 180):
            raise serializers.ValidationError('Longitude must be between -180 and 180.')
        return value

    def validate(self, attrs):
        username = (attrs.get('username') or '').strip().lower()
        email = (attrs.get('email') or '').strip().lower()
        password = attrs.get('password') or ''
        confirm_password = attrs.get('confirm_password') or ''

        if not username and not email:
            raise serializers.ValidationError({'email': 'A valid email address (or store username) is required.'})

        if username and not password:
            raise serializers.ValidationError({'password': 'A password (minimum 6 characters) is required for store login.'})

        if password and confirm_password and password != confirm_password:
            raise serializers.ValidationError({'confirm_password': 'Passwords do not match.'})

        return attrs


class SellerApplicationTrackSerializer(serializers.Serializer):
    application_number = serializers.CharField(max_length=64, required=True)
    email = serializers.CharField(max_length=150, required=False, allow_blank=True)
    username = serializers.CharField(max_length=64, required=False, allow_blank=True)
    identifier = serializers.CharField(max_length=150, required=False, allow_blank=True)

    def validate(self, attrs):
        lookup = (attrs.get('identifier') or attrs.get('username') or attrs.get('email') or '').strip()
        if not lookup:
            raise serializers.ValidationError({'identifier': 'Please enter your username or email address.'})
        return attrs


class SellerApplicationAuditSerializer(serializers.ModelSerializer):
    actor_name = serializers.SerializerMethodField()

    class Meta:
        model = SellerApplicationAudit
        fields = [
            'id',
            'action',
            'actor_name',
            'notes',
            'previous_status',
            'new_status',
            'created_at',
        ]

    def get_actor_name(self, obj):
        if not obj.actor:
            return 'System'
        return obj.actor.full_name or obj.actor.email


class SellerApplicationListSerializer(serializers.ModelSerializer):
    has_credentials = serializers.SerializerMethodField()

    class Meta:
        model = SellerApplication
        fields = [
            'id',
            'application_number',
            'full_name',
            'username',
            'email',
            'phone',
            'business_name',
            'business_category',
            'province',
            'district',
            'status',
            'has_credentials',
            'created_at',
            'reviewed_at',
        ]

    def get_has_credentials(self, obj):
        return bool((obj.username or obj.email) and obj.password_hash)


class SellerApplicationDetailSerializer(serializers.ModelSerializer):
    audit_logs = SellerApplicationAuditSerializer(many=True, read_only=True)
    reviewed_by_email = serializers.SerializerMethodField()
    has_credentials = serializers.SerializerMethodField()

    class Meta:
        model = SellerApplication
        exclude = ['password_hash']

    def get_reviewed_by_email(self, obj):
        return obj.reviewed_by.email if obj.reviewed_by else None

    def get_has_credentials(self, obj):
        return bool((obj.username or obj.email) and obj.password_hash)


class AdminApplicationStatusUpdateSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=SellerApplicationStatus.choices, required=False)
    notes = serializers.CharField(required=False, allow_blank=True)
    rejection_reason = serializers.CharField(required=False, allow_blank=True)
    additional_info = serializers.CharField(required=False, allow_blank=True)


class VendorActivationSubmitSerializer(serializers.Serializer):
    token = serializers.CharField(required=True)
    password = serializers.CharField(min_length=6, write_only=True, required=True)
    confirm_password = serializers.CharField(min_length=6, write_only=True, required=False)

    def validate(self, attrs):
        pw = attrs.get('password')
        cpw = attrs.get('confirm_password')
        if cpw and pw != cpw:
            raise serializers.ValidationError({'confirm_password': 'Passwords do not match.'})
        return attrs
