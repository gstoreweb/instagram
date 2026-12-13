#!/usr/bin/env python3
"""
Automatsko objavljivanje proizvoda sa gstore.rs na Instagram.

Svako pokretanje:
  1. proveri da li je prošlo dovoljno vremena od poslednje objave (config.json),
  2. izabere proizvod koji još nije objavljen (prvo iz izabrani_proizvodi.txt, inače nasumično sa sajta),
  3. napravi sliku za feed (1080x1080) i za Story (1080x1920, natpis "NOVI POST"),
  4. objavi post na Instagram, pa odmah i Story,
  5. upiše proizvod u objavljeno.json da se nikad ne ponovi.

Pokretanje:
  python autopost.py            # normalno (poštuje razmak od 2 dana)
  python autopost.py --force    # objavi odmah, bez obzira na razmak
  python autopost.py --dry-run  # samo napravi slike i tekst, ništa ne objavljuje

Potrebne promenljive okruženja (GitHub Secrets): IG_USER_ID, IG_ACCESS_TOKEN.
"""
from __future__ import annotations

import argparse
import html
import io
import json
import os
import random
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path

import requests
from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent
CONFIG_FILE = ROOT / "config.json"
STATE_FILE = ROOT / "objavljeno.json"
PICKS_FILE = ROOT / "izabrani_proizvodi.txt"
MEDIA_DIR = ROOT / "media"

SITE = "https://www.gstore.rs"
SITEMAP = SITE + "/sitemap.xml"
GRAPH_VERSION = os.environ.get("GRAPH_API_VERSION", "v26.0")
# IG_API=facebook  -> token Facebook stranice (graph.facebook.com), ne ističe
# IG_API=instagram -> token Instagram naloga (graph.instagram.com), 60 dana, skripta ga sama obnavlja
IG_API = (os.environ.get("IG_API") or "facebook").strip().lower()
GRAPH_HOST = "graph.instagram.com" if IG_API == "instagram" else "graph.facebook.com"
GRAPH = f"https://{GRAPH_HOST}/{GRAPH_VERSION}"
UA = {"User-Agent": "Mozilla/5.0 (compatible; gstore-instagram-autopost/1.0)"}

FONT_BOLD_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
]
FONT_REG_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans.ttf",
    "C:/Windows/Fonts/arial.ttf",
]


def log(msg: str) -> None:
    print(msg, flush=True)


# ---------------------------------------------------------------- stanje

def load_json(path: Path, default):
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return default


def save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- sajt

class MetaParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.meta: dict[str, str] = {}

    def handle_starttag(self, tag, attrs):
        if tag != "meta":
            return
        a = dict(attrs)
        key = a.get("property") or a.get("name")
        if key and "content" in a and key not in self.meta:
            self.meta[key] = html.unescape(a["content"] or "").strip()


def fetch_product(url: str) -> dict | None:
    r = requests.get(url, headers=UA, timeout=30)
    if r.status_code != 200:
        return None
    p = MetaParser()
    p.feed(r.text)
    m = p.meta
    name = m.get("og:title", "").strip()
    image = m.get("og:image", "").strip()
    if not name or not image:
        return None
    return {
        "url": m.get("og:url") or url,
        "name": name,
        "description": m.get("og:description") or m.get("description") or "",
        "image": image,
        "brand": m.get("product:brand", ""),
        "in_stock": m.get("product:availability", "").lower() in ("in stock", "instock", "available for order"),
    }


def sitemap_urls() -> list[str]:
    idx = requests.get(SITEMAP, headers=UA, timeout=30).text
    return re.findall(r"<loc>\s*(.*?)\s*</loc>", idx)


def random_product_urls(n_sitemaps: int = 3) -> list[str]:
    subs = sitemap_urls()
    random.shuffle(subs)
    urls: list[str] = []
    for s in subs[:n_sitemaps]:
        t = requests.get(s, headers=UA, timeout=60).text
        urls += [u for u in re.findall(r"<loc>\s*(.*?)\s*</loc>", t) if "/artikal/" in u]
    random.shuffle(urls)
    return urls


