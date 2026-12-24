import logging
from celery import Celery
from celery.signals import after_setup_logger

from app.core.config import settings
from app.core.telemetry import configure_logging


@after_setup_logger.connect
def _configure_celery_app_logger(logger=None, **kwargs) -> None:
    configure_logging(logging.INFO)


celery_app = Celery(
    "resume_triage",
    broker=settings.redis_url,
    backend=settings.celery_result_backend,
    include=["app.tasks.resume_tasks", "app.tasks.experience_tasks"],
)
celery_app.conf.update(
    accept_content=["json"],
    task_serializer="json",
    result_serializer="json",
    task_track_started=True,
    broker_connection_retry_on_startup=True,
    broker_connection_retry=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_time_limit=settings.resume_processing_timeout,
    task_soft_time_limit=max(1, settings.resume_processing_timeout - 15),
    result_expires=3600,
)
