from django.urls import path
from . import views

urlpatterns=[
    path('options/',views.OptionsView.as_view()),
    path('sources/probe/',views.ProbeView.as_view()),
    path('sources/',views.SourcesView.as_view()),
    path('sources/<int:pk>/',views.SourceView.as_view()),
    path('sources/<int:pk>/sync/',views.SyncView.as_view()),
    path('sources/<int:pk>/metadata/',views.MetadataView.as_view()),
    path('conversations/',views.ConversationsView.as_view()),
    path('conversations/<uuid:pk>/',views.ConversationView.as_view()),
    path('conversations/<uuid:pk>/questions/',views.QuestionsView.as_view()),
]