def pick_product(cfg: dict, posted: set[str]) -> dict:
    ignore = [w.lower() for w in cfg.get("ignorisi_reci", [])]
    only_stock = cfg.get("samo_proizvodi_na_stanju", True)

    def ok(prod: dict | None, from_list: bool) -> bool:
        if not prod or prod["url"] in posted:
            return False
        if from_list:
            return True  # ručno izabrane objavljujemo bez dodatnih filtera
        if only_stock and not prod["in_stock"]:
            return False
        return not any(w in prod["name"].lower() for w in ignore)

    # 1) Ručno izabrani proizvodi imaju prednost (jedan URL po redu)
    if PICKS_FILE.exists():
        for line in PICKS_FILE.read_text(encoding="utf-8").splitlines():
            u = line.strip()
            if not u or u.startswith("#") or u in posted:
                continue
            prod = fetch_product(u)
            if ok(prod, True):
                log(f"Izabran proizvod sa liste: {u}")
                return prod
            log(f"Preskačem (ne mogu da pročitam ili je već objavljen): {u}")

    # 2) Nasumično sa sajta
    tried = 0
    for u in random_product_urls():
        if u in posted:
            continue
        tried += 1
        if tried > 80:
            break
        try:
            prod = fetch_product(u)
        except requests.RequestException:
            continue
        if ok(prod, False):
            log(f"Izabran nasumičan proizvod: {u}")
            return prod
        time.sleep(0.3)
    raise SystemExit("Nisam našao odgovarajući proizvod (na stanju, sa slikom, neobjavljen).")


# ---------------------------------------------------------------- tekst

def hashtag(word: str) -> str:
    w = re.sub(r"[^0-9a-zA-ZčćšžđČĆŠŽĐ]", "", word)
    return "#" + w.lower() if w else ""


def build_caption(cfg: dict, prod: dict) -> str:
    desc = re.sub(r"\s+", " ", prod["description"]).strip()
    limit = int(cfg.get("max_duzina_opisa_proizvoda", 300))
    if len(desc) > limit:
        desc = desc[:limit].rsplit(" ", 1)[0].rstrip(",.;:-") + "…"
    tags = []
    if prod.get("brand"):
        tags.append(hashtag(prod["brand"]))
    tags += cfg.get("hashtagovi_uvek", [])
    tags = list(dict.fromkeys(t for t in tags if t))[:25]
    caption = cfg["opis_template"].format(
        naziv=prod["name"], opis=desc, hashtagovi=" ".join(tags), link=prod["url"]
    )
    return caption[:2200]  # Instagram limit


# ---------------------------------------------------------------- slike

def font(candidates: list[str], size: int):
    for c in candidates:
        if Path(c).exists():
            return ImageFont.truetype(c, size)
    return ImageFont.load_default(size=size)


def download_image(url: str) -> Image.Image:
    r = requests.get(url, headers=UA, timeout=60)
    r.raise_for_status()
    img = Image.open(io.BytesIO(r.content))
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        bg = Image.new("RGB", img.size, "white")
        bg.paste(img, mask=img.split()[-1])
        return bg
    return img.convert("RGB")


