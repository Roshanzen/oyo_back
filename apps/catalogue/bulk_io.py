import csv
import io
import uuid
from decimal import Decimal, InvalidOperation
from django.db import transaction
from django.utils.text import slugify
from apps.catalogue.models import Product, ProductVariant, ProductImage, Category, Brand, ProductStatus, is_edible_category
from apps.inventory.models import InventoryItem
from apps.warehouse.models import Warehouse


BULK_COLUMNS = [
    'name',
    'category_slug',
    'brand',
    'sku',
    'unit',
    'origin',
    'regular_price',
    'selling_price',
    'stock',
    'description',
    'image_url',
    'is_organic',
    'meta_title',
    'meta_description',
]


def build_bulk_template_bytes(fmt: str = 'csv') -> tuple[bytes, str, str]:
    sample_row = [
        'Organic Highland Honey',
        'food',
        'Himalayan Harvest',
        'HONEY-500G',
        '500g',
        'Jumla, Nepal',
        '950',
        '820',
        '25',
        'Raw mountain honey harvested in Jumla.',
        '/uploads/sample-honey.jpg',
        'true',
        'Organic Highland Honey | OyoPasal',
        'Buy raw Jumla organic honey online.',
    ]
    fmt_clean = (fmt or 'csv').strip().lower()
    if fmt_clean == 'xlsx':
        try:
            import openpyxl
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = 'Products'
            ws.append(BULK_COLUMNS)
            ws.append(sample_row)
            buf = io.BytesIO()
            wb.save(buf)
            return (
                buf.getvalue(),
                'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                'oyopasal_product_template.xlsx',
            )
        except ImportError:
            pass

    sio = io.StringIO()
    writer = csv.writer(sio)
    writer.writerow(BULK_COLUMNS)
    writer.writerow(sample_row)
    return sio.getvalue().encode('utf-8-sig'), 'text/csv; charset=utf-8', 'oyopasal_product_template.csv'


def export_vendor_products_bytes(vendor, fmt: str = 'csv') -> tuple[bytes, str, str]:
    products = (
        Product.objects.filter(vendor=vendor)
        .select_related('category', 'brand')
        .prefetch_related('variants', 'variants__inventory_records', 'images')
        .order_by('-created_at')
    )
    rows = []
    for p in products:
        v = p.variants.filter(is_default=True).first() or p.variants.first()
        stock_qty = 0
        if v:
            stock_qty = sum(max(0, inv.quantity_on_hand - inv.quantity_reserved) for inv in v.inventory_records.all())
        p_img = p.images.filter(is_primary=True).first() or p.images.first()
        rows.append([
            p.name,
            p.category.slug if p.category else '',
            p.brand.name if p.brand else '',
            v.sku if v else p.base_sku,
            p.unit or '',
            getattr(p, 'origin', '') or '',
            str(v.regular_price if v else 0),
            str(v.selling_price if v else 0),
            str(stock_qty),
            p.description or '',
            p_img.image_url if p_img else '',
            'true' if p.is_organic else 'false',
            getattr(p, 'meta_title', '') or '',
            getattr(p, 'meta_description', '') or '',
        ])

    fmt_clean = (fmt or 'csv').strip().lower()
    if fmt_clean == 'xlsx':
        try:
            import openpyxl
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = 'Catalog'
            ws.append(BULK_COLUMNS)
            for row in rows:
                ws.append(row)
            buf = io.BytesIO()
            wb.save(buf)
            return (
                buf.getvalue(),
                'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                f'oyopasal_products_{vendor.slug}.xlsx',
            )
        except ImportError:
            pass

    sio = io.StringIO()
    writer = csv.writer(sio)
    writer.writerow(BULK_COLUMNS)
    for row in rows:
        writer.writerow(row)
    return sio.getvalue().encode('utf-8-sig'), 'text/csv; charset=utf-8', f'oyopasal_products_{vendor.slug}.csv'


def _parse_upload_rows(file_obj) -> list[dict]:
    name = (getattr(file_obj, 'name', '') or '').lower()
    raw_bytes = file_obj.read()
    if name.endswith('.xlsx') or name.endswith('.xls'):
        try:
            import openpyxl
        except ImportError as exc:
            raise ValueError('XLSX support requires openpyxl on server; please upload .csv or install openpyxl.') from exc
        wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
        ws = wb.active
        all_rows = list(ws.iter_rows(values_only=True))
        if not all_rows:
            return []
        headers = [str(h or '').strip().lower() for h in all_rows[0]]
        parsed = []
        for r in all_rows[1:]:
            if not r or not any(cell is not None and str(cell).strip() for cell in r):
                continue
            row_dict = {headers[idx]: ('' if idx >= len(r) or r[idx] is None else str(r[idx]).strip()) for idx in range(len(headers)) if headers[idx]}
            parsed.append(row_dict)
        return parsed

    text = raw_bytes.decode('utf-8-sig', errors='replace')
    reader = csv.DictReader(io.StringIO(text))
    parsed = []
    for row in reader:
        cleaned = {str(k or '').strip().lower(): str(v or '').strip() for k, v in (row or {}).items() if k}
        if any(cleaned.values()):
            parsed.append(cleaned)
    return parsed


