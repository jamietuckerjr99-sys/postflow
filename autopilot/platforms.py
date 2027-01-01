"""Platform definitions and posting connectors.

Every connector uses the official API and the keys from settings. A connector
returns a dict: {"ok", "skipped", "detail", "url"}.
"""

import json
import mimetypes
import time
from pathlib import Path
from urllib.parse import quote, urlsplit

from . import config, net

GRAPH = "https://graph.facebook.com/v21.0"
X_API = "https://api.x.com/2"
X_CHUNK_BYTES = 4 * 1024 * 1024
X_MAX_IMAGE_BYTES = 5 * 1024 * 1024

PLATFORMS = {
    "instagram": {
        "label": "Instagram",
        "media": ("photo", "video"),
        "max_caption": 2200,
        "requires": ["meta_access_token", "ig_user_id"],
    },
    "facebook": {
        "label": "Facebook Page",
        "media": ("photo", "video"),
        "max_caption": 5000,
        "requires": ["meta_access_token", "fb_page_id"],
    },
    "tiktok": {
        "label": "TikTok",
        "media": ("video",),
        "max_caption": 2200,
        "requires": ["tiktok_access_token"],
    },
    "youtube": {
        "label": "YouTube",
        "media": ("video",),
        "max_caption": 5000,
        "requires": ["youtube_access_token"],
    },
    "pinterest": {
        "label": "Pinterest",
        "media": ("photo",),
        "max_caption": 500,
        "requires": ["pinterest_access_token", "pinterest_board_id"],
    },
    "x": {
        "label": "X (Twitter)",
        "media": ("photo", "video"),
        "max_caption": 280,
        "requires": ["x_access_token"],
    },
}


class PostError(Exception):
    """A post cannot go to this platform. The message is shown to the user."""


def local_media(post):
    """Return the local file for the post media, or None when media is a web link."""
    media = (post.get("media") or "").strip()
    if not media:
        raise PostError("This post has no picture or video.")
    if media.startswith(("http://", "https://")):
        return None
    path = Path(media)
    if not path.is_absolute():
        path = config.ROOT / path
    if not path.is_file():
        raise PostError(f"The file {media} was not found.")
    return path


def public_media_url(post, cfg):
    """Return a public link for the media, or explain what is missing."""
    media = (post.get("media") or "").strip()
    if not media:
        raise PostError("This post has no picture or video.")
    if media.startswith(("http://", "https://")):
        return media
    base = str(cfg.get("public_media_base_url") or "").strip().rstrip("/")
    if not base:
        raise PostError(
            "This platform needs a public link to the file. Add a public media base URL in Settings, "
            "or use a web link for the picture or video instead of a local file."
        )
    path = Path(media)
    if path.is_absolute():
        try:
            path = path.resolve().relative_to(config.ROOT.resolve())
        except ValueError as error:
            raise PostError("Local files must be inside the project folder to get a public link.") from error
    return f"{base}/{quote(path.as_posix())}"


def full_text(post, max_chars, include_link=True):
    """Build the caption text with hashtags and link, cut to the platform limit."""
    caption = (post.get("caption") or "").strip()
    tags = " ".join("#" + str(tag).lstrip("#") for tag in post.get("hashtags", []) if str(tag).strip())
    link = (post.get("link") or "").strip() if include_link else ""
    tail_parts = [part for part in (tags, link) if part]
    tail = "\n".join(tail_parts)
    sep = "\n\n" if caption and tail else ""
    if len(caption) + len(sep) + len(tail) > max_chars:
        tail = link
        sep = "\n" if caption and tail else ""
    budget = max_chars - len(sep) - len(tail)
    if len(caption) > budget:
        caption = caption[: max(0, budget - 1)].rstrip() + "…"
    return caption + sep + tail


def _missing(cfg, platform):
    names = [config.label(key) for key in PLATFORMS[platform]["requires"] if not str(cfg.get(key, "")).strip()]
    if not names:
        return ""
    return "Not connected. Add " + ", ".join(names) + " in Settings."


def is_auth_error(error):
    """Say whether a failure looks like an expired or invalid token."""
    text = str(error)
    return " 401 " in (" " + text + " ") or " 403 " in (" " + text + " ") or "Unauthorized" in text or "Forbidden" in text


def _auth_error(error):
    return is_auth_error(error)



