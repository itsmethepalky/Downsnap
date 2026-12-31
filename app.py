
import os
import re
import uuid
import logging
import datetime
import unicodedata
from io import BytesIO
from urllib.parse import urlparse
from urllib.parse import quote
from xml.sax.saxutils import escape

import requests
import instaloader

from flask import (
    Flask, jsonify, render_template, render_template_string,
    request, send_file, abort, send_from_directory,
    redirect, url_for, make_response
)

from flask_talisman import Talisman
from supabase import create_client, Client
from werkzeug.utils import secure_filename


# ============================================================
# APPLICATION CONFIGURATION
# ============================================================

app = Flask(__name__, static_url_path="/static")

app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024

BASE_URL = "https://www.downsnap.online"

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("Downsnap")


# ============================================================
# SUPABASE CONFIGURATION
# ============================================================

SUPABASE_URL = os.environ.get("SUPABASE_URL")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY")

if not SUPABASE_URL or not SUPABASE_KEY:
    raise RuntimeError(
        "Set SUPABASE_URL and SUPABASE_KEY environment variables."
    )

supabase: Client = create_client(
    SUPABASE_URL,
    SUPABASE_KEY
)


# ============================================================
# INSTAGRAM CONFIGURATION
# ============================================================

L = instaloader.Instaloader(
    quiet=False,
    download_pictures=False,
    download_videos=False,
    download_video_thumbnails=False,
    save_metadata=False,
    compress_json=False
)

# Optional: Instagram authenticated session.
# Set these environment variables only if you have a valid
# Instagram session and are authorized to use it.

INSTAGRAM_USERNAME = os.environ.get("INSTAGRAM_USERNAME")
INSTAGRAM_SESSIONID = os.environ.get("INSTAGRAM_SESSIONID")

if INSTAGRAM_USERNAME and INSTAGRAM_SESSIONID:
    try:
        L.context.load_sessionid(
            INSTAGRAM_USERNAME,
            INSTAGRAM_SESSIONID
        )
        logger.info("Instagram session loaded.")
    except Exception:
        logger.exception("Could not load Instagram session.")


# ============================================================
# UPLOAD CONFIGURATION
# ============================================================

app.config["UPLOAD_FOLDER"] = "static/uploads"

app.config["ALLOWED_EXTENSIONS"] = {
    "png", "jpg", "jpeg", "gif"
}

os.makedirs(
    app.config["UPLOAD_FOLDER"],
    exist_ok=True
)


def allowed_file(filename):
    return (
        "." in filename
        and filename.rsplit(".", 1)[1].lower()
        in app.config["ALLOWED_EXTENSIONS"]
    )


# ============================================================
# CONTENT SECURITY POLICY
# ============================================================

csp = {
    "default-src": ["'self'"],

    "script-src": [
        "'self'",
        "'unsafe-inline'",
        "'unsafe-eval'",
        "https://www.googletagmanager.com",
        "https://www.google-analytics.com",
        "https://pagead2.googlesyndication.com",
        "https://googleads.g.doubleclick.net",
        "https://tpc.googlesyndication.com",
        "https://*.adtrafficquality.google",
        "https://www.googletagservices.com",
        "https://www.google.com",
        "https://www.gstatic.com",
        "https://cdnjs.cloudflare.com"
    ],

    "style-src": [
        "'self'",
        "'unsafe-inline'",
        "https://cdnjs.cloudflare.com"
    ],

    "img-src": [
        "'self'",
        "data:",
        "https:"
    ],

    "connect-src": [
        "'self'",
        "https://www.googletagmanager.com",
        "https://www.google-analytics.com",
        "https://*.supabase.co",
        "https://pagead2.googlesyndication.com",
        "https://googleads.g.doubleclick.net",
        "https://*.adtrafficquality.google",
        "https://csi.gstatic.com",
        "https://www.google.com"
    ],

    "frame-src": [
        "'self'",
        "https://googleads.g.doubleclick.net",
        "https://tpc.googlesyndication.com",
        "https://*.adtrafficquality.google",
        "https://www.google.com"
    ],

    "font-src": [
        "'self'",
        "https:",
        "data:",
        "https://cdnjs.cloudflare.com",
        "https://fonts.gstatic.com"
    ]
}

