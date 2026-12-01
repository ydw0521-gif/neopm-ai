from django.contrib import admin
from django.urls import include, path
from accounts.auth_views import LoginView, RefreshView, change_password
from .views import health, profile

from accounts import integration_views as integration
from accounts.channel_views import ChatChannelsView, ChatChannelView

urlpatterns = [
    path('api/integration/channels/', ChatChannelsView.as_view()),
    path('api/integration/channels/<int:channel_id>/', ChatChannelView.as_view()),
    path('api/integration/token/', integration.TokenView.as_view()),
    path('api/integration/clients/', integration.ManageClientsView.as_view()),
    path('api/integration/clients/<uuid:client_id>/', integration.ClientView.as_view()),
    path('api/integration/clients/<uuid:client_id>/rotate/', integration.RotateView.as_view()),
    path('health/', health),
    path('admin/', admin.site.urls),
    path('api/auth/token/', LoginView.as_view()),
    path('api/auth/token/refresh/', RefreshView.as_view()),
    path('api/auth/me/', profile),
    path('api/auth/password/', change_password),
    path('api/ai/', include('ai.urls')),
    path('api/ops/', include('ops.urls')),
]