def post_to_platform(platform, post, cfg):
    """Post one item to one platform. Never raises for normal failures."""
    missing = _missing(cfg, platform)
    if missing:
        return {"ok": False, "skipped": True, "detail": missing, "url": "", "auth_error": False, "transient": False}
    refresh = REFRESH.get(platform)
    # Try to refresh the token first when refresh is set up.
    if refresh is not None:
        ok, detail = refresh(cfg)
        if not ok and "not set up" not in detail:
            return {"ok": False, "skipped": False, "detail": "Token refresh failed: " + detail, "url": ""}
    # Post, retrying once after a refresh if the server rejects the token.
    for attempt in range(2):
        try:
            url, detail = POSTERS[platform](post, cfg)
            return {"ok": True, "skipped": False, "detail": detail, "url": url, "auth_error": False, "transient": False}
        except PostError as error:
            return {"ok": False, "skipped": False, "detail": str(error), "url": ""}
        except net.NetworkError as error:
            if attempt == 0 and refresh is not None and _auth_error(error):
                ok, detail = refresh(cfg)
                if ok:
                    continue
                return {"ok": False, "skipped": False, "detail": "Token refresh failed: " + detail, "url": ""}
            detail = str(error)
            auth = _auth_error(error)
            if auth:
                if refresh is None:
                    detail = "Token expired or invalid. Get a new token in Settings."
                else:
                    detail = detail + " (token may be expired)"
            transient = getattr(error, "transient", False)
            return {"ok": False, "skipped": False, "detail": detail, "url": "", "auth_error": auth, "transient": transient}
    return {"ok": False, "skipped": False, "detail": "Post failed.", "url": ""}


def _instagram(post, cfg):
    token = str(cfg.get("meta_access_token", "")).strip()
    user = cfg["ig_user_id"].strip()
    media_url = public_media_url(post, cfg)
    caption = full_text(post, PLATFORMS["instagram"]["max_caption"])
    payload = {"access_token": token, "caption": caption}
    if post["media_type"] == "video":
        payload.update({"media_type": "REELS", "video_url": media_url})
    else:
        payload["image_url"] = media_url
    created = net.request_json("POST", f"{GRAPH}/{user}/media", form=payload)
    creation_id = created.get("id")
    if not creation_id:
        raise PostError("Instagram did not accept the media. Check the public link and try again.")
    if post["media_type"] == "video":
        _wait_for_instagram(creation_id, token)
    published = net.request_json(
        "POST", f"{GRAPH}/{user}/media_publish", form={"access_token": token, "creation_id": creation_id}
    )
    if not published.get("id"):
        raise PostError("Instagram did not publish the post. Make sure your account is a Business account.")
    return "", "Published to Instagram."


def _wait_for_instagram(creation_id, token):
    for _ in range(20):
        info = net.request_json("GET", f"{GRAPH}/{creation_id}?fields=status_code&access_token={quote(token)}")
        status = info.get("status_code")
        if status in ("FINISHED", "PUBLISHED"):
            return
        if status == "ERROR":
            raise PostError("Instagram could not process the video. Check the file format and size.")
        time.sleep(5)
    raise PostError("Instagram is still processing the video. Check Instagram in a few minutes.")


def _facebook(post, cfg):
    token = str(cfg.get("meta_access_token", "")).strip()
    page = cfg["fb_page_id"].strip()
    caption = full_text(post, PLATFORMS["facebook"]["max_caption"])
    path = local_media(post)
    if post["media_type"] == "video":
        endpoint, remote_key, field = f"{GRAPH}/{page}/videos", "file_url", "description"
    else:
        endpoint, remote_key, field = f"{GRAPH}/{page}/photos", "url", "message"
    if path is not None:
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        result = net.request_multipart(
            endpoint,
            fields={field: caption, "access_token": token},
            files={"source": (path.name, path.read_bytes(), content_type)},
        )
    else:
        result = net.request_json(
            "POST", endpoint, form={field: caption, remote_key: post["media"], "access_token": token}
        )
    post_id = result.get("post_id") or result.get("id") or ""
    return (f"https://www.facebook.com/{post_id}" if post_id else ""), "Published to your Facebook Page."


