from django.db import migrations
from apps.catalogue.models import is_edible_category


def reset_non_edible_organic_products(apps, schema_editor):
    Product = apps.get_model('catalogue', 'Product')
    organic_products = Product.objects.filter(is_organic=True).select_related(
        'category',
        'category__parent',
    )
    to_update = []
    for product in organic_products:
        if not is_edible_category(getattr(product, 'category', None)):
            product.is_organic = False
            to_update.append(product)
    if to_update:
        Product.objects.bulk_update(to_update, ['is_organic'])


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('catalogue', '0007_category_image'),
    ]

    operations = [
        migrations.RunPython(reset_non_edible_organic_products, noop_reverse),
    ]