talisman = Talisman(
    app,
    content_security_policy=csp,
    force_https=False
)


# ============================================================
# HELPER FUNCTIONS
# ============================================================

def slugify(text):
    text = unicodedata.normalize(
        "NFKD", text
    ).encode("ascii", "ignore").decode("ascii")

    text = re.sub(
        r"[^\w\s-]", "", text
    ).strip().lower()

    text = re.sub(
        r"[-\s]+", "-", text
    )

    return text


def get_instagram_shortcode(url):

    try:
        parsed = urlparse(url)

        if parsed.scheme not in ("http", "https"):
            return None

        hostname = (parsed.hostname or "").lower()

        if hostname not in (
            "instagram.com",
            "www.instagram.com",
        ):
            return None

        match = re.search(
            r"/(?:p|reel|reels|tv)/([A-Za-z0-9_-]+)",
            parsed.path
        )

        if not match:
            return None

        return match.group(1)

    except Exception:
        return None


# ============================================================
# INSTAGRAM MEDIA EXTRACTION
# ============================================================

def extract_instagram_data(url):

    try:

        shortcode = get_instagram_shortcode(url)

        if not shortcode:
            logger.warning("Invalid Instagram URL: %s", url)
            return None

        logger.info(
            "Fetching Instagram post: %s",
            shortcode
        )

        post = instaloader.Post.from_shortcode(
            L.context,
            shortcode
        )

        media_items = []

        # ----------------------------------------------------
        # CAROUSEL: MULTIPLE PHOTOS / VIDEOS
        # ----------------------------------------------------

        if post.typename == "GraphSidecar":

            logger.info("Instagram carousel detected.")

            for node in post.get_sidecar_nodes():

                if node.is_video:

                    media_items.append({
                        "url": node.video_url,
                        "type": "video"
                    })

                else:

                    media_items.append({
                        "url": node.display_url,
                        "type": "image"
                    })

        # ----------------------------------------------------
        # SINGLE VIDEO / REEL
        # ----------------------------------------------------

        elif post.is_video:

            logger.info("Instagram video detected.")

            media_items.append({
                "url": post.video_url,
                "type": "video"
            })

        # ----------------------------------------------------
        # SINGLE IMAGE
        # ----------------------------------------------------

        else:

            logger.info("Instagram image detected.")

            media_items.append({
                "url": post.url,
                "type": "image"
            })

        if not media_items:
            logger.warning("No media found.")
            return None

        logger.info(
            "Successfully extracted %s media items.",
            len(media_items)
        )

        return media_items

    except Exception:

        logger.exception(
            "Instagram extraction failed."
        )

        return None


# ============================================================
# MEDIA URL VALIDATION
# ============================================================

def is_allowed_media_host(host):

    if not host:
        return False

    host = host.lower().rstrip(".")

    allowed_domains = (
        "cdninstagram.com",
        "fbcdn.net"
    )

    return any(
        host == domain or host.endswith("." + domain)
        for domain in allowed_domains
    )


# ============================================================
# HTTPS / WWW REDIRECT
# ============================================================

# Intentionally do not force HTTPS here.
# Configure canonical HTTPS redirects at your hosting provider.
# This prevents Flask from unexpectedly redirecting POST requests.


# ============================================================
# HOME PAGE
# ============================================================

@app.route("/")
def home():

    return render_template(
        "index.html",
        title="Downsnap",
        content_title="Check out Downsnap"
    )


# ============================================================
# API HEALTH CHECK
# ============================================================

@app.route("/api/health", methods=["GET"])
def api_health():

    return jsonify({
        "status": "ok",
        "service": "Downsnap API",
        "time": datetime.datetime.now(
            datetime.timezone.utc
        ).isoformat()
    })


