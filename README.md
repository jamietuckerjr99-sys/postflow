# PostFlow

PostFlow is a small app that posts your pictures and videos to social media.
Five agents do the work. You can use it on this computer with a web dashboard
or with simple commands. Python 3.10 or newer is the only requirement. No
packages, no account and no server are needed to start.

## The five agents

| Agent | What it does |
| --- | --- |
| Video agent | Finds new videos in `media/videos`, makes posts for Instagram, Facebook, TikTok and YouTube, and picks good times. |
| Photo agent | Finds new pictures in `media/photos`, makes posts for Instagram, Facebook and Pinterest, and picks good times. |
| Shop agent | Turns products from Shopify, Etsy or a CSV/JSON feed into posts with the picture and product link. |
| Caption AI | Writes the caption and hashtags with ChatGPT (OpenAI) or Google Gemini. Without a key, it uses a simple template. |
| Scheduler and publisher | Posts due items in auto mode. In queue mode, it asks you to press Post now first. |

## Start

On Windows, double-click **start-postflow.bat**. It checks for Python, sets up
the first run, and opens the dashboard.

Or run it by hand:

```sh
python main.py web
```

On Windows, use `py -3` in place of `python` if needed. The dashboard opens
at `http://127.0.0.1:8765/`. The server listens on this computer only.

1. Open **Settings** and add your keys (see below). You can skip this at first.
2. Open **New post**, choose a picture or video, and press **Add post**.
   The Caption AI writes the caption and the scheduler picks the best time.
3. Open **Queue** to check the caption and press **Post now**, or switch
   posting mode to **auto** and let due posts go out on their own.
4. Open **Shop** to import products from Shopify, Etsy or a feed file, then
   press **Share now** or let the Shop agent make posts.

When a platform is not connected, **Post now** says "Post by hand". Post it
yourself, then press **Mark posted**. The queue works without any keys.

The dashboard checks for due posts and new files every 5 minutes. Change this
with **Background check every (minutes, 0 = off)** in Settings.

## Commands

```sh
python main.py web                 # start the dashboard
python main.py web --no-browser    # do not open the browser
python main.py agents run          # run all five agents one time
python main.py agents list         # show the agents and their last run
python main.py add --media media/photos/shoes.jpg --title "New shoes"
python main.py add --media https://example.com/a.jpg --caption "Big sale" --platforms instagram,x
python main.py queue               # show the queue and results
python main.py post p-1234abcd     # post one item now
python main.py shops import shopify
python main.py shops import etsy
python main.py shops import feed --file products.csv
python main.py shops list
python main.py run                 # run agents on a timer in this window
```

In queue mode (the default), `post` sends the item now. In auto mode, the
publisher agent sends due items itself.

## Keys and connections

Settings are saved in `config.json` on this computer. Secret values are never
shown again in the browser. Environment variables with the same name in upper
case override the file, for example `OPENAI_API_KEY` or `POSTING_MODE`.

| Where | What you need | Used for |
| --- | --- | --- |
| AI captions | OpenAI API key, Gemini API key, or both | Caption AI. Pick `auto`, `openai` or `gemini`. |
| Instagram | Meta access token, Instagram user ID | Instagram Business account posts. |
| Facebook | Meta access token, Facebook Page ID | Facebook Page posts. |
| TikTok | TikTok access token | Video posts through the Content Posting API. |
| YouTube | YouTube access token | Video uploads to your channel. |
| Pinterest | Pinterest access token, board ID | Pins with a link. |
| X (Twitter) | X user access token with write access | Text posts and posts with one picture, GIF or video. |
| Shopify | Store name, Admin API access token | Product import. |
| Etsy | Etsy API key, Etsy shop ID (and token if needed) | Listing import. |
| Dropshipping / other | A CSV or JSON feed file | Product import. Columns: `title`, `description`, `image_url`, `product_url`, `price`. |

Each platform must approve your developer app before its API accepts posts.
Add the keys after that. Make an Instagram account a Business account for
Instagram posting.

