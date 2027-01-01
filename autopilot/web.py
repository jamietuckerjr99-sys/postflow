"""Local web dashboard for PostFlow. Uses only the standard library.

Run `python main.py web` and open the address it prints. The server listens on
127.0.0.1 only, so other computers cannot reach it.
"""

import base64
import binascii
import json
import mimetypes
import os
import re
import threading
import time
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import agents, ai, config, shops
from . import platforms as plat
from .store import Store, now_iso

DASHBOARD = Path(__file__).with_name("dashboard.html")
MAX_UPLOAD_BYTES = 60 * 1024 * 1024
FEED_EXT = {".csv", ".json", ".tsv", ".txt"}


class App:
    def __init__(self, store=None):
        self.store = store or Store()


def snapshot(app):
    """Return everything the dashboard needs as plain JSON data."""
    cfg = config.load()
    products = app.store.list_products()
    state = app.store.get_state()
    platform_info = {}
    for name, spec in plat.PLATFORMS.items():
        missing = [config.label(key) for key in spec["requires"] if not str(cfg.get(key, "")).strip()]
        platform_info[name] = {
            "label": spec["label"],
            "media": list(spec["media"]),
            "max_caption": spec["max_caption"],
            "connected": not missing,
            "missing": missing,
        }
    return {
        "posts": app.store.list_posts(),
        "products": products,
        "shared_products": state.get("shared_products", []),
        "agents": [
            {
                "name": agent["name"],
                "label": agent["label"],
                "what": agent["what"],
                "last": state.get("agents", {}).get(agent["name"]),
            }
            for agent in agents.AGENTS
        ],
        "platforms": platform_info,
        "settings": config.public_view(cfg),
        "ai": {"provider": ai.active_provider(cfg)},
        "mode": (cfg.get("posting_mode") or "queue").strip().lower(),
        "token_issues": state.get("token_issues", {}) or {},
        "now": now_iso(),
    }


def _parse_when(value):
    """Accept 'YYYY-MM-DDTHH:MM' from a form or a full ISO time."""
    if not value:
        return None
    text = str(value).strip().replace(" ", "T")
    try:
        return datetime.fromisoformat(text).isoformat(timespec="seconds")
    except ValueError as error:
        raise ValueError("Use a date and time like 2026-01-05T18:30.") from error


def _save_upload(data):
    """Save a base64 upload into media/ or data/feeds. Returns the path from the project root."""
    filename = str(data.get("filename") or "").strip()
    payload = str(data.get("data") or "")
    if not filename or not payload:
        raise ValueError("No file was sent.")
    name = re.sub(r"[^A-Za-z0-9._-]", "_", Path(filename).name).lstrip(".") or "upload"
    if "," in payload and payload.lstrip().startswith("data:"):
        payload = payload.split(",", 1)[1]
    try:
        content = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError) as error:
        raise ValueError("The file data is damaged. Try again.") from error
    if len(content) > MAX_UPLOAD_BYTES:
        raise ValueError("The file is larger than 60 MB.")
    suffix = Path(name).suffix.lower()
    if suffix in agents.VIDEO_EXT:
        target_dir = config.VIDEO_DIR
    elif suffix in agents.PHOTO_EXT:
        target_dir = config.PHOTO_DIR
    elif suffix in FEED_EXT:
        target_dir = config.DATA_DIR / "feeds"
    else:
        raise ValueError("Use a picture, a video, or a CSV/JSON feed file.")
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / name
    counter = 1
    while target.exists():
        target = target_dir / f"{Path(name).stem}-{counter}{suffix}"
        counter += 1
    target.write_bytes(content)
    return {"path": agents._rel(target), "name": target.name}