# ============================================================
# INSTAGRAM DOWNLOAD API
# ============================================================

@app.route("/download", methods=["POST"])
def download():

    try:

        data = request.get_json(silent=True) or {}

        url = data.get("url", "")

        if not isinstance(url, str):
            return jsonify({
                "error": "Invalid URL format."
            }), 400

        url = url.strip()

        if not url:
            return jsonify({
                "error": "Instagram URL is required."
            }), 400

        shortcode = get_instagram_shortcode(url)

        if not shortcode:
            return jsonify({
                "error": "Please enter a valid Instagram post or Reel URL."
            }), 400

        media_data = extract_instagram_data(url)

        if not media_data:

            return jsonify({
                "success": False,
                "error": (
                    "Unable to fetch Instagram media. "
                    "The post may be private, unavailable, "
                    "or Instagram may be blocking the request."
                )
            }), 400

        return jsonify({
            "success": True,
            "media": media_data
        }), 200

    except Exception:

        logger.exception("Download API failed.")

        return jsonify({
            "success": False,
            "error": "An internal server error occurred."
        }), 500


# ============================================================
# DOWNLOAD MEDIA FILE
# ============================================================

@app.route("/download-file", methods=["GET"])
def download_file():

    media_url = request.args.get("url", "").strip()

    if not media_url:

        return jsonify({
            "error": "Media URL is required."
        }), 400

    try:

        parsed = urlparse(media_url)

        if (
            parsed.scheme != "https"
            or not is_allowed_media_host(parsed.hostname)
        ):

            return jsonify({
                "error": "Invalid media URL."
            }), 400

        # Follow redirects manually and validate every destination.
        response = None

        with requests.Session() as session:

            session.max_redirects = 5

            current_url = media_url

            for _ in range(6):

                parsed = urlparse(current_url)

                if (
                    parsed.scheme != "https"
                    or not is_allowed_media_host(parsed.hostname)
                ):
                    return jsonify({
                        "error": "Untrusted media destination."
                    }), 400

                response = session.get(
                    current_url,
                    stream=True,
                    timeout=(15, 60),
                    allow_redirects=False,
                    headers={
                        "User-Agent": (
                            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                            "AppleWebKit/537.36 Chrome/131.0 Safari/537.36"
                        )
                    }
                )

                if response.is_redirect or response.is_permanent_redirect:

                    next_url = response.headers.get("Location")

                    response.close()

                    if not next_url:
                        return jsonify({
                            "error": "Invalid media redirect."
                        }), 400

                    from urllib.parse import urljoin
                    current_url = urljoin(current_url, next_url)
                    continue

                response.raise_for_status()
                break

            else:
                return jsonify({
                    "error": "Too many media redirects."
                }), 400

            content_type = response.headers.get(
                "Content-Type", ""
            ).split(";")[0].lower()

            if content_type not in (
                "video/mp4",
                "video/quicktime",
                "image/jpeg",
                "image/png",
                "image/webp",
                "image/gif"
            ):

                response.close()

                return jsonify({
                    "error": "Unsupported media type."
                }), 400

            extension_map = {
                "video/mp4": ".mp4",
                "video/quicktime": ".mov",
                "image/jpeg": ".jpg",
                "image/png": ".png",
                "image/webp": ".webp",
                "image/gif": ".gif"
            }

            extension = extension_map[content_type]

            filename = (
                "Downsnap-"
                + datetime.datetime.now().strftime(
                    "%Y-%m-%d_%H-%M-%S"
                )
                + extension
            )

            file_buffer = BytesIO()
            total_size = 0
            max_size = 250 * 1024 * 1024

            try:

                for chunk in response.iter_content(
                    chunk_size=1024 * 1024
                ):

                    if not chunk:
                        continue

                    total_size += len(chunk)

                    if total_size > max_size:

                        return jsonify({
                            "error": "Media exceeds the 250 MB limit."
                        }), 413

                    file_buffer.write(chunk)

            finally:
                response.close()

        file_buffer.seek(0)

        return send_file(
            file_buffer,
            as_attachment=True,
            download_name=filename,
            mimetype=content_type
        )

    except requests.RequestException:

        logger.exception("Media download request failed.")

        return jsonify({
            "error": "Failed to download media from Instagram."
        }), 502

    except Exception:

        logger.exception("Media download failed.")

        return jsonify({
            "error": "Failed to download the file."
        }), 500


