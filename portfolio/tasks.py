import logging
from datetime import timedelta

from celery import shared_task
from django.utils import timezone

from .analytics import FUNNEL_RETENTION_DAYS
from .models import FunnelEvent

logger = logging.getLogger(__name__)


@shared_task(name="portfolio.tasks.prune_old_funnel_events_task")
def prune_old_funnel_events_task(
    *,
    now=None,
    retention_days: int = FUNNEL_RETENTION_DAYS,
) -> int:
    """Delete FunnelEvent rows older than retention_days (default 180 days)."""
    current_time = now or timezone.now()
    cutoff = current_time - timedelta(days=retention_days)
    deleted_count, _ = FunnelEvent.objects.filter(created_at__lt=cutoff).delete()
    logger.info(
        "Pruned %d FunnelEvent record(s) older than %d days.",
        deleted_count,
        retention_days,
    )
    return deleted_count
