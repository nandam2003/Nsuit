from django.apps import AppConfig


class NsuiteCorConfig(AppConfig):
    name = "nsuite_core"
    verbose_name = "NSuite Core"

    def ready(self):
        from . import schema  # noqa: F401
