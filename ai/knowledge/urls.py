from django.urls import path
from . import views

urlpatterns = [
    path('tenants/', views.TenantsView.as_view()),
    path('roles/', views.RolesView.as_view()),
    path('query/', views.QueryView.as_view(), name='knowledge-query'),
    path('options/', views.OptionsView.as_view()),
    path('embeddings/', views.EmbeddingsView.as_view()),
    path('embeddings/<int:embedding_id>/', views.EmbeddingView.as_view()),
    path('embeddings/<int:embedding_id>/test/', views.EmbeddingTestView.as_view()),
    path('chunking/preview/', views.ChunkingPreviewView.as_view()),
    path('bases/', views.BasesView.as_view()),
    path('bases/<uuid:base_id>/', views.BaseView.as_view()),
    path('bases/<uuid:base_id>/documents/', views.DocumentsView.as_view()),
    path('documents/<uuid:document_id>/', views.DocumentView.as_view()),
    path('documents/<uuid:document_id>/versions/', views.VersionsView.as_view()),
    path('documents/<uuid:document_id>/rebuild/', views.DocumentRebuildView.as_view()),
    path('versions/<uuid:version_id>/', views.VersionView.as_view()),
    path('versions/<uuid:version_id>/status/', views.VersionStatusView.as_view()),
    path('versions/<uuid:version_id>/retry/', views.RetryView.as_view()),
    path('versions/<uuid:version_id>/publish/', views.PublishView.as_view()),
    path('search/', views.SearchView.as_view()),
    path('sources/<uuid:chunk_id>/', views.SourceView.as_view()),
    path('sources/<uuid:chunk_id>/download/', views.DownloadView.as_view()),
]
