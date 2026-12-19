from datetime import timedelta
import logging
import secrets
from django.conf import settings
from django.db.models import Q
from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.core.mail import EmailMultiAlternatives, send_mail
from django.utils import timezone
from django.utils.encoding import force_bytes, force_str
from django.utils.html import escape
from django.utils.http import urlsafe_base64_encode, urlsafe_base64_decode
from django.views.decorators.csrf import ensure_csrf_cookie
from django.middleware.csrf import get_token
from django.utils.decorators import method_decorator
from rest_framework import generics, status, serializers
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework_simplejwt.views import TokenObtainPairView
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.exceptions import TokenError
from drf_spectacular.utils import extend_schema

from apps.accounts.serializers import (
    CustomTokenObtainPairSerializer,
    UserRegistrationSerializer,
    CustomerRegistrationSerializer,
    VendorRegistrationSerializer,
    UserDetailSerializer,
    ChangePasswordSerializer,
    LogoutSerializer,
    PasswordResetRequestSerializer,
    PasswordResetConfirmSerializer,
    AccountActivationSerializer,
    SellerForgotPasswordRequestSerializer,
    SellerForgotPasswordConfirmSerializer,
)
from apps.accounts.models import SellerPasswordResetOTP, UserRole

User = get_user_model()

class CustomTokenObtainPairView(TokenObtainPairView):
    """
    Customer Login Endpoint (POST /api/auth/login/).
    Strictly verifies that the authenticated user has the CUSTOMER role.
    Rejects Vendors attempting to log in through the Customer portal with HTTP 403 Forbidden.
    """
    serializer_class = CustomTokenObtainPairSerializer

    @extend_schema(
        summary="Customer Login (JWT Token Obtain)",
        description="Authenticate customer via email/phone and password. Strictly rejects merchant/vendor credentials.",
        responses={200: CustomTokenObtainPairSerializer}
    )
    def post(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        try:
            serializer.is_valid(raise_exception=True)
        except AuthenticationFailed as e:
            detail_msg = e.detail if hasattr(e, 'detail') else 'Invalid credentials provided.'
            if isinstance(detail_msg, dict) and 'detail' in detail_msg:
                detail_msg = detail_msg['detail']
            return Response({'detail': detail_msg}, status=status.HTTP_401_UNAUTHORIZED)
        except serializers.ValidationError as e:
            return Response(e.detail, status=status.HTTP_400_BAD_REQUEST)

        user = serializer.user
        role_str = getattr(user, 'role', '')

        # Check for administrative roles
        is_admin = role_str in [
            UserRole.SUPER_ADMIN, UserRole.ADMIN, UserRole.SUPPORT_ADMIN,
            UserRole.FINANCE_ADMIN, UserRole.OPERATIONS_ADMIN,
            'SUPER_ADMIN', 'ADMIN', 'SUPPORT_ADMIN', 'FINANCE_ADMIN', 'OPERATIONS_ADMIN'
        ] or user.is_superuser or user.is_staff

        # Merchant / Vendor detection
        vendor_roles = [UserRole.VENDOR, UserRole.VENDOR_OWNER, UserRole.VENDOR_STAFF, 'VENDOR', 'VENDOR_OWNER', 'VENDOR_STAFF']
        is_vendor = role_str in vendor_roles or hasattr(user, 'vendor_profile') or getattr(user, 'is_vendor', False)

        # Rider detection
        rider_roles = [UserRole.DELIVERY_RIDER, UserRole.RIDER, 'DELIVERY_RIDER', 'DELIVERY_AGENT', 'RIDER']
        is_rider = role_str in rider_roles or hasattr(user, 'delivery_agent')

        if is_rider and not is_admin:
            return Response({
                'success': False,
                'detail': "This account is registered as a Delivery Rider. Please sign in via the Rider Portal at /rider.",
                'error': {
                    'code': 'RIDER_ACCOUNT_PORTAL_MISMATCH',
                    'message': "This account is registered as a Delivery Rider. Please sign in via the Rider Portal at /rider.",
                    'action': 'GO_TO_RIDER_PORTAL',
                    'portal': '/rider',
                }
            }, status=status.HTTP_403_FORBIDDEN)

        if is_vendor and not is_admin:
            return Response({
                'success': False,
                'detail': "This account is registered as a Merchant/Vendor. Please sign in via the Merchant Portal at /seller.",
                'error': {
                    'code': 'VENDOR_ACCOUNT_PORTAL_MISMATCH',
                    'message': "This account is registered as a Merchant/Vendor. Please sign in via the Merchant Portal at /seller.",
                    'action': 'GO_TO_SELLER_PORTAL',
                    'portal': '/seller',
                }
            }, status=status.HTTP_403_FORBIDDEN)

        if role_str != UserRole.CUSTOMER and not is_admin:
            return Response({
                'success': False,
                'detail': "Only customer accounts are permitted to sign in through the customer storefront.",
                'error': {
                    'code': 'CUSTOMER_ROLE_REQUIRED',
                    'message': "Only customer accounts are permitted to sign in through the customer storefront.",
                    'action': 'CUSTOMER_LOGIN_ONLY',
                }
            }, status=status.HTTP_403_FORBIDDEN)

        return Response(serializer.validated_data, status=status.HTTP_200_OK)


class RegisterView(generics.CreateAPIView):
    """
    Register a new Customer, Vendor Owner, or Supplier Owner account.
    """
    queryset = User.objects.all()
    serializer_class = UserRegistrationSerializer
    permission_classes = [AllowAny]

    @extend_schema(
        summary="User Registration",
        description="Self-registration for Customers, Vendors, and Wholesale Suppliers.",
        responses={201: UserDetailSerializer}
    )
    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        user_data = UserDetailSerializer(user).data
        
        token_serializer = CustomTokenObtainPairSerializer()
        refresh = token_serializer.get_token(user)
        access_token = str(refresh.access_token)

        return Response({
            'success': True,
            'message': 'Account created successfully.',
            'token': access_token,
            'access': access_token,
            'refresh': str(refresh),
            'tokens': {
                'access': access_token,
                'refresh': str(refresh)
            },
            'user': user_data,
            'data': user_data
        }, status=status.HTTP_201_CREATED)


class CustomerRegisterView(generics.CreateAPIView):
    """
    Dedicated Customer Registration Endpoint (POST /api/auth/register-customer/).
    Accepts ONLY full_name, email_or_phone, and password.
    Creates a user with role='CUSTOMER' and is_vendor=False.
    Does NOT auto-create a Store or VendorProfile.
    """
    queryset = User.objects.all()
    serializer_class = CustomerRegistrationSerializer
    permission_classes = [AllowAny]

    @extend_schema(
        summary="Customer Registration",
        description="Self-registration for Customers only. Never grants vendor/store access.",
        responses={201: UserDetailSerializer}
    )
    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        user_data = UserDetailSerializer(user).data
        user_data['is_vendor'] = False
        user_data['has_vendor_access'] = False

        token_serializer = CustomTokenObtainPairSerializer()
        refresh = token_serializer.get_token(user)
        access_token = str(refresh.access_token)

        return Response({
            'success': True,
            'message': 'Customer account created successfully.',
            'token': access_token,
            'access': access_token,
            'refresh': str(refresh),
            'tokens': {
                'access': access_token,
                'refresh': str(refresh)
            },
            'user': user_data,
            'data': user_data
        }, status=status.HTTP_201_CREATED)


class VendorRegisterView(generics.CreateAPIView):
    """
    Vendor / Partner Store Registration Endpoint (POST /api/auth/register-vendor/).
    Triggered exclusively from 'Become a Seller / Apply to Become a Partner Store'.
    Requires merchant-specific fields: owner_name, store_name, store_category,
    store_address, email_or_phone, password, and optional pan_vat_number.
    Creates user with role='VENDOR' and linked Store with is_verified=False (status='PENDING').
    """
    queryset = User.objects.all()
    serializer_class = VendorRegistrationSerializer
    permission_classes = [AllowAny]

    @extend_schema(
        summary="Vendor / Merchant Store Registration",
        description="Merchant partner application to register store and vendor profile awaiting admin verification.",
        responses={201: UserDetailSerializer}
    )
    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        user_data = UserDetailSerializer(user).data
        user_data['is_vendor'] = True
        user_data['has_vendor_access'] = True

        token_serializer = CustomTokenObtainPairSerializer()
        refresh = token_serializer.get_token(user)
        access_token = str(refresh.access_token)

        vp = getattr(user, 'vendor_profile', None)
        v_dict = None
        if vp:
            v_dict = {
                'id': str(vp.id),
                'name': vp.business_name,
                'business_name': vp.business_name,
                'status': vp.status,
                'approval_status': str(vp.status).lower(),
                'is_approved': False,
                'is_verified': False,
                'slug': vp.slug,
            }

        return Response({
            'success': True,
            'message': 'Seller application submitted successfully! Your store is pending admin approval.',
            'token': access_token,
            'access': access_token,
            'refresh': str(refresh),
            'tokens': {
                'access': access_token,
                'refresh': str(refresh)
            },
            'user': user_data,
            'vendor': v_dict,
            'data': user_data
        }, status=status.HTTP_201_CREATED)


class MeView(APIView):
    """
    Retrieve or update profile details of the authenticated user.
    """
    permission_classes = [IsAuthenticated]

    @extend_schema(
        summary="Current User Profile",
        description="Retrieve active user profile, assigned roles, and organization references.",
        responses={200: UserDetailSerializer}
    )
    def get(self, request):
        serializer = UserDetailSerializer(request.user)
        payload = dict(serializer.data)
        payload['success'] = True
        payload['message'] = 'Profile retrieved successfully'
        payload['data'] = serializer.data
        return Response(payload)

    @extend_schema(
        summary="Update Current User Profile",
        description="Update personal details (names, phone, avatar) of authenticated user.",
        request=UserDetailSerializer,
        responses={200: UserDetailSerializer}
    )
    def patch(self, request):
        serializer = UserDetailSerializer(request.user, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        payload = dict(serializer.data)
        payload['success'] = True
        payload['message'] = 'Profile updated successfully'
        payload['data'] = serializer.data
        return Response(payload)

    def put(self, request):
        return self.patch(request)


class ChangePasswordView(APIView):
    """
    Secure password change for authenticated users.
    """
    permission_classes = [IsAuthenticated]

    @extend_schema(
        summary="Change Password",
        description="Update account password with validation against previous password.",
        request=ChangePasswordSerializer,
        responses={200: dict}
    )
    def post(self, request):
        serializer = ChangePasswordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        user = request.user
        if not user.check_password(serializer.validated_data['old_password']):
            return Response({
                'success': False,
                'error': {
                    'code': 'INVALID_OLD_PASSWORD',
                    'message': 'The old password entered is incorrect.',
                    'details': None
                }
            }, status=status.HTTP_400_BAD_REQUEST)

        user.set_password(serializer.validated_data['new_password'])
        user.save()

        return Response({
            'success': True,
            'message': 'Password has been updated successfully.'
        })


class LogoutView(APIView):
    """
    Logout and blacklist the provided refresh token.
    """
    permission_classes = [IsAuthenticated]
    serializer_class = LogoutSerializer

    @extend_schema(
        summary="User Logout",
        description="Blacklist refresh token to securely terminate user session.",
        request=LogoutSerializer,
        responses={200: dict}
    )
    def post(self, request):
        serializer = self.serializer_class(data=request.data)
        serializer.is_valid(raise_exception=True)
        refresh_token = serializer.validated_data.get('refresh')
        if not refresh_token:
            return Response({
                'success': False,
                'error': {
                    'code': 'MISSING_TOKEN',
                    'message': 'Refresh token is required to logout.',
                    'details': None
                }
            }, status=status.HTTP_400_BAD_REQUEST)

        try:
            token = RefreshToken(refresh_token)
            token.blacklist()
            return Response({
                'success': True,
                'message': 'Successfully logged out. Refresh token revoked.'
            })
        except TokenError as e:
            return Response({
                'success': False,
                'error': {
                    'code': 'INVALID_TOKEN',
                    'message': str(e),
                    'details': None
                }
            }, status=status.HTTP_400_BAD_REQUEST)


_FIREBASE_AUTH_APP_NAME = 'oyopasal-firebase-auth'


def _decode_unverified_jwt_metadata(id_token: str) -> dict:
    """Extract only safe non-secret diagnostic claims (no signature, full token, or PII)."""
    import base64
    import json

    meta = {'token_length': len(id_token)}
    try:
        parts = id_token.split('.')
        meta['segments'] = len(parts)
        if len(parts) < 2:
            return meta

        def _b64_json(segment: str) -> dict:
            padded = segment + '=' * (-len(segment) % 4)
            return json.loads(base64.urlsafe_b64decode(padded.encode('ascii')).decode('utf-8'))

        header = _b64_json(parts[0])
        payload = _b64_json(parts[1])
        meta['alg'] = header.get('alg')
        meta['has_kid'] = bool(header.get('kid'))
        meta['aud'] = payload.get('aud')
        meta['iss'] = payload.get('iss')
        meta['exp'] = payload.get('exp')
        meta['iat'] = payload.get('iat')
    except Exception:
        meta['unparseable'] = True
    return meta


def _get_or_init_firebase_app():
    import logging
    import os
    import firebase_admin
    from firebase_admin import credentials

    logger = logging.getLogger(__name__)
    expected_project_id = (
        getattr(settings, 'FIREBASE_PROJECT_ID', '') or os.getenv('GOOGLE_CLOUD_PROJECT') or ''
    ).strip()

    if _FIREBASE_AUTH_APP_NAME in firebase_admin._apps:
        existing_app = firebase_admin.get_app(_FIREBASE_AUTH_APP_NAME)
        if not expected_project_id or getattr(existing_app, 'project_id', None) == expected_project_id:
            return existing_app
        logger.warning(
            "Reinitializing Firebase Auth app due to project mismatch (current=%s, expected=%s).",
            getattr(existing_app, 'project_id', None),
            expected_project_id,
        )
        firebase_admin.delete_app(existing_app)

    cred_path = (
        getattr(settings, 'FIREBASE_CREDENTIALS_PATH', '') or os.getenv('GOOGLE_APPLICATION_CREDENTIALS') or ''
    ).strip()

    if cred_path:
        if not os.path.exists(cred_path):
            logger.error(
                "Configured Firebase credentials file does not exist (expected_project=%s).",
                expected_project_id or 'unset',
            )
            return None
        try:
            cred = credentials.Certificate(cred_path)
            if expected_project_id and cred.project_id and cred.project_id != expected_project_id:
                logger.error(
                    "Firebase service-account project mismatch (credential_project=%s, expected_project=%s).",
                    cred.project_id,
                    expected_project_id,
                )
                return None
            options = {'projectId': expected_project_id} if expected_project_id else None
            return firebase_admin.initialize_app(cred, options=options, name=_FIREBASE_AUTH_APP_NAME)
        except Exception as e:
            logger.error("Failed to initialize Firebase Admin certificate credential: %s", type(e).__name__)
            return None

    # No explicit service-account JSON path configured:
    # Try Application Default Credentials if available; otherwise verify RS256 ID tokens
    # against Google's official public certificates scoped to FIREBASE_PROJECT_ID.
    emulator_host = (os.getenv('FIREBASE_AUTH_EMULATOR_HOST') or '').strip()
    if emulator_host and expected_project_id:
        logger.info("Initializing Firebase Auth app in emulator mode for project=%s.", expected_project_id)
        return firebase_admin.initialize_app(
            options={'projectId': expected_project_id},
            name=_FIREBASE_AUTH_APP_NAME,
        )

    try:
        import google.auth
        from google.auth.credentials import AnonymousCredentials
        from google.auth.exceptions import DefaultCredentialsError

        try:
            adc_cred, adc_project = google.auth.default()
            target_project = expected_project_id or adc_project
            if target_project:
                if expected_project_id and adc_project and adc_project != expected_project_id:
                    logger.warning(
                        "ADC project (%s) differs from configured FIREBASE_PROJECT_ID (%s); pinning %s.",
                        adc_project,
                        expected_project_id,
                        expected_project_id,
                    )
                return firebase_admin.initialize_app(
                    adc_cred,
                    options={'projectId': target_project},
                    name=_FIREBASE_AUTH_APP_NAME,
                )
        except DefaultCredentialsError:
            pass

        if expected_project_id:
            logger.info(
                "Initializing Firebase Auth public-cert token verifier for project=%s (no service account JSON set).",
                expected_project_id,
            )
            return firebase_admin.initialize_app(
                AnonymousCredentials(),
                options={'projectId': expected_project_id},
                name=_FIREBASE_AUTH_APP_NAME,
            )

        logger.warning(
            "Firebase authentication unconfigured: neither FIREBASE_PROJECT_ID nor GOOGLE_APPLICATION_CREDENTIALS is set."
        )
        return None
    except Exception as e:
        logger.warning("Firebase Admin init failed (%s): %s", type(e).__name__, e)
        return None


class FirebaseLoginView(APIView):
    """
    Authenticate or register customer via cryptographically verified Firebase JWT ID Token.
    Derives user claims strictly from verified token payload.
    """
    permission_classes = [AllowAny]

    def post(self, request):
        import logging
        import time

        logger = logging.getLogger(__name__)
        id_token = request.data.get('id_token')
        if not id_token or not isinstance(id_token, str):
            return Response({
                'success': False,
                'error': {
                    'code': 'MISSING_TOKEN',
                    'message': 'A valid Firebase id_token string is required.'
                }
            }, status=status.HTTP_400_BAD_REQUEST)

        # Cryptographically verify the ID token via Firebase Admin SDK
        app = None
        try:
            from firebase_admin import auth as fb_auth
            from google.auth.exceptions import DefaultCredentialsError

            app = _get_or_init_firebase_app()
            if not app:
                return Response({
                    'success': False,
                    'error': {
                        'code': 'FIREBASE_UNAVAILABLE',
                        'message': 'Firebase authentication service is not configured or credentials are unavailable.'
                    }
                }, status=status.HTTP_503_SERVICE_UNAVAILABLE)

            skew = min(60, max(0, int(getattr(settings, 'FIREBASE_CLOCK_SKEW_SECONDS', 0) or 0)))
            if skew > 0:
                decoded_token = fb_auth.verify_id_token(id_token, app=app, clock_skew_seconds=skew)
            else:
                decoded_token = fb_auth.verify_id_token(id_token, app=app)
        except Exception as e:
            from firebase_admin import auth as fb_auth
            from google.auth.exceptions import DefaultCredentialsError

            meta = _decode_unverified_jwt_metadata(id_token)
            err_name = type(e).__name__
            err_msg = str(e)
            err_lower = err_msg.lower()
            expected_project = getattr(app, 'project_id', None) or getattr(settings, 'FIREBASE_PROJECT_ID', None)

            if isinstance(e, fb_auth.CertificateFetchError):
                logger.warning(
                    "Firebase verification failure [CERT_FETCH_ERROR] project=%s detail=%s",
                    expected_project,
                    err_name,
                )
                return Response({
                    'success': False,
                    'error': {
                        'code': 'FIREBASE_UNAVAILABLE',
                        'message': 'Unable to fetch Google verification certificates. Please try again.'
                    }
                }, status=status.HTTP_503_SERVICE_UNAVAILABLE)

            if isinstance(e, DefaultCredentialsError) or (
                isinstance(e, ValueError) and 'project id' in err_lower
            ):
                logger.error(
                    "Firebase verification failure [SERVER_CONFIG_ERROR] (%s) expected_project=%s token_aud=%s",
                    err_name,
                    expected_project,
                    meta.get('aud'),
                )
                return Response({
                    'success': False,
                    'error': {
                        'code': 'FIREBASE_UNAVAILABLE',
                        'message': 'Firebase authentication service is not properly configured on the server.'
                    }
                }, status=status.HTTP_503_SERVICE_UNAVAILABLE)

            if isinstance(e, fb_auth.ExpiredIdTokenError) or 'token expired' in err_lower:
                exp = meta.get('exp')
                skew_delta = round(time.time() - exp, 1) if isinstance(exp, (int, float)) else None
                logger.warning(
                    "Firebase verification failure [EXPIRED_TOKEN] project=%s expired_by_s=%s",
                    expected_project,
                    skew_delta,
                )
                return Response({
                    'success': False,
                    'error': {
                        'code': 'FIREBASE_TOKEN_EXPIRED',
                        'message': 'Firebase ID token has expired. Please sign in with Google again.'
                    }
                }, status=status.HTTP_401_UNAUTHORIZED)

            if (
                'incorrect "aud"' in err_lower
                or 'incorrect "iss"' in err_lower
                or 'wrong project' in err_lower
            ):
                logger.warning(
                    "Firebase verification failure [PROJECT_MISMATCH] expected_project=%s token_aud=%s token_iss=%s",
                    expected_project,
                    meta.get('aud'),
                    meta.get('iss'),
                )
                return Response({
                    'success': False,
                    'error': {
                        'code': 'FIREBASE_PROJECT_MISMATCH',
                        'message': f"Firebase token project mismatch (expected '{expected_project}')."
                    }
                }, status=status.HTTP_401_UNAUTHORIZED)

            if isinstance(e, (fb_auth.RevokedIdTokenError, fb_auth.UserDisabledError)):
                logger.warning(
                    "Firebase verification failure [REVOKED_OR_DISABLED] (%s) project=%s",
                    err_name,
                    expected_project,
                )
                return Response({
                    'success': False,
                    'error': {
                        'code': 'INVALID_FIREBASE_TOKEN',
                        'message': 'Firebase user session has been revoked or disabled.'
                    }
                }, status=status.HTTP_401_UNAUTHORIZED)

            logger.warning(
                "Firebase verification failure [INVALID_SIGNATURE_OR_TOKEN] (%s) project=%s alg=%s has_kid=%s token_aud=%s",
                err_name,
                expected_project,
                meta.get('alg'),
                meta.get('has_kid'),
                meta.get('aud'),
            )
            return Response({
                'success': False,
                'error': {
                    'code': 'INVALID_FIREBASE_TOKEN',
                    'message': 'Invalid Firebase ID token signature or format.'
                }
            }, status=status.HTTP_401_UNAUTHORIZED)

        # Strictly derive user identity from verified cryptographic claims
        verified_email = (decoded_token.get('email') or '').strip().lower()
        verified_phone = (decoded_token.get('phone_number') or '').strip()
        verified_name = decoded_token.get('name') or 'Customer'
        uid = decoded_token.get('uid')

        if not verified_email and not verified_phone:
            verified_email = f"fb_{uid}@oyopasal.com"

        user = None
        if verified_email:
            user = User.objects.filter(email__iexact=verified_email).first()
        if not user and verified_phone:
            user = User.objects.filter(phone_number=verified_phone).first()

        if not user:
            from apps.customers.models import CustomerProfile
            user = User.objects.create_user(
                email=verified_email,
                phone_number=verified_phone or None,
                first_name=verified_name,
                role=UserRole.CUSTOMER,
                is_verified=True
            )
            CustomerProfile.objects.get_or_create(user=user)
        elif not user.is_active:
            return Response({
                'success': False,
                'error': {
                    'code': 'ACCOUNT_INACTIVE',
                    'message': 'This account has been disabled. Please contact customer support.'
                }
            }, status=status.HTTP_403_FORBIDDEN)

        # Enforce role isolation for Customer Firebase Login
        role_str = getattr(user, 'role', '')
        vendor_roles = [UserRole.VENDOR, UserRole.VENDOR_OWNER, UserRole.VENDOR_STAFF, 'VENDOR', 'VENDOR_OWNER', 'VENDOR_STAFF']
        is_vendor = role_str in vendor_roles or hasattr(user, 'vendor_profile') or getattr(user, 'is_vendor', False)
        is_admin = role_str in [UserRole.SUPER_ADMIN, UserRole.ADMIN] or user.is_superuser or user.is_staff
        if is_vendor and not is_admin:
            return Response({
                'success': False,
                'detail': "This account is registered as a Merchant/Vendor. Please sign in via the Merchant Portal at /seller.",
                'error': {
                    'code': 'VENDOR_ACCOUNT_PORTAL_MISMATCH',
                    'message': "This account is registered as a Merchant/Vendor. Please sign in via the Merchant Portal at /seller.",
                    'action': 'GO_TO_SELLER_PORTAL'
                }
            }, status=status.HTTP_403_FORBIDDEN)

        serializer = CustomTokenObtainPairSerializer()
        refresh = serializer.get_token(user)
        user_data = UserDetailSerializer(user).data
        return Response({
            'success': True,
            'token': str(refresh.access_token),
            'access': str(refresh.access_token),
            'refresh': str(refresh),
            'tokens': {
                'access': str(refresh.access_token),
                'refresh': str(refresh),
            },
            'user': user_data,
            'data': user_data
        }, status=status.HTTP_200_OK)


class VendorLoginView(APIView):
    """
    Merchant Login Endpoint (POST /api/auth/login-vendor/ on /seller).
    Strictly verifies that the authenticated user has role='VENDOR' (or VENDOR_OWNER/STAFF/ADMIN)
    AND an associated Store / VendorProfile.
    If a CUSTOMER-only account attempts to log into /seller, returns HTTP 403 Forbidden with:
    "This account is registered as a Customer only. Please click 'Apply to Become a Partner Store' to register a seller store."
    """
    permission_classes = [AllowAny]

    @extend_schema(
        summary="Vendor / Merchant Portal Login",
        description="Authenticate merchant credentials to access the Vendor Portal. Requires a valid vendor profile.",
        responses={200: dict}
    )
    def post(self, request, *args, **kwargs):
        serializer = CustomTokenObtainPairSerializer(data=request.data, context={'request': request})
        try:
            serializer.is_valid(raise_exception=True)
        except AuthenticationFailed as e:
            raw_id = str(
                request.data.get('phone_or_email')
                or request.data.get('identifier')
                or request.data.get('email')
                or request.data.get('username')
                or request.data.get('phone')
                or ''
            ).strip()
            raw_pw = request.data.get('password') or ''
            if raw_id and raw_pw:
                from apps.vendors.models import SellerApplication, SellerApplicationStatus
                from django.contrib.auth.hashers import check_password
                from django.db.models import Q
                pending_app = SellerApplication.objects.filter(
                    Q(username__iexact=raw_id) | Q(email__iexact=raw_id)
                ).order_by('-created_at').first()
                if pending_app and pending_app.password_hash and check_password(raw_pw, pending_app.password_hash):
                    if pending_app.status in [SellerApplicationStatus.PENDING, SellerApplicationStatus.UNDER_REVIEW]:
                        msg = (
                            f"Your seller application ({pending_app.application_number}) for '{pending_app.business_name}' "
                            f"is pending Admin approval. Once approved, log in immediately using your username and password."
                        )
                        track_id = pending_app.username or pending_app.email
                        return Response({
                            'success': False,
                            'detail': msg,
                            'error': {
                                'code': 'APPLICATION_PENDING_REVIEW',
                                'message': msg,
                                'application_number': pending_app.application_number,
                                'business_name': pending_app.business_name,
                                'username': pending_app.username,
                                'action': 'TRACK_APPLICATION',
                                'track_url': f"/seller/track?app={pending_app.application_number}&id={track_id}",
                            }
                        }, status=status.HTTP_403_FORBIDDEN)
                    elif pending_app.status == SellerApplicationStatus.REJECTED:
                        msg = (
                            f"Your seller application ({pending_app.application_number}) was not approved. "
                            f"Reason: {pending_app.rejection_reason or 'Details provided did not meet verification criteria.'}"
                        )
                        return Response({
                            'success': False,
                            'detail': msg,
                            'error': {
                                'code': 'APPLICATION_REJECTED',
                                'message': msg,
                                'application_number': pending_app.application_number,
                                'action': 'CONTACT_SUPPORT',
                            }
                        }, status=status.HTTP_403_FORBIDDEN)
            detail_msg = e.detail if hasattr(e, 'detail') else 'Invalid credentials provided.'
            if isinstance(detail_msg, dict) and 'detail' in detail_msg:
                detail_msg = detail_msg['detail']
            return Response({'detail': detail_msg}, status=status.HTTP_401_UNAUTHORIZED)
        except serializers.ValidationError as e:
            return Response(e.detail, status=status.HTTP_400_BAD_REQUEST)

        user = serializer.user
        is_admin = getattr(user, 'role', '') in [UserRole.SUPER_ADMIN, UserRole.ADMIN, 'SUPER_ADMIN', 'ADMIN'] or user.is_superuser or user.is_staff
        vp = getattr(user, 'vendor_profile', None)
        has_staff_role = hasattr(user, 'vendor_staff_roles') and user.vendor_staff_roles.exists()

        if not is_admin:
            from apps.vendors.models import SellerApplication, SellerApplicationStatus, VendorInvitation, VendorStatus
            from django.db.models import Q

            # Check if user has an application or active invitation
            app_filter = Q(applicant_user=user) | Q(email__iexact=user.email)
            if getattr(user, 'username', None):
                app_filter = app_filter | Q(username__iexact=user.username)
            seller_app = SellerApplication.objects.filter(app_filter).order_by('-created_at').first()

            active_invitation = VendorInvitation.objects.filter(
                email__iexact=user.email,
                is_used=False
            ).order_by('-created_at').first()
            is_invitation_active = bool(active_invitation and active_invitation.is_valid())

            # Case 1: Account has an invitation awaiting activation
            if is_invitation_active or (seller_app and seller_app.status == SellerApplicationStatus.INVITATION_SENT):
                b_name = seller_app.business_name if seller_app else (vp.business_name if vp else 'your store')
                app_no = seller_app.application_number if seller_app else ''
                msg = f"Your seller application for '{b_name}' has been approved! Please activate your merchant account via the secure invitation link sent to {user.email}."
                return Response({
                    'success': False,
                    'detail': msg,
                    'error': {
                        'code': 'ACCOUNT_AWAITING_ACTIVATION',
                        'message': msg,
                        'application_number': app_no,
                        'business_name': b_name,
                        'email': user.email,
                        'action': 'ACTIVATE_ACCOUNT',
                    }
                }, status=status.HTTP_403_FORBIDDEN)

            # Case 2: User has a pending or under-review seller application
            if seller_app and seller_app.status in [SellerApplicationStatus.PENDING, SellerApplicationStatus.UNDER_REVIEW]:
                uses_username_login = bool(seller_app.username and seller_app.password_hash)
                track_id = seller_app.username or ('' if str(user.email).endswith('@seller.oyopasal.local') else user.email)
                msg = (
                    f"Your seller application ({seller_app.application_number}) for '{seller_app.business_name}' is pending Admin approval. Once approved, sign in here immediately using your username and password."
                    if uses_username_login
                    else f"Your seller application ({seller_app.application_number}) for '{seller_app.business_name}' is currently pending administrative review. You will receive an invitation once approved."
                )
                return Response({
                    'success': False,
                    'detail': msg,
                    'error': {
                        'code': 'APPLICATION_PENDING_REVIEW',
                        'message': msg,
                        'application_number': seller_app.application_number,
                        'business_name': seller_app.business_name,
                        'username': seller_app.username,
                        'email': '' if str(user.email).endswith('@seller.oyopasal.local') else user.email,
                        'action': 'TRACK_APPLICATION',
                        'track_url': f"/seller/track?app={seller_app.application_number}&id={track_id}",
                    }
                }, status=status.HTTP_403_FORBIDDEN)

            # Case 3: Application was rejected
            if seller_app and seller_app.status == SellerApplicationStatus.REJECTED and not vp:
                msg = f"Your seller application ({seller_app.application_number}) was not approved. Reason: {seller_app.rejection_reason or 'Details provided did not meet verification criteria.'}"
                return Response({
                    'success': False,
                    'detail': msg,
                    'error': {
                        'code': 'APPLICATION_REJECTED',
                        'message': msg,
                        'application_number': seller_app.application_number,
                        'action': 'CONTACT_SUPPORT',
                    }
                }, status=status.HTTP_403_FORBIDDEN)

            # Case 4: Customer account without vendor staff roles
            if getattr(user, 'role', '') == UserRole.CUSTOMER and not has_staff_role:
                return Response({
                    'success': False,
                    'detail': "This account is registered as a Customer only. Please click 'Apply to Become a Partner Store' to register a seller store.",
                    'error': {
                        'code': 'CUSTOMER_ACCOUNT_ONLY',
                        'message': "This account is registered as a Customer only. Please click 'Apply to Become a Partner Store' to register a seller store.",
                        'action': 'APPLY_SELLER',
                    }
                }, status=status.HTTP_403_FORBIDDEN)

            # Case 5: Non-vendor role and no vendor profile or staff role
            vendor_roles = [UserRole.VENDOR, UserRole.VENDOR_OWNER, UserRole.VENDOR_STAFF, 'VENDOR', 'VENDOR_OWNER', 'VENDOR_STAFF']
            if getattr(user, 'role', '') not in vendor_roles and not has_staff_role:
                return Response({
                    'success': False,
                    'detail': "Only users with the Vendor role and an approved vendor account are permitted to sign in to the Vendor portal.",
                    'error': {
                        'code': 'VENDOR_ROLE_REQUIRED',
                        'message': "Only users with the Vendor role and an approved vendor account are permitted to sign in to the Vendor portal.",
                        'action': 'APPLY_SELLER',
                    }
                }, status=status.HTTP_403_FORBIDDEN)

            if not vp and not has_staff_role:
                return Response({
                    'success': False,
                    'detail': "This account is not associated with an approved merchant store.",
                    'error': {
                        'code': 'VENDOR_STORE_NOT_FOUND',
                        'message': "This account is not associated with an approved merchant store.",
                        'action': 'APPLY_SELLER',
                    }
                }, status=status.HTTP_403_FORBIDDEN)

            # Case 6: Has vendor profile, check verification & status
            if vp:
                has_verified_store = vp.stores.filter(is_verified=True).exists()
                is_approved = (vp.status in [VendorStatus.APPROVED, 'APPROVED']) or has_verified_store
                if not is_approved:
                    if vp.status in [VendorStatus.PENDING, 'PENDING', 'UNDER_REVIEW']:
                        uses_username_login = bool(seller_app and seller_app.username and seller_app.password_hash)
                        msg = (
                            f"Your seller application for '{vp.business_name}' is currently pending Admin approval. Once approved, log in immediately with your username and password."
                            if uses_username_login
                            else f"Your seller application for '{vp.business_name}' is currently pending administrative review. You will receive an invitation once approved."
                        )
                        err_code = "APPLICATION_PENDING_REVIEW"
                    elif vp.status in [VendorStatus.REJECTED, 'REJECTED']:
                        msg = "Your seller application has been rejected. Please contact OyoPasal Merchant Support."
                        err_code = "APPLICATION_REJECTED"
                    elif vp.status in [VendorStatus.SUSPENDED, 'SUSPENDED']:
                        msg = "Your vendor account has been suspended by administration. Please contact OyoPasal Support."
                        err_code = "ACCOUNT_SUSPENDED"
                    else:
                        msg = "Your seller account is awaiting activation. Please click the invitation link sent to your email to set your password."
                        err_code = "ACCOUNT_AWAITING_ACTIVATION"
                    return Response({
                        'success': False,
                        'detail': msg,
                        'error': {
                            'code': err_code,
                            'message': msg,
                            'business_name': vp.business_name,
                            'action': 'ACTIVATE_ACCOUNT' if err_code == 'ACCOUNT_AWAITING_ACTIVATION' else 'TRACK_APPLICATION',
                        }
                    }, status=status.HTTP_403_FORBIDDEN)

        # If admin without personal vendor_profile, allow specifying target or default to first
        if is_admin and not vp:
            vendor_id = request.data.get('vendor_id')
            if vendor_id:
                from apps.common.utils import is_valid_uuid
                vp = VendorProfile.objects.filter(id=vendor_id).first() if is_valid_uuid(vendor_id) else VendorProfile.objects.filter(slug=vendor_id).first()
            if not vp:
                vp = VendorProfile.objects.first()

        # Optional 2FA enforcement when enabled on account
        if getattr(user, 'two_factor_enabled', False) and getattr(user, 'two_factor_secret', ''):
            from apps.accounts.totp import verify_totp_code
            otp_code = request.data.get('otp_code') or request.data.get('two_factor_code') or ''
            if not otp_code:
                return Response({
                    'success': False,
                    'detail': 'Two-factor authentication code required.',
                    'error': {
                        'code': 'TWO_FACTOR_REQUIRED',
                        'message': 'Please enter the 6-digit code from your authenticator app.',
                    }
                }, status=status.HTTP_403_FORBIDDEN)
            if not verify_totp_code(user.two_factor_secret, otp_code):
                return Response({
                    'success': False,
                    'detail': 'Invalid two-factor authentication code.',
                    'error': {
                        'code': 'INVALID_TWO_FACTOR_CODE',
                        'message': 'The 6-digit authentication code is incorrect or expired.',
                    }
                }, status=status.HTTP_401_UNAUTHORIZED)

        res_data = dict(serializer.validated_data)
        remember_me = str(request.data.get('remember_me', '')).lower() in ('true', '1', 'yes') or request.data.get('remember_me') is True
        if remember_me:
            refresh = CustomTokenObtainPairSerializer.get_token(user)
            refresh.set_exp(lifetime=timedelta(days=30))
            res_data['refresh'] = str(refresh)
            res_data['access'] = str(refresh.access_token)
            res_data['remember_me'] = True
        if vp:
            has_verified_store = vp.stores.filter(is_verified=True).exists()
            is_approved = (vp.status == 'APPROVED') or has_verified_store
            effective_status = 'APPROVED' if is_approved else vp.status
            v_dict = {
                'id': str(vp.id),
                'name': vp.business_name,
                'business_name': vp.business_name,
                'status': effective_status,
                'approval_status': 'approved' if is_approved else str(effective_status).lower(),
                'is_approved': is_approved,
                'is_verified': is_approved,
                'slug': vp.slug,
            }
            res_data['vendor'] = v_dict
            if 'user' in res_data and isinstance(res_data['user'], dict):
                res_data['user']['vendor'] = v_dict
                res_data['user']['has_vendor_access'] = True
                res_data['user']['is_vendor'] = True

        return Response(res_data, status=status.HTTP_200_OK)


SellerLoginView = VendorLoginView


class RiderLoginView(APIView):
    """
    Dedicated Delivery Rider Login Endpoint (POST /api/v1/auth/login-rider/).
    Strictly verifies that the authenticated user has role RIDER / DELIVERY_RIDER
    AND an APPROVED, ACTIVE DeliveryAgent profile.
    Rejects Customers, Vendors, unapproved/pending applicants, and suspended riders.
    """
    permission_classes = [AllowAny]

    @extend_schema(
        summary="Delivery Rider Portal Login",
        description="Authenticate approved delivery rider credentials for the Rider Portal.",
        responses={200: dict}
    )
    def post(self, request, *args, **kwargs):
        serializer = CustomTokenObtainPairSerializer(data=request.data, context={'request': request})
        try:
            serializer.is_valid(raise_exception=True)
        except AuthenticationFailed as e:
            detail_msg = e.detail if hasattr(e, 'detail') else 'Invalid credentials provided.'
            if isinstance(detail_msg, dict) and 'detail' in detail_msg:
                detail_msg = detail_msg['detail']
            return Response({'detail': detail_msg}, status=status.HTTP_401_UNAUTHORIZED)
        except serializers.ValidationError as e:
            return Response(e.detail, status=status.HTTP_400_BAD_REQUEST)

        user = serializer.user
        role_str = str(getattr(user, 'role', '') or '').upper()
        rider_roles = ['DELIVERY_RIDER', 'DELIVERY_AGENT', 'RIDER']
        agent = getattr(user, 'delivery_agent', None)

        if role_str not in rider_roles and not agent:
            # Check if the user has a pending/rejected RiderApplication
            from apps.delivery.models import RiderApplication, RiderApplicationStatus
            from django.db.models import Q
            rider_app = RiderApplication.objects.filter(
                Q(email__iexact=user.email) | Q(applicant_user=user)
            ).order_by('-created_at').first()

            if rider_app:
                if rider_app.status in [RiderApplicationStatus.PENDING, RiderApplicationStatus.UNDER_REVIEW]:
                    msg = f"Your rider application ({rider_app.application_number}) is currently under review by Fleet Operations."
                    return Response({
                        'success': False,
                        'detail': msg,
                        'error': {'code': 'RIDER_PENDING_REVIEW', 'message': msg, 'application_number': rider_app.application_number}
                    }, status=status.HTTP_403_FORBIDDEN)
                if rider_app.status == RiderApplicationStatus.INVITATION_SENT:
                    msg = f"Your rider application ({rider_app.application_number}) is approved! Please complete account activation using the link sent to {user.email}."
                    return Response({
                        'success': False,
                        'detail': msg,
                        'error': {'code': 'RIDER_AWAITING_ACTIVATION', 'message': msg, 'application_number': rider_app.application_number}
                    }, status=status.HTTP_403_FORBIDDEN)
                if rider_app.status == RiderApplicationStatus.REJECTED:
                    msg = f"Your rider application was not approved. Reason: {rider_app.rejection_reason or 'Verification criteria not met.'}"
                    return Response({
                        'success': False,
                        'detail': msg,
                        'error': {'code': 'RIDER_REJECTED', 'message': msg}
                    }, status=status.HTTP_403_FORBIDDEN)

            return Response({
                'success': False,
                'detail': "This account is not registered as an approved OyoPasal Delivery Rider. Please apply via /rider/apply.",
                'error': {'code': 'RIDER_ROLE_REQUIRED', 'message': "Only approved Delivery Riders can access the Rider Portal."}
            }, status=status.HTTP_403_FORBIDDEN)

        if not agent:
            return Response({
                'success': False,
                'detail': "Rider profile not found or not yet activated.",
                'error': {'code': 'RIDER_PROFILE_NOT_FOUND', 'message': "Rider profile not found or not yet activated."}
            }, status=status.HTTP_403_FORBIDDEN)

        if agent.verification_status == 'PENDING':
            return Response({
                'success': False,
                'detail': "Your rider profile is awaiting administrative verification.",
                'error': {'code': 'RIDER_PENDING_REVIEW', 'message': "Your rider profile is awaiting administrative verification."}
            }, status=status.HTTP_403_FORBIDDEN)
        if agent.verification_status == 'REJECTED':
            return Response({
                'success': False,
                'detail': "Your rider verification has been rejected.",
                'error': {'code': 'RIDER_REJECTED', 'message': "Your rider verification has been rejected."}
            }, status=status.HTTP_403_FORBIDDEN)
        if agent.verification_status == 'SUSPENDED' or agent.account_status == 'SUSPENDED':
            return Response({
                'success': False,
                'detail': "Your rider account is currently suspended. Contact Fleet Operations.",
                'error': {'code': 'RIDER_SUSPENDED', 'message': "Your rider account is currently suspended."}
            }, status=status.HTTP_403_FORBIDDEN)
        if agent.account_status != 'ACTIVE':
            return Response({
                'success': False,
                'detail': "Your rider account is inactive. Contact Fleet Operations.",
                'error': {'code': 'RIDER_INACTIVE', 'message': "Your rider account is inactive."}
            }, status=status.HTTP_403_FORBIDDEN)

        return Response(serializer.validated_data, status=status.HTTP_200_OK)


class PasswordResetRequestView(APIView):
    """
    Initiate secure password reset by generating an encrypted UID and one-time token.
    Always returns success to prevent user enumeration attacks.
    """
    permission_classes = [AllowAny]

    @extend_schema(
        summary="Request Password Reset",
        request=PasswordResetRequestSerializer,
        responses={200: dict}
    )
    def post(self, request):
        from apps.notifications.email import is_real_notification_email

        serializer = PasswordResetRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        raw_id = serializer.validated_data['email'].strip()
        raw_lower = raw_id.lower()
        user = (
            User.objects.filter(
                Q(email__iexact=raw_lower)
                | Q(username__iexact=raw_lower)
                | Q(phone_number__endswith=raw_id[-10:] if len(raw_id) >= 7 else raw_id)
                | Q(vendor_profile__recovery_email__iexact=raw_lower)
                | Q(vendor_profile__stores__notification_email__iexact=raw_lower)
            )
            .select_related('vendor_profile')
            .distinct()
            .first()
        )
        if user and user.is_active:
            uidb64 = urlsafe_base64_encode(force_bytes(user.pk))
            token = default_token_generator.make_token(user)
            frontend_url = getattr(settings, 'FRONTEND_URL', 'http://localhost:3000').rstrip('/')
            reset_link = f"{frontend_url}/reset-password?uidb64={uidb64}&token={token}"

            recipient_email = None
            vp = getattr(user, 'vendor_profile', None)
            candidates = [
                getattr(vp, 'recovery_email', None) if vp else None,
                getattr(user, 'email', None),
            ]
            if vp:
                for store in vp.stores.all():
                    candidates.append(getattr(store, 'notification_email', None))
                    candidates.append(getattr(store, 'contact_email', None))
            for cand in candidates:
                if is_real_notification_email(cand):
                    recipient_email = str(cand).strip().lower()
                    break

            if recipient_email:
                sender = getattr(settings, 'DEFAULT_FROM_EMAIL', 'OyoPasal <support@oyopasal.com>')
                text_body = (
                    f"Namaste,\n\n"
                    f"Click the link below to reset your OyoPasal password:\n"
                    f"{reset_link}\n\n"
                    f"Reset UID: {uidb64}\n"
                    f"Verification Token: {token}\n\n"
                    f"If you did not request a password reset, please ignore this email.\n"
                    f"— OyoPasal Support"
                )
                html_body = (
                    f"<div style=\"font-family:Arial,sans-serif;max-width:520px;margin:0 auto;padding:24px;"
                    f"border:1px solid #e2e8f0;border-radius:12px;color:#0f172a;\">"
                    f"<h2 style=\"margin:0 0 12px;color:#059669;\">Reset Your OyoPasal Password</h2>"
                    f"<p style=\"margin:0 0 16px;font-size:14px;\">Click the button below to choose a new password:</p>"
                    f"<p style=\"margin:0 0 18px;\">"
                    f"<a href=\"{escape(reset_link)}\" style=\"display:inline-block;padding:12px 22px;background:#059669;color:#ffffff;"
                    f"text-decoration:none;border-radius:8px;font-weight:700;font-size:14px;\">Reset Password</a></p>"
                    f"<p style=\"margin:0 0 8px;font-size:12px;color:#475569;\">Or enter these credentials manually:</p>"
                    f"<p style=\"margin:0;font-size:12px;color:#0f172a;font-family:monospace;\">"
                    f"UID: {escape(uidb64)}<br/>Token: {escape(token)}</p>"
                    f"</div>"
                )
                try:
                    msg = EmailMultiAlternatives(
                        subject="OyoPasal Password Reset",
                        body=text_body,
                        from_email=sender,
                        to=[recipient_email],
                    )
                    msg.attach_alternative(html_body, "text/html")
                    msg.send(fail_silently=True)
                except Exception:
                    pass

        return Response({
            'success': True,
            'message': 'If an account exists with this email, password reset instructions have been sent.'
        }, status=status.HTTP_200_OK)


class PasswordResetConfirmView(APIView):
    """
    Confirm password reset with verified token and set new password.
    Resolves user cleanly whether uidb64 is a base64-encoded user PK or a raw email/username.
    """
    permission_classes = [AllowAny]

    @extend_schema(
        summary="Confirm Password Reset",
        request=PasswordResetConfirmSerializer,
        responses={200: dict}
    )
    def post(self, request):
        serializer = PasswordResetConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        uidb64 = serializer.validated_data['uidb64']
        token = serializer.validated_data['token']
        new_password = serializer.validated_data['new_password']

        user = None
        if '@' not in uidb64:
            from django.core.exceptions import ValidationError
            try:
                decoded_uid = force_str(urlsafe_base64_decode(uidb64))
                if decoded_uid:
                    user = User.objects.filter(pk=decoded_uid).first()
            except (TypeError, ValueError, OverflowError, UnicodeDecodeError, ValidationError):
                user = None

        if user is None:
            raw_identifier = uidb64.strip()
            user = (
                User.objects.filter(
                    Q(email__iexact=raw_identifier)
                    | Q(username__iexact=raw_identifier)
                    | Q(vendor_profile__recovery_email__iexact=raw_identifier)
                    | Q(vendor_profile__stores__notification_email__iexact=raw_identifier)
                )
                .distinct()
                .first()
            )

        if not user or not default_token_generator.check_token(user, token):
            return Response({
                'success': False,
                'error': {'code': 'INVALID_TOKEN', 'message': 'Invalid or expired password reset link.', 'details': None}
            }, status=status.HTTP_400_BAD_REQUEST)

        user.set_password(new_password)
        user.save(update_fields=['password'])
        return Response({
            'success': True,
            'message': 'Password has been reset successfully. You can now login with your new password.'
        }, status=status.HTTP_200_OK)


def _mask_email(email: str) -> str:
    local, _, domain = str(email or '').partition('@')
    if not domain:
        return '***'
    if len(local) <= 2:
        masked_local = f"{local[:1]}***"
    else:
        masked_local = f"{local[:2]}{'*' * min(max(len(local) - 2, 3), 6)}"
    return f"{masked_local}@{domain}"


def _resolve_seller_user(raw_identifier: str):
    cleaned = raw_identifier.strip()
    if not cleaned:
        return None
    seller_roles = [UserRole.VENDOR, UserRole.VENDOR_OWNER, UserRole.VENDOR_STAFF]
    return (
        User.objects.filter(
            Q(role__in=seller_roles)
            | Q(vendor_profile__isnull=False)
            | Q(vendor_staff_roles__isnull=False),
            is_active=True,
        )
        .filter(
            Q(username__iexact=cleaned)
            | Q(email__iexact=cleaned)
            | Q(vendor_profile__recovery_email__iexact=cleaned)
            | Q(vendor_profile__stores__notification_email__iexact=cleaned)
            | Q(vendor_profile__stores__contact_email__iexact=cleaned)
        )
        .select_related('vendor_profile')
        .distinct()
        .first()
    )


def _resolve_seller_recovery_email(user) -> str | None:
    from apps.notifications.email import is_real_notification_email

    vp = getattr(user, 'vendor_profile', None)
    candidates = []
    if vp:
        candidates.append(getattr(vp, 'recovery_email', None))
        for store in vp.stores.all():
            candidates.append(getattr(store, 'notification_email', None))
            candidates.append(getattr(store, 'contact_email', None))
    candidates.append(getattr(user, 'email', None))

    # Prefer recovery_email, then real user.email, then store emails
    ordered = []
    if vp and getattr(vp, 'recovery_email', None):
        ordered.append(vp.recovery_email)
    ordered.append(getattr(user, 'email', None))
    ordered.extend(candidates)

    for candidate in ordered:
        if is_real_notification_email(candidate):
            return str(candidate).strip().lower()
    return None


class SellerForgotPasswordRequestView(APIView):
    """
    Request a 6-digit OTP email (10-minute expiry) for resetting a seller's password.
    Supports lookup by seller username, account email, or VendorProfile.recovery_email.
    """
    permission_classes = [AllowAny]

    @extend_schema(
        summary="Seller Forgot Password OTP Request",
        request=SellerForgotPasswordRequestSerializer,
        responses={200: dict},
    )
    def post(self, request):
        serializer = SellerForgotPasswordRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        identifier = serializer.validated_data['identifier']

        user = _resolve_seller_user(identifier)
        if not user:
            return Response(
                {
                    'success': False,
                    'error': {
                        'code': 'SELLER_NOT_FOUND',
                        'message': 'No active seller account matched that username or recovery email.',
                    },
                },
                status=status.HTTP_404_NOT_FOUND,
            )

        target_email = _resolve_seller_recovery_email(user)
        if not target_email:
            return Response(
                {
                    'success': False,
                    'error': {
                        'code': 'NO_RECOVERY_EMAIL',
                        'message': 'No verified recovery email is configured for this seller account. Please contact support@oyopasal.com.',
                    },
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        otp_code = f"{secrets.randbelow(1000000):06d}"
        expires_at = timezone.now() + timedelta(minutes=10)

        SellerPasswordResetOTP.objects.filter(user=user, is_used=False).update(is_used=True)
        otp_obj = SellerPasswordResetOTP.objects.create(
            user=user,
            target_email=target_email,
            otp_code=otp_code,
            expires_at=expires_at,
        )

        sender = getattr(settings, 'DEFAULT_FROM_EMAIL', 'OyoPasal <support@oyopasal.com>')
        seller_label = user.username or user.full_name or user.email
        subject = 'OyoPasal Seller Password Reset OTP'
        text_body = (
            f"Namaste {seller_label},\n\n"
            f"Your 6-digit OyoPasal Seller Password Reset OTP is: {otp_code}\n\n"
            f"This code expires in 10 minutes. If you did not request a password reset, please ignore this email.\n\n"
            f"— OyoPasal Support (support@oyopasal.com)"
        )
        html_body = (
            f"<div style=\"font-family:Arial,sans-serif;max-width:520px;margin:0 auto;padding:24px;"
            f"border:1px solid #e2e8f0;border-radius:12px;color:#0f172a;\">"
            f"<h2 style=\"margin:0 0 12px;color:#059669;\">OyoPasal Seller Password Reset</h2>"
            f"<p style=\"margin:0 0 16px;font-size:14px;\">Namaste <strong>{escape(seller_label)}</strong>,</p>"
            f"<p style=\"margin:0 0 16px;font-size:14px;\">Use the 6-digit OTP below to reset your seller portal password:</p>"
            f"<div style=\"font-size:28px;font-weight:800;letter-spacing:6px;text-align:center;"
            f"padding:14px 20px;background:#ecfdf5;color:#047857;border-radius:10px;border:1px solid #a7f3d0;\">"
            f"{otp_code}</div>"
            f"<p style=\"margin:16px 0 0;font-size:12px;color:#64748b;\">"
            f"This OTP expires in <strong>10 minutes</strong>. If you didn't request this, you can safely ignore this message.</p>"
            f"</div>"
        )

        try:
            email_msg = EmailMultiAlternatives(
                subject=subject,
                body=text_body,
                from_email=sender,
                to=[target_email],
            )
            email_msg.attach_alternative(html_body, 'text/html')
            email_msg.send(fail_silently=False)
        except Exception as exc:
            otp_obj.is_used = True
            otp_obj.save(update_fields=['is_used', 'updated_at'])
            logging.getLogger('apps.accounts.auth').warning(
                'Seller forgot-password OTP email failed for user=%s email=%s: %s',
                user.id,
                target_email,
                exc,
            )
            return Response(
                {
                    'success': False,
                    'error': {
                        'code': 'EMAIL_DELIVERY_FAILED',
                        'message': 'Unable to dispatch OTP email right now. Please try again shortly.',
                    },
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        masked = _mask_email(target_email)
        return Response(
            {
                'success': True,
                'message': f'A 6-digit OTP has been sent to {masked}. It expires in 10 minutes.',
                'masked_email': masked,
                'expires_in_minutes': 10,
            },
            status=status.HTTP_200_OK,
        )


class SellerForgotPasswordConfirmView(APIView):
    """
    Verify 6-digit OTP and reset a seller account's password.
    """
    permission_classes = [AllowAny]

    @extend_schema(
        summary="Seller Forgot Password OTP Confirm",
        request=SellerForgotPasswordConfirmSerializer,
        responses={200: dict},
    )
    def post(self, request):
        serializer = SellerForgotPasswordConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        identifier = serializer.validated_data['identifier']
        submitted_otp = serializer.validated_data['otp']
        new_password = serializer.validated_data['new_password']

        user = _resolve_seller_user(identifier)
        if not user:
            return Response(
                {
                    'success': False,
                    'error': {'code': 'INVALID_OTP', 'message': 'Invalid or expired OTP verification request.'},
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        otp_record = (
            SellerPasswordResetOTP.objects.filter(user=user, is_used=False)
            .order_by('-created_at')
            .first()
        )
        if not otp_record:
            return Response(
                {
                    'success': False,
                    'error': {'code': 'INVALID_OTP', 'message': 'No active OTP found. Please request a new code.'},
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        if otp_record.expires_at < timezone.now():
            otp_record.is_used = True
            otp_record.save(update_fields=['is_used', 'updated_at'])
            return Response(
                {
                    'success': False,
                    'error': {'code': 'OTP_EXPIRED', 'message': 'OTP has expired. Please request a new 6-digit code.'},
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        if otp_record.attempts >= 5:
            otp_record.is_used = True
            otp_record.save(update_fields=['is_used', 'updated_at'])
            return Response(
                {
                    'success': False,
                    'error': {'code': 'OTP_LOCKED', 'message': 'Too many invalid attempts. Please request a new OTP.'},
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not secrets.compare_digest(str(otp_record.otp_code), submitted_otp):
            otp_record.attempts += 1
            otp_record.save(update_fields=['attempts', 'updated_at'])
            return Response(
                {
                    'success': False,
                    'error': {'code': 'INVALID_OTP', 'message': 'Invalid 6-digit OTP code.'},
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        user.set_password(new_password)
        user.save(update_fields=['password'])
        otp_record.is_used = True
        otp_record.save(update_fields=['is_used', 'updated_at'])

        return Response(
            {
                'success': True,
                'message': 'Password reset successfully. You can now sign in with your new password.',
            },
            status=status.HTTP_200_OK,
        )


class AccountActivationView(APIView):
    """
    Activate user account using verified one-time token.
    """
    permission_classes = [AllowAny]

    @extend_schema(
        summary="Activate Account",
        request=AccountActivationSerializer,
        responses={200: dict}
    )
    def post(self, request):
        serializer = AccountActivationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        uidb64 = serializer.validated_data['uidb64']
        token = serializer.validated_data['token']

        try:
            uid = force_str(urlsafe_base64_decode(uidb64))
            user = User.objects.get(pk=uid)
        except (TypeError, ValueError, OverflowError, User.DoesNotExist):
            return Response({
                'success': False,
                'error': {'code': 'INVALID_TOKEN', 'message': 'Invalid activation token.', 'details': None}
            }, status=status.HTTP_400_BAD_REQUEST)

        if not default_token_generator.check_token(user, token):
            return Response({
                'success': False,
                'error': {'code': 'INVALID_TOKEN', 'message': 'Invalid or expired activation link.', 'details': None}
            }, status=status.HTTP_400_BAD_REQUEST)

        user.is_verified = True
        user.is_active = True
        user.save(update_fields=['is_verified', 'is_active'])
        return Response({
            'success': True,
            'message': 'Account activated successfully.'
        }, status=status.HTTP_200_OK)


@method_decorator(ensure_csrf_cookie, name='dispatch')
class CsrfTokenView(APIView):
    """
    Returns the CSRF token and sets the 'csrftoken' cookie.
    Allows SPA clients and session-authenticated requests to obtain a valid CSRF token.
    """
    permission_classes = [AllowAny]

    @extend_schema(
        summary="Get CSRF Token",
        description="Returns the active CSRF token and sets the csrftoken cookie.",
        responses={200: dict}
    )
    def get(self, request):
        token = get_token(request)
        return Response({
            'success': True,
            'csrfToken': token
        }, status=status.HTTP_200_OK)


class TwoFactorSetupView(APIView):
    """Initialize TOTP 2FA secret for the authenticated account without exposing secret once enabled."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response({
            'two_factor_enabled': bool(getattr(request.user, 'two_factor_enabled', False)),
        })

    def post(self, request):
        from apps.accounts.totp import generate_totp_secret, build_otpauth_uri
        user = request.user
        secret = generate_totp_secret()
        user.two_factor_secret = secret
        user.save(update_fields=['two_factor_secret', 'updated_at'])
        return Response({
            'success': True,
            'secret': secret,
            'otpauth_uri': build_otpauth_uri(user.email, secret),
            'two_factor_enabled': bool(user.two_factor_enabled),
        })


class TwoFactorVerifyView(APIView):
    """Verify 6-digit TOTP authenticator code and activate 2FA."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        from apps.accounts.totp import verify_totp_code
        user = request.user
        code = request.data.get('code') or request.data.get('otp_code') or ''
        if not verify_totp_code(getattr(user, 'two_factor_secret', ''), code):
            return Response({
                'success': False,
                'message': 'Invalid 6-digit authentication code. Please try again.'
            }, status=status.HTTP_400_BAD_REQUEST)
        user.two_factor_enabled = True
        user.save(update_fields=['two_factor_enabled', 'updated_at'])
        return Response({
            'success': True,
            'two_factor_enabled': True,
            'message': 'Two-factor authentication has been enabled on your account.'
        })


class TwoFactorDisableView(APIView):
    """Disable 2FA after confirming the user's current password."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        user = request.user
        password = request.data.get('password') or ''
        if not password or not user.check_password(password):
            return Response({
                'success': False,
                'message': 'Current password is required to disable 2FA.'
            }, status=status.HTTP_400_BAD_REQUEST)
        user.two_factor_enabled = False
        user.two_factor_secret = ''
        user.save(update_fields=['two_factor_enabled', 'two_factor_secret', 'updated_at'])
        return Response({
            'success': True,
            'two_factor_enabled': False,
            'message': 'Two-factor authentication has been disabled.'
        })