def import_vendor_products_file(vendor, file_obj, default_status: str = ProductStatus.SUBMITTED) -> dict:
    """
    Parse CSV/XLSX rows and atomically create validated vendor products in bulk.
    """
    rows = _parse_upload_rows(file_obj)
    if not rows:
        return {'created': 0, 'errors': ['Uploaded file has no data rows.']}

    store = vendor.stores.filter(is_active=True).first() or vendor.stores.first()
    if not store:
        from apps.stores.models import Store
        store = Store.objects.create(
            vendor=vendor,
            name=vendor.business_name,
            slug=f"{vendor.slug}-{uuid.uuid4().hex[:4]}",
            is_active=True,
        )

    warehouse = Warehouse.objects.filter(is_active=True).first()
    if not warehouse:
        warehouse = Warehouse.objects.create(
            name='Central KTM Hub',
            code='KTM-HUB-01',
            district='Kathmandu',
            city='Kathmandu',
            address_line='Kathmandu Valley',
            is_active=True,
            is_default=True,
        )

    created_products = []
    row_errors = []

    for idx, row in enumerate(rows, start=2):
        name = (row.get('name') or '').strip()
        if len(name) < 2:
            row_errors.append(f"Row {idx}: missing or invalid product name.")
            continue

        cat_key = (row.get('category_slug') or row.get('category') or '').strip()
        category = (
            Category.objects.filter(slug=cat_key, is_active=True, is_deleted=False).first()
            or Category.objects.filter(name__iexact=cat_key, is_active=True, is_deleted=False).first()
        )
        if not category:
            row_errors.append(f"Row {idx}: category '{cat_key}' not found.")
            continue

        try:
            sell_price = Decimal(str(row.get('selling_price') or row.get('discounted_price') or '0'))
            reg_price = Decimal(str(row.get('regular_price') or row.get('original_price') or sell_price))
            if sell_price <= 0:
                raise InvalidOperation()
            if reg_price < sell_price:
                reg_price = sell_price
        except (InvalidOperation, ValueError):
            row_errors.append(f"Row {idx}: invalid selling/regular price.")
            continue

        try:
            stock_qty = max(0, int(float(row.get('stock') or '0')))
        except (ValueError, TypeError):
            stock_qty = 0

        brand_name = (row.get('brand') or '').strip()
        brand_obj = None
        if brand_name:
            brand_slug = slugify(brand_name) or f"brand-{uuid.uuid4().hex[:6]}"
            brand_obj, _ = Brand.objects.get_or_create(slug=brand_slug, defaults={'name': brand_name})

        raw_sku = (row.get('sku') or '').strip()
        base_sku = raw_sku or f"SKU-{uuid.uuid4().hex[:8].upper()}"
        if Product.objects.filter(base_sku=base_sku).exists():
            base_sku = f"{base_sku[:40]}-{uuid.uuid4().hex[:4].upper()}"
        var_sku = f"{base_sku}-STD"
        if ProductVariant.objects.filter(sku=var_sku).exists():
            var_sku = f"{base_sku[:40]}-{uuid.uuid4().hex[:4].upper()}"

        with transaction.atomic():
            base_slug = slugify(name) or f"prod-{uuid.uuid4().hex[:6]}"
            prod_slug = f"{base_slug}-{uuid.uuid4().hex[:6]}"
            is_org = str(row.get('is_organic') or '').lower() in {'true', '1', 'yes'} and is_edible_category(category)
            product = Product.objects.create(
                vendor=vendor,
                store=store,
                category=category,
                brand=brand_obj,
                name=name[:255],
                slug=prod_slug,
                base_sku=base_sku,
                unit=(row.get('unit') or '')[:50],
                origin=(row.get('origin') or '')[:150],
                description=row.get('description') or '',
                short_description=(row.get('description') or name)[:490],
                meta_title=(row.get('meta_title') or '')[:255],
                meta_description=row.get('meta_description') or '',
                is_organic=is_org,
                status=default_status,
            )
            variant = ProductVariant.objects.create(
                product=product,
                sku=var_sku,
                regular_price=reg_price,
                selling_price=sell_price,
                attributes={'name': 'Standard', 'unit': product.unit},
                is_default=True,
                is_active=True,
            )
            InventoryItem.objects.create(
                variant=variant,
                warehouse=warehouse,
                quantity_on_hand=stock_qty,
                reorder_threshold=5,
            )
            img_url = (row.get('image_url') or '').strip()
            if img_url and (img_url.startswith('http://') or img_url.startswith('https://') or img_url.startswith('/')):
                ProductImage.objects.create(
                    product=product,
                    variant=variant,
                    image_url=img_url[:500],
                    is_primary=True,
                    ordering=0,
                )
            created_products.append(str(product.id))

    return {
        'created': len(created_products),
        'created_ids': created_products,
        'errors': row_errors,
    }
