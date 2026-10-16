import os

from django.conf import settings


def option(name, default=None):
    """读取 AI 配置，优先使用 Django settings，其次使用环境变量。"""
    return getattr(settings, 'AI_' + name, os.environ.get('AI_' + name, default))


def enabled():
    """判断部署环境是否已显式启用 AI 功能。"""
    return str(option('ENABLED', 'false')).lower() in ('true', '1', 'yes')


def integer(name, default):
    """将超时、数量和额度等配置统一转换为整数。"""
    return int(option(name, default))
