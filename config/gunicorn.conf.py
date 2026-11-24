"""模型请求以网络等待为主；线程避免少量慢请求占满同步 Web worker。"""
import os


def positive(name, default, maximum):
    value = int(os.environ.get(name, default))
    if not 1 <= value <= maximum:
        raise ValueError(f'{name} must be between 1 and {maximum}')
    return value


bind = '0.0.0.0:8010'
worker_class = 'gthread'
workers = positive('WEB_WORKERS', 2, 32)
threads = positive('WEB_THREADS', 16, 128)
timeout = 330
graceful_timeout = 330
errorlog = '-'
