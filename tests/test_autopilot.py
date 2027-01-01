import base64
import csv
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

from autopilot import agents, ai, config, platforms, scheduler, shops, web
from autopilot.store import Store

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "main.py"


class ConfigCase(unittest.TestCase):
    """Point every config path at a temporary folder and clear PostFlow env vars."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.data = self.root / "data"
        self.media = self.root / "media"
        self.photo_dir = self.media / "photos"
        self.video_dir = self.media / "videos"
        self.photo_dir.mkdir(parents=True)
        self.video_dir.mkdir(parents=True)
        patches = [
            mock.patch.object(config, "ROOT", self.root),
            mock.patch.object(config, "CONFIG_PATH", self.root / "config.json"),
            mock.patch.object(config, "DATA_DIR", self.data),
            mock.patch.object(config, "MEDIA_DIR", self.media),
            mock.patch.object(config, "PHOTO_DIR", self.photo_dir),
            mock.patch.object(config, "VIDEO_DIR", self.video_dir),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        saved_env = {}
        for field in config.FIELDS.values():
            if field["env"] in os.environ:
                saved_env[field["env"]] = os.environ.pop(field["env"])
        self.addCleanup(os.environ.update, saved_env)
        self.store = Store(self.data)

    def add_photo(self, name="shoes.jpg"):
        path = self.photo_dir / name
        path.write_bytes(b"fake image bytes")
        return path

    def add_video(self, name="clip.mp4"):
        path = self.video_dir / name
        path.write_bytes(b"fake video bytes")
        return path


class ConfigTests(ConfigCase):
    def test_save_load_and_secret_mask(self):
        config.save({"openai_api_key": "sk-test", "posting_mode": "auto", "max_posts_per_run": "7"})
        cfg = config.load()
        self.assertEqual(cfg["openai_api_key"], "sk-test")
        self.assertEqual(cfg["posting_mode"], "auto")
        self.assertEqual(cfg["max_posts_per_run"], "7")
        view = config.public_view(cfg)
        self.assertEqual(view["openai_api_key"], config.MASK)
        self.assertEqual(view["posting_mode"], "auto")
        saved = json.loads(config.CONFIG_PATH.read_text(encoding="utf-8"))
        self.assertEqual(saved["openai_api_key"], "sk-test")

    def test_masked_value_and_unknown_keys_are_not_saved(self):
        config.save({"openai_api_key": "sk-test"})
        config.save({"openai_api_key": config.MASK, "not_a_key": "x"})
        self.assertEqual(config.load()["openai_api_key"], "sk-test")
        self.assertNotIn("not_a_key", config.CONFIG_PATH.read_text(encoding="utf-8"))

    def test_environment_overrides_file(self):
        config.save({"posting_mode": "auto"})
        with mock.patch.dict(os.environ, {"POSTING_MODE": "queue"}):
            self.assertEqual(config.load()["posting_mode"], "queue")
            self.assertIn("posting_mode", config.public_view(config.load())["_env"])


class StoreTests(ConfigCase):
    def test_post_status_and_persistence(self):
        draft = self.store.add_post({"media": "media/photos/a.jpg", "platforms": ["instagram"]})
        self.assertEqual(draft["status"], "draft")
        ready = self.store.add_post({"media": "x.jpg", "caption": "Hello"})
        self.assertEqual(ready["status"], "ready")
        scheduled = self.store.add_post({"media": "x.jpg", "caption": "Hi", "scheduled_at": "2030-01-01T10:00:00"})
        self.assertEqual(scheduled["status"], "scheduled")
        self.store.update_post(ready["id"], status="posted")
        reloaded = Store(self.data)
        self.assertEqual(reloaded.get_post(ready["id"])["status"], "posted")
        self.assertTrue(reloaded.delete_post(draft["id"]))
        self.assertIsNone(reloaded.get_post(draft["id"]))

    def test_products_and_state(self):
        self.store.replace_products("shopify", [{"id": "shopify:1", "title": "A"}])
        self.store.replace_products("etsy", [{"id": "etsy:2", "title": "B"}])
        self.store.replace_products("shopify", [{"id": "shopify:3", "title": "C"}])
        products = self.store.list_products()
        self.assertEqual([p["id"] for p in products], ["etsy:2", "shopify:3"])
        self.store.mark_shared("etsy:2")
        self.store.set_agent("shop", "done")
        reloaded = Store(self.data)
        self.assertEqual(reloaded.get_state()["shared_products"], ["etsy:2"])
        self.assertEqual(reloaded.get_state()["agents"]["shop"]["message"], "done")


class SchedulerTests(unittest.TestCase):
    def test_next_slot_is_in_the_future_and_uses_best_times(self):
        now = scheduler.datetime(2026, 6, 1, 12, 30)
        slot = scheduler.next_slot(["instagram"], now=now)
        self.assertGreater(slot, now)
        self.assertEqual(slot.replace(second=0, microsecond=0).strftime("%H:%M"), "19:00")
        self.assertEqual(slot.date(), now.date())

    def test_taken_times_are_skipped(self):
        now = scheduler.datetime(2026, 6, 1, 9, 0)
        first = scheduler.next_slot(["instagram"], now=now)
        second = scheduler.next_slot(["instagram"], now=now, taken=[first.isoformat(timespec="seconds")])
        self.assertNotEqual(first, second)
        self.assertGreater(second, first)


class AiTests(ConfigCase):
    def test_template_when_no_key(self):
        result = ai.generate_caption(config.load(), "Instagram", title="Red running shoes", description="Light shoes for summer")
        self.assertEqual(result["provider"], "template")
        self.assertIn("Red running shoes", result["caption"])
        self.assertTrue(result["hashtags"])
        self.assertEqual(ai.active_provider(config.load()), None)

    def test_openai_is_used_when_key_is_set(self):
        cfg = config.load()
        cfg["openai_api_key"] = "sk-test"
        cfg["gemini_api_key"] = "gm-test"
        self.assertEqual(ai.active_provider(cfg), "openai")
        reply = {"choices": [{"message": {"content": '{"caption": "Step out in style", "hashtags": ["#shoes", "summer sale"]}'}}]}
        with mock.patch.object(ai.net, "request_json", return_value=reply) as call:
            result = ai.generate_caption(cfg, "Instagram", title="Red shoes", max_chars=2200)
        self.assertEqual(result["provider"], "openai")
        self.assertEqual(result["caption"], "Step out in style")
        self.assertEqual(result["hashtags"], ["shoes", "summersale"])
        url = call.call_args.args[1]
        self.assertEqual(url, "https://api.openai.com/v1/chat/completions")

    def test_gemini_is_used_when_chosen(self):
        cfg = config.load()
        cfg["openai_api_key"] = "sk-test"
        cfg["gemini_api_key"] = "gm-test"
        cfg["ai_provider"] = "gemini"
        reply = {"candidates": [{"content": {"parts": [{"text": '{"caption": "Fresh drop", "hashtags": ["new"]}'}]}}]}
        with mock.patch.object(ai.net, "request_json", return_value=reply) as call:
            result = ai.generate_caption(cfg, "Instagram", title="Red shoes")
        self.assertEqual(result["provider"], "gemini")
        self.assertEqual(result["caption"], "Fresh drop")
        self.assertIn("generativelanguage.googleapis.com", call.call_args.args[1])

    def test_ai_error_falls_back_to_template(self):
        cfg = config.load()
        cfg["openai_api_key"] = "sk-test"
        with mock.patch.object(ai.net, "request_json", side_effect=ai.net.NetworkError("HTTP 401")):
            result = ai.generate_caption(cfg, "Instagram", title="Red shoes")
        self.assertEqual(result["provider"], "template")
        self.assertIn("401", result["note"])


class PlatformTests(ConfigCase):
    def connected(self, **extra):
        cfg = config.load()
        cfg.update(
            {
                "meta_access_token": "token",
                "ig_user_id": "178",
                "fb_page_id": "99",
                "tiktok_access_token": "tt",
                "youtube_access_token": "yt",
                "pinterest_access_token": "pin",
                "pinterest_board_id": "board1",
                "x_access_token": "xt",
            }
        )
        cfg.update(extra)
        return cfg

    def test_full_text_respects_limit_and_keeps_link(self):
        post = {"caption": "A" * 400, "hashtags": ["shoes", "sale"], "link": "https://shop.example/p/1"}
        text = platforms.full_text(post, 280)
        self.assertLessEqual(len(text), 280)
        self.assertTrue(text.endswith("https://shop.example/p/1"))
        plain = platforms.full_text(post, 500, include_link=False)
        self.assertNotIn("https://shop.example", plain)
        self.assertIn("#shoes", plain)

    def test_missing_keys_are_skipped(self):
        result = platforms.post_to_platform("instagram", {"media": "x.jpg", "media_type": "photo"}, config.load())
        self.assertFalse(result["ok"])
        self.assertTrue(result["skipped"])
        self.assertIn("Meta access token", result["detail"])

    def test_instagram_photo_publishes(self):
        post = {"media": "https://cdn.example/a.jpg", "media_type": "photo", "caption": "Hello", "hashtags": ["a"], "link": "", "platforms": ["instagram"]}
        replies = [{"id": "creation1"}, {"id": "media1"}]
        with mock.patch.object(platforms.net, "request_json", side_effect=replies) as call:
            result = platforms.post_to_platform("instagram", post, self.connected())
        self.assertTrue(result["ok"], result["detail"])
        self.assertEqual(call.call_count, 2)
        first_url = call.call_args_list[0].args[1]
        self.assertTrue(first_url.endswith("/178/media"))
        self.assertEqual(call.call_args_list[0].kwargs["form"]["image_url"], "https://cdn.example/a.jpg")
        self.assertIn("media_publish", call.call_args_list[1].args[1])

    def test_local_media_needs_public_base_url(self):
        post = {"media": "media/photos/a.jpg", "media_type": "photo", "caption": "Hi", "hashtags": [], "link": ""}
        result = platforms.post_to_platform("instagram", post, self.connected())
        self.assertFalse(result["ok"])
        self.assertIn("public link", result["detail"])
        cfg = self.connected(public_media_base_url="https://files.example")
        self.assertEqual(
            platforms.public_media_url(post, cfg), "https://files.example/media/photos/a.jpg"
        )

    def test_facebook_uploads_local_file(self):
        path = self.add_photo()
        post = {"media": f"media/photos/{path.name}", "media_type": "photo", "caption": "Hello", "hashtags": [], "link": ""}
        with mock.patch.object(platforms.net, "request_multipart", return_value={"id": "1", "post_id": "1_2"}) as call:
            result = platforms.post_to_platform("facebook", post, self.connected())
        self.assertTrue(result["ok"], result["detail"])
        self.assertIn("/99/photos", call.call_args.args[0])
        self.assertIn("source", call.call_args.kwargs["files"])

    def test_youtube_uploads_local_video(self):
        path = self.add_video()
        post = {"media": f"media/videos/{path.name}", "media_type": "video", "caption": "Watch this", "hashtags": ["fun"], "title": "Clip", "link": ""}
        headers = {"Location": "https://upload.example/session"}
        replies = [(200, headers, b""), (200, {}, b'{"id": "vid123"}')]
        with mock.patch.object(platforms.net, "request_raw", side_effect=replies) as call:
            result = platforms.post_to_platform("youtube", post, self.connected())
        self.assertTrue(result["ok"], result["detail"])
        self.assertEqual(result["url"], "https://youtu.be/vid123")
        self.assertEqual(call.call_args_list[1].args[0], "PUT")
        self.assertEqual(call.call_args_list[1].args[1], "https://upload.example/session")

    def test_tiktok_needs_video_and_pull_url(self):
        cfg = self.connected(tiktok_privacy="SELF_ONLY")
        photo = {"media": "https://cdn.example/a.jpg", "media_type": "photo", "caption": "Hi"}
        self.assertFalse(platforms.post_to_platform("tiktok", photo, cfg)["ok"])
        video = {"media": "https://cdn.example/a.mp4", "media_type": "video", "caption": "Hi", "hashtags": [], "link": ""}
        with mock.patch.object(platforms.net, "request_json", return_value={"data": {"publish_id": "v1"}, "error": {"code": "ok"}}) as call:
            result = platforms.post_to_platform("tiktok", video, cfg)
        self.assertTrue(result["ok"], result["detail"])
        body = call.call_args.kwargs["json_body"]
        self.assertEqual(body["source_info"]["video_url"], "https://cdn.example/a.mp4")
        self.assertEqual(body["post_info"]["privacy_level"], "SELF_ONLY")

    def test_pinterest_and_x(self):
        pin = {"media": "https://cdn.example/a.jpg", "media_type": "photo", "caption": "Pin me", "hashtags": ["x"], "link": "https://shop.example/p/1", "title": "Nice"}
        with mock.patch.object(platforms.net, "request_json", return_value={"id": "p9"}) as call:
            result = platforms.post_to_platform("pinterest", pin, self.connected())
        self.assertTrue(result["ok"], result["detail"])
        self.assertEqual(result["url"], "https://www.pinterest.com/pin/p9/")
        self.assertEqual(call.call_args.kwargs["json_body"]["media_source"]["url"], "https://cdn.example/a.jpg")
    def test_text_post_without_media_still_works_on_x(self):
        post = {"media": "", "media_type": "photo", "caption": "Just words", "hashtags": ["hi"], "link": ""}
        with mock.patch.object(platforms.net, "request_json", return_value={"data": {"id": "t5"}}) as call:
            result = platforms.post_to_platform("x", post, self.connected())
        self.assertTrue(result["ok"], result["detail"])
        self.assertEqual(result["url"], "https://x.com/i/web/status/t5")
        self.assertNotIn("media", call.call_args.kwargs["json_body"])

    def test_x_photo_uploads_local_file_and_attaches_media(self):
        path = self.add_photo("promo.png")
        post = {"media": f"media/photos/{path.name}", "media_type": "photo", "caption": "New drop", "hashtags": ["sale"], "link": "https://shop.example/p"}
        with mock.patch.object(platforms.net, "request_multipart", return_value={"data": {"id": "m1"}}) as upload, \
                mock.patch.object(platforms.net, "request_json", return_value={"data": {"id": "t9"}}) as create:
            result = platforms.post_to_platform("x", post, self.connected())
        self.assertTrue(result["ok"], result["detail"])
        self.assertEqual(result["url"], "https://x.com/i/web/status/t9")
        self.assertIn("picture", result["detail"])
        self.assertEqual(upload.call_args.args[0], "https://api.x.com/2/media/upload")
        self.assertEqual(upload.call_args.kwargs["fields"]["media_category"], "tweet_image")
        self.assertEqual(upload.call_args.kwargs["files"]["media"][0], "promo.png")
        self.assertNotIn("request_raw", upload.call_args.kwargs.get("headers", {}))
        body = create.call_args.kwargs["json_body"]
        self.assertEqual(create.call_args.args[1], "https://api.x.com/2/tweets")
        self.assertEqual(body["media"], {"media_ids": ["m1"]})
        self.assertIn("New drop", body["text"])
        self.assertIn("#sale", body["text"])

    def test_x_remote_link_is_downloaded_then_uploaded(self):
        post = {"media": "https://cdn.example/pic.jpg", "media_type": "photo", "caption": "Hello", "hashtags": [], "link": ""}
        raw = (200, {"Content-Type": "image/jpeg"}, b"image-bytes")
        with mock.patch.object(platforms.net, "request_raw", return_value=raw) as download, \
                mock.patch.object(platforms.net, "request_multipart", return_value={"data": {"id": "m2"}}) as upload, \
                mock.patch.object(platforms.net, "request_json", return_value={"data": {"id": "t10"}}):
            result = platforms.post_to_platform("x", post, self.connected())
        self.assertTrue(result["ok"], result["detail"])
        self.assertEqual(download.call_args.args[0], "GET")
        self.assertEqual(download.call_args.args[1], "https://cdn.example/pic.jpg")
        self.assertEqual(upload.call_args.kwargs["files"]["media"][1], b"image-bytes")
        self.assertEqual(upload.call_args.kwargs["files"]["media"][2], "image/jpeg")

    def test_x_photo_over_five_megabytes_is_refused_before_upload(self):
        big = self.photo_dir / "big.png"
        big.write_bytes(b"x" * (5 * 1024 * 1024 + 1))
        post = {"media": "media/photos/big.png", "media_type": "photo", "caption": "Hi", "hashtags": [], "link": ""}
        with mock.patch.object(platforms.net, "request_multipart") as upload:
            result = platforms.post_to_platform("x", post, self.connected())
        self.assertFalse(result["ok"])
        self.assertIn("5 MB", result["detail"])
        upload.assert_not_called()

    def test_x_video_uses_chunked_upload_and_waits_for_processing(self):
        path = self.add_video("clip.mp4")
        post = {"media": f"media/videos/{path.name}", "media_type": "video", "caption": "Watch", "hashtags": [], "link": ""}
        replies = [
            {"data": {"id": "v1"}},
            {"data": {"id": "v1", "processing_info": {"state": "pending", "check_after_secs": 1}}},
            {"data": {"id": "v1", "processing_info": {"state": "succeeded"}}},
            {"data": {"id": "t11"}},
        ]
        with mock.patch.object(platforms.net, "request_json", side_effect=replies) as call, \
                mock.patch.object(platforms.net, "request_multipart", return_value={"data": {}}) as append, \
                mock.patch.object(platforms.time, "sleep") as sleep:
            result = platforms.post_to_platform("x", post, self.connected())
        self.assertTrue(result["ok"], result["detail"])
        self.assertIn("video", result["detail"])
        urls = [c.args[1] for c in call.call_args_list]
        self.assertEqual(urls[0], "https://api.x.com/2/media/upload/initialize")
        self.assertEqual(call.call_args_list[0].kwargs["json_body"]["media_category"], "tweet_video")
        self.assertEqual(urls[1], "https://api.x.com/2/media/upload/v1/finalize")
        self.assertEqual(urls[2], "https://api.x.com/2/media/upload?command=STATUS&media_id=v1")
        self.assertEqual(urls[3], "https://api.x.com/2/tweets")
        self.assertEqual(call.call_args_list[3].kwargs["json_body"]["media"], {"media_ids": ["v1"]})
        self.assertEqual(append.call_args.args[0], "https://api.x.com/2/media/upload/v1/append")
        self.assertEqual(append.call_args.kwargs["fields"]["segment_index"], "0")
        sleep.assert_called_once()

    def test_x_video_failed_processing_is_reported(self):
        path = self.add_video("bad.mp4")
        post = {"media": f"media/videos/{path.name}", "media_type": "video", "caption": "Watch", "hashtags": [], "link": ""}
        replies = [
            {"data": {"id": "v2"}},
            {"data": {"id": "v2", "processing_info": {"state": "failed"}}},
        ]
        with mock.patch.object(platforms.net, "request_json", side_effect=replies), \
                mock.patch.object(platforms.net, "request_multipart", return_value={"data": {}}):
            result = platforms.post_to_platform("x", post, self.connected())
        self.assertFalse(result["ok"])
        self.assertIn("could not process", result["detail"])

    def test_x_without_key_stays_in_the_queue(self):
        post = agents.add_post(
            self.store,
            config.load(),
            {"media": "https://cdn.example/a.jpg", "title": "Sale", "caption": "Big sale", "platforms": ["x"]},
        )
        self.store.update_post(post["id"], scheduled_at="2020-01-01T10:00:00")
        # Queue mode only asks for OK. It makes no API calls.
        with mock.patch.object(platforms.net, "request_json") as api_call, \
                mock.patch.object(platforms.net, "request_multipart") as upload:
            agents.run_agent(self.store, config.load(), "publisher")
            self.assertEqual(self.store.get_post(post["id"])["status"], "needs_approval")
            api_call.assert_not_called()
            upload.assert_not_called()
            # Post now without an X key asks for a hand post and makes no API calls.
            result = agents.publish_post(self.store, post["id"], config.load(), force=True)
            api_call.assert_not_called()
            upload.assert_not_called()
        self.assertEqual(result["status"], "needs_manual")
        self.assertTrue(result["results"]["x"]["skipped"])
        self.assertIn("X access token", result["results"]["x"]["detail"])


class AgentTests(ConfigCase):
    def test_full_pipeline_finds_media_writes_caption_and_publishes(self):
        self.add_photo()
        self.add_video()
        cfg = config.load()
        results = agents.run_all(self.store, cfg)
        by_name = {r["agent"]: r for r in results}
        self.assertEqual(by_name["photo"]["changes"], 1)
        self.assertEqual(by_name["video"]["changes"], 1)
        self.assertEqual(by_name["caption_ai"]["changes"], 2)

        posts = self.store.list_posts()
        self.assertEqual(len(posts), 2)
        for post in posts:
            self.assertEqual(post["status"], "scheduled")
            self.assertTrue(post["caption"])
            self.assertTrue(post["hashtags"])
            self.assertTrue(post["scheduled_at"])
        photo = next(p for p in posts if p["media_type"] == "photo")
        video = next(p for p in posts if p["media_type"] == "video")
        self.assertEqual(video["platforms"], ["instagram", "facebook", "tiktok", "youtube"])
        self.assertIn("pinterest", photo["platforms"])

        # A second run does not make duplicates.
        agents.run_all(self.store, config.load())
        self.assertEqual(len(self.store.list_posts()), 2)

    def test_queue_mode_asks_for_approval_then_manual_then_auto(self):
        self.add_photo()
        agents.run_all(self.store, config.load())
        post = self.store.list_posts()[0]
        past = "2020-01-01T10:00:00"
        self.store.update_post(post["id"], scheduled_at=past)

        agents.run_agent(self.store, config.load(), "publisher")
        self.assertEqual(self.store.get_post(post["id"])["status"], "needs_approval")

        # Pressing "Post now" with no platform connected asks for a hand post.
        result = agents.publish_post(self.store, post["id"], config.load(), force=True)
        self.assertEqual(result["status"], "needs_manual")
        self.assertTrue(all(r["skipped"] for r in result["results"].values()))

        # Connect Instagram and retry: Instagram succeeds, the others stay waiting.
        cfg = config.load()
        cfg.update({"meta_access_token": "t", "ig_user_id": "1", "public_media_base_url": "https://files.example"})
        replies = [{"id": "c1"}, {"id": "m1"}]
        with mock.patch.object(platforms.net, "request_json", side_effect=replies):
            result = agents.publish_post(self.store, post["id"], cfg, force=True)
        self.assertEqual(result["status"], "partial")
        self.assertTrue(result["results"]["instagram"]["ok"])
        self.assertTrue(result["results"]["facebook"]["skipped"])

    def test_transient_503_schedules_retry(self):
        self.add_photo()
        agents.run_all(self.store, config.load())
        post = self.store.list_posts()[0]
        cfg = config.load()
        cfg.update({"meta_access_token": "t", "ig_user_id": "1", "public_media_base_url": "https://files.example"})
        outcome = {"ok": False, "skipped": False, "detail": "HTTP 503 from example", "url": "", "auth_error": False, "transient": True}
        with mock.patch.object(platforms, "post_to_platform", return_value=outcome):
            result = agents.publish_post(self.store, post["id"], cfg, force=True)
        self.assertEqual(result["status"], "scheduled")
        self.assertTrue(result["retry_at"])
        self.assertEqual(result["retry_count"], 1)

    def test_auto_mode_posts_due_items(self):
        self.add_photo()
        cfg = config.load()
        cfg["posting_mode"] = "auto"
        agents.run_all(self.store, cfg)
        post = self.store.list_posts()[0]
        self.store.update_post(post["id"], scheduled_at="2020-01-01T10:00:00")
        agents.run_agent(self.store, cfg, "publisher")
        self.assertEqual(self.store.get_post(post["id"])["status"], "needs_manual")

    def test_add_post_with_caption_and_time_skips_ai(self):
        post = agents.add_post(
            self.store,
            config.load(),
            {"media": "https://cdn.example/a.jpg", "title": "Sale", "caption": "Big sale", "link": "https://shop.example/p"},
        )
        self.assertEqual(post["caption"], "Big sale")
        self.assertEqual(post["status"], "scheduled")
        self.assertTrue(post["scheduled_at"])
        with self.assertRaises(ValueError):
            agents.add_post(self.store, config.load(), {"title": "No media"})

    def test_caption_respects_short_platform_limit(self):
        post = agents.add_post(
            self.store,
            config.load(),
            {"media": "https://cdn.example/a.jpg", "title": "A" * 50, "platforms": ["x"]},
        )
        self.assertLessEqual(len(post["caption"]), 200)


class ShopTests(ConfigCase):
    def test_shopify_import_and_share(self):
        cfg = config.load()
        cfg.update({"shopify_store": "my-store", "shopify_access_token": "shpat_x"})
        response = {
            "products": [
                {
                    "id": 11,
                    "title": "Blue mug",
                    "body_html": "<p>Great <b>mug</b></p>",
                    "handle": "blue-mug",
                    "images": [{"src": "https://cdn.example/mug.jpg"}],
                    "variants": [{"price": "12.00"}],
                }
            ]
        }
        with mock.patch.object(shops.net, "request_json", return_value=response) as call:
            result = shops.import_source(self.store, cfg, "shopify")
        self.assertEqual(result["count"], 1)
        self.assertTrue(call.call_args.args[1].startswith("https://my-store.myshopify.com/admin/api/"))
        product = self.store.list_products()[0]
        self.assertEqual(product["description"], "Great mug")
        self.assertEqual(product["product_url"], "https://my-store.myshopify.com/products/blue-mug")
        self.assertEqual(product["price"], "12.00")

        agents.run_agent(self.store, cfg, "shop")
        agents.run_agent(self.store, cfg, "caption_ai")
        posts = self.store.list_posts()
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0]["source"], "shopify")
        self.assertEqual(posts[0]["link"], product["product_url"])
        self.assertIn("Blue mug", posts[0]["caption"])
        agents.run_agent(self.store, cfg, "shop")
        self.assertEqual(len(self.store.list_posts()), 1)

    def test_etsy_import(self):
        cfg = config.load()
        cfg.update({"etsy_api_key": "key", "etsy_shop_id": "42"})
        listings = {"results": [{"listing_id": 7, "title": "Candle", "description": "Smells good", "url": "https://etsy.com/listing/7", "price": {"amount": 1999, "divisor": 100}}]}
        images = {"results": [{"url_570xN": "https://cdn.example/candle.jpg"}]}
        with mock.patch.object(shops.net, "request_json", side_effect=[listings, images]):
            result = shops.import_source(self.store, cfg, "etsy")
        self.assertEqual(result["count"], 1)
        product = self.store.list_products("etsy")[0]
        self.assertEqual(product["image_url"], "https://cdn.example/candle.jpg")
        self.assertEqual(product["price"], "19.99")

    def test_feed_import_accepts_common_column_names(self):
        feed = self.root / "feed.csv"
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=["name", "desc", "image", "link", "price"])
        writer.writeheader()
        writer.writerow({"name": "Phone stand", "desc": "Cheap stand", "image": "https://cdn.example/s.jpg", "link": "https://shop.example/s", "price": "5"})
        writer.writerow({"name": "", "desc": "no title", "image": "", "link": "", "price": ""})
        feed.write_text(buffer.getvalue(), encoding="utf-8")
        result = shops.import_source(self.store, config.load(), "feed", path=str(feed))
        self.assertEqual(result["count"], 1)
        product = self.store.list_products("feed")[0]
        self.assertEqual(product["title"], "Phone stand")
        self.assertEqual(product["image_url"], "https://cdn.example/s.jpg")

    def test_shop_agent_skips_products_without_picture(self):
        self.store.replace_products("feed", [{"id": "feed:1", "source": "feed", "title": "No image", "description": "", "image_url": "", "product_url": ""}])
        result = agents.run_agent(self.store, config.load(), "shop")
        self.assertEqual(result["changes"], 0)
        self.assertIn("no picture", result["message"])


class WebTests(ConfigCase):
    def setUp(self):
        super().setUp()
        self.server, self.app = web.make_server(0, self.store)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def request(self, method, path, body=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if data else {}
        req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=15) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.read()

    def test_dashboard_and_state(self):
        status, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"PostFlow", body)
        status, body = self.request("GET", "/api/state")
        self.assertEqual(status, 200)
        state = json.loads(body)
        self.assertEqual(len(state["platforms"]), 6)
        self.assertEqual(len(state["agents"]), 5)
        self.assertFalse(state["platforms"]["instagram"]["connected"])

    def test_upload_add_post_and_mark_posted(self):
        image = base64.b64encode(b"png-bytes").decode("ascii")
        status, body = self.request("POST", "/api/upload", {"filename": "my photo.png", "data": "data:image/png;base64," + image})
        self.assertEqual(status, 200, body)
        uploaded = json.loads(body)
        self.assertEqual(uploaded["path"], "media/photos/my_photo.png")
        self.assertTrue((self.photo_dir / "my_photo.png").is_file())
        status, _ = self.request("GET", "/media/photos/my_photo.png")
        self.assertEqual(status, 200)
        status, _ = self.request("GET", "/media/../config.json")
        self.assertNotEqual(status, 200)

        status, body = self.request("POST", "/api/posts", {"media": uploaded["path"], "title": "My post", "platforms": ["instagram"]})
        self.assertEqual(status, 200, body)
        post = json.loads(body)["post"]
        self.assertEqual(post["status"], "scheduled")
        self.assertTrue(post["caption"])
        self.assertEqual(post["platforms"], ["instagram"])

        status, body = self.request("POST", f"/api/posts/{post['id']}/post_now", {})
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["post"]["status"], "needs_manual")

        status, body = self.request("POST", f"/api/posts/{post['id']}/mark_posted", {})
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["post"]["status"], "posted")

        status, body = self.request("POST", "/api/posts", {"title": "No media"})
        self.assertEqual(status, 400)
        self.assertIn("error", json.loads(body))

    def test_agents_settings_and_shop_routes(self):
        self.add_photo("a.jpg")
        status, body = self.request("POST", "/api/agents/run", {"agent": "all"})
        self.assertEqual(status, 200, body)
        results = json.loads(body)["results"]
        self.assertEqual(len(results), 5)
        state = json.loads(self.request("GET", "/api/state")[1])
        self.assertEqual(len(state["posts"]), 1)

        status, body = self.request("POST", "/api/settings", {"updates": {"posting_mode": "auto", "openai_api_key": "sk-secret"}})
        self.assertEqual(status, 200, body)
        view = json.loads(body)["settings"]
        self.assertEqual(view["openai_api_key"], config.MASK)
        self.assertEqual(view["posting_mode"], "auto")
        status, _ = self.request("POST", "/api/settings", {"updates": {"posting_mode": "sometimes"}})
        self.assertEqual(status, 400)

        feed = "title,image_url,product_url\nMug,https://cdn.example/mug.jpg,https://shop.example/mug\n"
        status, body = self.request("POST", "/api/upload", {"filename": "feed.csv", "data": "data:text/csv;base64," + base64.b64encode(feed.encode()).decode()})
        self.assertEqual(status, 200, body)
        path = json.loads(body)["path"]
        status, body = self.request("POST", "/api/shops/import", {"source": "feed", "path": path})
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["result"]["count"], 1)
        status, body = self.request("POST", "/api/products/share", {"product_id": "feed:1"})
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["post"]["status"], "scheduled")
        status, body = self.request("POST", "/api/products/share", {"product_id": "feed:1"})
        self.assertEqual(status, 400)

    def test_connection_checks_return_pass_or_fail(self):
        self.request("POST", "/api/settings", {"updates": {"openai_api_key": "sk-test"}})
        with mock.patch.object(ai.net, "request_json", return_value={"data": []}):
            status, body = self.request("POST", "/api/test", {"target": "openai"})
            self.assertEqual(status, 200, body)
            self.assertTrue(json.loads(body)["ok"])
            self.assertIn("Pass", json.loads(body)["detail"])
        status, body = self.request("POST", "/api/test", {"target": "nope"})
        self.assertEqual(status, 400)
        self.request("POST", "/api/settings", {"updates": {"x_access_token": "xt"}})
        with mock.patch.object(platforms.net, "request_json", side_effect=platforms.net.NetworkError("HTTP 401")):
            status, body = self.request("POST", "/api/test", {"target": "x"})
            self.assertEqual(status, 200, body)
            result = json.loads(body)
            self.assertFalse(result["ok"])
            self.assertIn("Fail", result["detail"])


class CommandLineTests(ConfigCase):
    def run_cli(self, *args):
        env = dict(os.environ)
        env.update(
            {
                "POSTFLOW_DATA_DIR": str(self.data),
                "POSTFLOW_MEDIA_DIR": str(self.media),
                "POSTFLOW_CONFIG": str(self.root / "config.json"),
            }
        )
        for field in config.FIELDS.values():
            env.pop(field["env"], None)
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args], capture_output=True, text=True, env=env, cwd=str(self.root)
        )

    def test_help_and_unknown_command(self):
        result = self.run_cli("--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        for word in ("web", "agents", "queue", "shops"):
            self.assertIn(word, result.stdout)
        self.assertNotEqual(self.run_cli("nonsense").returncode, 0)

    def test_add_queue_agents_and_list(self):
        result = self.run_cli("add", "--media", "https://cdn.example/a.jpg", "--title", "Blue mug", "--platforms", "instagram,x")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("scheduled", result.stdout)
        self.assertIn("Blue mug", result.stdout)
        queue = self.run_cli("queue")
        self.assertEqual(queue.returncode, 0, queue.stderr)
        self.assertIn("Blue mug", queue.stdout)
        self.assertIn("scheduled", queue.stdout)
        self.assertIn("instagram", queue.stdout)
        self.assertIn("x", queue.stdout)
        agents_list = self.run_cli("agents", "list")
        self.assertEqual(agents_list.returncode, 0, agents_list.stderr)
        self.assertIn("Caption AI", agents_list.stdout)


class TokenRefreshTests(ConfigCase):
    def test_youtube_refresh_success(self):
        cfg = config.load()
        cfg.update({"youtube_client_id": "cid", "youtube_client_secret": "csec", "youtube_refresh_token": "rtok", "youtube_access_token": "old"})
        with mock.patch.object(platforms.net, "request_json", return_value={"access_token": "newtok", "expires_in": 3600}) as call:
            ok, detail = platforms.refresh_youtube(cfg)
        self.assertTrue(ok)
        self.assertIn("refreshed", detail)
        self.assertEqual(cfg["youtube_access_token"], "newtok")
        self.assertTrue(cfg["youtube_token_expires_at"])
        self.assertEqual(call.call_args.args[1], "https://oauth2.googleapis.com/token")

    def test_youtube_refresh_missing_credentials(self):
        cfg = config.load()
        cfg.update({"youtube_refresh_token": "rtok"})
        ok, detail = platforms.refresh_youtube(cfg)
        self.assertFalse(ok)
        self.assertIn("not set up", detail)
        self.assertEqual(cfg.get("youtube_access_token", ""), "")

    def test_youtube_refresh_failure(self):
        cfg = config.load()
        cfg.update({"youtube_client_id": "cid", "youtube_client_secret": "csec", "youtube_refresh_token": "rtok", "youtube_access_token": "old"})
        with mock.patch.object(platforms.net, "request_json", side_effect=platforms.net.NetworkError("HTTP 401")):
            ok, detail = platforms.refresh_youtube(cfg)
        self.assertFalse(ok)
        self.assertIn("failed", detail)
        self.assertEqual(cfg["youtube_access_token"], "old")

    def test_youtube_refresh_still_valid_skips_call(self):
        cfg = config.load()
        cfg.update({"youtube_client_id": "cid", "youtube_client_secret": "csec", "youtube_refresh_token": "rtok", "youtube_access_token": "old", "youtube_token_expires_at": str(int(__import__("time").time()) + 3600)})
        with mock.patch.object(platforms.net, "request_json") as call:
            ok, detail = platforms.refresh_youtube(cfg)
        self.assertTrue(ok)
        self.assertIn("still valid", detail)
        call.assert_not_called()

    def test_etsy_refresh_success(self):
        cfg = config.load()
        cfg.update({"etsy_api_key": "keystring:shared", "etsy_refresh_token": "ert", "etsy_access_token": "old"})
        reply = {"access_token": "newetsy", "refresh_token": "newert", "expires_in": 3600}
        with mock.patch.object(shops.net, "request_json", return_value=reply) as call:
            ok, detail = shops.refresh_etsy(cfg)
        self.assertTrue(ok)
        self.assertEqual(cfg["etsy_access_token"], "newetsy")
        self.assertEqual(cfg["etsy_refresh_token"], "newert")
        self.assertTrue(cfg["etsy_token_expires_at"])
        self.assertIn("api.etsy.com", call.call_args.args[1])

    def test_etsy_refresh_missing_credentials(self):
        cfg = config.load()
        cfg.update({"etsy_api_key": "keystring:shared"})
        ok, detail = shops.refresh_etsy(cfg)
        self.assertFalse(ok)
        self.assertIn("not set up", detail)

    def test_etsy_refresh_failure(self):
        cfg = config.load()
        cfg.update({"etsy_api_key": "keystring:shared", "etsy_refresh_token": "ert", "etsy_access_token": "old"})
        with mock.patch.object(shops.net, "request_json", side_effect=shops.net.NetworkError("HTTP 400")):
            ok, detail = shops.refresh_etsy(cfg)
        self.assertFalse(ok)
        self.assertIn("failed", detail)
        self.assertEqual(cfg["etsy_access_token"], "old")


if __name__ == "__main__":
    unittest.main()
