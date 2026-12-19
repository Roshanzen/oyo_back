from django.db import models
from django.conf import settings
from django.utils.text import slugify
from django.db.models.functions import Lower
from django.core.exceptions import ValidationError
import re
from apps.common.models import BaseModel, SoftDeletableModel
from apps.vendors.models import VendorProfile
from apps.stores.models import Store

EDIBLE_CATEGORY_SLUGS = frozenset({
    'groceries',
    'grocery',
    'grocery-staples',
    'fruits',
    'vegetables',
    'fruits-vegetables',
    'fruits-and-vegetables',
    'dairy',
    'dairy-bakery',
    'dairy-eggs',
    'bakery',
    'food',
    'foods',
    'fresh-produce',
    'produce',
    'spices',
    'grains',
    'organic-gourmet',
    'organic-products',
    'organic',
    'snacks-beverages',
    'meat-seafood',
    'beverages',
    'beverage',
    'snacks',
    'tea-coffee',
    'honey',
})

EDIBLE_CATEGORY_TOKENS = frozenset({
    'groceries',
    'grocery',
    'fruit',
    'fruits',
    'vegetable',
    'vegetables',
    'dairy',
    'bakery',
    'food',
    'foods',
    'organic',
    'beverage',
    'beverages',
    'produce',
    'spice',
    'spices',
    'grain',
    'grains',
})


def is_edible_category(category) -> bool:
    """
    Return True if the category (or any ancestor category) represents an edible
    food/grocery category eligible for the Organic / Fresh Produce experience.
    """
    current = category
    seen_ids = set()
    depth = 0
    while current is not None and depth < 10:
        cur_id = getattr(current, 'id', None)
        if cur_id is not None and cur_id in seen_ids:
            break
        if cur_id is not None:
            seen_ids.add(cur_id)

        if bool(getattr(current, 'is_edible', False)) or getattr(current, 'category_group', '') == 'fresh_food':
            return True

        slug = (getattr(current, 'slug', '') or '').strip().lower()
        name = (getattr(current, 'name', '') or '').strip().lower()
        if slug in EDIBLE_CATEGORY_SLUGS or name in EDIBLE_CATEGORY_SLUGS:
            return True

        tokens = set(re.split(r'[\s\-_&,/]+', f"{slug} {name}".strip()))
        if tokens & EDIBLE_CATEGORY_TOKENS:
            return True

        current = getattr(current, 'parent', None)
        depth += 1
    return False

