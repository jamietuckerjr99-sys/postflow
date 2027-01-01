"""Import products from Shopify, Etsy or a CSV/JSON feed.

A feed file works for dropshipping suppliers (AliExpress, CJ, and others) that
export products as CSV or JSON. Columns: title, description, image_url,
product_url, price. Common other names are accepted too.
"""

import csv
import html
import io
import json
import re
import time
from datetime import datetime
from pathlib import Path

from . import config, net

FEED_FIELDS = {
    "title": ("title", "name", "product_name"),
    "description": ("description", "desc", "body"),
    "image_url": ("image_url", "image", "image_link", "picture", "img"),
    "product_url": ("product_url", "url", "link"),
    "price": ("price", "sale_price"),
}


def clean(text):
    """Turn product HTML into one line of plain text."""
    text = re.sub(r"<[^>]+>", " ", text or "")
    return " ".join(html.unescape(text).split())


def _product(source, external_id, title, description, image_url, product_url, price=""):
    return {
        "id": f"{source}:{external_id}",
        "source": source,
        "external_id": str(external_id),
        "title": clean(title)[:200],
        "description": clean(description)[:2000],
        "image_url": (image_url or "").strip(),
        "product_url": (product_url or "").strip(),
        "price": str(price or ""),
        "imported_at": datetime.now().isoformat(timespec="seconds"),
    }


def fetch_shopify(cfg, limit=50):
    store = (cfg.get("shopify_store") or "").strip().replace("https://", "").replace("http://", "").rstrip("/")
    if not store:
        raise ValueError("Add your Shopify store name in Settings first.")
    if "." not in store:
        store += ".myshopify.com"
    url = f"https://{store}/admin/api/2024-10/products.json?limit={limit}&status=active"
    result = net.request_json("GET", url, headers={"X-Shopify-Access-Token": cfg["shopify_access_token"].strip()})
    products = []
    for item in result.get("products", []):
        images = item.get("images") or []
        image = images[0].get("src", "") if images else ""
        variants = item.get("variants") or [{}]
        products.append(
            _product(
                "shopify",
                item.get("id"),
                item.get("title", ""),
                item.get("body_html", ""),
                image,
                f"https://{store}/products/{item.get('handle', '')}",
                variants[0].get("price", ""),
            )
        )
    return products


def fetch_etsy(cfg, limit=25):
    key = (cfg.get("etsy_api_key") or "").strip()
    token = (cfg.get("etsy_access_token") or "").strip()
    shop_id = (cfg.get("etsy_shop_id") or "").strip()
    if not (key and shop_id):
        raise ValueError("Add your Etsy API key and shop ID in Settings first.")
    headers = {"x-api-key": key}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    url = f"https://openapi.etsy.com/v3/application/shops/{shop_id}/listings/active?limit={limit}"
    result = net.request_json("GET", url, headers=headers)
    products = []
    for item in result.get("results", []):
        listing_id = item.get("listing_id")
        image = ""
        try:
            images = net.request_json(
                "GET", f"https://openapi.etsy.com/v3/application/listings/{listing_id}/images", headers=headers
            )
            found = images.get("results") or []
            if found:
                image = found[0].get("url_570xN") or found[0].get("url_fullxfull") or ""
        except net.NetworkError:
            image = ""
        price = item.get("price") or {}
        amount = ""
        if price.get("amount") is not None:
            try:
                amount = f"{float(price['amount']) / float(price.get('divisor') or 100):.2f}"
            except (TypeError, ValueError):
                amount = ""
        products.append(
            _product(
                "etsy",
                listing_id,
                item.get("title", ""),
                item.get("description", ""),
                image,
                item.get("url", ""),
                amount,
            )
        )
    return products


