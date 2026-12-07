"""Tests for Firebase Admin initialization and /api/v1/auth/firebase-login/ verification."""

import datetime
import json
import time
from unittest.mock import patch

import firebase_admin
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from django.contrib.auth import get_user_model
from django.test import override_settings
from google.auth import crypt as google_crypt
from google.auth import jwt as google_jwt
from rest_framework import status
from rest_framework.test import APITestCase

from apps.accounts.models import UserRole
from apps.accounts.views import _FIREBASE_AUTH_APP_NAME
from apps.customers.models import CustomerProfile
from apps.vendors.models import VendorProfile, VendorStatus

User = get_user_model()


def _generate_test_rsa_cert_and_signer(kid='test-kid-1'):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.datetime.now(datetime.timezone.utc)
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'test-firebase-signer')])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(private_key, hashes.SHA256())
    )
    pem_private = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    pem_cert = cert.public_bytes(serialization.Encoding.PEM).decode('ascii')
    signer = google_crypt.RSASigner.from_string(pem_private)
    return signer, {kid: pem_cert}, kid


def _mint_firebase_jwt(signer, kid, *, project_id='test-c647ddb0', exp_offset=3600, email='newuser@example.com', name='Sita Gurung', sub='fb-uid-1001'):
    now = int(time.time())
    payload = {
        'iss': f'https://securetoken.google.com/{project_id}',
        'aud': project_id,
        'auth_time': now - 5,
        'user_id': sub,
        'sub': sub,
        'iat': now - 5 if exp_offset > 0 else now - 7200,
        'exp': now + exp_offset,
        'email': email,
        'email_verified': True,
        'name': name,
        'firebase': {'sign_in_provider': 'google.com'},
    }
    token_bytes = google_jwt.encode(signer, payload, key_id=kid)
    return token_bytes.decode('ascii')


class _FakeCertResponse:
    def __init__(self, certs_dict):
        self.status = 200
        self.headers = {'cache-control': 'public, max-age=3600'}
        self.data = json.dumps(certs_dict).encode('utf-8')