class Category(BaseModel, SoftDeletableModel):
    """
    Hierarchical product category structure supporting arbitrary subcategory depths.
    """
    parent = models.ForeignKey(
        'self',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='subcategories'
    )
    name = models.CharField(max_length=150, db_index=True)
    slug = models.SlugField(max_length=180, unique=True, blank=True, db_index=True)
    description = models.TextField(blank=True)
    icon_url = models.URLField(max_length=500, blank=True)
    image = models.ImageField(upload_to="categories/", blank=True, null=True)
    image_url = models.URLField(max_length=500, blank=True)
    is_edible = models.BooleanField(default=False, db_index=True)
    category_group = models.CharField(
        max_length=32,
        choices=[('fresh_food', 'Fresh & Edible'), ('retail', 'General Retail')],
        default='retail',
        db_index=True,
    )
    is_active = models.BooleanField(default=True, db_index=True)
    ordering = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name = 'Category'
        verbose_name_plural = 'Categories'
        ordering = ['ordering', 'name']
        constraints = [
            models.UniqueConstraint(
                Lower('name'),
                condition=models.Q(parent__isnull=True),
                name='unique_top_level_category_name'
            )
        ]

    def clean(self):
        super().clean()
        if self.name:
            self.name = self.name.strip()
            # Enforce case-insensitive uniqueness for top-level categories
            if not self.parent_id:
                existing = Category.objects.filter(
                    parent__isnull=True,
                    name__iexact=self.name
                )
                if self.pk:
                    existing = existing.exclude(pk=self.pk)
                if existing.exists():
                    raise ValidationError({'name': f"A top-level category with the name '{self.name}' already exists."})

    def __str__(self):
        if self.parent:
            return f"{self.parent.name} > {self.name}"
        return self.name

    def get_ancestors(self):
        """Returns ancestor categories from root down to parent for breadcrumbs."""
        ancestors = []
        curr = self.parent
        while curr:
            ancestors.append(curr)
            curr = curr.parent
        return ancestors[::-1]

    def get_descendant_ids(self):
        """Returns self.id and all active descendant subcategory IDs recursively."""
        descendant_ids = [self.id]
        queue = list(self.subcategories.filter(is_active=True).values_list('id', flat=True))
        while queue:
            child_id = queue.pop(0)
            descendant_ids.append(child_id)
            queue.extend(list(Category.objects.filter(parent_id=child_id, is_active=True).values_list('id', flat=True)))
        return descendant_ids

    def save(self, *args, **kwargs):
        if self.name:
            self.name = self.name.strip()
            # Enforce case-insensitive uniqueness for top-level categories
            if not self.parent_id:
                existing = Category.objects.filter(
                    parent__isnull=True,
                    name__iexact=self.name
                )
                if self.pk:
                    existing = existing.exclude(pk=self.pk)
                if existing.exists():
                    raise ValidationError(f"A top-level category with the name '{self.name}' already exists.")

        if not self.slug:
            base_slug = slugify(self.name) or 'cat'
        else:
            base_slug = slugify(self.slug) or slugify(self.name) or 'cat'

        slug = base_slug
        counter = 1
        manager = getattr(Category, 'all_objects', Category.objects)
        while manager.filter(slug=slug).exclude(id=self.id).exists():
            slug = f"{base_slug}-{counter}"
            counter += 1
        self.slug = slug

        if self._state.adding and not self.is_edible and self.category_group != 'fresh_food':
            slug_tokens = set(re.split(r'[\s\-_&,/]+', f"{self.slug} {self.name}".lower().strip()))
            if (
                (self.slug or '').lower() in EDIBLE_CATEGORY_SLUGS
                or (self.name or '').lower() in EDIBLE_CATEGORY_SLUGS
                or bool(slug_tokens & EDIBLE_CATEGORY_TOKENS)
                or (self.parent_id and getattr(self.parent, 'is_edible', False))
            ):
                self.is_edible = True
                self.category_group = 'fresh_food'

        if self.is_edible:
            self.category_group = 'fresh_food'
        elif self.category_group == 'fresh_food':
            self.is_edible = True

        super().save(*args, **kwargs)


class Brand(BaseModel, SoftDeletableModel):
    """
    Product brand registry.
    """
    name = models.CharField(max_length=150, unique=True, db_index=True)
    slug = models.SlugField(max_length=180, unique=True, db_index=True)
    logo_url = models.URLField(max_length=500, blank=True)
    website = models.URLField(blank=True)
    is_active = models.BooleanField(default=True, db_index=True)

    class Meta:
        verbose_name = 'Brand'
        verbose_name_plural = 'Brands'
        ordering = ['name']

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name) or 'brand'
        super().save(*args, **kwargs)


class ProductStatus(models.TextChoices):
    DRAFT = 'DRAFT', 'Draft'
    SUBMITTED = 'SUBMITTED', 'Submitted for Review'
    APPROVED = 'APPROVED', 'Approved & Active'
    REJECTED = 'REJECTED', 'Rejected'
    SUSPENDED = 'SUSPENDED', 'Suspended'
    ARCHIVED = 'ARCHIVED', 'Archived'


