"""PostgreSQL test settings with a uniquely named disposable database."""
from uuid import uuid4

from .base import *  # noqa: F401, F403

DATABASES["default"]["TEST"] = {"NAME": f"test_nsuit_{uuid4().hex}"}  # noqa: F405