def _tiktok(post, cfg):
    token = str(cfg.get("tiktok_access_token", "")).strip()
    if post["media_type"] != "video":
        raise PostError("TikTok accepts videos only.")
    media_url = public_media_url(post, cfg)
    body = {
        "post_info": {
            "title": full_text(post, PLATFORMS["tiktok"]["max_caption"]),
            "privacy_level": (cfg.get("tiktok_privacy") or "PUBLIC_TO_EVERYONE").strip(),
            "disable_comment": False,
        },
        "source_info": {"source": "PULL_FROM_URL", "video_url": media_url},
    }
    result = net.request_json(
        "POST",
        "https://open.tiktokapis.com/v2/post/publish/video/init/",
        headers={"Authorization": f"Bearer {token}"},
        json_body=body,
    )
    error = result.get("error") or {}
    data = result.get("data") or {}
    if error.get("code") not in (None, "", "ok") or not data.get("publish_id"):
        raise PostError("TikTok did not accept the video: " + json.dumps(result)[:300])
    return "", "Sent to TikTok for publishing."


def _youtube(post, cfg):
    token = str(cfg.get("youtube_access_token", "")).strip()
    path = local_media(post)
    if path is None:
        raise PostError("YouTube upload needs the video file on this computer, not a web link.")
    video = path.read_bytes()
    title = (post.get("title") or (post.get("caption") or "New video").splitlines()[0]).strip()[:100] or "New video"
    snippet = {
        "title": title,
        "description": full_text(post, PLATFORMS["youtube"]["max_caption"]),
        "categoryId": "22",
    }
    tags = [str(tag).lstrip("#") for tag in post.get("hashtags", []) if str(tag).strip()][:15]
    if tags:
        snippet["tags"] = tags
    meta = {
        "snippet": snippet,
        "status": {
            "privacyStatus": (cfg.get("youtube_privacy") or "public").strip(),
            "selfDeclaredMadeForKids": False,
        },
    }
    init_url = "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status"
    auth = {"Authorization": f"Bearer {token}"}
    status, headers, raw = net.request_raw(
        "POST",
        init_url,
        headers={
            **auth,
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Type": "video/*",
            "X-Upload-Content-Length": str(len(video)),
        },
        body=json.dumps(meta).encode("utf-8"),
    )
    location = {str(k).lower(): v for k, v in headers.items()}.get("location")
    if status >= 300 or not location:
        raise PostError("YouTube did not start the upload: " + raw[:300].decode("utf-8", "replace"))
    status, headers, raw = net.request_raw(
        "PUT",
        location,
        headers={**auth, "Content-Type": "video/*", "Content-Length": str(len(video))},
        body=video,
        timeout=600,
    )
    if status >= 300:
        raise PostError("YouTube upload failed: " + raw[:300].decode("utf-8", "replace"))
    try:
        video_id = json.loads(raw.decode("utf-8")).get("id", "")
    except (ValueError, UnicodeDecodeError):
        video_id = ""
    return (f"https://youtu.be/{video_id}" if video_id else ""), "Uploaded to YouTube."


def _pinterest(post, cfg):
    token = cfg["pinterest_access_token"].strip()
    if post["media_type"] != "photo":
        raise PostError("Pinterest pins need a photo.")
    board = cfg["pinterest_board_id"].strip()
    body = {
        "board_id": board,
        "title": (post.get("title") or "New pin")[:100],
        "description": full_text(post, PLATFORMS["pinterest"]["max_caption"], include_link=False),
        "media_source": {"source_type": "image_url", "url": public_media_url(post, cfg)},
    }
    if (post.get("link") or "").strip():
        body["link"] = post["link"].strip()
    result = net.request_json(
        "POST",
        "https://api.pinterest.com/v5/pins",
        headers={"Authorization": f"Bearer {token}"},
        json_body=body,
    )
    pin_id = result.get("id", "")
    if not pin_id:
        raise PostError("Pinterest did not accept the pin: " + json.dumps(result)[:300])
    return f"https://www.pinterest.com/pin/{pin_id}/", "Published to Pinterest."


def _x_media_file(post, cfg):
    """Return (bytes, filename, content type) for the post media. Downloads web links first."""
    path = local_media(post)
    if path is not None:
        data = path.read_bytes()
        content_type = mimetypes.guess_type(path.name)[0] or _x_default_type(post)
        return data, path.name, content_type
    url = post["media"].strip()
    _, headers, data = net.request_raw("GET", url, timeout=300)
    lowered = {str(key).lower(): value for key, value in headers.items()}
    content_type = (lowered.get("content-type") or "").split(";")[0].strip().lower()
    if not content_type.startswith(("image/", "video/")):
        content_type = mimetypes.guess_type(urlsplit(url).path)[0] or _x_default_type(post)
    filename = Path(urlsplit(url).path).name or ("media.mp4" if post["media_type"] == "video" else "media.jpg")
    return data, filename, content_type


def _x_default_type(post):
    return "video/mp4" if post.get("media_type") == "video" else "image/jpeg"


def _x_upload_chunked(token, data, filename, content_type, category):
    """Upload a video or GIF in chunks. Returns the X media id when the file is ready."""
    headers = {"Authorization": f"Bearer {token}"}
    init = net.request_json(
        "POST",
        f"{X_API}/media/upload/initialize",
        headers=headers,
        json_body={"media_type": content_type, "total_bytes": len(data), "media_category": category},
    )
    media_id = str((init.get("data") or {}).get("id") or "")
    if not media_id:
        raise PostError("X did not start the media upload: " + json.dumps(init)[:300])
    for index, offset in enumerate(range(0, len(data), X_CHUNK_BYTES)):
        chunk = data[offset:offset + X_CHUNK_BYTES]
        net.request_multipart(
            f"{X_API}/media/upload/{media_id}/append",
            fields={"segment_index": str(index)},
            files={"media": (filename, chunk, content_type)},
            headers=headers,
            timeout=600,
        )
    finalize = net.request_json("POST", f"{X_API}/media/upload/{media_id}/finalize", headers=headers, timeout=120)
    info = (finalize.get("data") or {}).get("processing_info") or {}
    _x_wait_for_media(token, media_id, info)
    return media_id


def _x_wait_for_media(token, media_id, info):
    """Wait while X processes the video. Returns when the media is ready to use."""
    for _ in range(30):
        state = (info or {}).get("state")
        if state in (None, "", "succeeded"):
            return
        if state == "failed":
            raise PostError("X could not process the video. Check the file format and size, then try again.")
        try:
            wait = int(info.get("check_after_secs") or 1)
        except (TypeError, ValueError):
            wait = 1
        time.sleep(min(15, max(1, wait)))
        status = net.request_json(
            "GET",
            f"{X_API}/media/upload?command=STATUS&media_id={quote(media_id)}",
            headers={"Authorization": f"Bearer {token}"},
        )
        info = (status.get("data") or {}).get("processing_info") or {}
    raise PostError("X is still processing the video. Press Post now again in a few minutes.")


def _x(post, cfg):
    token = cfg["x_access_token"].strip()
    headers = {"Authorization": f"Bearer {token}"}
    body = {"text": full_text(post, PLATFORMS["x"]["max_caption"])}
    detail = "Posted the text to X."
    if post.get("media"):
        data, filename, content_type = _x_media_file(post, cfg)
        if not data:
            raise PostError("The media file is empty.")
        is_gif = content_type == "image/gif" or filename.lower().endswith(".gif")
        if post["media_type"] == "photo" and not is_gif:
            if len(data) > X_MAX_IMAGE_BYTES:
                raise PostError("X accepts pictures up to 5 MB. Make the picture smaller and try again.")
            uploaded = net.request_multipart(
                f"{X_API}/media/upload",
                fields={"media_category": "tweet_image"},
                files={"media": (filename, data, content_type)},
                headers=headers,
            )
            media_id = str((uploaded.get("data") or {}).get("id") or "")
            if not media_id:
                raise PostError("X did not accept the picture: " + json.dumps(uploaded)[:300])
        else:
            category = "tweet_gif" if is_gif and post["media_type"] == "photo" else "tweet_video"
            media_id = _x_upload_chunked(token, data, filename, content_type, category)
        body["media"] = {"media_ids": [media_id]}
        kind = "video" if post["media_type"] == "video" else ("GIF" if is_gif else "picture")
        detail = f"Posted to X with the {kind}."
    result = net.request_json("POST", f"{X_API}/tweets", headers=headers, json_body=body)
    tweet_id = (result.get("data") or {}).get("id", "")
    if not tweet_id:
        raise PostError("X did not publish the post: " + json.dumps(result)[:300])
    return f"https://x.com/i/web/status/{tweet_id}", detail


def test_meta(cfg):
    """Check the Meta token against the Facebook Graph API."""
    token = str(cfg.get("meta_access_token", "")).strip()
    if not token:
        return False, "No Meta access token saved yet."
    try:
        page = str(cfg.get("fb_page_id", "")).strip()
        if page:
            result = net.request_json("GET", f"{GRAPH}/{page}?fields=id,name&access_token={quote(token)}")
            name = result.get("name") or result.get("id") or page
            return True, f"Pass: Facebook Page '{name}' found."
        result = net.request_json("GET", f"{GRAPH}/me?fields=id,name&access_token={quote(token)}")
        name = result.get("name") or result.get("id") or "token"
        return True, f"Pass: Meta token works ({name})."
    except net.NetworkError as error:
        return False, "Fail: " + str(error)[:180]


def test_tiktok(cfg):
    """Check the TikTok access token with the user info endpoint."""
    token = str(cfg.get("tiktok_access_token", "")).strip()
    if not token:
        return False, "No TikTok access token saved yet."
    try:
        result = net.request_json(
            "GET",
            "https://open.tiktokapis.com/v2/user/info/?fields=open_id,display_name",
            headers={"Authorization": f"Bearer {token}"},
        )
        error = result.get("error") or {}
        if error.get("code") not in (None, "", "ok"):
            return False, "Fail: " + (error.get("message") or str(error))
        user = (result.get("data") or {}).get("user") or {}
        name = user.get("display_name") or user.get("open_id") or "account"
        return True, f"Pass: TikTok account '{name}' found."
    except net.NetworkError as error:
        return False, "Fail: " + str(error)[:180]


def test_youtube(cfg):
    """Check the YouTube access token with the channels endpoint."""
    token = str(cfg.get("youtube_access_token", "")).strip()
    if not token:
        return False, "No YouTube access token saved yet."
    try:
        result = net.request_json(
            "GET",
            "https://www.googleapis.com/youtube/v3/channels?part=snippet&mine=true",
            headers={"Authorization": f"Bearer {token}"},
        )
        items = result.get("items") or []
        if not items:
            return False, "Fail: no YouTube channel found for this token."
        name = (items[0].get("snippet") or {}).get("title") or items[0].get("id")
        return True, f"Pass: YouTube channel '{name}' found."
    except net.NetworkError as error:
        return False, "Fail: " + str(error)[:180]


def test_pinterest(cfg):
    """Check the Pinterest access token with the user account endpoint."""
    token = str(cfg.get("pinterest_access_token", "")).strip()
    if not token:
        return False, "No Pinterest access token saved yet."
    try:
        result = net.request_json(
            "GET",
            "https://api.pinterest.com/v5/user_account",
            headers={"Authorization": f"Bearer {token}"},
        )
        name = result.get("username") or result.get("id") or "account"
        return True, f"Pass: Pinterest account '{name}' found."
    except net.NetworkError as error:
        return False, "Fail: " + str(error)[:180]


def test_x(cfg):
    """Check the X access token with the users/me endpoint."""
    token = str(cfg.get("x_access_token", "")).strip()
    if not token:
        return False, "No X access token saved yet."
    try:
        result = net.request_json(
            "GET",
            "https://api.x.com/2/users/me",
            headers={"Authorization": f"Bearer {token}"},
        )
        data = result.get("data") or {}
        name = data.get("username") or data.get("id") or "account"
        return True, f"Pass: X account '{name}' found."
    except net.NetworkError as error:
        return False, "Fail: " + str(error)[:180]


def refresh_youtube(cfg):
    """Refresh the YouTube access token using the saved refresh token."""
    client_id = str(cfg.get("youtube_client_id", "")).strip()
    client_secret = str(cfg.get("youtube_client_secret", "")).strip()
    refresh_token = str(cfg.get("youtube_refresh_token", "")).strip()
    if not refresh_token or not client_id or not client_secret:
        return False, "YouTube token refresh is not set up (client ID/secret or refresh token missing)."
    if config.token_expiry(cfg, "youtube") and time.time() + 300 < config.token_expiry(cfg, "youtube"):
        return True, "YouTube token still valid."
    try:
        result = net.request_json(
            "POST",
            "https://oauth2.googleapis.com/token",
            form={
                "client_id": client_id,
                "client_secret": client_secret,
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
            },
        )
    except net.NetworkError as error:
        return False, "YouTube token refresh failed: " + str(error)[:180]
    new_token = result.get("access_token")
    if not new_token:
        return False, "YouTube token refresh failed: " + str(result)[:180]
    updates = {"youtube_access_token": new_token}
    expires_in = result.get("expires_in")
    if expires_in:
        updates["youtube_token_expires_at"] = str(int(time.time()) + int(expires_in))
    config.save_tokens(cfg, updates)
    return True, "YouTube access token refreshed."


REFRESH = {
    "youtube": refresh_youtube,
}


POSTERS = {
    "instagram": _instagram,
    "facebook": _facebook,
    "tiktok": _tiktok,
    "youtube": _youtube,
    "pinterest": _pinterest,
    "x": _x,
}
