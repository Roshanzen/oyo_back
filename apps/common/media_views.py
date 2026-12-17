import base64
import os
import re
import time
import uuid
from pathlib import Path
from django.conf import settings
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.parsers import JSONParser, MultiPartParser, FormParser
from drf_spectacular.utils import extend_schema

from apps.common.models import MediaAsset

ALLOWED_MEDIA_ROLES = {
    'SUPER_ADMIN', 'ADMIN', 'OPERATIONS_ADMIN', 'SUPPORT_ADMIN', 'FINANCE_ADMIN',
    'VENDOR', 'VENDOR_OWNER', 'VENDOR_STAFF', 'SUPPLIER_OWNER', 'SUPPLIER_STAFF'
}

DOCUMENT_ENTITY_TYPES = {
    'vendor_document',
    'seller_application',
    'chat_attachment',
    'document',
}

MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB


def detect_image_type(buffer: bytes) -> str | None:
    """Validate image magic bytes. Returns detected extension or None."""
    if len(buffer) < 8:
        return None
    if buffer.startswith(b'\xff\xd8\xff'):
        return 'jpg'
    if buffer.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'png'
    if buffer.startswith(b'GIF87a') or buffer.startswith(b'GIF89a'):
        return 'gif'
    if len(buffer) >= 12 and buffer[:4] == b'RIFF' and buffer[8:12] == b'WEBP':
        return 'webp'
    return None


