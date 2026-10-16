from django.apps import AppConfig


class ContractFixtureConfig(AppConfig):
    name = 'contract_tests.host'
    label = 'contract_fixture'
    default_auto_field = 'django.db.models.BigAutoField'
