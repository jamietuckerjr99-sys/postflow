"""Settings for PostFlow.

Values come from config.json in the project folder. Environment variables with
the same name in upper case override the file. Key values never leave the
machine: the dashboard shows them as ********.
"""

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = Path(os.environ.get("POSTFLOW_CONFIG") or ROOT / "config.json")
DATA_DIR = Path(os.environ.get("POSTFLOW_DATA_DIR") or ROOT / "data")
MEDIA_DIR = Path(os.environ.get("POSTFLOW_MEDIA_DIR") or ROOT / "media")
PHOTO_DIR = MEDIA_DIR / "photos"
VIDEO_DIR = MEDIA_DIR / "videos"

MASK = "********"

FIELDS = {
    # Posting
    "posting_mode": {"default": "queue", "label": "Posting mode (queue or auto)"},
    "public_media_base_url": {"default": "", "label": "Public media base URL"},
    "worker_interval_minutes": {"default": "5", "label": "Background check interval in minutes"},
    "password": {"default": "", "label": "Dashboard password (leave empty to disable)", "secret": True},
    "max_posts_per_run": {"default": "3", "label": "Max new posts per agent run"},
    "dry_run": {"default": "false", "label": "Dry run (simulate posts, do not send)"},
    # AI captions
    "ai_provider": {"default": "auto", "label": "AI provider (auto, openai or gemini)"},
    "openai_api_key": {"default": "", "label": "OpenAI API key", "secret": True},
    "openai_model": {"default": "gpt-4o-mini", "label": "OpenAI model"},
    "gemini_api_key": {"default": "", "label": "Gemini API key", "secret": True},
    "gemini_model": {"default": "gemini-2.0-flash", "label": "Gemini model"},
    # Instagram and Facebook
    "ig_user_id": {"default": "", "label": "Instagram user ID"},
    "fb_page_id": {"default": "", "label": "Facebook Page ID"},
    "meta_access_token": {"default": "", "label": "Meta access token", "secret": True},
    # TikTok
    "tiktok_access_token": {"default": "", "label": "TikTok access token", "secret": True},
    "tiktok_privacy": {"default": "PUBLIC_TO_EVERYONE", "label": "TikTok privacy (PUBLIC_TO_EVERYONE or SELF_ONLY)"},
    # YouTube
    "youtube_access_token": {"default": "", "label": "YouTube access token", "secret": True},
    "youtube_privacy": {"default": "public", "label": "YouTube privacy (public, unlisted or private)"},
    "youtube_client_id": {"default": "", "label": "YouTube client ID (for token refresh)"},
    "youtube_client_secret": {"default": "", "label": "YouTube client secret (for token refresh)", "secret": True},
    "youtube_refresh_token": {"default": "", "label": "YouTube refresh token", "secret": True},
    "youtube_token_expires_at": {"default": "", "label": "YouTube token expires at (epoch, auto)"},
    # Pinterest
    "pinterest_access_token": {"default": "", "label": "Pinterest access token", "secret": True},
    "pinterest_board_id": {"default": "", "label": "Pinterest board ID"},
    # X
    "x_access_token": {"default": "", "label": "X access token", "secret": True},
    # Shopify
    "shopify_store": {"default": "", "label": "Shopify store name"},
    "shopify_access_token": {"default": "", "label": "Shopify Admin API access token", "secret": True},
    # Etsy
    "etsy_api_key": {"default": "", "label": "Etsy API key (keystring:shared_secret)", "secret": True},
    "etsy_access_token": {"default": "", "label": "Etsy access token", "secret": True},
    "etsy_refresh_token": {"default": "", "label": "Etsy refresh token", "secret": True},
    "etsy_token_expires_at": {"default": "", "label": "Etsy token expires at (epoch, auto)"},
    "etsy_shop_id": {"default": "", "label": "Etsy shop ID"},
}

for _key, _field in FIELDS.items():
    _field.setdefault("env", _key.upper())
    _field.setdefault("secret", False)


def label(key):
    """Return a human name for a settings key."""
    return FIELDS.get(key, {}).get("label", key.replace("_", " "))


def load():
    """Return all settings as strings, file values first, then environment values."""
    values = {key: str(field["default"]) for key, field in FIELDS.items()}
    if CONFIG_PATH.exists():
        try:
            file_data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            file_data = {}
        if isinstance(file_data, dict):
            for key in FIELDS:
                if file_data.get(key) is not None:
                    values[key] = str(file_data[key])
    for key, field in FIELDS.items():
        env_value = os.environ.get(field["env"])
        if env_value:
            values[key] = env_value
    return values


def save(updates):
    """Save changed settings to config.json and return the new settings."""
    current = {}
    if CONFIG_PATH.exists():
        try:
            loaded = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                current = loaded
        except (OSError, ValueError):
            current = {}
    for key, value in updates.items():
        if key not in FIELDS or value is None:
            continue
        if FIELDS[key]["secret"] and value == MASK:
            continue
        current[key] = str(value).strip()
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(current, indent=2), encoding="utf-8")
    try:
        os.chmod(CONFIG_PATH, 0o600)
    except OSError:
        pass
    return load()


def public_view(cfg):
    """Return settings that are safe to show in the browser."""
    view = {}
    env_keys = []
    for key, field in FIELDS.items():
        if os.environ.get(field["env"]):
            env_keys.append(key)
        value = cfg.get(key, "")
        view[key] = MASK if field["secret"] and value else value
    view["_env"] = env_keys
    return view


def token_expiry(cfg, prefix):
    """Return the stored expiry time (epoch seconds) for a platform token, or 0 if unknown."""
    try:
        return int(str(cfg.get(prefix + "_token_expires_at", "") or "0").strip() or 0)
    except (TypeError, ValueError):
        return 0


def save_tokens(cfg, updates):
    """Save refreshed token values to config.json and update cfg in place."""
    save(updates)
    for key, value in updates.items():
        cfg[key] = str(value)

