from django.urls import path
from apps.delivery.views import OrderDeliveryTrackingView
from apps.vendors.store_profile_views import SellerStoreProfileView
from apps.vendors.seller_views import (
    SellerDashboardView,
    SellerAnalyticsView,
    SellerProductsView,
    SellerProductDetailView,
    SellerProductImagesView,
    SellerProductImageDetailView,
    SellerToggleStockView,
    SellerRestockView,
    SellerOrdersView,
    SellerOrderDetailView,
    SellerOrderStatusView,
    SellerStoreView,
    SellerReviewsView,
    SellerInventoryMovementsView,
)
from apps.vendors.seller_phase5_views import (
    SellerBulkProductTemplateView,
    SellerBulkProductImportView,
    SellerBulkProductExportView,
    SellerEarningsWithdrawalsView,
    SellerFinancialStatementExportView,
    SellerCustomersCRMView,
    SellerCustomersExportView,
    SellerCustomersImportView,
    SellerCustomersImportTemplateView,
    SellerMarketingView,
)
from apps.vendors.application_views import (
    SellerApplicationApplyView,
    SellerApplicationTrackView,
    SellerOnboardingDocumentUploadView,
    AdminSellerApplicationListView,
    AdminSellerApplicationDetailView,
    AdminSellerApplicationStatusView,
    AdminSellerApplicationApproveView,
    AdminSellerApplicationRejectView,
    AdminSellerApplicationResendInviteView,
    VendorActivationVerifyView,
    VendorActivationSubmitView,
)

app_name = 'seller'

urlpatterns = [
    # Seller Onboarding & Application Public Endpoints
    path('applications/apply/', SellerApplicationApplyView.as_view(), name='application_apply'),
    path('applications/track/', SellerApplicationTrackView.as_view(), name='application_track'),
    path('applications/upload-document/', SellerOnboardingDocumentUploadView.as_view(), name='application_upload_document'),

    # Admin Management of Seller Applications
    path('admin/applications/', AdminSellerApplicationListView.as_view(), name='admin_applications_list'),
    path('admin/applications/<str:pk>/', AdminSellerApplicationDetailView.as_view(), name='admin_application_detail'),
    path('admin/applications/<str:pk>/status/', AdminSellerApplicationStatusView.as_view(), name='admin_application_status'),
    path('admin/applications/<str:pk>/approve/', AdminSellerApplicationApproveView.as_view(), name='admin_application_approve'),
    path('admin/applications/<str:pk>/reject/', AdminSellerApplicationRejectView.as_view(), name='admin_application_reject'),
    path('admin/applications/<str:pk>/resend-invitation/', AdminSellerApplicationResendInviteView.as_view(), name='admin_application_resend_invite'),

    # Vendor Invitation & Account Activation
    path('activation/verify/', VendorActivationVerifyView.as_view(), name='activation_verify'),
    path('activation/activate/', VendorActivationSubmitView.as_view(), name='activation_submit'),

    # Vendor Portal Internal Operations
    path('dashboard/', SellerDashboardView.as_view(), name='dashboard'),
    path('analytics/', SellerAnalyticsView.as_view(), name='analytics'),
    path('products/', SellerProductsView.as_view(), name='products'),
    path('products/bulk/template/', SellerBulkProductTemplateView.as_view(), name='products_bulk_template'),
    path('products/bulk/import/', SellerBulkProductImportView.as_view(), name='products_bulk_import'),
    path('products/bulk/export/', SellerBulkProductExportView.as_view(), name='products_bulk_export'),
    path('products/<str:id>/', SellerProductDetailView.as_view(), name='product_detail'),
    path('products/<str:id>/images/', SellerProductImagesView.as_view(), name='product_images'),
    path('products/<str:id>/images/<str:image_id>/', SellerProductImageDetailView.as_view(), name='product_image_detail'),
    path('products/<str:id>/toggle-stock/', SellerToggleStockView.as_view(), name='product_toggle_stock'),
    path('products/<str:id>/restock/', SellerRestockView.as_view(), name='product_restock'),
    path('orders/', SellerOrdersView.as_view(), name='orders'),
    path('orders/<str:fulfillment_id>/', SellerOrderDetailView.as_view(), name='order_detail'),
    path('orders/<str:fulfillment_id>/status/', SellerOrderStatusView.as_view(), name='order_status'),
    path('orders/<str:order_id>/tracking/', OrderDeliveryTrackingView.as_view(), name='order_tracking'),
    path('store/', SellerStoreView.as_view(), name='store'),
    path('store-profile/', SellerStoreProfileView.as_view(), name='store_profile'),
    path('reviews/', SellerReviewsView.as_view(), name='reviews'),
    path('inventory/movements/', SellerInventoryMovementsView.as_view(), name='inventory_movements'),
    path('inventory-movements/', SellerInventoryMovementsView.as_view(), name='inventory_movements_alias'),
    path('withdrawals/', SellerEarningsWithdrawalsView.as_view(), name='withdrawals'),
    path('bank-details/', SellerEarningsWithdrawalsView.as_view(), name='bank_details'),
    path('statements/export/', SellerFinancialStatementExportView.as_view(), name='statements_export'),
    path('customers/', SellerCustomersCRMView.as_view(), name='customers_crm'),
    path('customers/export/', SellerCustomersExportView.as_view(), name='customers_export'),
    path('customers/import/', SellerCustomersImportView.as_view(), name='customers_import'),
    path('customers/import-template/', SellerCustomersImportTemplateView.as_view(), name='customers_import_template'),
    path('marketing/', SellerMarketingView.as_view(), name='marketing'),
]
