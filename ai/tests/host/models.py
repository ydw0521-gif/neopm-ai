"""Minimal host fixtures; never imported by production settings."""
from django.contrib.auth.models import AbstractUser
from django.db import models


class Tenant(models.Model):
    name = models.CharField(max_length=100)
    is_active = models.BooleanField(default=True)


class User(AbstractUser):
    tenant_id = models.ForeignKey(Tenant, null=True, on_delete=models.CASCADE)
    can_view = models.BooleanField(default=True)
    is_delete = models.BooleanField(default=False)
    is_locked = models.BooleanField(default=False)

    def get_access_track_projects(self):
        return TrackProject.objects.filter(tenant_id=self.tenant_id).values_list('pk', flat=True) if self.can_view else []


class BusinessRecord(models.Model):
    tenant_id = models.ForeignKey(Tenant, on_delete=models.CASCADE)
    name = models.CharField(max_length=100, default='')
    number = models.CharField(max_length=100, default='')
    is_delete = models.BooleanField(default=False)

    class Meta:
        abstract = True


class TrackProject(BusinessRecord):
    scope_content = models.TextField(default='')
    notes = models.TextField(default='')

    class Meta:
        db_table = 'track_project'


class TrackProjectProgressLog(BusinessRecord):
    track_project_id = models.ForeignKey(TrackProject, on_delete=models.CASCADE)
    create_time = models.DateTimeField(auto_now_add=True)
    application_date = models.DateTimeField(null=True)
    notes = models.TextField(default='')
    client_log = models.TextField(default='')
    market_log = models.TextField(default='')
    company_log = models.TextField(default='')
    status_log = models.TextField(default='')


class Contract(BusinessRecord):
    terms_content = models.TextField(default='')
    content = models.TextField(default='')
    breach_clause = models.TextField(default='')

    class Meta:
        db_table = 'contract'


class AttachmentIndexTransaction(BusinessRecord):
    object_id = models.PositiveBigIntegerField()
    object_type = models.CharField(max_length=50)
    file = models.FileField()
    file_name = models.CharField(max_length=200)