class Product(BaseModel, SoftDeletableModel):
    """
    Core marketplace product entity owned by a vendor and attached to a store.
    """
    vendor = models.ForeignKey(
        VendorProfile,
        on_delete=models.CASCADE,
        related_name='products'
    )
    store = models.ForeignKey(
        Store,
        on_delete=models.CASCADE,
        related_name='products'
    )
    category = models.ForeignKey(
        Category,
        on_delete=models.PROTECT,
        related_name='products'
    )
    brand = models.ForeignKey(
        Brand,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='products'
    )

    name = models.CharField(max_length=255, db_index=True)
    slug = models.SlugField(max_length=280, unique=True, db_index=True)
    base_sku = models.CharField(max_length=100, unique=True, db_index=True)
    short_description = models.CharField(max_length=500, blank=True)
    description = models.TextField(blank=True)

    status = models.CharField(
        max_length=20,
        choices=ProductStatus.choices,
        default=ProductStatus.DRAFT,
        db_index=True
    )
    rejection_reason = models.TextField(blank=True)
    moderated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='moderated_products'
    )
    moderated_at = models.DateTimeField(null=True, blank=True)

    # Tax & Logistics settings
    tax_rate = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=13.00,
        help_text='VAT/Tax percentage in Nepal (e.g. 13.00 for 13%)'
    )
    unit = models.CharField(
        max_length=50,
        default='',
        blank=True,
        help_text='Optional product unit or variant spec e.g. kg, ml, Size M, Edition'
    )
    origin = models.CharField(
        max_length=150,
        default='',
        blank=True,
        help_text='Product origin / country or region of origin'
    )
    catalog_group_key = models.CharField(
        max_length=120,
        blank=True,
        db_index=True,
        help_text='Shared catalog identifier linking identical products across multiple vendor stores'
    )
    meta_title = models.CharField(max_length=255, blank=True)
    meta_description = models.TextField(blank=True)
    video_url = models.CharField(max_length=500, blank=True, help_text='Direct or hosted product demo video URL')
    video = models.FileField(upload_to='products/videos/', null=True, blank=True)
    is_organic = models.BooleanField(
        default=False,
        db_index=True,
        help_text='Whether the product is certified organic produce'
    )
    unit_label = models.CharField(
        max_length=60,
        default='',
        blank=True,
        help_text='Portion or weight unit label e.g. per 1 kg, 500 g pack, 1 Plate'
    )
    is_veg = models.BooleanField(
        null=True,
        blank=True,
        db_index=True,
        help_text='True for Pure Veg, False for Non-Veg, None for non-food retail'
    )
    prep_or_harvest_note = models.CharField(
        max_length=120,
        default='',
        blank=True,
        help_text='Freshness note e.g. Farm Fresh Today, Cooked Fresh on Order, Same-Day Harvest'
    )
    sections = models.JSONField(
        default=list,
        blank=True,
        help_text='Featured placement sections e.g. ["nearby", "trending", "new_arrivals", "hot_deals"]'
    )
    show_in_nearby = models.BooleanField(default=True, db_index=True)
    is_trending = models.BooleanField(default=False, db_index=True)
    is_featured = models.BooleanField(default=False, db_index=True)
    is_best_selling = models.BooleanField(default=False, db_index=True)
    is_new_arrival = models.BooleanField(default=True, db_index=True)
    is_hot_deal = models.BooleanField(default=False, db_index=True)
    categories = models.ManyToManyField(
        Category,
        blank=True,
        related_name='multi_products',
        help_text='Additional categories for multi-category assignment'
    )
    product_type = models.CharField(
        max_length=20,
        choices=[('SIMPLE', 'Simple Product'), ('VARIABLE', 'Variable Product')],
        default='SIMPLE',
        db_index=True,
        help_text='Simple single-variant product or variable multi-attribute product'
    )
    variation_attributes = models.JSONField(
        default=list,
        blank=True,
        help_text='Configured variation attributes e.g. [{"name": "Size", "values": ["S", "M"]}]'
    )
    specifications = models.JSONField(
        default=list,
        blank=True,
        help_text='Dynamic technical/product specifications list e.g. [{"label": "Material", "value": "Cotton"}]'
    )
    is_returnable = models.BooleanField(default=True)
    warranty_info = models.CharField(max_length=255, blank=True)

    class Meta:
        verbose_name = 'Product'
        verbose_name_plural = 'Products'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['status', 'created_at']),
            models.Index(fields=['category', 'status']),
            models.Index(fields=['vendor', 'status']),
            models.Index(fields=['is_featured', 'status']),
        ]

    def __str__(self):
        return f"{self.name} ({self.base_sku})"

    def clean(self):
        super().clean()
        if self.category_id:
            cat = getattr(self, 'category', None)
            if cat and (not cat.is_active or cat.is_deleted):
                if not self.pk or (hasattr(self, '_state') and self._state.adding):
                    raise ValidationError({'category': 'Cannot assign products to an inactive or archived category.'})
                else:
                    orig = Product.all_objects.filter(pk=self.pk).values('category_id').first()
                    if orig and orig['category_id'] != self.category_id:
                        raise ValidationError({'category': 'Cannot reassign products to an inactive or archived category.'})

    def save(self, *args, **kwargs):
        if self.category_id:
            cat = getattr(self, 'category', None)
            if cat and (not cat.is_active or cat.is_deleted):
                if not self.pk or (hasattr(self, '_state') and self._state.adding):
                    raise ValidationError('Cannot assign products to an inactive or archived category.')
                else:
                    orig = Product.all_objects.filter(pk=self.pk).values('category_id').first()
                    if orig and orig['category_id'] != self.category_id:
                        raise ValidationError('Cannot reassign products to an inactive or archived category.')

        if not self.slug:
            base_slug = slugify(self.name) or str(self.id)[:8]
            slug = base_slug
            counter = 1
            while Product.all_objects.filter(slug=slug).exclude(id=self.id).exists():
                slug = f"{base_slug}-{counter}"
                counter += 1
            self.slug = slug
        super().save(*args, **kwargs)