@override_settings(
    FIREBASE_PROJECT_ID='test-c647ddb0',
    FIREBASE_CREDENTIALS_PATH='',
    FIREBASE_CLOCK_SKEW_SECONDS=0,
)
class FirebaseLoginEndToEndTests(APITestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.signer, cls.certs, cls.kid = _generate_test_rsa_cert_and_signer()
        cls.other_signer, _, cls.other_kid = _generate_test_rsa_cert_and_signer('other-kid')

    def setUp(self):
        super().setUp()
        if _FIREBASE_AUTH_APP_NAME in firebase_admin._apps:
            firebase_admin.delete_app(firebase_admin.get_app(_FIREBASE_AUTH_APP_NAME))

    def tearDown(self):
        if _FIREBASE_AUTH_APP_NAME in firebase_admin._apps:
            firebase_admin.delete_app(firebase_admin.get_app(_FIREBASE_AUTH_APP_NAME))
        super().tearDown()

    def _cert_patch(self):
        return patch(
            'firebase_admin._token_gen.CertificateFetchRequest.__call__',
            return_value=_FakeCertResponse(self.certs),
        )

    def test_valid_firebase_login_registers_new_customer(self):
        token = _mint_firebase_jwt(
            self.signer,
            self.kid,
            project_id='test-c647ddb0',
            email='newbuyer@example.com',
            name='New Buyer',
            sub='uid-new-001',
        )
        with self._cert_patch():
            resp = self.client.post('/api/v1/auth/firebase-login/', {'id_token': token}, format='json')

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertTrue(resp.data.get('success'))
        self.assertTrue(resp.data.get('token'))
        self.assertTrue(resp.data.get('access'))
        user = User.objects.get(email='newbuyer@example.com')
        self.assertEqual(user.role, UserRole.CUSTOMER)
        self.assertTrue(user.is_verified)
        self.assertTrue(CustomerProfile.objects.filter(user=user).exists())

    def test_existing_customer_login_reuses_account(self):
        existing = User.objects.create_user(
            email='existing@example.com',
            first_name='Existing Customer',
            role=UserRole.CUSTOMER,
            is_verified=True,
        )
        token = _mint_firebase_jwt(
            self.signer,
            self.kid,
            project_id='test-c647ddb0',
            email='EXISTING@example.com',
            name='Existing Customer',
            sub='uid-existing-001',
        )
        with self._cert_patch():
            resp = self.client.post('/api/v1/auth/firebase-login/', {'id_token': token}, format='json')

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(User.objects.filter(email__iexact='existing@example.com').count(), 1)
        self.assertEqual(str(resp.data['user']['id']), str(existing.id))

    def test_expired_id_token_returns_clear_401_and_safe_log(self):
        expired_token = _mint_firebase_jwt(
            self.signer,
            self.kid,
            project_id='test-c647ddb0',
            exp_offset=-300,
        )
        with self._cert_patch(), self.assertLogs('apps.accounts.views', level='WARNING') as cm:
            resp = self.client.post('/api/v1/auth/firebase-login/', {'id_token': expired_token}, format='json')

        self.assertEqual(resp.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(resp.data['error']['code'], 'FIREBASE_TOKEN_EXPIRED')
        log_output = '\n'.join(cm.output)
        self.assertIn('EXPIRED_TOKEN', log_output)
        self.assertNotIn(expired_token, log_output)

    def test_wrong_firebase_project_returns_project_mismatch_error(self):
        wrong_project_token = _mint_firebase_jwt(
            self.signer,
            self.kid,
            project_id='precise-hue-fc70r',
        )
        with self._cert_patch(), self.assertLogs('apps.accounts.views', level='WARNING') as cm:
            resp = self.client.post('/api/v1/auth/firebase-login/', {'id_token': wrong_project_token}, format='json')

        self.assertEqual(resp.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(resp.data['error']['code'], 'FIREBASE_PROJECT_MISMATCH')
        self.assertIn('test-c647ddb0', resp.data['error']['message'])
        log_output = '\n'.join(cm.output)
        self.assertIn('PROJECT_MISMATCH', log_output)
        self.assertIn('precise-hue-fc70r', log_output)
        self.assertNotIn(wrong_project_token, log_output)

    def test_invalid_signature_token_rejected_without_leaking_token(self):
        forged_token = _mint_firebase_jwt(
            self.other_signer,
            self.kid,  # Claims valid kid, signed by wrong private key
            project_id='test-c647ddb0',
        )
        with self._cert_patch(), self.assertLogs('apps.accounts.views', level='WARNING') as cm:
            resp = self.client.post('/api/v1/auth/firebase-login/', {'id_token': forged_token}, format='json')

        self.assertEqual(resp.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(resp.data['error']['code'], 'INVALID_FIREBASE_TOKEN')
        log_output = '\n'.join(cm.output)
        self.assertIn('INVALID_SIGNATURE_OR_TOKEN', log_output)
        self.assertNotIn(forged_token, log_output)

    def test_malformed_token_rejected(self):
        with self._cert_patch():
            resp = self.client.post('/api/v1/auth/firebase-login/', {'id_token': 'malformed.jwt'}, format='json')

        self.assertEqual(resp.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(resp.data['error']['code'], 'INVALID_FIREBASE_TOKEN')

    def test_vendor_account_blocked_from_customer_firebase_login(self):
        vendor_user = User.objects.create_user(
            email='merchant@oyopasal.com',
            role=UserRole.VENDOR_OWNER,
            is_verified=True,
        )
        VendorProfile.objects.create(
            user=vendor_user,
            business_name='Merchant Store',
            slug='merchant-store',
            status=VendorStatus.APPROVED,
        )
        token = _mint_firebase_jwt(
            self.signer,
            self.kid,
            project_id='test-c647ddb0',
            email='merchant@oyopasal.com',
            name='Merchant Owner',
            sub='uid-merchant-001',
        )
        with self._cert_patch():
            resp = self.client.post('/api/v1/auth/firebase-login/', {'id_token': token}, format='json')

        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(resp.data['error']['code'], 'VENDOR_ACCOUNT_PORTAL_MISMATCH')
