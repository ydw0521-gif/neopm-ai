"""合同后端隔离测试，业务主从模型仅为替身，不加载原业务 core。"""
from .test_settings import *

INSTALLED_APPS = INSTALLED_APPS + ['contract_tests.host.apps.ContractFixtureConfig']
MIGRATION_MODULES = {'contract_fixture': None}
AI_CONTRACT_BACKEND = 'contract_tests.host.backend.FixtureBackend'
