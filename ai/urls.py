from django.urls import path

from . import views

app_name = 'ai'
urlpatterns = [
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