**Tokens that expire.** YouTube and Etsy access tokens stop working after a
short time. Save a refresh token (and the app client ID/secret) in Settings
and PostFlow gets a new access token by itself before the old one expires, so
auto mode keeps running. TikTok and Meta tokens do not auto-refresh; when one
expires, the dashboard shows the reason and Settings has a Test button to
check it.

**Pictures and videos on the web.** YouTube, Facebook and X upload files from
this computer. For X, a web link is downloaded and then uploaded. Instagram,
TikTok and Pinterest need a public link to the file. Use a web link for the
media, or set **Public media link** to a web address that serves the `media`
folder. Without it, those platforms say "needs a public link".

## Key setup guide

Queue mode works with no keys. Posts wait in the queue and say "Post by hand".
Add keys only for the platforms you want to automate.

### Instagram and Facebook (Meta)

1. Go to developers.facebook.com and create an app (type Business). Add Facebook Login and Instagram Graph API.
2. In the app, get an access token with pages_manage_posts and instagram_content_publish. Use the Graph API Explorer.
3. Paste the token in "Meta access token". Put your Instagram user ID in "Instagram user ID" and your Facebook Page ID in "Facebook Page ID".
4. For auto-refresh, paste your app ID and app secret in the matching fields.

### TikTok

1. Go to developers.tiktok.com, create an app, and request the Content Posting API.
2. Get an access token with video.publish scope.
3. Paste the token in "TikTok access token". Pick privacy (use SELF_ONLY until the app is approved).
4. For auto-refresh, paste client key, client secret and refresh token.

### YouTube

1. Go to console.cloud.google.com, create a project, and enable YouTube Data API v3.
2. Create an OAuth client (Desktop app) and get client ID and secret.
3. Run the OAuth flow with youtube.upload scope to get an access token and refresh token.
4. Paste access token, client ID, client secret and refresh token.

### Pinterest

1. Go to developers.pinterest.com, create an app, and get an access token with pins:write.
2. Paste the token in "Pinterest access token" and your board ID in "Pinterest board ID".

### X (Twitter)

1. Go to developer.x.com, create a project and app with write permission.
2. Generate a user access token with tweet.write and media.write.
3. Paste the token in "X access token".

### Shopify

1. In Shopify admin, create a custom app with read_products scope.
2. Install the app and copy the Admin API access token.
3. Paste store name and token in Settings.

### Etsy

1. Go to etsy.com/developers, create an app (keystring plus shared secret).
2. Paste "keystring:shared_secret" in "Etsy API key".
3. Add your shop ID and access token if you have one.

## How posts move

`draft` → `scheduled` → `needs_approval` → `posted` (or `partial`, `failed`,
`needs_manual`)

- `draft`: no caption yet. Caption AI fills it.
- `scheduled`: caption and time are ready.
- `needs_approval`: the time is due in queue mode. Press **Post now**.
- `needs_manual`: no platform accepted the post (usually not connected). Post
  by hand and press **Mark posted**.
- `partial` / `failed`: some or all connected platforms refused the post. The
  Queue shows the reason per platform. Press **Post now** to retry only the
  failed ones.

## Files

- `data/`: `posts.json`, `products.json`, `state.json`, `feeds/`. Safe to back up.
- `media/photos`, `media/videos`: drop files here and the Photo or Video agent
  finds them on its next run. You can also upload in **New post**.
- `config.json`: your settings and keys. Not for sharing.
- `autopilot/`: app code (`agents.py`, `platforms.py`, `shops.py`, `ai.py`,
  `web.py`, `dashboard.html`).
- `config.example.json` and `.env.example`: copies you can fill in.

## Check

```sh
python -m unittest discover -s tests -v
```

Tests use fake servers and temporary folders. They make no real posts and need
no keys.

## Limits

- One account per platform.
- X takes one picture, GIF or video per post. X limits a picture to 5 MB.
  Video length and size limits depend on your X plan. Without a key, X posts
  wait in the queue for you to post them by hand.
- Instagram, TikTok and Pinterest need public media links.
- Pinterest and Facebook results show an ID; Instagram shows the profile link.
- The app does not read or reply to comments or messages.
