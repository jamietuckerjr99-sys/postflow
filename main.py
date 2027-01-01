"""PostFlow command line.

Start the dashboard on this computer:

    python main.py web

Other commands:

    python main.py agents run
    python main.py add --media media/photos/shoes.jpg --title "New shoes"
    python main.py queue
    python main.py post p-1234abcd
    python main.py shops import shopify
    python main.py shops import feed --file products.csv
    python main.py run
"""

import argparse
import sys
import time
from datetime import datetime

from autopilot import agents, config, shops
from autopilot.store import Store


def _store():
    return Store()


def cmd_web(args):
    from autopilot.web import serve

    serve(port=args.port, open_browser=not args.no_browser, worker=not args.no_worker, host=getattr(args, "host", None))


def cmd_run(args):
    store = _store()
    while True:
        results = agents.run_all(store, config.load())
        print(time.strftime("%H:%M:%S"), flush=True)
        for result in results:
            print(f"  {result['agent']}: {result['message']}", flush=True)
        if args.once:
            return
        try:
            interval = max(1.0, float(config.load().get("worker_interval_minutes") or 5))
        except ValueError:
            interval = 5.0
        try:
            time.sleep(interval * 60)
        except KeyboardInterrupt:
            print("\nStopped.")
            return


def cmd_agents(args):
    store = _store()
    cfg = config.load()
    action = args.action or "run"
    if action == "list":
        state = store.get_state().get("agents", {})
        for agent in agents.AGENTS:
            last = state.get(agent["name"])
            print(f"{agent['name']:<11} {agent['label']}: {agent['what']}")
            if last:
                print(f"{'':<11} Last run {last['last_run'].replace('T', ' ')}: {last['message']}")
        return
    results = agents.run_all(store, cfg) if not args.name else [agents.run_agent(store, cfg, args.name)]
    for result in results:
        print(f"{result['agent']}: {result['message']}")


def cmd_add(args):
    store = _store()
    cfg = config.load()
    platforms = [p.strip().lower() for p in (args.platforms or "").split(",") if p.strip()]
    scheduled_at = None
    if args.at:
        try:
            scheduled_at = datetime.fromisoformat(args.at.replace(" ", "T")).isoformat(timespec="seconds")
        except ValueError:
            sys.exit("Could not read --at. Use a time like 2026-01-05T18:30.")
    try:
        post = agents.add_post(
            store,
            cfg,
            {
                "media": args.media,
                "title": args.title or "",
                "description": args.description or "",
                "caption": args.caption or "",
                "link": args.link or "",
                "platforms": platforms,
                "scheduled_at": scheduled_at,
            },
        )
    except ValueError as error:
        sys.exit(str(error))
    print(f"Post {post['id']}: {post['status']} for {post['scheduled_at'] or 'no time yet'}")
    print(f"Platforms: {', '.join(post['platforms'])}")
    print("Caption: " + post["caption"])
    if post["hashtags"]:
        print("Hashtags: " + " ".join("#" + tag for tag in post["hashtags"]))


def cmd_queue(args):
    store = _store()
    posts = store.list_posts()
    if not posts:
        print("The queue is empty. Add a post with 'add' or in the web dashboard.")
        return
    for post in posts:
        when = (post["scheduled_at"] or "no time").replace("T", " ")[:16]
        print(f"{post['id']}  {post['status']:<14} {when:<16} {post['title'] or '(untitled)'}")
        print(f"    platforms: {', '.join(post['platforms'])}")
        for platform in post["platforms"]:
            result = (post.get("results") or {}).get(platform)
            if result:
                mark = "ok" if result["ok"] else ("skip" if result.get("skipped") else "FAIL")
                print(f"    {platform:<10} {mark:<5} {result['detail']}")


def cmd_post(args):
    store = _store()
    try:
        post = agents.publish_post(store, args.id, config.load(), force=True)
    except KeyError as error:
        sys.exit(str(error.args[0]) if error.args else "Post not found.")
    print(f"Post {post['id']}: {post['status']}")
    for platform, result in (post.get("results") or {}).items():
        mark = "ok" if result["ok"] else ("skip" if result.get("skipped") else "FAIL")
        print(f"  {platform:<10} {mark:<5} {result['detail']}")


def cmd_shops(args):
    store = _store()
    if args.action == "list":
        products = store.list_products(args.source)
        if not products:
            print("No products yet.")
            return
        for product in products:
            price = f"  {product['price']}" if product.get("price") else ""
            print(f"{product['id']:<24} {product['title']}{price}")
        return
    try:
        result = shops.import_source(store, config.load(), args.source, path=args.file)
    except (ValueError, shops.net.NetworkError) as error:
        sys.exit(str(error))
    print(result["message"])


def build_parser():
    parser = argparse.ArgumentParser(
        prog="main.py", description="PostFlow: agents that plan, write and publish social posts."
    )
    sub = parser.add_subparsers(dest="command")

    web = sub.add_parser("web", help="Start the dashboard on this computer.")
    web.add_argument("--port", type=int, default=None, help="Port to listen on. Default: PORT env or 8765.")
    web.add_argument("--host", default=None, help="Host to bind. Default: HOST env or 127.0.0.1.")
    web.add_argument("--no-browser", action="store_true", help="Do not open the browser.")
    web.add_argument("--no-worker", action="store_true", help="Do not run agents in the background.")
    web.set_defaults(func=cmd_web)

    run = sub.add_parser("run", help="Run all agents on a timer in this window.")
    run.add_argument("--once", action="store_true", help="Run the agents one time and exit.")
    run.set_defaults(func=cmd_run)

    agent = sub.add_parser("agents", help="Run or list the five agents.")
    agent.add_argument("action", nargs="?", choices=["run", "list"], default="run")
    agent.add_argument("--name", help="Run only this agent: video, photo, shop, caption_ai or publisher.")
    agent.set_defaults(func=cmd_agents)

    add = sub.add_parser("add", help="Add a post to the queue.")
    add.add_argument("--media", required=True, help="Picture or video file, or a web link.")
    add.add_argument("--title", help="Short title for the post and for YouTube.")
    add.add_argument("--description", help="Product or video details, used by the AI for the caption.")
    add.add_argument("--caption", help="Write the caption yourself. Leave out and the AI writes it.")
    add.add_argument("--link", help="Product or page link to add to the post.")
    add.add_argument("--platforms", help="Comma list: instagram,facebook,tiktok,youtube,pinterest,x")
    add.add_argument("--at", help="Post time, for example 2026-01-05T18:30. Default: best time.")
    add.set_defaults(func=cmd_add)

    queue = sub.add_parser("queue", help="Show the post queue.")
    queue.set_defaults(func=cmd_queue)

    post = sub.add_parser("post", help="Post one queue item now to its platforms.")
    post.add_argument("id")
    post.set_defaults(func=cmd_post)

    shop = sub.add_parser("shops", help="Import or list shop products.")
    shop.add_argument("action", choices=["import", "list"])
    shop.add_argument("source", help="shopify, etsy or feed")
    shop.add_argument("--file", help="CSV or JSON feed file, for source 'feed'.")
    shop.set_defaults(func=cmd_shops)
    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()
    if not args.command:
        parser.print_help()
        return
    args.func(args)


if __name__ == "__main__":
    main()
