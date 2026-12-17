from django.contrib import admin
from django.urls import path, include, re_path
from django.views.static import serve
from django.conf import settings
from django.conf.urls.static import static
from drf_spectacular.views import (
    SpectacularAPIView,
    SpectacularRedocView,
    SpectacularSwaggerView
)
from apps.common.views import (
    ApiHomepageView,
    HealthCheckView,
    DbStatusView,
    ImageKitAuthView,
    ResolveImageUrlView,
    PublicSettingsView,
    LegalPrivacyPolicyMetadataView,
    api_not_found_view,
    api_server_error_view
)
from apps.common.media_views import (
    MediaUploadView,
    MediaAssetListView,
    MediaAssetDetailView,
    serve_upload_asset,
    serve_static_asset_fallback,
)
from apps.promotions.views import (
    PublicAdvertisementListView,
    AdvertisementClickView,
    ActiveCouponsListView,
    CouponApplyView,
    CouponRemoveView,
    HeroBannerPublicListView,
    AdminHeroBannerListCreateView,
    AdminHeroBannerDetailView,
    AdminHeroBannerReorderView,
    AdminPromotionListCreateView,
    AdminPromotionDetailView,
    AdminCouponListCreateView,
    AdminCouponDetailView,
    AdminAdvertisementListCreateView,
    AdminAdvertisementDetailView,
)
from apps.catalogue.views import PublicCategoryListView, PublicCategoryDetailView
from apps.customers.views import WishlistListView, WishlistToggleView, CustomerAddressViewSet
from apps.cart.views import ValidateCheckoutView
from apps.delivery.views import PublicDeliveryZoneListView, protected_media_forbidden_view
from apps.delivery.admin_views import AdminOrderAssignRiderView
from apps.analytics.views import AdminOverviewView
from apps.vendors.views import (
    AdminSellerListView,
    AdminSellerDetailView,
    AdminSellerApprovalView,
)
from apps.orders.views import AdminOrderListView
from apps.common.admin_views import (
    AdminAuditLogsConsoleView,
    AdminPaymentsConsoleView,
    AdminPlatformSettingsView,
    AdminProductModerationConsoleView,
    AdminProductsConsoleView,
    AdminRefundDetailConsoleView,
    AdminRefundsConsoleView,
    AdminSettlementGenerateConsoleView,
    AdminSettlementPayConsoleView,
    AdminSettlementsConsoleView,
    AdminTicketDetailConsoleView,
    AdminTicketsConsoleView,
    AdminUserDetailConsoleView,
    AdminUsersConsoleView,
    AdminZonesConsoleView,
)
from apps.common.admin_phase6_views import (
    AdminCustomersConsoleView,
    AdminOrderDetailConsoleView,
    AdminProductBulkConsoleView,
    AdminProductDetailConsoleView,
    AdminSellerSummaryConsoleView,
)
from apps.commissions.views import (
    AdminCommissionRuleDetailView,
    AdminCommissionRuleListCreateView,
)
from apps.reports.accounting_views import (
    AdminAccountingExportView,
    AdminAccountingOverviewView,
    AdminBankReconciliationView,
    AdminExpensesListCreateView,
)