# ============================================================
# ADD BLOG
# ============================================================

@app.route("/add_blog", methods=["GET", "POST"])
def add_blog():

    if request.method == "POST":

        title = request.form.get(
            "title", ""
        ).strip()

        content = request.form.get(
            "content", ""
        ).strip()

        if not title or not content:
            return "Title and content are required.", 400

        slug = slugify(title)

        if not slug:
            return "Invalid blog title.", 400

        image_url = None

        file = request.files.get("image")

        if file and file.filename and allowed_file(file.filename):

            filename = secure_filename(
                f"{uuid.uuid4()}_{file.filename}"
            )

            file_path = os.path.join(
                app.config["UPLOAD_FOLDER"],
                filename
            )

            file.save(file_path)

            try:

                with open(file_path, "rb") as f:

                    supabase.storage.from_(
                        "blog-images"
                    ).upload(
                        filename,
                        f.read()
                    )

                image_url = (
                    f"{SUPABASE_URL}/storage/v1/object/public/"
                    f"blog-images/{filename}"
                )

            finally:

                if os.path.exists(file_path):
                    os.remove(file_path)

        supabase.table("blogs").insert({

            "title": title,
            "content": content,
            "image_url": image_url,
            "slug": slug,

            "date_posted": datetime.datetime.now(
                datetime.timezone.utc
            ).isoformat()

        }).execute()

        return redirect(url_for("blog"))

    return render_template("add_blog.html")


# ============================================================
# VIEW ALL BLOGS
# ============================================================

@app.route("/blog")
def blog():

    try:

        result = (
            supabase.table("blogs")
            .select("*")
            .order("date_posted", desc=True)
            .execute()
        )

        return render_template(
            "blog.html",
            blogs=result.data or []
        )

    except Exception:

        logger.exception("Blog loading failed.")

        return render_template(
            "blog.html",
            blogs=[]
        )


# ============================================================
# EDIT BLOG
# ============================================================

@app.route("/blog/edit/<slug>", methods=["GET", "POST"])
def edit_blog(slug):

    result = (
        supabase.table("blogs")
        .select("*")
        .eq("slug", slug)
        .execute()
    )

    if not result.data:
        return "Blog not found", 404

    blog = result.data[0]

    if request.method == "POST":

        title = request.form.get(
            "title", ""
        ).strip()

        content = request.form.get(
            "content", ""
        ).strip()

        if not title or not content:
            return "Title and content are required.", 400

        new_slug = slugify(title)

        if not new_slug:
            return "Invalid blog title.", 400

        image_url = blog.get("image_url")

        file = request.files.get("image")

        if file and file.filename and allowed_file(file.filename):

            filename = secure_filename(
                f"{uuid.uuid4()}_{file.filename}"
            )

            file_path = os.path.join(
                app.config["UPLOAD_FOLDER"],
                filename
            )

            file.save(file_path)

            try:

                with open(file_path, "rb") as f:

                    supabase.storage.from_(
                        "blog-images"
                    ).upload(
                        filename,
                        f.read()
                    )

                image_url = (
                    f"{SUPABASE_URL}/storage/v1/object/public/"
                    f"blog-images/{filename}"
                )

            finally:

                if os.path.exists(file_path):
                    os.remove(file_path)

        supabase.table("blogs").update({

            "title": title,
            "content": content,
            "slug": new_slug,
            "image_url": image_url

        }).eq("slug", slug).execute()

        return redirect(url_for("blog"))

    return render_template(
        "edit_blog.html",
        blog=blog
    )


