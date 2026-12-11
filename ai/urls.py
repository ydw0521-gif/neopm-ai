from django.urls import path, include

from . import views
from . import agent_views as agent
from .contracts import views as contracts
from .workflows import views as workflows

app_name = 'ai'
from .model_host_views import ModelHostsView

urlpatterns = [
    path('workflow/connections/', workflows.ConnectionsView.as_view(), name='business-connections'),
    path('workflow/connections/<int:pk>/', workflows.ConnectionView.as_view(), name='business-connection'),
    path('workflow/forms/', workflows.FormsView.as_view(), name='business-forms'),
    path('workflow/import/', workflows.ImportView.as_view(), name='business-import'),
    path('insights/', include('ai.insights.urls')),
    path('model-hosts/', ModelHostsView.as_view(), name='model-hosts'),
    path('knowledge/', include('ai.knowledge.urls')),
    path('agent/options/', agent.OptionsView.as_view(), name='agent-options'),
    path('agent/conversations/', agent.ConversationsView.as_view(), name='agent-conversations'),
    path('agent/conversations/<uuid:conversation_id>/', agent.ConversationView.as_view(), name='agent-conversation'),
    path('agent/conversations/<uuid:conversation_id>/messages/', agent.MessageView.as_view(), name='agent-messages'),
    path('contracts/fields/', contracts.FieldsView.as_view(), name='contract-fields'),
    path('', views.IndexView.as_view(), name='index'),
    path('configurations/', views.ConfigurationListView.as_view(), name='configurations'),
    path('configurations/<int:pk>/', views.ConfigurationDetailView.as_view(), name='configuration'),
    path('configurations/<int:pk>/test/', views.ConfigurationTestView.as_view(), name='configuration-test'),
    path('default-model/', views.DefaultModelView.as_view(), name='default-model'),
    path('scenarios/<slug:code>/', views.CustomScenarioView.as_view(), name='custom-scenario'),
    path('scenarios/', views.ScenarioListView.as_view(), name='scenarios'),
    path('tasks/', views.TaskListView.as_view(), name='tasks'),
    path('tasks/<uuid:task_id>/', views.TaskDetailView.as_view(), name='task'),
    path('tasks/<uuid:task_id>/confirm/', workflows.ConfirmationView.as_view(), name='scenario-confirm'),
    path('tasks/<uuid:task_id>/execution/', workflows.ExecutionView.as_view(), name='scenario-execution'),
    path('tasks/<uuid:task_id>/cancel/', views.TaskCancelView.as_view(), name='task-cancel'),
    path('tasks/<uuid:task_id>/retry/', views.TaskRetryView.as_view(), name='task-retry'),
    path('usage/', views.UsageView.as_view(), name='usage'),
]
