from django.urls import path, include

from . import views
from . import agent_views as agent
from .contracts import views as contracts

app_name = 'ai'
from .model_host_views import ModelHostsView

urlpatterns = [
    path('model-hosts/', ModelHostsView.as_view(), name='model-hosts'),
    path('knowledge/', include('ai.knowledge.urls')),
    path('contracts/simulations/<int:record_id>/', contracts.SimulationRecordView.as_view(), name='contract-simulation-record'),
    path('agent/options/', agent.OptionsView.as_view(), name='agent-options'),
    path('agent/conversations/', agent.ConversationsView.as_view(), name='agent-conversations'),
    path('agent/conversations/<uuid:conversation_id>/', agent.ConversationView.as_view(), name='agent-conversation'),
    path('agent/conversations/<uuid:conversation_id>/messages/', agent.MessageView.as_view(), name='agent-messages'),
    path('agent/conversations/<uuid:conversation_id>/drafts/<uuid:draft_id>/', agent.DraftView.as_view(), name='agent-draft'),
    path('agent/conversations/<uuid:conversation_id>/drafts/<uuid:draft_id>/confirm/', agent.ConfirmView.as_view(), name='agent-confirm'),
    path('contracts/fields/', contracts.FieldsView.as_view(), name='contract-fields'),
    path('contracts/drafts/', contracts.DraftListView.as_view(), name='contract-drafts'),
    path('contracts/drafts/<uuid:draft_id>/', contracts.DraftDetailView.as_view(), name='contract-draft'),
    path('contracts/drafts/<uuid:draft_id>/confirm/', contracts.DraftConfirmView.as_view(), name='contract-confirm'),
    path('', views.IndexView.as_view(), name='index'),
    path('configurations/', views.ConfigurationListView.as_view(), name='configurations'),
    path('configurations/<int:pk>/', views.ConfigurationDetailView.as_view(), name='configuration'),
    path('configurations/<int:pk>/test/', views.ConfigurationTestView.as_view(), name='configuration-test'),
    path('scenarios/', views.ScenarioListView.as_view(), name='scenarios'),
    path('tasks/', views.TaskListView.as_view(), name='tasks'),
    path('tasks/<uuid:task_id>/', views.TaskDetailView.as_view(), name='task'),
    path('tasks/<uuid:task_id>/cancel/', views.TaskCancelView.as_view(), name='task-cancel'),
    path('tasks/<uuid:task_id>/retry/', views.TaskRetryView.as_view(), name='task-retry'),
    path('usage/', views.UsageView.as_view(), name='usage'),
]