class Handler(BaseHTTPRequestHandler):
    app = None

    def log_message(self, fmt, *args):
        pass

    def _password(self):
        # Environment wins so hosting platforms can set it without config.json.
        env = os.environ.get("POSTFLOW_PASSWORD", "").strip()
        if env:
            return env
        try:
            return str((config.load() or {}).get("password") or "").strip()
        except Exception:  # noqa: BLE001
            return ""

    def _authorized(self):
        expected = self._password()
        if not expected:
            return True
        header = self.headers.get("Authorization", "")
        if not header.startswith("Basic "):
            return False
        try:
            decoded = base64.b64decode(header[6:].strip()).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return False
        # Accept any username; only the password matters.
        if ":" not in decoded:
            return False
        _user, password = decoded.split(":", 1)
        return password == expected

    def _require_auth(self):
        if self._authorized():
            return True
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="PostFlow"')
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", "19")
        self.end_headers()
        try:
            self.wfile.write(b"Authentication required.")
        except (BrokenPipeError, ConnectionResetError):
            pass
        return False

    def _send(self, status, body, content_type="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            raw = json.dumps(body).encode("utf-8")
        elif isinstance(body, str):
            raw = body.encode("utf-8")
        else:
            raw = body
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_UPLOAD_BYTES * 2:
            raise ValueError("The request is too large.")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError) as error:
            raise ValueError("Bad JSON body.") from error
        if not isinstance(data, dict):
            raise ValueError("Bad JSON body.")
        return data

    def do_GET(self):
        path = urlsplit(self.path).path
        # Media files stay public so platforms like Instagram and TikTok can fetch them.
        if path.startswith("/media/"):
            return self._serve_media(path[len("/media/"):])
        if not self._require_auth():
            return
        if path in ("/", "/index.html"):
            return self._send(200, DASHBOARD.read_text(encoding="utf-8"), "text/html; charset=utf-8")
        if path == "/api/state":
            return self._send(200, snapshot(self.app))
        if path == "/api/backup":
            return self._send(200, self._backup())
        self._send(404, {"error": "Not found."})

    def do_POST(self):
        if not self._require_auth():
            return
        path = urlsplit(self.path).path
        try:
            data = self._json_body()
            result = self._route(path, data)
        except ValueError as error:
            return self._send(400, {"error": str(error)})
        except KeyError as error:
            return self._send(404, {"error": str(error.args[0]) if error.args else "Not found."})
        except Exception as error:  # noqa: BLE001 - show the problem in the dashboard
            return self._send(500, {"error": f"{type(error).__name__}: {error}"})
        self._send(200, result)

    def _serve_media(self, rel):
        media_root = config.MEDIA_DIR.resolve()
        target = (media_root / unquote(rel)).resolve()
        try:
            target.relative_to(media_root)
        except ValueError:
            return self._send(403, {"error": "Not allowed."})
        if not target.is_file():
            return self._send(404, {"error": "File not found."})
        content_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        self._send(200, target.read_bytes(), content_type)

    def _route(self, path, data):
        store = self.app.store
        if path == "/api/posts":
            cfg = config.load()
            post = agents.add_post(store, cfg, data)
            return {"post": post}
        parts = [part for part in path.split("/") if part]
        if len(parts) == 4 and parts[0] == "api" and parts[1] == "posts":
            return self._post_action(parts[2], parts[3], data)
        if path == "/api/agents/run":
            cfg = config.load()
            name = str(data.get("agent") or "all")
            if name == "all":
                return {"results": agents.run_all(store, cfg)}
            return {"results": [agents.run_agent(store, cfg, name)]}
        if path == "/api/settings":
            return self._save_settings(data)
        if path == "/api/shops/import":
            return self._shop_import(data)
        if path == "/api/test":
            return self._test_connection(data)
        if path == "/api/refresh_all":
            return self._refresh_all()
        if path == "/api/backup":
            return self._backup()
        if path == "/api/restore":
            return self._restore(data)
        if path == "/api/products/share":
            product = store.get_product(str(data.get("product_id") or ""))
            if product is None:
                raise KeyError("Product not found.")
            return {"post": agents.share_product(store, config.load(), product)}
        if path == "/api/upload":
            return _save_upload(data)

    TESTERS = {
        "openai": ai.test_openai,
        "gemini": ai.test_gemini,
        "meta": plat.test_meta,
        "tiktok": plat.test_tiktok,
        "youtube": plat.test_youtube,
        "pinterest": plat.test_pinterest,
        "x": plat.test_x,
        "shopify": shops.test_shopify,
        "etsy": shops.test_etsy,
    }

    def _test_connection(self, data):
        target = str(data.get("target") or "").strip().lower()
        tester = self.TESTERS.get(target)
        if tester is None:
            raise ValueError("Unknown test target: " + target)
        ok, detail = tester(config.load())
        return {"ok": ok, "detail": detail}

    def _refresh_all(self):
        cfg = config.load()
        results = {}
        # Refresh tokens where the platform supports it.
        for name, func in (("youtube", plat.refresh_youtube), ("etsy", shops.refresh_etsy)):
            ok, detail = func(cfg)
            results[name] = {"ok": ok, "detail": detail}
        # Check the remaining platforms too, so every platform reports pass or fail.
        for name in ("openai", "gemini", "meta", "tiktok", "pinterest", "x", "shopify"):
            tester = self.TESTERS.get(name)
            if tester is None:
                continue
            ok, detail = tester(cfg)
            results[name] = {"ok": ok, "detail": detail}
        return {"results": results}

    def _backup(self):
        store = self.app.store
        return {
            "posts": store.list_posts(),
            "products": store.list_products(),
            "state": store.get_state(),
        }

    def _restore(self, data):
        store = self.app.store
        posts = data.get("posts")
        products = data.get("products")
        state = data.get("state")
        if isinstance(posts, list):
            store._posts = posts
            store._write("posts.json", posts)
        if isinstance(products, list):
            store._products = products
            store._write("products.json", products)
        if isinstance(state, dict):
            state.setdefault("agents", {})
            state.setdefault("shared_products", [])
            state.setdefault("token_issues", {})
            store._state = state
            store._write("state.json", state)
        return {"restored": True}
        raise ValueError("Unknown action: " + path)

    def _post_action(self, post_id, action, data):
        store = self.app.store
        cfg = config.load()
        post = store.get_post(post_id)
        if action != "delete" and post is None:
            raise KeyError("Post not found.")
        if action == "post_now":
            if post["status"] == "posted":
                raise ValueError("This post is already posted.")
            return {"post": agents.publish_post(store, post_id, cfg, force=True)}
        if action == "mark_posted":
            if not post.get("caption", "").strip():
                raise ValueError("Write a caption first.")
            return {"post": store.update_post(post_id, status="posted")}
        if action == "schedule":
            when = _parse_when(data.get("scheduled_at"))
            if when is None:
                raise ValueError("Pick a date and time.")
            status = "scheduled" if post.get("caption", "").strip() else "draft"
            if post["status"] in ("posted",):
                status = "posted"
            return {"post": store.update_post(post_id, scheduled_at=when, status=status)}
        if action == "caption":
            if post["status"] == "posted":
                raise ValueError("This post is already posted. Delete it or add a new one.")
            return {"post": agents.caption_post(store, cfg, post, rewrite=True, schedule=False)}
        if action == "delete":
            if not store.delete_post(post_id):
                raise KeyError("Post not found.")
            return {"deleted": post_id}
        raise ValueError("Unknown action: " + str(action))

    def _save_settings(self, data):
        updates = data.get("updates")
        if not isinstance(updates, dict):
            raise ValueError("No settings were sent.")
        clean = {}
        for key, value in updates.items():
            if key not in config.FIELDS or value is None:
                continue
            if config.FIELDS[key]["secret"] and str(value).strip() in ("", config.MASK):
                continue
            clean[key] = value
        if "posting_mode" in clean and clean["posting_mode"] not in ("queue", "auto"):
            raise ValueError("Posting mode must be queue or auto.")
        if "ai_provider" in clean and clean["ai_provider"] not in ("auto", "openai", "gemini"):
            raise ValueError("AI provider must be auto, openai or gemini.")
        if "youtube_privacy" in clean and clean["youtube_privacy"] not in ("public", "unlisted", "private"):
            raise ValueError("YouTube privacy must be public, unlisted or private.")
        for key in ("worker_interval_minutes", "max_posts_per_run"):
            if key in clean:
                try:
                    number = float(clean[key])
                except (TypeError, ValueError) as error:
                    raise ValueError("Enter a number for " + config.label(key) + ".") from error
                if number < 0:
                    raise ValueError(config.label(key) + " cannot be negative.")
        saved = config.save(clean)
        return {"settings": config.public_view(saved)}

    def _shop_import(self, data):
        source = str(data.get("source") or "").strip().lower()
        path = data.get("path") or ""
        if data.get("file"):
            uploaded = _save_upload(data["file"])
            path = str(config.ROOT / uploaded["path"])
        cfg = config.load()
        return {"result": shops.import_source(self.app.store, cfg, source, path=path or None)}


