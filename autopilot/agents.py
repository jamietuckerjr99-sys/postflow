"""The five agents that plan, write and publish posts.

- Video agent: finds new videos and picks good posting times.
- Photo agent: finds new pictures and picks good posting times.
- Shop agent: turns shop products into posts with the picture and link.
- Caption AI: writes the caption and hashtags with ChatGPT or Gemini.
- Scheduler and publisher: posts due items, or asks you to OK them first.
"""

from pathlib import Path

from . import ai, config, scheduler
from . import platforms as plat
from .store import now_iso

PHOTO_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".webm"}

DEFAULT_PLATFORMS = {
    "photo": ["instagram", "facebook", "pinterest"],
    "video": ["instagram", "facebook", "tiktok", "youtube"],
}


def default_platforms(media_type):
    return list(DEFAULT_PLATFORMS.get(media_type, ["instagram", "facebook"]))


def guess_media_type(media):
    suffix = Path(str(media).split("?")[0]).suffix.lower()
    return "video" if suffix in VIDEO_EXT else "photo"


def _limit(cfg):
    try:
        return max(1, int(float(cfg.get("max_posts_per_run") or 3)))
    except (TypeError, ValueError):
        return 3


def _media_key(media):
    return str(media or "").replace("\\", "/").strip().lower()


