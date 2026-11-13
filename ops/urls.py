from .source_views import SourceListView, SourceDetailView, SourceProbeView, DockerContainersView
from django.urls import path
from .views import LogDetailView, LogListView, TenantListView
from .central import LogSystemsView, CentralLogView
from .log_assistant import LogAssistantView
from .alert_views import (AcknowledgeView, AlertListView, CheckRulesView, MonitoringSummaryView, RuleDetailView, RuleListView)

urlpatterns = [path('log-assistant/', LogAssistantView.as_view()),
               path('docker-containers/', DockerContainersView.as_view()),
               path('log-sources/', SourceListView.as_view()),
               path('log-sources/<str:pk>/', SourceDetailView.as_view()),
               path('log-sources/<str:pk>/probe/', SourceProbeView.as_view()),
               path('monitoring/', MonitoringSummaryView.as_view()), path('monitoring/check/', CheckRulesView.as_view()),
               path('alert-rules/', RuleListView.as_view()), path('alert-rules/<int:pk>/', RuleDetailView.as_view()),
               path('alerts/', AlertListView.as_view()), path('alerts/<uuid:pk>/acknowledge/', AcknowledgeView.as_view()),
               path('logs/', LogListView.as_view()), path('logs/<uuid:pk>/', LogDetailView.as_view()),
               path('tenants/', TenantListView.as_view()), path('log-systems/', LogSystemsView.as_view()),
               path('central-logs/', CentralLogView.as_view())]
