from django.urls import path

from .views import MasterDataAuditListView, SecurityAuditDetailView, SecurityAuditListView

app_name = "audit"

urlpatterns = [
    path("security/audit/", SecurityAuditListView.as_view(), name="list"),
    path("security/audit/<int:pk>/", SecurityAuditDetailView.as_view(), name="detail"),
    path("audit/master-data/", MasterDataAuditListView.as_view(), name="master-data-list"),
]