def _rel(path):
    path = Path(path).resolve()
    try:
        return path.relative_to(config.ROOT.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _title_from_name(stem):
    words = stem.replace("_", " ").replace("-", " ").split()
    return " ".join(word.capitalize() for word in words) or stem


def _done(store, name, message, changes=0):
    store.set_agent(name, message)
    return {"agent": name, "message": message, "changes": changes}


# Creating and captioning posts


def add_post(store, cfg, data):
    """Create a post from the dashboard or the command line.

    When no caption is given, the Caption AI writes one. When no time is given,
    the post gets the next best time slot. Returns the saved post.
    """
    media = str(data.get("media") or "").strip()
    if not media:
        raise ValueError("Add a picture or video first.")
    media_type = data.get("media_type") or guess_media_type(media)
    if media_type not in ("photo", "video"):
        raise ValueError("Media type must be photo or video.")
    wanted = data.get("platforms") or []
    platforms = [p for p in wanted if p in plat.PLATFORMS and media_type in plat.PLATFORMS[p]["media"]]
    if not platforms:
        platforms = default_platforms(media_type)
    caption = str(data.get("caption") or "").strip()
    scheduled_at = data.get("scheduled_at") or None
    post = store.add_post(
        {
            "title": str(data.get("title") or "").strip(),
            "description": str(data.get("description") or "").strip(),
            "caption": caption,
            "hashtags": data.get("hashtags") or [],
            "media": media,
            "media_type": media_type,
            "link": str(data.get("link") or "").strip(),
            "alt_text": str(data.get("alt_text") or "").strip(),
            "platforms": platforms,
            "scheduled_at": scheduled_at,
            "source": data.get("source") or "manual",
        }
    )
    if not caption or not post.get("scheduled_at") or not post.get("hashtags"):
        post = caption_post(store, cfg, post, rewrite=not caption)
    return post


def caption_post(store, cfg, post, rewrite=False, schedule=True):
    """Write a caption with AI when needed, and set a posting time when the post has none."""
    platforms = [
        p for p in post.get("platforms", []) if p in plat.PLATFORMS and post["media_type"] in plat.PLATFORMS[p]["media"]
    ]
    if not platforms:
        platforms = default_platforms(post["media_type"])
    max_chars = min(plat.PLATFORMS[p]["max_caption"] for p in platforms)
    tightest = min(platforms, key=lambda p: plat.PLATFORMS[p]["max_caption"])
    caption = (post.get("caption") or "").strip()
    hashtags = post.get("hashtags") or []
    if rewrite or not caption:
        result = ai.generate_caption(
            cfg,
            platform=plat.PLATFORMS[tightest]["label"],
            title=post.get("title", ""),
            description=post.get("description", ""),
            media_type=post["media_type"],
            max_chars=max_chars,
            link=post.get("link", ""),
        )
        caption = result["caption"]
        hashtags = result["hashtags"]
    scheduled_at = post.get("scheduled_at")
    if schedule and not scheduled_at:
        taken = [
            other["scheduled_at"]
            for other in store.list_posts()
            if other["id"] != post["id"]
            and other.get("scheduled_at")
            and other["status"] in ("scheduled", "needs_approval")
        ]
        scheduled_at = scheduler.next_slot(platforms, taken=taken).isoformat(timespec="seconds")
    status = "scheduled" if caption and scheduled_at else "draft"
    return store.update_post(
        post["id"],
        platforms=platforms,
        caption=caption,
        hashtags=hashtags,
        scheduled_at=scheduled_at,
        status=status,
    )


def share_product(store, cfg, product):
    """Make a post from one shop product and write its caption."""
    shared = set(store.get_state().get("shared_products", []))
    if product["id"] in shared:
        raise ValueError("This product already has a post.")
    if not product.get("image_url"):
        raise ValueError("This product has no picture to post.")
    post = store.add_post(
        {
            "title": product.get("title", ""),
            "description": product.get("description", ""),
            "media": product["image_url"],
            "media_type": "photo",
            "link": product.get("product_url", ""),
            "platforms": default_platforms("photo"),
            "source": product.get("source", "shop"),
        }
    )
    store.mark_shared(product["id"])
    return caption_post(store, cfg, post, rewrite=True)


def publish_post(store, post_id, cfg, force=False):
    """Try to post to every platform in the post and keep the result per platform."""
    post = store.get_post(post_id)
    if post is None:
        raise KeyError("Post not found.")
    if not force and (cfg.get("posting_mode") or "queue").lower() != "auto":
        return store.update_post(post_id, status="needs_approval")
    dry_run = str(cfg.get("dry_run") or "").strip().lower() in ("true", "1", "yes", "on")
    if dry_run:
        results = {}
        for platform in post.get("platforms", []):
            if platform not in plat.PLATFORMS:
                continue
            results[platform] = {"ok": True, "skipped": False, "detail": "Dry run (not actually posted).", "url": "", "at": now_iso()}
        return store.update_post(post_id, results=results, status="dry_run")
    results = {}
    previous = post.get("results") or {}
    retry_needed = False
    for platform in post.get("platforms", []):
        if platform not in plat.PLATFORMS:
            continue
        if (previous.get(platform) or {}).get("ok"):
            results[platform] = previous[platform]
            continue
        outcome = plat.post_to_platform(platform, post, cfg)
        outcome["at"] = now_iso()
        if outcome.get("ok"):
            store.clear_token_issue(platform)
        elif outcome.get("auth_error") or "Token refresh failed" in str(outcome.get("detail", "")):
            store.set_token_issue(platform, outcome["detail"])
        if not outcome.get("ok") and not outcome.get("skipped") and outcome.get("transient"):
            retry_needed = True
        results[platform] = outcome
    ok = sum(1 for r in results.values() if r.get("ok"))
    failed = sum(1 for r in results.values() if not r.get("ok") and not r.get("skipped"))
    retry_count = int(post.get("retry_count") or 0)
    retry_at = None
    if results and ok == len(results):
        status = "posted"
        retry_count = 0
    elif ok:
        status = "partial"
    elif retry_needed and retry_count < 5:
        retry_count += 1
        delay = min(60, 5 * (2 ** (retry_count - 1)))
        from datetime import datetime, timedelta
        retry_at = (datetime.now() + timedelta(minutes=delay)).isoformat(timespec="seconds")
        status = "scheduled"
    elif failed:
        status = "failed"
    else:
        status = "needs_manual"
    # Partial posts with a transient failure also wait before retrying.
    if status == "partial" and retry_needed and retry_count < 5 and retry_at is None:
        retry_count += 1
        delay = min(60, 5 * (2 ** (retry_count - 1)))
        from datetime import datetime, timedelta
        retry_at = (datetime.now() + timedelta(minutes=delay)).isoformat(timespec="seconds")
    return store.update_post(
        post_id,
        results=results,
        status=status,
        retry_at=retry_at,
        retry_count=retry_count,
    )


# The five agents


def video_agent(store, cfg):
    return _scan_folder(store, cfg, config.VIDEO_DIR, "video", "video", "video")


def photo_agent(store, cfg):
    return _scan_folder(store, cfg, config.PHOTO_DIR, "photo", "photo", "photo")


def _scan_folder(store, cfg, folder, ext_kind, media_type, agent_name):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    extensions = VIDEO_EXT if ext_kind == "video" else PHOTO_EXT
    limit = _limit(cfg)
    used = {_media_key(post.get("media")) for post in store.list_posts()}
    created = 0
    for path in sorted(folder.iterdir()):
        if created >= limit:
            break
        if not path.is_file() or path.suffix.lower() not in extensions:
            continue
        media = _rel(path)
        if _media_key(media) in used:
            continue
        store.add_post(
            {
                "title": _title_from_name(path.stem),
                "media": media,
                "media_type": media_type,
                "platforms": default_platforms(media_type),
                "source": f"{agent_name}_agent",
            }
        )
        used.add(_media_key(media))
        created += 1
    kind = "video(s)" if media_type == "video" else "picture(s)"
    if created:
        message = f"Found {created} new {kind} in {_rel(folder)} and made drafts."
    else:
        message = f"No new {kind} in {_rel(folder)}. Add files there or upload them in New post."
    return _done(store, agent_name, message, created)


def shop_agent(store, cfg):
    limit = _limit(cfg)
    created = 0
    no_image = 0
    shared = set(store.get_state().get("shared_products", []))
    products = store.list_products()
    for product in products:
        if created >= limit:
            break
        if product["id"] in shared:
            continue
        if not product.get("image_url"):
            no_image += 1
            continue
        try:
            share_product(store, cfg, product)
            created += 1
        except ValueError:
            continue
    if not products:
        message = "No products yet. Import your shop on the Shop tab."
    elif created:
        message = f"Made {created} post(s) from products."
    elif no_image:
        message = f"{no_image} product(s) have no picture, so they were skipped."
    else:
        message = "All products already have posts."
    return _done(store, "shop", message, created)


def caption_agent(store, cfg):
    count = 0
    for post in store.list_posts():
        if post["status"] not in ("draft", "ready"):
            continue
        caption_post(store, cfg, post)
        count += 1
    message = f"Wrote captions and set times for {count} post(s)." if count else "No drafts need captions."
    return _done(store, "caption_ai", message, count)


def publisher_agent(store, cfg):
    mode = (cfg.get("posting_mode") or "queue").strip().lower()
    now = now_iso()
    due = []
    for post in store.list_posts():
        if post["status"] not in ("scheduled", "partial", "failed"):
            continue
        when = post.get("retry_at") or post.get("scheduled_at")
        if not when or when > now:
            continue
        due.append(post["id"])
        if mode == "auto":
            publish_post(store, post["id"], cfg, force=True)
        else:
            store.update_post(post["id"], status="needs_approval")
    if not due:
        message = "Nothing is due right now."
    elif mode == "auto":
        message = f"Posted {len(due)} due item(s). Check the Queue for results."
    else:
        message = f"{len(due)} post(s) are due. Press Post now to send them."
    return _done(store, "publisher", message, len(due))


AGENTS = [
    {
        "name": "video",
        "label": "Video agent",
        "what": "Finds new videos, makes posts for Instagram, Facebook, TikTok and YouTube, and picks good times.",
        "run": video_agent,
    },
    {
        "name": "photo",
        "label": "Photo agent",
        "what": "Finds new pictures, makes posts for Instagram, Facebook and Pinterest, and picks good times.",
        "run": photo_agent,
    },
    {
        "name": "shop",
        "label": "Shop agent",
        "what": "Takes products from Shopify, Etsy and your dropshipping feed, and makes posts with the picture and link.",
        "run": shop_agent,
    },
    {
        "name": "caption_ai",
        "label": "Caption AI",
        "what": "Uses ChatGPT or Gemini to write the caption and hashtags, then sets the best time for each post.",
        "run": caption_agent,
    },
    {
        "name": "publisher",
        "label": "Scheduler and publisher",
        "what": "Posts due items in auto mode. In queue mode, it asks you to OK each post first.",
        "run": publisher_agent,
    },
]
AGENTS_BY_NAME = {agent["name"]: agent for agent in AGENTS}


def run_agent(store, cfg, name):
    """Run one agent by name. Errors become a message so other agents keep working."""
    agent = AGENTS_BY_NAME.get(name)
    if agent is None:
        raise ValueError("Unknown agent: " + str(name))
    try:
        return agent["run"](store, cfg)
    except Exception as error:  # noqa: BLE001 - one agent must not stop the others
        message = f"Error: {error}"
        store.set_agent(name, message)
        return {"agent": name, "message": message, "changes": 0}


def run_all(store, cfg):
    """Run all five agents in order: find media, share products, write captions, publish."""
    return [run_agent(store, cfg, agent["name"]) for agent in AGENTS]
