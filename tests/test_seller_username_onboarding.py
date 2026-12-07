import uuid
from rest_framework.test import APITestCase
from apps.accounts.models import User, UserRole
from apps.vendors.models import (
    VendorProfile,
    VendorStatus,
    SellerApplication,
    SellerApplicationStatus,
)
from apps.stores.models import Store


class TestSellerUsernameOptionAOnboarding(APITestCase):
    """End-to-end verification of Option A: Username + Password store registration, Admin approval, and instant /seller login with zero email required."""

    def setUp(self):
        self.admin_user = User.objects.create_user(
            email=f"admin_{uuid.uuid4().hex[:6]}@oyopasal.np",
            password="AdminStrongPassword123!",
            role=UserRole.SUPER_ADMIN,
            is_staff=True,
            is_superuser=True,
        )

    def test_full_option_a_username_flow_without_email(self):
        suffix = uuid.uuid4().hex[:6]
        chosen_username = f"Himalayan_Mart_{suffix}"
        normalized_username = chosen_username.lower()
        chosen_password = "SellerPass2026!"
        store_name = f"Himalayan Organic Mart {suffix}"

        # 1. Submit application with username + password and NO email
        apply_payload = {
            'full_name': 'Suman Gurung',
            'username': chosen_username,
            'password': chosen_password,
            'confirm_password': chosen_password,
            'email': '',
            'phone': '+977 9801122334',
            'business_name': store_name,
            'business_category': 'Organic & Local Farm Specialties',
            'province': 'Bagmati Province',
            'district': 'Kathmandu',
            'municipality': 'Kathmandu Metropolitan',
            'complete_address': 'Jhamsikhel, Lalitpur',
            'declaration_confirmed': True,
        }
        res_apply = self.client.post('/api/v1/seller/applications/apply/', apply_payload, format='json')
        assert res_apply.status_code == 201, res_apply.content
        apply_json = res_apply.json()
        assert apply_json['success'] is True
        assert apply_json['status'] == SellerApplicationStatus.PENDING
        assert apply_json['data']['username'] == normalized_username
        assert apply_json['data']['activated_mode'] == 'INSTANT_AFTER_APPROVAL'
        app_num = apply_json['application_number']

        app_obj = SellerApplication.objects.get(application_number=app_num)
        assert app_obj.username == normalized_username
        assert app_obj.email == ''
        assert app_obj.password_hash != '' and app_obj.password_hash != chosen_password

        # 2. Duplicate pending username must be rejected
        dup_payload = dict(apply_payload)
        dup_payload['business_name'] = f"Another Store {suffix}"
        res_dup = self.client.post('/api/v1/seller/applications/apply/', dup_payload, format='json')
        assert res_dup.status_code == 400

        # 3. Attempting /seller login BEFORE admin approval is blocked with 403 APPLICATION_PENDING_REVIEW
        res_pending_login = self.client.post(
            '/api/auth/login-vendor/',
            {'identifier': normalized_username, 'password': chosen_password},
            format='json',
        )
        assert res_pending_login.status_code == 403, res_pending_login.content
        pending_err = res_pending_login.json().get('error', {})
        assert pending_err.get('code') == 'APPLICATION_PENDING_REVIEW'

        # 4. Track application using reference number + username (no email needed)
        res_track = self.client.post(
            '/api/v1/seller/applications/track/',
            {'application_number': app_num, 'identifier': normalized_username},
            format='json',
        )
        assert res_track.status_code == 200, res_track.content
        track_data = res_track.json()['data']
        assert track_data['application_number'] == app_num
        assert track_data['username'] == normalized_username
        assert track_data['has_credentials'] is True
        assert track_data['status'] == SellerApplicationStatus.PENDING

        # 5. Admin inspects detail endpoint -> must NOT leak password_hash
        self.client.force_authenticate(user=self.admin_user)
        res_detail = self.client.get(f'/api/v1/seller/admin/applications/{app_obj.id}/')
        assert res_detail.status_code == 200
        detail_app = res_detail.json()['application']
        assert 'password_hash' not in detail_app
        assert detail_app['username'] == normalized_username
        assert detail_app['has_credentials'] is True

        # 6. Admin approves -> store & seller account activate immediately
        res_approve = self.client.post(f'/api/v1/seller/admin/applications/{app_obj.id}/approve/', {}, format='json')
        assert res_approve.status_code == 200, res_approve.content
        approve_json = res_approve.json()
        assert approve_json['success'] is True
        assert approve_json['activated_immediately'] is True
        assert approve_json['status'] == SellerApplicationStatus.ACTIVE
        assert approve_json['username'] == normalized_username

        app_obj.refresh_from_db()
        assert app_obj.status == SellerApplicationStatus.ACTIVE
        seller_user = User.objects.get(username__iexact=normalized_username)
        assert seller_user.role == UserRole.VENDOR
        assert seller_user.is_active is True
        assert seller_user.is_verified is True

        vp = VendorProfile.objects.get(user=seller_user)
        assert vp.status == VendorStatus.APPROVED
        store = Store.objects.get(vendor=vp)
        assert store.is_verified is True
        assert store.is_active is True

        # 7. Seller immediately logs into /seller using username + password (zero email needed)
        self.client.force_authenticate(user=None)
        res_wrong_pw = self.client.post(
            '/api/auth/login-vendor/',
            {'identifier': normalized_username, 'password': 'WrongPassword99!'},
            format='json',
        )
        assert res_wrong_pw.status_code == 401

        res_login = self.client.post(
            '/api/auth/login-vendor/',
            {'identifier': chosen_username, 'password': chosen_password},
            format='json',
        )
        assert res_login.status_code == 200, res_login.content
        login_json = res_login.json()
        assert login_json.get('access')
        assert login_json['user']['username'] == normalized_username
        assert login_json['user']['vendor']['is_approved'] is True
        assert login_json['user']['vendor']['business_name'] == store_name

        # 8. Username remains reserved after activation
        res_reuse = self.client.post('/api/v1/seller/applications/apply/', dup_payload, format='json')
        assert res_reuse.status_code == 400

    def test_validation_rejects_missing_username_and_email_or_mismatched_passwords(self):
        # Missing username and email
        res_empty = self.client.post(
            '/api/v1/seller/applications/apply/',
            {
                'full_name': 'Test Owner',
                'phone': '+977 9800001122',
                'business_name': 'Zero Creds Store',
                'complete_address': 'Pokhara',
                'declaration_confirmed': True,
            },
            format='json',
        )
        assert res_empty.status_code == 400

        # Mismatched passwords
        res_mismatch = self.client.post(
            '/api/v1/seller/applications/apply/',
            {
                'full_name': 'Test Owner',
                'username': f'pokhara_{uuid.uuid4().hex[:5]}',
                'password': 'Password123',
                'confirm_password': 'DifferentPassword456',
                'phone': '+977 9800001122',
                'business_name': 'Pokhara Store',
                'complete_address': 'Lakeside, Pokhara',
                'declaration_confirmed': True,
            },
            format='json',
        )
        assert res_mismatch.status_code == 400
