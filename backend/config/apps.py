"""Project-level AppConfig overrides.

``DjangoCeleryBeatConfig`` pins ``default_auto_field`` for the
``django_celery_beat`` app to ``AutoField``.

Why: the project sets ``DEFAULT_AUTO_FIELD = BigAutoField``
(``config/settings/base.py``), but the pinned ``django-celery-beat`` 2.1.0
release ships migrations (0001-0014) whose ``id`` columns are
``AutoField``. Without this override Django's model state (BigAutoField)
diverges from the migration state (AutoField), so ``makemigrations``
wants to generate an ``AlterField`` migration *inside the installed
third-party package* — an environment-specific stray file that cannot be
reproduced from the lockfile (this caused the Phase 4.3 clean-install
failure). Pinning the app to ``AutoField`` makes model state match the
shipped migration history exactly; beat scheduler tables are tiny and an
``IntegerField`` primary key is entirely sufficient for them.
"""

from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class DjangoCeleryBeatConfig(AppConfig):
    """AppConfig for django-celery-beat with AutoField id columns."""

    name = "django_celery_beat"
    label = "django_celery_beat"
    verbose_name = _("Periodic Tasks")
    default_auto_field = "django.db.models.AutoField"