def make_feed(img: Image.Image) -> Image.Image:
    size = 1080
    canvas = Image.new("RGB", (size, size), "white")
    p = img.copy()
    p.thumbnail((int(size * 0.92), int(size * 0.92)), Image.LANCZOS)
    canvas.paste(p, ((size - p.width) // 2, (size - p.height) // 2))
    return canvas


def centered(draw, text, y, fnt, fill, width=1080):
    w = draw.textlength(text, font=fnt)
    draw.text(((width - w) / 2, y), text, font=fnt, fill=fill)


def make_story(img: Image.Image, cfg: dict) -> Image.Image:
    W, H = 1080, 1920
    bg = img.copy().resize((W, H), Image.LANCZOS).filter(ImageFilter.GaussianBlur(40))
    bg = Image.blend(bg, Image.new("RGB", (W, H), (15, 15, 20)), 0.55)
    d = ImageDraw.Draw(bg)

    # bela kartica sa proizvodom
    card = 860
    cx, cy = (W - card) // 2, 520
    d.rounded_rectangle([cx, cy, cx + card, cy + card], radius=40, fill="white")
    p = img.copy()
    p.thumbnail((card - 80, card - 80), Image.LANCZOS)
    bg.paste(p, (cx + (card - p.width) // 2, cy + (card - p.height) // 2))

    # natpisi
    badge_f = font(FONT_BOLD_CANDIDATES, 110)
    sub_f = font(FONT_REG_CANDIDATES, 54)
    url_f = font(FONT_BOLD_CANDIDATES, 58)
    title = cfg.get("story_naslov", "NOVI POST")
    tw = d.textlength(title, font=badge_f)
    bx0, by0 = (W - tw) / 2 - 50, 220
    d.rounded_rectangle([bx0, by0, bx0 + tw + 100, by0 + 160], radius=30, fill=(230, 30, 60))
    centered(d, title, by0 + 18, badge_f, "white")
    centered(d, cfg.get("story_podnaslov", ""), 420, sub_f, "white")
    centered(d, cfg.get("story_dno", ""), 1530, url_f, "white")
    return bg


def save_jpeg(img: Image.Image, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, "JPEG", quality=90, optimize=True)


# ---------------------------------------------------------------- git (javni link za slike)

def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout.strip()


def publish_media_to_repo(files: list[Path], msg: str) -> dict[Path, str]:
    """Commit-uje slike u repo i vraća javne raw.githubusercontent.com linkove."""
    repo = os.environ["GITHUB_REPOSITORY"]
    # obriši stare slike (zadrži samo nove), da repo ne raste
    for old in MEDIA_DIR.glob("*.jpg"):
        if old not in files:
            old.unlink()
    git("add", "-A", "media")
    git("commit", "-m", msg)
    git("push")
    sha = git("rev-parse", "HEAD")
    urls = {f: f"https://raw.githubusercontent.com/{repo}/{sha}/media/{f.name}" for f in files}
    for u in urls.values():  # sačekaj da link proradi
        for _ in range(20):
            if requests.head(u, timeout=20).status_code == 200:
                break
            time.sleep(3)
        else:
            raise SystemExit(f"Slika nije javno dostupna: {u}\nDa li je repozitorijum javan (Public)?")
    return urls


# ---------------------------------------------------------------- Instagram

def graph(method: str, path: str, **params):
    params["access_token"] = os.environ["IG_ACCESS_TOKEN"]
    r = requests.request(method, f"{GRAPH}/{path}", data=params if method == "POST" else None,
                         params=params if method == "GET" else None, timeout=60)
    data = r.json()
    if "error" in data:
        raise SystemExit(f"Instagram API greška: {json.dumps(data['error'], ensure_ascii=False)}")
    return data


def ig_publish(**container_params) -> str:
    ig = os.environ["IG_USER_ID"]
    cid = graph("POST", f"{ig}/media", **container_params)["id"]
    for _ in range(30):
        status = graph("GET", cid, fields="status_code").get("status_code")
        if status == "FINISHED":
            break
        if status in ("ERROR", "EXPIRED"):
            raise SystemExit(f"Instagram nije prihvatio sliku (status {status}).")
        time.sleep(5)
    return graph("POST", f"{ig}/media_publish", creation_id=cid)["id"]


def refresh_instagram_token() -> None:
    """Za Instagram Login token: produži ga na novih 60 dana i upiši u GitHub Secret."""
    if IG_API != "instagram":
        return
    r = requests.get("https://graph.instagram.com/refresh_access_token",
                     params={"grant_type": "ig_refresh_token",
                             "access_token": os.environ["IG_ACCESS_TOKEN"]}, timeout=30)
    data = r.json()
    new = data.get("access_token")
    if not new:
        log(f"Napomena: obnova tokena nije uspela ({data.get('error', {}).get('message', data)}).")
        return
    days = int(data.get("expires_in", 0)) // 86400
    os.environ["IG_ACCESS_TOKEN"] = new
    pat, repo = os.environ.get("GH_PAT"), os.environ.get("GITHUB_REPOSITORY")
    if not pat or not repo:
        log(f"Token obnovljen ({days} dana), ali GH_PAT nije podešen pa novi token nije sačuvan.")
        return
    from base64 import b64encode
    from nacl import encoding, public
    h = {"Authorization": f"Bearer {pat}", "Accept": "application/vnd.github+json"}
    key = requests.get(f"https://api.github.com/repos/{repo}/actions/secrets/public-key", headers=h, timeout=30)
    key.raise_for_status()
    k = key.json()
    box = public.SealedBox(public.PublicKey(k["key"].encode(), encoding.Base64Encoder()))
    enc = b64encode(box.encrypt(new.encode())).decode()
    put = requests.put(f"https://api.github.com/repos/{repo}/actions/secrets/IG_ACCESS_TOKEN",
                       headers=h, json={"encrypted_value": enc, "key_id": k["key_id"]}, timeout=30)
    if put.status_code in (201, 204):
        log(f"Token obnovljen i sačuvan (važi još {days} dana).")
    else:
        log(f"UPOZORENJE: token obnovljen, ali nije sačuvan u GitHub ({put.status_code}). Proverite GH_PAT.")


# ---------------------------------------------------------------- main

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="objavi odmah, ignoriši razmak")
    ap.add_argument("--dry-run", action="store_true", help="ne objavljuj ništa, samo napravi slike i tekst")
    ap.add_argument("--url", default=os.environ.get("URL") or None,
                    help="objavi baš ovaj proizvod (URL sa gstore.rs)")
    args = ap.parse_args()

    if not args.dry_run:
        refresh_instagram_token()

    cfg = load_json(CONFIG_FILE, {})
    state = load_json(STATE_FILE, {"objave": []})
    posted = {o["url"] for o in state["objave"]}

    if state["objave"] and not (args.force or args.dry_run or args.url):
        last = datetime.fromisoformat(state["objave"][-1]["vreme"])
        gap = timedelta(hours=float(cfg.get("razmak_izmedju_postova_sati", 46)))
        if datetime.now(timezone.utc) - last < gap:
            log(f"Poslednja objava {last:%d.%m. %H:%M} UTC, još nije vreme. Preskačem.")
            return

    if args.url:
        prod = fetch_product(args.url)
        if not prod:
            raise SystemExit(f"Ne mogu da pročitam proizvod: {args.url}")
    else:
        prod = pick_product(cfg, posted)

    caption = build_caption(cfg, prod)
    img = download_image(prod["image"])
    slug = re.sub(r"[^a-z0-9-]", "", prod["url"].rstrip("/").rsplit("/", 1)[-1].lower())[:60] or "proizvod"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M")
    feed_path = MEDIA_DIR / f"{stamp}-{slug}-post.jpg"
    story_path = MEDIA_DIR / f"{stamp}-{slug}-story.jpg"
    save_jpeg(make_feed(img), feed_path)
    save_jpeg(make_story(img, cfg), story_path)

    log("\n--- OPIS POSTA ---\n" + caption + "\n------------------")
    if args.dry_run:
        log(f"Probni rad: slike su u {feed_path} i {story_path}. Ništa nije objavljeno.")
        return

    urls = publish_media_to_repo([feed_path, story_path], f"Slike za Instagram: {prod['name']}")

    post_id = ig_publish(image_url=urls[feed_path], caption=caption)
    log(f"Post objavljen (id {post_id}).")

    story_id = None
    try:
        story_id = ig_publish(image_url=urls[story_path], media_type="STORIES")
        log(f"Story objavljen (id {story_id}).")
    except SystemExit as e:  # post je već gore; ne ponavljaj ga zbog greške na Story-ju
        log(f"UPOZORENJE: post je objavljen, ali Story nije: {e}")

    state["objave"].append({
        "vreme": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "url": prod["url"],
        "naziv": prod["name"],
        "post_id": post_id,
        "story_id": story_id,
    })
    save_state(state)
    git("add", STATE_FILE.name)
    git("commit", "-m", f"Objavljeno: {prod['name']}")
    git("push")
    if story_id is None:
        sys.exit(1)  # da GitHub pošalje mejl o grešci


if __name__ == "__main__":
    main()