# ============================================================
# DELETE BLOG
# ============================================================

@app.route("/delete_blog/<slug>", methods=["POST"])
def delete_blog(slug):

    result = (
        supabase.table("blogs")
        .select("*")
        .eq("slug", slug)
        .execute()
    )

    if not result.data:
        return "Blog not found", 404

    blog = result.data[0]

    if blog.get("image_url"):

        filename = blog["image_url"].split("/")[-1]

        try:

            supabase.storage.from_(
                "blog-images"
            ).remove([filename])

        except Exception:

            logger.exception(
                "Blog image deletion failed."
            )

    supabase.table("blogs").delete().eq(
        "slug", slug
    ).execute()

    return redirect(url_for("blog"))


# ============================================================
# VIEW SINGLE BLOG
# ============================================================

@app.route("/blog/<slug>", endpoint="view_blog")
def view_blog(slug):

    result = (
        supabase.table("blogs")
        .select("*")
        .eq("slug", slug)
        .execute()
    )

    if not result.data:
        abort(404)

    return render_template(
        "view_blog.html",
        blog=result.data[0]
    )


# ============================================================
# STATIC PAGES
# ============================================================

@app.route("/terms")
def terms():
    return render_template("terms.html")


@app.route("/privacy")
def privacy():
    return render_template("privacy.html")


@app.route("/disclaimer")
def disclaimer():
    return render_template("disclaimer.html")


@app.route("/about")
def about():
    return render_template("about.html")


@app.route("/contact")
def contact():
    return render_template("contact.html")


@app.route("/thankyou")
def thankyou():
    return render_template("thankyou.html")


@app.route("/amp")
def amp_page():
    return render_template("amp_index.html")


@app.route("/app")
def app_page():
    return render_template("app.html")


# ============================================================
# ADS AND SEO FILES
# ============================================================

@app.route("/app-ads.txt")
def app_ads():

    return send_from_directory(
        "static",
        "app-ads.txt",
        mimetype="text/plain"
    )


@app.route("/robots.txt")
def robots_txt():

    return send_from_directory(
        "static",
        "robots.txt",
        mimetype="text/plain"
    )


@app.route("/ads.txt")
def ads_txt():

    return send_from_directory(
        "static",
        "ads.txt",
        mimetype="text/plain"
    )


@app.route("/favicon.ico")
def favicon():

    return send_from_directory(
        app.root_path,
        "favicon.ico"
    )


@app.route("/logo.png")
def logo():

    return send_from_directory(
        app.root_path,
        "logo.png"
    )


# ============================================================
# XML SITEMAP
# ============================================================

@app.route("/sitemap.xml", methods=["GET"])
def sitemap_xml():

    urls = []

    static_pages = [
        "home",
        "about",
        "contact",
        "terms",
        "privacy",
        "disclaimer"
    ]

    for endpoint in static_pages:

        urls.append(
            BASE_URL + url_for(endpoint)
        )

    try:

        result = (
            supabase.table("blogs")
            .select("slug")
            .execute()
        )

        for blog in result.data or []:

            slug = quote(
                blog["slug"],
                safe="-_"
            )

            urls.append(
                f"{BASE_URL}/blog/{slug}"
            )

    except Exception:

        logger.exception("Sitemap blog loading failed.")

    xml_sitemap = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
    ]

    for url in urls:

        xml_sitemap.append(
            f"<url><loc>{escape(url)}</loc></url>"
        )

    xml_sitemap.append("</urlset>")

    response = make_response(
        "\n".join(xml_sitemap)
    )

    response.headers["Content-Type"] = (
        "application/xml; charset=utf-8"
    )

    return response


# ============================================================
# HTML SITEMAP
# ============================================================

