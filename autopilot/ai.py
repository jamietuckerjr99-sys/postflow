"""AI captions with OpenAI (ChatGPT) or Google Gemini.

When no key is set, or the AI call fails, a simple built-in template writes the
caption so the app still works.
"""

import json
import re

from . import net

STOP_WORDS = {
    "the", "and", "for", "with", "your", "you", "this", "that", "from", "our", "are", "was",
    "new", "a", "an", "to", "of", "in", "on", "it", "is", "at", "by", "or", "be", "as",
}


def active_provider(cfg):
    """Return 'openai', 'gemini' or None, based on the chosen provider and the keys that exist."""
    choice = (cfg.get("ai_provider") or "auto").strip().lower()
    order = {
        "openai": ["openai", "gemini"],
        "gemini": ["gemini", "openai"],
    }.get(choice, ["openai", "gemini"])
    for provider in order:
        if str(cfg.get(f"{provider}_api_key", "")).strip():
            return provider
    return None


def _prompt(platform, title, description, media_type, max_chars, link):
    return (
        f"Write one social media caption for {platform} about a {media_type}.\n"
        f"Title: {title or 'not given'}\n"
        f"Details: {description or 'not given'}\n"
        f"Link: {link or 'none'}\n"
        f"Rules: Keep the caption under {max(40, max_chars - 60)} characters. Use simple, friendly words. "
        "Add a short call to action. Do not write a link; it is added later.\n"
        'Reply with JSON only, in this shape: {"caption": "text without hashtags", "hashtags": ["tag1", "tag2"]}. '
        "Give 3 to 6 hashtags without the # sign."
    )


def generate_caption(cfg, platform, title="", description="", media_type="photo", max_chars=2200, link=""):
    """Return {"caption", "hashtags", "provider"} for one post."""
    provider = active_provider(cfg)
    if provider is None:
        result = _template(title, description, max_chars)
        result["provider"] = "template"
        return result
    prompt = _prompt(platform, title, description, media_type, max_chars, link)
    try:
        if provider == "openai":
            text = _ask_openai(cfg, prompt)
        else:
            text = _ask_gemini(cfg, prompt)
        caption, hashtags = _parse(text)
        if caption:
            return {"caption": caption, "hashtags": hashtags, "provider": provider}
        error = "The AI reply was empty."
    except (net.NetworkError, KeyError, IndexError, TypeError) as problem:
        error = str(problem)
    result = _template(title, description, max_chars)
    result["provider"] = "template"
    result["note"] = error
    return result


def _ask_openai(cfg, prompt):
    url = "https://api.openai.com/v1/chat/completions"
    body = {
        "model": (cfg.get("openai_model") or "gpt-4o-mini").strip(),
        "messages": [
            {"role": "system", "content": "You write short social media captions and reply with JSON only."},
            {"role": "user", "content": prompt},
        ],
        "response_format": {"type": "json_object"},
        "temperature": 0.7,
    }
    headers = {"Authorization": f"Bearer {cfg['openai_api_key'].strip()}"}
    result = net.request_json("POST", url, headers=headers, json_body=body)
    return result["choices"][0]["message"]["content"]


def _ask_gemini(cfg, prompt):
    model = (cfg.get("gemini_model") or "gemini-2.0-flash").strip()
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        f"?key={cfg['gemini_api_key'].strip()}"
    )
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.7},
    }
    result = net.request_json("POST", url, json_body=body)
    return result["candidates"][0]["content"]["parts"][0]["text"]


def _parse(text):
    cleaned = (text or "").strip()
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned)
    caption = ""
    hashtags = []
    try:
        data = json.loads(cleaned)
        if isinstance(data, dict):
            caption = str(data.get("caption") or "").strip()
            raw_tags = data.get("hashtags") or []
            if isinstance(raw_tags, str):
                raw_tags = re.findall(r"[A-Za-z0-9_]+", raw_tags)
            for tag in raw_tags:
                tag = re.sub(r"[^A-Za-z0-9_]", "", str(tag).lstrip("#"))
                if tag and tag.lower() not in [h.lower() for h in hashtags]:
                    hashtags.append(tag)
    except ValueError:
        caption = " ".join(cleaned.split())
        hashtags = re.findall(r"#([A-Za-z0-9_]+)", cleaned)
        caption = re.sub(r"#[A-Za-z0-9_]+", "", caption).strip()
    return caption, hashtags[:8]


def test_openai(cfg):
    """Make one small OpenAI call and say whether the key works."""
    key = str(cfg.get("openai_api_key", "")).strip()
    if not key:
        return False, "No OpenAI key saved yet."
    try:
        net.request_json("GET", "https://api.openai.com/v1/models", headers={"Authorization": f"Bearer {key}"})
    except net.NetworkError as error:
        return False, "Fail: " + str(error)[:180]
    return True, "Pass: OpenAI accepted the key."


def test_gemini(cfg):
    """Make one small Gemini call and say whether the key works."""
    key = str(cfg.get("gemini_api_key", "")).strip()
    if not key:
        return False, "No Gemini key saved yet."
    try:
        net.request_json("GET", f"https://generativelanguage.googleapis.com/v1beta/models?key={key}")
    except net.NetworkError as error:
        return False, "Fail: " + str(error)[:180]
    return True, "Pass: Gemini accepted the key."


def _template(title, description, max_chars):
    base = " ".join((title or "").split())
    details = " ".join((description or "").split())
    caption = base or details or "New from our shop."
    if details and details.lower() != base.lower():
        caption = f"{caption}\n\n{details}"
    caption = caption[: max(40, max_chars - 80)].strip() or "New from our shop."
    words = re.findall(r"[A-Za-z0-9]+", f"{title} {description}".lower())
    tags = []
    for word in words:
        if len(word) >= 3 and word not in STOP_WORDS and word not in tags:
            tags.append(word)
        if len(tags) == 5:
            break
    if not tags:
        tags = ["shop", "new"]
    return {"caption": caption, "hashtags": tags}