urlpatterns = [
    # Homepage API Welcome Directory
    path('', ApiHomepageView.as_view(), name='api_homepage'),

    # Administration
    path('admin/', admin.site.urls),

    # Health Check & Common Utilities
    path('api/v1/health/', HealthCheckView.as_view(), name='health_check'),
    path('api/v1/db/status/', DbStatusView.as_view(), name='db_status'),
    path('api/v1/settings/public/', PublicSettingsView.as_view(), name='public_settings'),
    path('api/v1/legal/privacy-policies/', LegalPrivacyPolicyMetadataView.as_view(), name='privacy_policy_metadata'),
    path('api/v1/advertisements/', PublicAdvertisementListView.as_view(), name='public_advertisements'),
    path('api/v1/advertisements/<str:id>/click/', AdvertisementClickView.as_view(), name='advertisement_click'),
    path('api/v1/wishlist/', WishlistListView.as_view(), name='wishlist_list'),
    path('api/v1/wishlist/toggle/', WishlistToggleView.as_view(), name='wishlist_toggle'),
    path('api/v1/media/upload/', MediaUploadView.as_view(), name='media_upload'),
    path('api/media/upload/', MediaUploadView.as_view(), name='media_upload_alias'),
    path('api/v1/media/', MediaAssetListView.as_view(), name='media_list'),
    path('api/v1/media/<int:pk>/', MediaAssetDetailView.as_view(), name='media_detail'),
    path('api/v1/media/imagekit-auth/', ImageKitAuthView.as_view(), name='imagekit_auth'),
    path('api/v1/media/resolve-image/', ResolveImageUrlView.as_view(), name='resolve_image_url'),

    # Protected private delivery docs/proofs MUST NEVER be exposed directly under /media/
    re_path(
        r'^media/(?P<path>(?:protected_rider_docs|protected_delivery_proofs)/.*)$',
        protected_media_forbidden_view,
        name='protected_media_forbidden',
    ),

    # Direct static file serving for /uploads/, /media/uploads/, and assets
    re_path(r'^uploads/(?P<path>.*)$', serve_upload_asset, name='serve_uploads'),
    re_path(r'^media/uploads/(?P<path>.*)$', serve_upload_asset, name='serve_media_uploads'),
    re_path(r'^(?P<path>(src/assets/images|assets/images)/.*)$', serve_static_asset_fallback, name='serve_asset_fallback'),

    # Checkout & Cart Validation
    path('api/v1/checkout/validate/', ValidateCheckoutView.as_view(), name='checkout_validate'),

    # Promotional Coupons
    path('api/v1/coupons/active/', ActiveCouponsListView.as_view(), name='active_coupons'),
    path('api/v1/coupons/apply/', CouponApplyView.as_view(), name='apply_coupon'),
    path('api/v1/coupons/remove/', CouponRemoveView.as_view(), name='remove_coupon'),

    # Delivery Zones
    path('api/v1/zones/', PublicDeliveryZoneListView.as_view(), name='public_zones'),

    # Customer Account Addresses
    path('api/v1/account/addresses/', CustomerAddressViewSet.as_view({'get': 'list', 'post': 'create'}), name='account_addresses'),
    path('api/v1/account/addresses/<uuid:pk>/', CustomerAddressViewSet.as_view({'get': 'retrieve', 'put': 'update', 'patch': 'partial_update', 'delete': 'destroy'}), name='account_address_detail'),
    path('api/v1/account/addresses/<uuid:pk>/set-default/', CustomerAddressViewSet.as_view({'post': 'set_default'}), name='account_address_set_default'),

    # OpenAPI 3 Schema & Interactive Documentation
    path('api/schema/', SpectacularAPIView.as_view(), name='schema'),
    path('api/docs/', SpectacularSwaggerView.as_view(url_name='schema'), name='swagger-ui'),
    path('api/redoc/', SpectacularRedocView.as_view(url_name='schema'), name='redoc'),

    # API v1 Domain Routes
    path('api/auth/', include('apps.accounts.urls', namespace='auth_root')),
    path('api/seller/', include('apps.vendors.seller_urls', namespace='seller_root')),
    path('api/v1/seller/', include('apps.vendors.seller_urls', namespace='seller')),
    path('api/v1/vendors/seller/', include('apps.vendors.seller_urls', namespace='vendors_seller')),
    path('api/v1/auth/', include('apps.accounts.urls', namespace='auth')),
    path('api/v1/customers/', include('apps.customers.urls', namespace='customers')),
    path('api/v1/vendors/', include('apps.vendors.urls', namespace='vendors')),
    path('api/v1/stores/', include('apps.stores.urls', namespace='stores')),
    path('api/v1/warehouses/', include('apps.warehouse.urls', namespace='warehouse')),
    path('api/v1/inventory/', include('apps.inventory.urls', namespace='inventory')),
    path('api/v1/delivery/', include('apps.delivery.urls', namespace='delivery')),
    path('api/v1/cart/', include('apps.cart.urls', namespace='cart')),
    path('api/v1/orders/', include('apps.orders.urls', namespace='orders')),
    path('api/v1/payments/', include('apps.payments.urls', namespace='payments')),
    path('api/v1/settlements/', include('apps.settlements.urls', namespace='settlements')),
    path('api/v1/refunds/', include('apps.refunds.urls', namespace='refunds')),
    path('api/v1/analytics/', include('apps.analytics.urls', namespace='analytics')),
    path('api/v1/reports/', include('apps.reports.urls', namespace='reports')),
    path('api/v1/subscriptions/', include('apps.subscriptions.urls', namespace='subscriptions')),
    path('api/v1/messaging/', include('apps.messaging.urls', namespace='messaging')),
    path('api/v1/chat/', include('apps.ai.chat_urls', namespace='chat')),
    path('api/v1/assistant/', include('apps.assistant.urls', namespace='assistant')),
    path('api/v1/audit/', include('apps.audit.urls', namespace='audit')),
    path('api/v1/promotions/', include('apps.promotions.urls', namespace='promotions')),
    path('api/categories/', PublicCategoryListView.as_view(), name='public_categories_root'),
    path('api/categories/<str:slug>/', PublicCategoryDetailView.as_view(), name='public_category_detail_root'),
    path('api/admin/categories/', PublicCategoryListView.as_view(), name='admin_categories_root'),
    path('api/admin/categories/<str:slug>/', PublicCategoryDetailView.as_view(), name='admin_category_detail_root'),
    path('api/hero-banners/', HeroBannerPublicListView.as_view(), name='public_hero_banners_root'),
    path('api/admin/hero-banners/', AdminHeroBannerListCreateView.as_view(), name='admin_hero_banners_root'),
    path('api/admin/hero-banners/<int:pk>/', AdminHeroBannerDetailView.as_view(), name='admin_hero_banners_detail_root'),
    path('api/admin/hero-banners/reorder/', AdminHeroBannerReorderView.as_view(), name='admin_hero_banners_reorder_root'),
    path('api/v1/hero-banners/', HeroBannerPublicListView.as_view(), name='public_hero_banners_v1'),
    path('api/v1/admin/hero-banners/', AdminHeroBannerListCreateView.as_view(), name='admin_hero_banners_v1'),
    path('api/v1/admin/hero-banners/<int:pk>/', AdminHeroBannerDetailView.as_view(), name='admin_hero_banners_detail_v1'),
    path('api/v1/admin/hero-banners/reorder/', AdminHeroBannerReorderView.as_view(), name='admin_hero_banners_reorder_v1'),
    path('api/v1/admin/overview/', AdminOverviewView.as_view(), name='admin_overview_v1'),
    path('api/v1/admin/sellers/', AdminSellerListView.as_view(), name='admin_sellers_v1'),
    path('api/v1/admin/sellers/<uuid:pk>/', AdminSellerDetailView.as_view(), name='admin_seller_detail_v1'),
    path('api/v1/admin/sellers/<uuid:pk>/approval/', AdminSellerApprovalView.as_view(), name='admin_seller_approval_v1'),
    path('api/v1/admin/sellers/<uuid:pk>/summary/', AdminSellerSummaryConsoleView.as_view(), name='admin_seller_summary_v1'),
    path('api/v1/admin/orders/', AdminOrderListView.as_view(), name='admin_orders_v1'),
    path('api/v1/admin/orders/<str:order_id>/assign-rider/', AdminOrderAssignRiderView.as_view(), name='admin_order_assign_rider_v1'),
    path('api/v1/admin/orders/<str:pk>/', AdminOrderDetailConsoleView.as_view(), name='admin_order_detail_v1'),
    path('api/v1/admin/promotions/', AdminPromotionListCreateView.as_view(), name='admin_promotions_v1'),
    path('api/v1/admin/promotions/<uuid:pk>/', AdminPromotionDetailView.as_view(), name='admin_promotion_detail_v1'),
    path('api/v1/admin/coupons/', AdminCouponListCreateView.as_view(), name='admin_coupons_v1'),
    path('api/v1/admin/coupons/<uuid:pk>/', AdminCouponDetailView.as_view(), name='admin_coupon_detail_v1'),
    path('api/v1/admin/advertisements/', AdminAdvertisementListCreateView.as_view(), name='admin_advertisements_v1'),
    path('api/v1/admin/advertisements/<uuid:pk>/', AdminAdvertisementDetailView.as_view(), name='admin_advertisement_detail_v1'),
    path('api/v1/admin/categories/', PublicCategoryListView.as_view(), name='admin_categories_v1'),
    path('api/v1/admin/categories/<str:slug>/', PublicCategoryDetailView.as_view(), name='admin_category_detail_v1'),
    path('api/v1/admin/products/', AdminProductsConsoleView.as_view(), name='admin_products_v1'),
    path('api/v1/admin/products/bulk/<str:action>/', AdminProductBulkConsoleView.as_view(), name='admin_products_bulk_v1'),
    path('api/v1/admin/products/<str:pk>/moderation/', AdminProductModerationConsoleView.as_view(), name='admin_product_moderation_v1'),
    path('api/v1/admin/products/<str:pk>/', AdminProductDetailConsoleView.as_view(), name='admin_product_detail_v1'),
    path('api/v1/admin/customers/', AdminCustomersConsoleView.as_view(), name='admin_customers_v1'),
    path('api/v1/admin/commissions/', AdminCommissionRuleListCreateView.as_view(), name='admin_commissions_v1'),
    path('api/v1/admin/commissions/<str:pk>/', AdminCommissionRuleDetailView.as_view(), name='admin_commission_detail_v1'),
    path('api/v1/admin/accounting/overview/', AdminAccountingOverviewView.as_view(), name='admin_accounting_overview_v1'),
    path('api/v1/admin/accounting/expenses/', AdminExpensesListCreateView.as_view(), name='admin_accounting_expenses_v1'),
    path('api/v1/admin/accounting/bank-reconciliation/', AdminBankReconciliationView.as_view(), name='admin_accounting_bank_reconciliation_v1'),
    path('api/v1/admin/accounting/exports/', AdminAccountingExportView.as_view(), name='admin_accounting_exports_v1'),
    path('api/v1/admin/payments/', AdminPaymentsConsoleView.as_view(), name='admin_payments_v1'),
    path('api/v1/admin/refunds/', AdminRefundsConsoleView.as_view(), name='admin_refunds_v1'),
    path('api/v1/admin/refunds/<str:pk>/', AdminRefundDetailConsoleView.as_view(), name='admin_refund_detail_v1'),
    path('api/v1/admin/zones/', AdminZonesConsoleView.as_view(), name='admin_zones_v1'),
    path('api/v1/admin/users/', AdminUsersConsoleView.as_view(), name='admin_users_v1'),
    path('api/v1/admin/users/<str:pk>/', AdminUserDetailConsoleView.as_view(), name='admin_user_detail_v1'),
    path('api/v1/admin/settlements/', AdminSettlementsConsoleView.as_view(), name='admin_settlements_v1'),
    path('api/v1/admin/settlements/generate/', AdminSettlementGenerateConsoleView.as_view(), name='admin_settlements_generate_v1'),
    path('api/v1/admin/settlements/<str:pk>/pay/', AdminSettlementPayConsoleView.as_view(), name='admin_settlements_pay_v1'),
    path('api/v1/admin/settings/', AdminPlatformSettingsView.as_view(), name='admin_settings_v1'),
    path('api/v1/admin/tickets/', AdminTicketsConsoleView.as_view(), name='admin_tickets_v1'),
    path('api/v1/admin/tickets/<str:pk>/', AdminTicketDetailConsoleView.as_view(), name='admin_ticket_detail_v1'),
    path('api/v1/admin/audit-logs/', AdminAuditLogsConsoleView.as_view(), name='admin_audit_logs_v1'),
    path('api/v1/reviews/', include('apps.reviews.urls', namespace='reviews')),
    path('api/v1/notifications/', include('apps.notifications.urls', namespace='notifications')),
    path('api/v1/support/', include('apps.support.urls', namespace='support')),
    path('api/v1/catalogue/', include('apps.catalogue.urls', namespace='catalogue_alias')),
    path('api/v1/', include('apps.catalogue.urls', namespace='catalogue')),

    # API Catch-all 404 for undefined api routes
    path('api/<path:unmatched>', api_not_found_view, name='api_not_found_catchall'),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
    urlpatterns += static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)
else:
    urlpatterns += [
        re_path(r'^media/(?P<path>.*)$', serve, {'document_root': settings.MEDIA_ROOT}),
    ]

handler404 = 'apps.common.views.api_not_found_view'
handler500 = 'apps.common.views.api_server_error_view'


