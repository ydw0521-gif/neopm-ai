from django.urls import path
from .views import LogDetailView, LogListView, TenantListView
from .central import LogSystemsView, CentralLogView

urlpatterns = [path('logs/', LogListView.as_view()), path('logs/<uuid:pk>/', LogDetailView.as_view()),
               path('tenants/', TenantListView.as_view()), path('log-systems/', LogSystemsView.as_view()),
               path('central-logs/', CentralLogView.as_view())]
