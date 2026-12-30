"""Celery periodic tasks for incremental Google Search Console & Business Profile syncs."""
from __future__ import annotations

import logging
from celery import shared_task

from apps.google_integrations.models import (
    BusinessProfileLocationMapping,
    GoogleOAuthConnection,
    SearchConsolePropertyMapping,
)
from apps.google_integrations.services.gbp_sync_service import sync_business_gbp
from apps.google_integrations.services.gsc_sync_service import sync_business_gsc
from apps.google_integrations.services.oauth_service import get_integration_config

logger = logging.getLogger(__name__)


@shared_task
def sync_all_active_gsc_mappings() -> dict:
    """Incrementally sync all active GSC mappings (consumes zero AI Answer Credits)."""
    cfg = get_integration_config()
    if not cfg.is_gsc_ready():
        return {"skipped": True, "reason": "gsc_not_ready"}
    synced = 0
    errors = 0
    for mapping in SearchConsolePropertyMapping.objects.select_related("business", "connection").filter(
        is_active=True,
        connection__status=GoogleOAuthConnection.STATUS_CONNECTED,
    ):
        try:
            sync_business_gsc(mapping.business)
            synced += 1
        except Exception as exc:
            errors += 1
            logger.warning("Scheduled GSC sync failed for business %s: %s", mapping.business_id, exc)
    return {"synced": synced, "errors": errors}


@shared_task
def sync_all_active_gbp_mappings() -> dict:
    """Incrementally sync all active GBP mappings (read-only; zero AI Answer Credits)."""
    cfg = get_integration_config()
    if not cfg.is_gbp_ready():
        return {"skipped": True, "reason": "gbp_not_ready"}
    synced = 0
    errors = 0
    for mapping in BusinessProfileLocationMapping.objects.select_related("business", "connection").filter(
        is_active=True,
        connection__status=GoogleOAuthConnection.STATUS_CONNECTED,
    ):
        try:
            sync_business_gbp(mapping.business)
            synced += 1
        except Exception as exc:
            errors += 1
            logger.warning("Scheduled GBP sync failed for business %s: %s", mapping.business_id, exc)
    return {"synced": synced, "errors": errors}
