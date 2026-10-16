import os
import logging
from django.core.wsgi import get_wsgi_application

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
application = get_wsgi_application()
from ops.events import log_context
with log_context(source='web'):
    logging.getLogger(f'neopm.{__name__}').info('Web 应用初始化完成')
