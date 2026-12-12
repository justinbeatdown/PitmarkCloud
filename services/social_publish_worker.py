from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select

from services.control_center import SocialPost, utcnow
from services import persistent_store
from services.database import SessionLocal
from services.first_party_models import FirstPartyEvent
from services.social_daily_campaign import DailyCampaign
from services.meta_publish_service import facebook_configured, instagram_configured, publish_facebook_post, publish_instagram_post
from services.x_publish_service import configured as x_configured, publish_x_post
from services.social_asset_pool import choose_asset, mark_used, sync_shopify_images
from services.social_quality_gate import assess_automatic_post_quality
from services.social_pacing import facebook_publish_decision
from utils.config import settings

log = logging.getLogger(__name__)


def _scheduled_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        try:
            local_zone = ZoneInfo(settings.pitmark_timezone)
        except Exception:
            local_zone = timezone.utc
        dt = dt.replace(tzinfo=local_zone)
    return dt.astimezone(timezone.utc)


def _platform_ready(platform: str) -> bool:
    return facebook_configured() if platform == "facebook" else instagram_configured() if platform == "instagram" else x_configured() if platform == "x" else False


def _automatic_social_source(source: str | None) -> bool:
    raw = str(source or "")
    return (
        raw == "operator:growth-loop"
        or raw.startswith("dailycampaign:")
        or raw.startswith("firstparty:")
        or raw.startswith("intelligence:")
        or raw == "control_center:auto"
    )


def _automatic_article_share(db, post) -> bool:
    """Keep automatic article promotion in Metricool, not this publisher."""
    source, _, key = str(post.source or "").strip().partition(":")
    if source not in {"firstparty", "dailycampaign"}:
        return False

    if key.isdecimal():
        if source == "firstparty":
            event = db.get(FirstPartyEvent, int(key))
            if event is not None:
                return event.event_type == "blog_publish"
        else:
            campaign = db.get(DailyCampaign, int(key))
            if campaign is not None:
                return campaign.topic_type == "blog_publish"

    # Older rows can outlive their source record. Match only the known
    # first-party fallback promoting a Pitmark article, not arbitrary link copy.
    body = " ".join(str(post.body or "").casefold().split())
    return (
        source == "firstparty"
        and body.startswith("new on pitmark:")
        and "https://pitmarkracing.com/blogs/" in body
    )


def _asset_for(post: SocialPost) -> str | None:
    if (post.media_url or "").strip():
        return post.media_url.strip()
    asset = choose_asset(body=post.body, content_type=post.content_type, platform="instagram")
    if not asset:
        try:
            sync_shopify_images()
        except Exception:
            return None
        asset = choose_asset(body=post.body, content_type=post.content_type, platform="instagram")
    return asset["url"] if asset else None


_RECOVERY_STATE_KEY = "social_quality_gate_missing_title_recovery_v1"


def _recover_missing_title_regression(db, now: datetime) -> int:
    """Requeue only the freshest posts stranded by the missing-title regression.

    This runs once across deployments via RuntimeState, recovers at most one
    Facebook and one X post, and still requires the repaired quality gate to pass.
    """
    try:
        if persistent_store.get_runtime_state(_RECOVERY_STATE_KEY):
            return 0
    except Exception:
        # Recovery is best-effort; publishing must keep running if state lookup fails.
        return 0

    recovered = 0
    for platform in ("facebook", "x"):
        max_age_minutes = (
            max(15, int(settings.x_realtime_max_age_minutes))
            if platform == "x"
            else max(30, int(float(settings.social_realtime_max_age_hours) * 60))
        )
        cutoff = now - timedelta(minutes=max_age_minutes)
        rows = list(
            db.scalars(
                select(SocialPost)
                .where(
                    SocialPost.status == "pending",
                    SocialPost.platform == platform,
                    SocialPost.source.like("intelligence:%"),
                    SocialPost.risk == "needs_review",
                    SocialPost.created_at >= cutoff,
                )
                .order_by(SocialPost.id.desc())
                .limit(10)
            ).all()
        )
        for post in rows:
            if str(post.title or "").strip():
                continue
            quality = assess_automatic_post_quality(
                platform=platform,
                title=post.title,
                body=post.body,
                source=post.source,
                media_url=post.media_url,
            )
            if not quality["ok"]:
                continue
            post.status = "scheduled"
            post.risk = "low"
            post.scheduled_for = (now + timedelta(minutes=2)).isoformat()
            post.updated_at = utcnow()
            recovered += 1
            log.warning(
                "Recovered social post %s from missing-title quality-gate regression",
                post.id,
            )
            break

    if recovered:
        db.commit()
    try:
        persistent_store.set_runtime_state(_RECOVERY_STATE_KEY, now.isoformat())
    except Exception:
        log.exception("Could not persist social quality-gate recovery marker")
    return recovered