class ProductVariant(BaseModel, SoftDeletableModel):
    """
    Product variant combinations (e.g. Size, Color, Storage capacity).
    Each variant has an independent SKU, barcode, and pricing.
    """
    product = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name='variants'
    )
    sku = models.CharField(max_length=100, unique=True, db_index=True)
    barcode = models.CharField(max_length=100, blank=True)
    regular_price = models.DecimalField(max_digits=12, decimal_places=2)
    selling_price = models.DecimalField(max_digits=12, decimal_places=2)
    cost_price = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0.00,
        help_text='Unit cost price used for COGS & gross profit calculations'
    )
    attributes = models.JSONField(
        default=dict,
        blank=True,
        help_text='Attributes key-value dictionary e.g. {"color": "Midnight Blue", "size": "L"}'
    )
    weight = models.CharField(
        max_length=60,
        blank=True,
        default='',
        help_text='Variant weight or capacity label e.g. 500 g, 1 L'
    )
    image_url = models.CharField(
        max_length=500,
        blank=True,
        default='',
        help_text='Variant-specific product image URL'
    )
    is_default = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True, db_index=True)

    class Meta:
        verbose_name = 'Product Variant'
        verbose_name_plural = 'Product Variants'
        ordering = ['product', '-is_default', 'regular_price']
        indexes = [
            models.Index(fields=['product', 'is_active']),
            models.Index(fields=['selling_price', 'is_active']),
        ]

    def __str__(self):
        return f"{self.product.name} - {self.sku}"

    @property
    def discount_percentage(self):
        if self.regular_price and self.regular_price > self.selling_price:
            calc = ((self.regular_price - self.selling_price) / self.regular_price) * 100
            return float(round(calc, 1))
        return 0.0


class ProductImage(BaseModel):
    """
    Product media gallery images, optionally associated with a specific variant.
    """
    product = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name='images'
    )
    variant = models.ForeignKey(
        ProductVariant,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='images'
    )
    image_url = models.CharField(max_length=500)
    alt_text = models.CharField(max_length=255, blank=True)
    is_primary = models.BooleanField(default=False)
    ordering = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name = 'Product Image'
        verbose_name_plural = 'Product Images'
        ordering = ['ordering', '-is_primary', '-created_at']

    def __str__(self):
        return f"Image for {self.product.name}"


class Product360Frame(BaseModel):
    """
    Ordered sequence of multi-angle product frames for interactive 360-degree spin viewer.
    """
    product = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name='frames_360'
    )
    image = models.ImageField(upload_to='products/360/', null=True, blank=True)
    image_url = models.CharField(max_length=500, blank=True)
    frame_order = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name = 'Product 360 Frame'
        verbose_name_plural = 'Product 360 Frames'
        ordering = ['frame_order', 'created_at']

    def __str__(self):
        return f"360 Frame #{self.frame_order} for {self.product.name}"


class ProductModerationLog(BaseModel):
    """
    Audit log tracking product approval, rejection, suspension, and reasons.
    """
    product = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name='moderation_logs'
    )
    action = models.CharField(max_length=50)
    previous_status = models.CharField(max_length=30)
    new_status = models.CharField(max_length=30)
    reason = models.TextField(blank=True)
    action_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True
    )

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.product.name}: {self.previous_status} -> {self.new_status}"