def detect_document_type(buffer: bytes, filename: str = '') -> tuple[str, str] | tuple[None, None]:
    """Validate PDF, DOC, and DOCX magic bytes paired with expected extension."""
    ext = Path(filename or '').suffix.lower().lstrip('.')
    if len(buffer) < 4:
        return None, None
    if buffer.startswith(b'%PDF-') and ext in ('pdf', ''):
        return 'pdf', 'application/pdf'
    if buffer.startswith(b'PK\x03\x04') and ext == 'docx':
        return 'docx', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
    if buffer.startswith(b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1') and ext == 'doc':
        return 'doc', 'application/msword'
    return None, None


def extract_upload_buffer(request):
    """Extract bytes, filename, and mime_type from multipart FILES, data_url, or raw base64."""
    data = request.data or {}
    data_url = data.get('data_url', '')
    raw_b64 = data.get('base64', '')
    filename = data.get('filename') or 'upload.png'
    mime_type = (data.get('mime_type') or '').lower().strip()
    buffer = None

    if 'file' in request.FILES:
        uploaded_file = request.FILES['file']
        filename = uploaded_file.name
        mime_type = (uploaded_file.content_type or '').lower()
        buffer = uploaded_file.read()
    elif 'image' in request.FILES:
        uploaded_file = request.FILES['image']
        filename = uploaded_file.name
        mime_type = (uploaded_file.content_type or '').lower()
        buffer = uploaded_file.read()
    elif data_url and str(data_url).startswith('data:'):
        match = re.match(r'^data:([^;]+);base64,(.+)$', str(data_url).strip(), re.DOTALL)
        if not match:
            return None, filename, mime_type, ('INVALID_IMAGE_DATA', 'Invalid data_url encoding.')
        mime_type = match.group(1).lower().strip()
        try:
            buffer = base64.b64decode(match.group(2))
        except Exception:
            return None, filename, mime_type, ('INVALID_BASE64', 'Failed to decode base64 upload data.')
    elif raw_b64:
        try:
            buffer = base64.b64decode(raw_b64)
        except Exception:
            return None, filename, mime_type, ('INVALID_BASE64', 'Failed to decode base64 upload data.')

    return buffer, filename, mime_type, None


def save_uploaded_asset(
    *,
    buffer: bytes,
    filename: str,
    owner=None,
    entity_type: str = 'general',
    entity_id: str | None = None,
    allow_documents: bool = False,
) -> tuple[MediaAsset | None, tuple[str, str, int] | None]:
    """Validate and save an uploaded image or document into MEDIA_ROOT (cPanel-safe)."""
    if not buffer:
        return None, ('MISSING_IMAGE_DATA', 'Image payload (data_url, base64, or file) is required.', status.HTTP_400_BAD_REQUEST)
    if len(buffer) > MAX_UPLOAD_BYTES:
        return None, ('FILE_TOO_LARGE', 'File exceeds maximum 10 MB size limit.', status.HTTP_413_REQUEST_ENTITY_TOO_LARGE)

    is_document = False
    detected_ext = detect_image_type(buffer)
    if detected_ext:
        mime_type = f"image/{'jpeg' if detected_ext == 'jpg' else detected_ext}"
    elif allow_documents:
        doc_ext, doc_mime = detect_document_type(buffer, filename)
        if not doc_ext:
            return None, (
                'UNSUPPORTED_FILE_TYPE',
                'Only valid JPEG, PNG, WebP, GIF images or PDF/DOC/DOCX documents are permitted.',
                status.HTTP_400_BAD_REQUEST,
            )
        detected_ext = doc_ext
        mime_type = doc_mime
        is_document = True
    else:
        return None, (
            'UNSUPPORTED_FILE_TYPE',
            'Only valid JPEG, PNG, WebP, and GIF images are permitted.',
            status.HTTP_400_BAD_REQUEST,
        )

    safe_stem = re.sub(r'[^a-zA-Z0-9_-]+', '-', Path(filename).stem).strip('-')[:32] or 'asset'
    stored_name = f"{int(time.time())}_{uuid.uuid4().hex[:12]}_{safe_stem}.{detected_ext}"
    subdir = 'documents' if is_document else 'uploads'

    # Authoritative cPanel-safe storage inside MEDIA_ROOT
    media_target_dir = Path(settings.MEDIA_ROOT) / subdir
    media_target_dir.mkdir(parents=True, exist_ok=True)
    disk_path = media_target_dir / stored_name
    with open(disk_path, 'wb') as fh:
        fh.write(buffer)

    # Optional dev-workspace mirror only when parent /public already exists
    if not is_document:
        parent_public = Path(settings.BASE_DIR).parent / 'public'
        if parent_public.is_dir():
            try:
                workspace_uploads_dir = parent_public / 'uploads'
                workspace_uploads_dir.mkdir(parents=True, exist_ok=True)
                with open(workspace_uploads_dir / stored_name, 'wb') as fh:
                    fh.write(buffer)
            except OSError:
                pass

    public_url = f"/media/documents/{stored_name}" if is_document else f"/uploads/{stored_name}"

    asset = MediaAsset.objects.create(
        owner=owner if (owner and getattr(owner, 'is_authenticated', False)) else None,
        entity_type=entity_type or 'general',
        entity_id=str(entity_id) if entity_id else None,
        filename=filename,
        mime_type=mime_type,
        size_bytes=len(buffer),
        url=public_url,
        storage_path=str(disk_path),
    )
    return asset, None


class MediaUploadView(APIView):
    """
    Handles file/data_url image (and authorized document) uploads from admin/seller portals.
    Supports data_url, base64 strings, or direct multipart form uploads.
    Restricted to authenticated sellers and administrators.
    """
    permission_classes = [IsAuthenticated]
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    @extend_schema(
        summary="Upload Media Asset",
        description="Uploads an image (or PDF/DOC/DOCX document when upload_kind=document) via base64, data_url, or multipart/form-data.",
        responses={201: dict, 400: dict}
    )
    def post(self, request):
        user = request.user
        user_role = getattr(user, 'role', '')
        if not (
            user.is_staff
            or user.is_superuser
            or user_role in ALLOWED_MEDIA_ROLES
            or getattr(user, 'is_vendor', False)
            or hasattr(user, 'vendor_profile')
        ):
            return Response({
                'success': False,
                'error': {
                    'code': 'FORBIDDEN',
                    'message': 'Only sellers and platform administrators are authorized to upload media.'
                }
            }, status=status.HTTP_403_FORBIDDEN)

        data = request.data or {}
        entity_type = (data.get('entity_type') or 'general').strip()
        entity_id = data.get('entity_id')
        upload_kind = str(data.get('upload_kind') or '').strip().lower()
        allow_documents = (
            upload_kind == 'document'
            or entity_type.lower() in DOCUMENT_ENTITY_TYPES
        )

        buffer, filename, _mime_type, extract_err = extract_upload_buffer(request)
        if extract_err:
            code, msg = extract_err
            return Response({'success': False, 'error': {'code': code, 'message': msg}}, status=status.HTTP_400_BAD_REQUEST)

        asset, save_err = save_uploaded_asset(
            buffer=buffer,
            filename=filename,
            owner=request.user,
            entity_type=entity_type,
            entity_id=entity_id,
            allow_documents=allow_documents,
        )
        if save_err:
            code, msg, http_status = save_err
            return Response({'success': False, 'error': {'code': code, 'message': msg}}, status=http_status)

        return Response({
            'success': True,
            'asset': {
                'id': asset.id,
                'url': asset.url,
                'filename': asset.filename,
                'mime_type': asset.mime_type,
                'size_bytes': asset.size_bytes,
                'entity_type': asset.entity_type,
                'created_at': asset.created_at.isoformat()
            }
        }, status=status.HTTP_201_CREATED)


class MediaAssetListView(APIView):
    """
    List uploaded media assets.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user if getattr(request, 'user', None) and request.user.is_authenticated else None
        if user and (getattr(user, 'role', '') in ('ADMIN', 'SUPER_ADMIN') or user.is_staff):
            qs = MediaAsset.objects.all()[:100]
        elif user:
            qs = MediaAsset.objects.filter(owner=user)[:50]
        else:
            qs = MediaAsset.objects.none()

        return Response({
            'count': qs.count(),
            'results': [
                {
                    'id': a.id,
                    'url': a.url,
                    'filename': a.filename,
                    'mime_type': a.mime_type,
                    'size_bytes': a.size_bytes,
                    'entity_type': a.entity_type,
                    'entity_id': a.entity_id,
                    'created_at': a.created_at.isoformat() if a.created_at else None,
                }
                for a in qs
            ]
        })


class MediaAssetDetailView(APIView):
    """
    Delete a media asset and clean up its file on disk.
    """
    permission_classes = [IsAuthenticated]

    def delete(self, request, pk):
        try:
            asset = MediaAsset.objects.get(pk=pk)
        except MediaAsset.DoesNotExist:
            return Response({
                'success': False,
                'error': {'code': 'NOT_FOUND', 'message': 'Media asset not found.'}
            }, status=status.HTTP_404_NOT_FOUND)

        user = request.user
        is_admin = getattr(user, 'role', '') in ('ADMIN', 'SUPER_ADMIN') or user.is_staff
        if not is_admin and asset.owner and asset.owner != user:
            return Response({
                'success': False,
                'error': {'code': 'FORBIDDEN', 'message': 'You can only delete your own media assets.'}
            }, status=status.HTTP_403_FORBIDDEN)

        if asset.storage_path and os.path.exists(asset.storage_path):
            try:
                os.remove(asset.storage_path)
            except OSError:
                pass

        asset.delete()
        return Response({'success': True})


def serve_upload_asset(request, path):
    """
    Serve uploaded assets seamlessly across MEDIA_ROOT/uploads, MEDIA_ROOT/documents,
    and workspace fallback paths so URLs resolve in both local dev and standalone cPanel.
    """
    from pathlib import Path as _Path
    from django.http import Http404
    from django.utils._os import safe_join
    from django.views.static import serve

    candidate_roots = [
        _Path(settings.MEDIA_ROOT) / 'uploads',
        _Path(settings.MEDIA_ROOT) / 'documents',
        _Path(settings.BASE_DIR).parent / 'front' / 'public' / 'uploads',
        _Path(settings.BASE_DIR).parent / 'public' / 'uploads',
    ]
    for root in candidate_roots:
        try:
            full_path = _Path(safe_join(str(root), path))
        except Exception:
            raise Http404('Invalid asset path.')
        if full_path.is_file():
            return serve(request, path, document_root=str(root))
    return serve(request, path, document_root=str(candidate_roots[0]))


def serve_static_asset_fallback(request, path):
    """Serve /assets/images/* or /src/assets/images/* cleanly without requiring workspace parent dirs."""
    from pathlib import Path as _Path
    from django.http import Http404
    from django.utils._os import safe_join
    from django.views.static import serve

    candidate_roots = [
        _Path(settings.MEDIA_ROOT),
        _Path(settings.BASE_DIR).parent / 'front' / 'public',
        _Path(settings.BASE_DIR).parent / 'public',
    ]
    for root in candidate_roots:
        try:
            full_path = _Path(safe_join(str(root), path))
        except Exception:
            raise Http404('Invalid asset path.')
        if full_path.is_file():
            return serve(request, path, document_root=str(root))
    raise Http404('Asset not found.')
