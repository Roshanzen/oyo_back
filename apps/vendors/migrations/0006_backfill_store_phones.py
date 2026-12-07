from django.db import migrations

PLACEHOLDER_DIGITS = {
    '9800000000',
    '0000000000',
    '015544332',
    '15544332',
    '9779800000000',
    '97715544332',
}


def is_placeholder_or_empty(phone_val):
    cleaned = (phone_val or '').strip()
    if not cleaned:
        return True
    digits = ''.join(ch for ch in cleaned if ch.isdigit())
    if not digits or digits in PLACEHOLDER_DIGITS:
        return True
    local = digits[3:] if digits.startswith('977') and len(digits) >= 10 else digits
    return len(local) < 7 or local in PLACEHOLDER_DIGITS


def backfill_store_phones(apps, schema_editor):
    Store = apps.get_model('stores', 'Store')
    SellerApplication = apps.get_model('vendors', 'SellerApplication')
    User = apps.get_model('accounts', 'User')

    for store in Store.objects.select_related('vendor', 'vendor__user').all():
        vendor = store.vendor
        user = vendor.user if vendor else None

        app = None
        if vendor:
            app = SellerApplication.objects.filter(vendor_profile_id=vendor.id).order_by('-created_at').first()
        if not app and user:
            app = SellerApplication.objects.filter(applicant_user_id=user.id).order_by('-created_at').first()
        if not app and user and user.email:
            app = SellerApplication.objects.filter(email__iexact=user.email).order_by('-created_at').first()

        resolved_phone = ''
        if user and not is_placeholder_or_empty(user.phone_number):
            resolved_phone = user.phone_number.strip()
        elif app:
            for candidate in (app.business_contact_phone, app.phone):
                if not is_placeholder_or_empty(candidate):
                    resolved_phone = candidate.strip()
                    break

        if not resolved_phone:
            continue

        if is_placeholder_or_empty(store.contact_phone):
            store.contact_phone = resolved_phone
            store.save(update_fields=['contact_phone'])

        if user and is_placeholder_or_empty(user.phone_number):
            if not User.objects.filter(phone_number=resolved_phone).exclude(id=user.id).exists():
                user.phone_number = resolved_phone
                user.save(update_fields=['phone_number'])


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):
    dependencies = [
        ('vendors', '0005_sellerapplication_password_hash_and_more'),
        ('stores', '0001_initial'),
        ('accounts', '0004_user_username'),
    ]

    operations = [
        migrations.RunPython(backfill_store_phones, noop_reverse),
    ]