def archive_stale_pending_posts(db, now: datetime) -> int:
    """Keep the approval queue current without deleting evidence or publishing drafts.

    Automatic discovery and campaigns expire after 72 hours pending; manually
    created drafts receive 30 days. Scheduled/published/approved posts are not
    affected, and the original record remains in the database as archived.
    """
    auto_cutoff = now - timedelta(hours=72)
    manual_cutoff = now - timedelta(days=30)
    rows = list(db.scalars(
        select(SocialPost)
        .where(SocialPost.status == "pending")
        .order_by(SocialPost.id.asc())
        .limit(1000)
    ).all())
    archived = 0
    for post in rows:
        created = post.created_at
        if not created:
            continue
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        cutoff = auto_cutoff if _automatic_social_source(post.source) else manual_cutoff
        if created.astimezone(timezone.utc) >= cutoff:
            continue
        post.status = "archived"
        post.scheduled_for = None
        post.updated_at = utcnow()
        archived += 1
        log.info("Archived stale pending social post %s source=%s", post.id, post.source)
    if archived:
        db.commit()
        log.warning("Archived %s stale pending social posts", archived)
    return archived


def publish_due_posts() -> int:
    now = datetime.now(timezone.utc)
    published = 0
    with SessionLocal() as db:
        archive_stale_pending_posts(db, now)
        _recover_missing_title_regression(db, now)
        rows = list(db.scalars(select(SocialPost).where(SocialPost.status == "scheduled", SocialPost.platform.in_(["facebook", "instagram", "x"])).order_by(SocialPost.id.asc())).all())
        for post in rows:
            if _automatic_article_share(db, post):
                post.status = "pending"
                post.risk = "needs_review"
                post.scheduled_for = None
                post.updated_at = utcnow()
                db.commit()
                log.info("AUTOMATIC_ARTICLE_SHARE_HELD post=%s platform=%s source=%s", post.id, post.platform, post.source)
                continue

            if not settings.social_operator_enabled and _automatic_social_source(post.source):
                log.info("Skipping automatic social post %s because Social Operations is disabled", post.id)
                continue

            platform = (post.platform or "").strip().lower()
            if not _platform_ready(platform):
                continue
            due = _scheduled_time(post.scheduled_for)
            if due is None or due > now:
                continue

            # Catalog imports are inventory operations, not approved campaigns.
            # Quarantine the known bulk template even if it was already scheduled.
            body = " ".join(str(post.body or "").lower().split())
            if (
                str(post.source or "").startswith("firstparty:")
                and "new drop from pitmark racing co." in body
                and "is live now" in body
                and "/products/" in body
            ):
                post.status = "pending"
                post.risk = "needs_review"
                post.scheduled_for = None
                post.updated_at = utcnow()
                db.commit()
                log.warning("CATALOG_AUTO_PUBLISH_BLOCKED post=%s platform=%s source=%s", post.id, platform, post.source)
                continue

            # Enforce actual Instagram publishes, not just planned slot spacing.
            if platform == "instagram":
                try:
                    zone = ZoneInfo(settings.pitmark_timezone)
                except Exception:
                    zone = ZoneInfo("America/New_York")
                local_now = now.astimezone(zone)
                if _automatic_social_source(post.source) and not 8 <= local_now.hour < 22:
                    continue
                times = []
                for previous in db.scalars(select(SocialPost).where(
                    SocialPost.platform == "instagram",
                    SocialPost.status == "published",
                )).all():
                    when = previous.updated_at or previous.created_at
                    if when:
                        if when.tzinfo is None:
                            when = when.replace(tzinfo=timezone.utc)
                        times.append(when.astimezone(timezone.utc))
                if (
                    sum(t.astimezone(zone).date() == local_now.date() for t in times) >= 3
                    or (times and (now - max(times)).total_seconds() < 7200)
                ):
                    log.warning("INSTAGRAM_PACING_BLOCKED post=%s source=%s", post.id, post.source)
                    continue

            quality = assess_automatic_post_quality(
                platform=platform,
                title=post.title,
                body=post.body,
                source=post.source,
                media_url=post.media_url,
            )
            if not quality["ok"]:
                post.status = "pending"
                post.risk = "needs_review"
                post.scheduled_for = None
                post.updated_at = utcnow()
                db.commit()
                log.error(
                    "QUALITY_GATE_BLOCKED social post %s source=%s platform=%s reasons=%s",
                    post.id,
                    post.source,
                    platform,
                    "; ".join(quality["reasons"]),
                )
                continue

            # Daily Campaign Instagram rows represent a six-slide carousel package.
            # The existing Meta publisher only supports one image, so never collapse
            # the campaign into a misleading single-image post. Social Operations
            # keeps the carousel ready for manual publishing until a real carousel
            # publishing path is added.
            if platform == "instagram" and str(post.source or "").startswith("dailycampaign:"):
                log.info("Keeping Daily Campaign Instagram carousel %s ready for manual publishing", post.id)
                continue

            if (post.source or "").startswith("intelligence:"):
                try:
                    from services.control_center import OpportunitySourceMeta
                    opportunity_id = int((post.source or "").split(":", 1)[1])
                    meta = db.scalar(select(OpportunitySourceMeta).where(OpportunitySourceMeta.opportunity_id == opportunity_id))
                    if meta and meta.published_at:
                        published_at = meta.published_at if meta.published_at.tzinfo else meta.published_at.replace(tzinfo=timezone.utc)
                        age_hours = (now - published_at.astimezone(timezone.utc)).total_seconds() / 3600
                        max_age = (settings.x_realtime_max_age_minutes / 60.0) if platform == "x" else settings.social_realtime_max_age_hours
                        if age_hours > max_age:
                            log.warning("Skipping expired reactive social post %s (%.1fh old)", post.id, age_hours)
                            post.status = "archived"
                            post.updated_at = utcnow()
                            db.commit()
                            continue
                except (ValueError, TypeError):
                    pass
            if platform == "facebook":
                allowed, reason = facebook_publish_decision(db, post, now)
                if not allowed:
                    log.warning("FACEBOOK_PACING_BLOCKED post=%s source=%s reason=%s", post.id, post.source, reason)
                    continue
            try:
                if platform == "facebook":
                    publish_facebook_post(post.body)
                elif platform == "x":
                    publish_x_post(post.body)
                else:
                    media_url = _asset_for(post)
                    if not media_url:
                        log.error("Scheduled Instagram post %s has no usable image", post.id)
                        continue
                    post.media_url = media_url
                    result = publish_instagram_post(caption=post.body, image_url=media_url)
                    post.media_url = str(result.get("media_url") or media_url)
                    mark_used(media_url)
            except Exception as exc:
                if platform == "x" and ("credits depleted" in str(exc).lower() or "402" in str(exc)):
                    # Return the row to approved/manual-ready instead of retrying every minute.
                    # x_publish_service still owns the provider-level credit cooldown; this
                    # prevents the scheduler from repeatedly revisiting the same depleted row.
                    post.status = "approved"
                    post.scheduled_for = None
                    post.updated_at = utcnow()
                    db.commit()
                    log.warning(
                        "Paused X post %s because API credits are depleted; returned it to approved for a later reschedule",
                        post.id,
                    )
                    continue
                log.exception("Scheduled %s publish failed for post %s", platform, post.id)
                continue
            post.status = "published"
            post.updated_at = utcnow()
            db.commit()
            published += 1
    return published


async def social_publish_worker_loop() -> None:
    while True:
        try:
            # Publishing can make several blocking HTTP calls (Meta media creation,
            # container polling, Shopify asset sync). Keep that work off the ASGI
            # event loop so a slow provider cannot freeze every Pitmark Cloud route.
            await asyncio.to_thread(publish_due_posts)
        except Exception:
            log.exception("Social publishing worker iteration failed")
        await asyncio.sleep(60)
