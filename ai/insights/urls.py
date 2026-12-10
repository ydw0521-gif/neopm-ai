from django.urls import path
from . import views
from . import dashboards

urlpatterns=[
    path('dashboards/',dashboards.BoardsView.as_view()),
    path('dashboards/<uuid:pk>/',dashboards.BoardView.as_view()),
    path('dashboards/<uuid:pk>/export/',dashboards.BoardExportView.as_view()),
    path('dashboards/<uuid:pk>/cards/',dashboards.CardsView.as_view()),
    path('dashboards/<uuid:pk>/order/',dashboards.OrderView.as_view()),
    path('dashboard-cards/<uuid:pk>/',dashboards.CardView.as_view()),
    path('dashboard-cards/<uuid:pk>/refresh/',dashboards.RefreshView.as_view()),
    path('options/',views.OptionsView.as_view()),
    path('sources/probe/',views.ProbeView.as_view()),
    path('sources/',views.SourcesView.as_view()),
    path('sources/<int:pk>/',views.SourceView.as_view()),
    path('sources/<int:pk>/sql/',views.SQLView.as_view()),
    path('sources/<int:pk>/sync/',views.SyncView.as_view()),
    path('sources/<int:pk>/tables/',views.TableCatalogView.as_view()),
    path('sources/<int:pk>/metadata/',views.MetadataView.as_view()),
    path('conversations/',views.ConversationsView.as_view()),
    path('conversations/<uuid:pk>/',views.ConversationView.as_view()),
    path('conversations/<uuid:pk>/questions/',views.QuestionsView.as_view()),
]
