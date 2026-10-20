from django.db import models


class DockerLogSource(models.Model):
    id = models.CharField(primary_key=True, max_length=80)
    name = models.CharField(max_length=80)
    project = models.CharField(max_length=128, blank=True)
    services = models.JSONField(default=list)
    containers = models.JSONField(default=list)
    is_enabled = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.PositiveBigIntegerField()

    class Meta:
        db_table = 'ops_docker_log_source'
        ordering = ['name', 'id']

    def system(self):
        return {'id': self.pk, 'name': self.name, 'backend': 'docker', 'tenant_mode': 'independent',
                'project': self.project, 'services': self.services, 'containers': self.containers}


class FileLogSource(models.Model):
    id = models.CharField(primary_key=True, max_length=80)
    name = models.CharField(max_length=80)
    directory = models.CharField(max_length=1000)
    pattern = models.CharField(max_length=120, default='*.log')
    encoding = models.CharField(max_length=20, default='utf-8')
    timezone = models.CharField(max_length=80, default='Asia/Hong_Kong')
    service = models.CharField(max_length=80)
    is_enabled = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.PositiveBigIntegerField()

    class Meta:
        db_table = 'ops_file_log_source'
        ordering = ['name', 'id']

    def system(self):
        return {'id': self.pk, 'name': self.name, 'backend': 'file', 'tenant_mode': 'independent',
                'directory': self.directory, 'pattern': self.pattern, 'encoding': self.encoding,
                'timezone': self.timezone, 'service': self.service}