def load_feed(path):
    """Read products from a CSV or JSON file."""
    path = Path(path)
    if not path.is_file() and not path.is_absolute():
        path = config.ROOT / path
    if not path.is_file():
        raise ValueError(f"File not found: {path}")
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() == ".json":
        data = json.loads(text)
        if isinstance(data, dict):
            data = data.get("products") or data.get("items") or []
        rows = data if isinstance(data, list) else []
    else:
        rows = list(csv.DictReader(io.StringIO(text)))
    products = []
    for index, row in enumerate(rows[:200]):
        if not isinstance(row, dict):
            continue
        lowered = {str(key).strip().lower(): ("" if value is None else str(value)) for key, value in row.items()}

        def pick(field):
            for name in FEED_FIELDS[field]:
                if lowered.get(name):
                    return lowered[name]
            return ""

        title = pick("title")
        if not title:
            continue
        products.append(
            _product(
                "feed", index + 1, title, pick("description"), pick("image_url"), pick("product_url"), pick("price")
            )
        )
    return products


def refresh_etsy(cfg):
    """Refresh the Etsy access token using the saved refresh token."""
    api_key = str(cfg.get("etsy_api_key", "")).strip()
    client_id = api_key.split(":", 1)[0].strip() if api_key else ""
    refresh_token = str(cfg.get("etsy_refresh_token", "")).strip()
    if not client_id or not refresh_token:
        return False, "Etsy token refresh is not set up (API key or refresh token missing)."
    if config.token_expiry(cfg, "etsy") and time.time() + 300 < config.token_expiry(cfg, "etsy"):
        return True, "Etsy token still valid."
    try:
        result = net.request_json(
            "POST",
            "https://api.etsy.com/v3/public/oauth/token",
            form={
                "grant_type": "refresh_token",
                "client_id": client_id,
                "refresh_token": refresh_token,
            },
        )
    except net.NetworkError as error:
        return False, "Etsy token refresh failed: " + str(error)[:180]
    new_token = result.get("access_token")
    if not new_token:
        return False, "Etsy token refresh failed: " + str(result)[:180]
    updates = {"etsy_access_token": new_token}
    if result.get("refresh_token"):
        updates["etsy_refresh_token"] = result["refresh_token"]
    expires_in = result.get("expires_in")
    if expires_in:
        updates["etsy_token_expires_at"] = str(int(time.time()) + int(expires_in))
    config.save_tokens(cfg, updates)
    return True, "Etsy access token refreshed."


def test_shopify(cfg):
    """Check the Shopify store name and Admin API token."""
    store = (cfg.get("shopify_store") or "").strip().replace("https://", "").replace("http://", "").rstrip("/")
    if not store:
        return False, "No Shopify store name saved yet."
    if "." not in store:
        store += ".myshopify.com"
    token = str(cfg.get("shopify_access_token", "")).strip()
    if not token:
        return False, "No Shopify access token saved yet."
    try:
        result = net.request_json(
            "GET",
            f"https://{store}/admin/api/2024-10/shop.json",
            headers={"X-Shopify-Access-Token": token},
        )
        name = (result.get("shop") or {}).get("name") or store
        return True, f"Pass: Shopify shop '{name}' found."
    except net.NetworkError as error:
        return False, "Fail: " + str(error)[:180]


def test_etsy(cfg):
    """Check the Etsy API key and shop ID."""
    key = str(cfg.get("etsy_api_key", "")).strip()
    shop_id = str(cfg.get("etsy_shop_id", "")).strip()
    if not key:
        return False, "No Etsy API key saved yet."
    if not shop_id:
        return False, "No Etsy shop ID saved yet."
    headers = {"x-api-key": key}
    token = str(cfg.get("etsy_access_token", "")).strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        result = net.request_json(
            "GET",
            f"https://openapi.etsy.com/v3/application/shops/{shop_id}",
            headers=headers,
        )
        name = result.get("shop_name") or result.get("title") or shop_id
        return True, f"Pass: Etsy shop '{name}' found."
    except net.NetworkError as error:
        return False, "Fail: " + str(error)[:180]


def import_source(store, cfg, source, path=None):
    """Read products from one source and save them in the store."""
    if source == "shopify":
        products = fetch_shopify(cfg)
    elif source == "etsy":
        products = fetch_etsy(cfg)
    elif source == "feed":
        if not path:
            raise ValueError("Choose a CSV or JSON feed file first.")
        products = load_feed(path)
    else:
        raise ValueError("Unknown shop: " + str(source))
    if not products:
        return {"source": source, "count": 0, "message": "No products were found."}
    store.replace_products(source, products)
    return {"source": source, "count": len(products), "message": f"Imported {len(products)} products."}
