from django.contrib import admin
from django.urls import include, path
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView
from .views import health, profile

from accounts import integration_views as integration

urlpatterns = [
    path('api/integration/token/', integration.TokenView.as_view()),
    path('api/integration/clients/', integration.ManageClientsView.as_view()),
    path('api/integration/clients/<uuid:client_id>/', integration.ClientView.as_view()),
    path('api/integration/clients/<uuid:client_id>/rotate/', integration.RotateView.as_view()),
    path('health/', health),
    path('admin/', admin.site.urls),
    path('api/auth/token/', TokenObtainPairView.as_view()),
    path('api/auth/token/refresh/', TokenRefreshView.as_view()),
    path('api/auth/me/', profile),
    path('api/ai/', include('ai.urls')),
    path('api/ops/', include('ops.urls')),
]
