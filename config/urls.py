from django.contrib import admin
from django.urls import include, path
from accounts.auth_views import LoginView, RefreshView, change_password
from .views import health, profile
from .api_docs import docs_view, schema_view

from accounts import integration_views as integration
from accounts.channel_views import ChatChannelsView, ChatChannelView
from accounts import identity_views as identities

urlpatterns = [
    path('api/docs/', docs_view, name='api-docs'),
    path('api/schema/', schema_view, name='api-schema'),
    path('api/integration/identity-data-sources/', identities.IdentityDataSourcesView.as_view()),
    path('api/integration/identity-sources/', identities.SourcesView.as_view()),
    path('api/integration/identity-sources/<uuid:source_id>/', identities.SourceView.as_view()),
    path('api/integration/identity-sources/<uuid:source_id>/sync-tenants/', identities.SyncTenantsView.as_view()),
    path('api/integration/identity-sources/<uuid:source_id>/bindings/', identities.BindingsView.as_view()),
    path('api/integration/identity-sources/<uuid:source_id>/bindings/<int:binding_id>/', identities.BindingView.as_view()),
    path('api/integration/roles/', identities.RolesView.as_view()),
    path('api/integration/members/', identities.MembersView.as_view()),
    path('api/integration/roles/<int:role_id>/', identities.RoleView.as_view()),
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
