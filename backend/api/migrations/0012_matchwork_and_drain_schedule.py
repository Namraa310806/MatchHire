"""Phase 4.2: durable matching-work state + reconciliation schedule.

Adds ``MatchCorpusState`` (singleton job-corpus dirty/pass state) and
``CandidateMatchWork`` (per-candidate dirty rows), then registers the
``drain_match_work`` PeriodicTask on the django-celery-beat
DatabaseScheduler (already the project scheduler) so missed dispatches
are reconciled every 300 seconds.
"""

import django.db.models.deletion
from django.db import migrations, models


def create_drain_periodic_task(apps, schema_editor):
    IntervalSchedule = apps.get_model("django_celery_beat", "IntervalSchedule")
    PeriodicTask = apps.get_model("django_celery_beat", "PeriodicTask")

    schedule, _ = IntervalSchedule.objects.get_or_create(every=300, period="seconds")
    task_name = "match-work-drain-reconciliation"
    existing = PeriodicTask.objects.filter(name=task_name).first()
    if existing is None:
        PeriodicTask.objects.create(
            name=task_name,
            task="api.tasks.drain_match_work",
            interval=schedule,
            args="[]",
            enabled=True,
        )
    else:
        existing.task = "api.tasks.drain_match_work"
        existing.interval = schedule
        existing.enabled = True
        existing.save()


def remove_drain_periodic_task(apps, schema_editor):
    PeriodicTask = apps.get_model("django_celery_beat", "PeriodicTask")
    PeriodicTask.objects.filter(name="match-work-drain-reconciliation").delete()


class Migration(migrations.Migration):
    dependencies = [
        ("api", "0011_job_domain_keywords"),
        (
            "django_celery_beat",
            "0015_alter_clockedschedule_id_alter_crontabschedule_id_and_more",
        ),
    ]

    operations = [
        migrations.CreateModel(
            name="MatchCorpusState",
            fields=[
                (
                    "id",
                    models.BigAutoField(primary_key=True, serialize=False),
                ),
                ("generation", models.BigIntegerField(default=0)),
                ("drained_generation", models.BigIntegerField(default=0)),
                (
                    "pass_generation",
                    models.BigIntegerField(blank=True, null=True),
                ),
                ("cursor", models.BigIntegerField(default=0)),
                (
                    "claim_token",
                    models.CharField(blank=True, default="", max_length=64),
                ),
                (
                    "claim_expires_at",
                    models.DateTimeField(blank=True, null=True),
                ),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "verbose_name": "match corpus state",
                "verbose_name_plural": "match corpus states",
                "db_table": "match_corpus_state",
            },
        ),
        migrations.CreateModel(
            name="CandidateMatchWork",
            fields=[
                (
                    "id",
                    models.BigAutoField(primary_key=True, serialize=False),
                ),
                ("generation", models.BigIntegerField(default=0)),
                ("acked_generation", models.BigIntegerField(default=0)),
                (
                    "claimed_generation",
                    models.BigIntegerField(blank=True, null=True),
                ),
                (
                    "claim_token",
                    models.CharField(blank=True, default="", max_length=64),
                ),
                (
                    "claim_expires_at",
                    models.DateTimeField(blank=True, null=True),
                ),
                ("attempts", models.IntegerField(default=0)),
                ("last_error", models.TextField(blank=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "candidate",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        to="api.candidateprofile",
                    ),
                ),
            ],
            options={
                "verbose_name": "candidate match work",
                "verbose_name_plural": "candidate match work items",
                "db_table": "match_candidate_work",
            },
        ),
        migrations.RunPython(
            create_drain_periodic_task,
            remove_drain_periodic_task,
        ),
    ]