def make_server(port=8765, store=None, host=None):
    """Create the server without starting it. Returns (server, app)."""
    if host is None:
        host = os.environ.get("HOST", "127.0.0.1")
    app = App(store)
    handler = type("PostFlowHandler", (Handler,), {"app": app})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server, app


def _start_worker(app):
    """Background thread: runs all agents every N minutes when the setting is above zero."""

    def loop():
        last = time.monotonic()
        while True:
            time.sleep(5)
            try:
                cfg = config.load()
                interval = max(0.0, float(cfg.get("worker_interval_minutes") or 0))
            except (TypeError, ValueError):
                interval = 5.0
            now = time.monotonic()
            if interval <= 0:
                last = now
                continue
            if now - last >= interval * 60:
                last = now
                try:
                    agents.run_all(app.store, config.load())
                except Exception:  # noqa: BLE001 - keep the worker alive
                    pass

    threading.Thread(target=loop, daemon=True, name="postflow-worker").start()


def serve(port=None, open_browser=True, worker=True, host=None):
    if port is None:
        port = int(os.environ.get("PORT", 8765))
    server, app = make_server(port, None, host=host)
    if worker:
        _start_worker(app)
    url = f"http://{host or os.environ.get('HOST', '127.0.0.1')}:{server.server_address[1]}/"
    print(f"PostFlow is running at {url}")
    print("Keep this window open. Press Ctrl+C to stop.")
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:  # noqa: BLE001 - a browser is nice to have, not required
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
