"""JSON file storage for the post queue, products and agent state.

Everything is kept in data/ so it is easy to back up or delete.
"""

import copy
import json
import os
import threading
import uuid
from datetime import datetime
from pathlib import Path

from . import config

POST_DEFAULTS = {
    "title": "",
    "description": "",
    "caption": "",
    "hashtags": [],
    "media": "",
    "media_type": "photo",
    "link": "",
    "alt_text": "",
    "platforms": [],
    "source": "manual",
    "scheduled_at": None,
    "retry_at": None,
    "retry_count": 0,
    "results": {},
}


def now_iso():
    return datetime.now().isoformat(timespec="seconds")


def _source_of(product):
    return product.get("source") or str(product.get("id", "")).split(":", 1)[0]


class Store:
    """Thread-safe store backed by JSON files in one folder."""

    def __init__(self, data_dir=None):
        self.dir = Path(data_dir) if data_dir else config.DATA_DIR
        self.dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._posts = self._read("posts.json", [])
        self._products = self._read("products.json", [])
        state = self._read("state.json", {})
        if not isinstance(state, dict):
            state = {}
        state.setdefault("agents", {})
        state.setdefault("shared_products", [])
        state.setdefault("token_issues", {})
        self._state = state

    def _read(self, name, default):
        path = self.dir / name
        if not path.exists():
            return default
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return default
        return data if isinstance(data, type(default)) else default

    def _write(self, name, data):
        path = self.dir / name
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)

    # Posts

    def list_posts(self):
        with self._lock:
            return copy.deepcopy(self._posts)

    def get_post(self, post_id):
        with self._lock:
            for post in self._posts:
                if post["id"] == post_id:
                    return copy.deepcopy(post)
        return None

    def add_post(self, data):
        with self._lock:
            post = {
                "id": "p-" + uuid.uuid4().hex[:8],
                "status": "draft",
                "created_at": now_iso(),
                "updated_at": now_iso(),
            }
            post.update(POST_DEFAULTS)
            for key in list(POST_DEFAULTS) + ["status"]:
                if key in data and data[key] is not None:
                    post[key] = data[key]
            if "status" not in data or not data.get("status"):
                if post["caption"].strip() and post["scheduled_at"]:
                    post["status"] = "scheduled"
                elif post["caption"].strip():
                    post["status"] = "ready"
            self._posts.append(post)
            self._write("posts.json", self._posts)
            return copy.deepcopy(post)

    def update_post(self, post_id, **fields):
        with self._lock:
            for post in self._posts:
                if post["id"] != post_id:
                    continue
                for key, value in fields.items():
                    if key in POST_DEFAULTS or key == "status":
                        post[key] = value
                post["updated_at"] = now_iso()
                self._write("posts.json", self._posts)
                return copy.deepcopy(post)
        return None

    def delete_post(self, post_id):
        with self._lock:
            for index, post in enumerate(self._posts):
                if post["id"] == post_id:
                    del self._posts[index]
                    self._write("posts.json", self._posts)
                    return True
        return False

    # Products

    def list_products(self, source=None):
        with self._lock:
            items = [p for p in self._products if source is None or p.get("source") == source]
            return copy.deepcopy(items)

    def get_product(self, product_id):
        with self._lock:
            for product in self._products:
                if product["id"] == product_id:
                    return copy.deepcopy(product)
        return None

    def replace_products(self, source, products):
        with self._lock:
            self._products = [p for p in self._products if _source_of(p) != source]
            self._products.extend(products)
            self._write("products.json", self._products)
            return len(products)

    # State

    def get_state(self):
        with self._lock:
            return copy.deepcopy(self._state)

    def set_agent(self, name, message):
        with self._lock:
            self._state["agents"][name] = {"last_run": now_iso(), "message": message}
            self._write("state.json", self._state)

    def set_token_issue(self, platform, message):
        with self._lock:
            self._state.setdefault("token_issues", {})
            self._state["token_issues"][platform] = {"message": message, "at": now_iso()}
            self._write("state.json", self._state)

    def clear_token_issue(self, platform):
        with self._lock:
            issues = self._state.get("token_issues") or {}
            if platform in issues:
                del issues[platform]
                self._state["token_issues"] = issues
                self._write("state.json", self._state)

    def mark_shared(self, product_id):
        with self._lock:
            if product_id not in self._state["shared_products"]:
                self._state["shared_products"].append(product_id)
                self._write("state.json", self._state)