SITEMAP_HTML = """
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Sitemap - Downsnap</title>

<style>
* {
    margin: 0;
    padding: 0;
    box-sizing: border-box;
}

body {
    font-family: 'Poppins', sans-serif;
    background: #0f172a;
    color: #fff;
}

nav {
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding: 20px 8%;
    background: rgba(255,255,255,0.05);
    backdrop-filter: blur(10px);
}

.logo {
    color: #38bdf8;
    font-weight: bold;
    font-size: 22px;
}

nav ul {
    display: flex;
    list-style: none;
    gap: 20px;
}

nav a {
    color: #cbd5f5;
    text-decoration: none;
}

nav a:hover {
    color: #38bdf8;
}

.header {
    text-align: center;
    margin-top: 40px;
}

.header h1 {
    font-size: 38px;
    background: linear-gradient(90deg,#38bdf8,#818cf8);
    -webkit-background-clip: text;
    -webkit-text-fill-color: transparent;
}

.container {
    max-width: 800px;
    margin: 40px auto;
    padding: 0 15px;
}

h2 {
    margin: 25px 0 10px;
    color: #94a3b8;
}

.item {
    margin: 12px 0;
}

.item a.link {
    display: block;
    width: 100%;
    background: rgba(255,255,255,0.05);
    padding: 16px;
    border-radius: 12px;
    color: #38bdf8;
    text-decoration: none;
    transition: 0.3s ease;
    box-shadow: 0 5px 20px rgba(0,0,0,0.2);
}

.item a.link:hover {
    background: rgba(56,189,248,0.15);
    transform: translateY(-3px);
}

footer {
    text-align: center;
    margin: 40px 0;
    color: #64748b;
}

@media(max-width:600px) {
    nav {
        flex-direction: column;
        gap: 10px;
    }

    .header h1 {
        font-size: 28px;
    }
}
</style>
</head>

<body>

<nav>
    <div class="logo">Downsnap</div>

    <ul>
        <li><a href="/">Home</a></li>
        <li><a href="/about">About</a></li>
        <li><a href="/contact">Contact</a></li>
    </ul>
</nav>

<div class="header">
    <h1>Downsnap Sitemap</h1>
</div>

<div class="container">

<h2>Main Pages</h2>

{% for page in pages %}
<div class="item">
    <a class="link" href="{{ url_for(page.endpoint) }}">
        {{ page.name }}
    </a>
</div>
{% endfor %}

<h2>Blogs</h2>

{% for blog in blogs %}
<div class="item">
    <a class="link" href="{{ url_for('view_blog', slug=blog['slug']) }}">
        {{ blog['title'] }}
    </a>
</div>
{% endfor %}

</div>

<footer>
© 2026 Downsnap. All rights reserved.
</footer>

</body>
</html>
"""


@app.route("/sitemap")
def sitemap():

    pages_list = [
        {"name": "Home", "endpoint": "home"},
        {"name": "About", "endpoint": "about"},
        {"name": "Contact", "endpoint": "contact"},
        {"name": "Terms", "endpoint": "terms"},
        {"name": "Privacy", "endpoint": "privacy"},
        {"name": "Disclaimer", "endpoint": "disclaimer"}
    ]

    try:

        result = (
            supabase.table("blogs")
            .select("slug, title")
            .order("date_posted", desc=True)
            .execute()
        )

        blogs_list = result.data or []

    except Exception:

        logger.exception("HTML sitemap loading failed.")

        blogs_list = []

    return render_template_string(
        SITEMAP_HTML,
        pages=pages_list,
        blogs=blogs_list
    )


# ============================================================
# ERROR HANDLERS
# ============================================================

@app.errorhandler(404)
def page_not_found(error):

    return render_template("404.html"), 404


@app.errorhandler(413)
def file_too_large(error):

    return jsonify({
        "error": "Uploaded file is too large."
    }), 413


# ============================================================
# APPLICATION START
# ============================================================

if __name__ == "__main__":

    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 5000)),
        debug=os.environ.get("FLASK_DEBUG") == "1"
    )
