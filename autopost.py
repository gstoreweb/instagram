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
import shutil
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path

import requests
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent
CONFIG_FILE = ROOT / "config.json"
STATE_FILE = ROOT / "objavljeno.json"
PICKS_FILE = ROOT / "izabrani_proizvodi.txt"
MEDIA_DIR = ROOT / "media"   # slike objavljenih postova (javni link za Instagram)
OUT_DIR = ROOT / "izlaz"     # slike samo ovog pokretanja (za pregled)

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


NO_BRAND = {"nedefinisan", "nedefinisano", "nedefinisana", "undefined", "unknown", "n/a", "-", "bez brenda", "ostalo"}


def clean_brand(b: str) -> str:
    """Brend 'Nedefinisan' i slično = bez brenda (ni logo ni tekst na slici)."""
    b = (b or "").strip()
    return "" if b.lower() in NO_BRAND else b


_FETCHED: dict[str, dict | None] = {}


def fetch_product(url: str) -> dict | None:
    if url in _FETCHED:
        return dict(_FETCHED[url]) if _FETCHED[url] else None
    _FETCHED[url] = prod = _fetch_product(url)
    return dict(prod) if prod else None


def _fetch_product(url: str) -> dict | None:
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
    def num(k):
        try:
            return int(float(m.get(k, "").replace(",", ".")))
        except ValueError:
            return None
    price, sale = num("product:price:amount"), num("product:sale_price:amount")
    # kategorija = poslednja stavka u "Početna > ... > Hladnjaci"
    crumbs = re.findall(r"breadcrumb-item['\"]>\s*<a href=['\"]([^'\"]+)['\"]>([^<]+)<", r.text)
    cat_url, cat_name = (crumbs[-1][0], html.unescape(crumbs[-1][1]).strip()) if len(crumbs) > 1 else ("", "")
    return {
        # rotiramo po glavnoj kategoriji sajta (npr. "komponente-i-mrezna-oprema"), da susedni postovi ne liče
        "kategorija": cat_url.split("gstore.rs/", 1)[-1].strip("/").split("/")[0],
        "podkategorija": cat_url.split("gstore.rs/", 1)[-1].strip("/"),
        "kategorija_naziv": cat_name,
        "price": sale or price,
        "old_price": price if (sale and price and sale < price) else None,
        "url": m.get("og:url") or url,
        "name": name,
        "description": m.get("og:description") or m.get("description") or "",
        "image": image,
        "brand": clean_brand(m.get("product:brand", "")),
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


def list_urls(path: str, pages: int) -> list[str]:
    """Linkovi artikala sa liste na sajtu (sortirano po najnovijem)."""
    sess = requests.Session()
    sess.headers.update(UA)
    sess.get(SITE + "/sortiranje/news", timeout=30)  # sajt pamti sortiranje u sesiji
    urls: list[str] = []
    for page in range(1, pages + 1):
        r = sess.get(f"{SITE}{path}?page={page}", timeout=30)
        if r.status_code != 200:
            break
        found = re.findall(r'https://www\.gstore\.rs/artikal/[a-z0-9-]+', r.text)
        new = [u for u in dict.fromkeys(found) if u not in urls]
        if not new:
            break
        urls += new
    return urls


def newest_urls(n_sitemaps: int = 3) -> list[str]:
    """Najnoviji artikli iz sitemap-a (lista /svi-artikli na sajtu više ne prikazuje artikle).
    Broj slike artikla raste sa svakim novim artiklom, pa je veći broj = noviji artikal.
    Artikli bez prave slike se odmah izbacuju."""
    subs = sitemap_urls()
    items: list[tuple[int, str]] = []
    for sm in subs[-n_sitemaps:]:
        t = requests.get(sm, headers=UA, timeout=60).text
        for block in re.findall(r"<url>(.*?)</url>", t, re.S):
            loc = re.search(r"<loc>\s*(https://www\.gstore\.rs/artikal/[^<\s]+)\s*</loc>", block)
            img = re.search(r"/images/products/big/(\d+)\.", block)
            if loc and img:
                items.append((int(img.group(1)), loc.group(1)))
    items.sort(reverse=True)
    return list(dict.fromkeys(u for _, u in items))


NOT_CATEGORY = {"images", "files", "css", "js", "public", "artikal", "sortiranje", "limit", "prikaz", "filter-lager",
                "blog", "tip", "brendovi", "akcija", "svi-artikli", "korpa", "prijava", "registracija", "kontakt"}


def leaf_categories() -> list[str]:
    """Krajnje kategorije iz menija sajta, npr. 'kucni-aparati/usisivaci/standardni-usisivaci'."""
    t = requests.get(SITE + "/", headers=UA, timeout=30).text
    paths = set()
    for p in re.findall(r'href=["\']https://www\.gstore\.rs/([a-z0-9-]+(?:/[a-z0-9-]+)+)/?["\'?#]', t):
        if p.split("/")[0] not in NOT_CATEGORY:
            paths.add(p)
    return sorted(p for p in paths if not any(o.startswith(p + "/") for o in paths))


_PRETRAGE = {"broj": 0}  # koliko puta je tražena zvanična slika u ovom pokretanju (trošak)


def pick_product(cfg: dict, posted: set[str], kind: str, randomize: bool = False,
                 avoid_cats: set[str] | None = None, strict_kind: bool = False,
                 avoid_top: str = "") -> dict | None:
    """avoid_cats: krajnje kategorije koje su već bile u ovom krugu; avoid_top: glavna kategorija prethodnog posta."""
    """kind: 'novo' (najnoviji artikli) ili 'akcija'."""
    ignore = [w.lower() for w in cfg.get("ignorisi_reci", [])]
    only_stock = cfg.get("samo_proizvodi_na_stanju", True)
    official = bool(cfg.get("zvanicna_slika", True)) and bool(os.environ.get("ANTHROPIC_API_KEY", "").strip())

    def ok(prod: dict | None, from_list: bool, need_sale: bool | None = False) -> bool:
        if not prod or prod["url"] in posted:
            return False
        if not from_list:  # ručno izabrane objavljujemo bez ovih filtera
            if avoid_cats and prod.get("podkategorija") in avoid_cats:
                return False
            if avoid_top and prod.get("kategorija") == avoid_top:
                return False
            if any((prod.get("podkategorija") or "").startswith(e.strip("/"))
                   for e in cfg.get("izuzete_kategorije", [])):
                return False
            if only_stock and not prod["in_stock"]:
                return False
            if any(w in prod["name"].lower() for w in ignore):
                return False
            if need_sale and not prod["old_price"]:
                return False
            if need_sale is None and prod["old_price"]:  # "najnovije": samo artikli koji NISU na akciji
                return False
        if official:
            # svaki post sa zvaničnom slikom proizvođača; ako je nema ili nije sigurno -> sledeći artikal
            if prod["url"] not in _ZVANICNE:
                if _PRETRAGE["broj"] >= int(cfg.get("max_pretraga_slike", 12)):
                    return False
                if _PRETRAGE.get("kategorija", 0) >= 2:
                    return False
                _PRETRAGE["broj"] += 1
                _PRETRAGE["kategorija"] = _PRETRAGE.get("kategorija", 0) + 1
            found = nadji_zvanicnu_sliku(prod)
            if not found:
                log(f"Preskačem (nema sigurne zvanične slike): {prod['url']}")
                return False
            prod["image"], prod["_img"] = found
            return True
        prod["_img"] = load_valid_image(prod["image"])
        if prod["_img"] is None:
            log(f"Preskačem (nema prave slike): {prod['url']}")
            return False
        if not ai_slika_odgovara(prod["name"], prod["_img"]):
            log(f"Preskačem (slika ne odgovara artiklu): {prod['url']} slika: {prod['image']}")
            return False
        return True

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

    def try_urls(urls: list[str], need_sale: bool | None, label: str, limit: int = 60) -> dict | None:
        tried = 0
        for u in urls:
            if u in posted:
                continue
            tried += 1
            if tried > limit:
                break
            try:
                prod = fetch_product(u)
            except requests.RequestException:
                continue
            if ok(prod, False, need_sale):
                log(f"Izabran proizvod ({label}): {u}  slika: {prod['image']}")
                return prod
            time.sleep(0.3)
        return None

    # 2) Akcija ili najnoviji artikli, naizmenično
    order = ["akcija", "novo"] if kind == "akcija" else ["novo", "akcija"]
    if strict_kind:  # samo traženi tip (naizmeničnost akcija / sa cenom je važnija od svega)
        order = order[:1]
    for k in order:
        try:
            if k == "akcija":
                urls = list_urls("/akcija", 10)
                random.shuffle(urls)
                _PRETRAGE["kategorija"] = -99
                prod = try_urls(urls, True, "akcija")
            else:
                # artikal sa cenom: iz krajnje kategorije koja još nije bila u ovom krugu
                excluded = [e.strip("/") for e in cfg.get("izuzete_kategorije", [])]
                leaves = [c for c in leaf_categories()
                          if c not in (avoid_cats or set()) and c.split("/")[0] != avoid_top
                          and not any(c == e or c.startswith(e + "/") for e in excluded)]
                random.shuffle(leaves)
                log(f"Krajnjih kategorija za izbor: {len(leaves)}")
                prod = None
                for leaf in leaves[:25]:
                    if _PRETRAGE["broj"] >= int(cfg.get("max_pretraga_slike", 10)):
                        break
                    urls = list_urls("/" + leaf, 2)
                    if urls:
                        # najviše 2 pretrage zvanične slike po kategoriji, pa sledeća kategorija
                        _PRETRAGE["kategorija"] = 0
                        prod = try_urls(urls, None, f"kategorija {leaf}", limit=15)
                    if prod:
                        break
        except requests.RequestException as e:
            log(f"Lista {k} nije dostupna: {e}")
            prod = None
        if prod:
            prod["kind"] = "akcija" if prod["old_price"] else "novo"
            return prod
        log(f"Na listi '{k}' nema odgovarajućeg proizvoda, probam dalje.")

    if strict_kind:
        return None
    # 3) Rezerva: nasumično sa sajta
    prod = try_urls(random_product_urls(), False, "nasumično", 80)
    if prod:
        prod["kind"] = "akcija" if prod["old_price"] else "novo"
        return prod
    return None


# ---------------------------------------------------------------- tekst

def hashtag(word: str) -> str:
    w = re.sub(r"[^0-9a-zA-ZčćšžđČĆŠŽĐ]", "", word)
    return "#" + w.lower() if w else ""


def show_price(prod: dict) -> bool:
    """Cena se prikazuje samo za artikle koji NISU na akciji (ili ako je ručno zadata)."""
    return bool(prod.get("price")) and (not prod.get("old_price") or prod.get("_force_price", False))


def fmt_price(v: int | None) -> str:
    return f"{v:,}".replace(",", ".") + " RSD" if v else ""


SKIP_SPEC = ("stanje", "garancija", "šifra", "sifra", "ean", "bar kod", "barkod")


def spec_pairs(text: str) -> list[tuple[str, str]]:
    """Specifikacija sa sajta često dođe slepljena ("BLACKStanje: novoGarancija:24 meseca").
    Razdvajamo je na parove naziv: vrednost."""
    t = re.sub(r"\s+", " ", text or "").strip()
    t = re.sub(r"(?<=\S)(?=[A-ZČĆŠŽĐ][a-zčćšžđ]+(?: [a-zčćšžđ]+){0,2}:)|(?<=\S)(?<![A-Z])(?=[A-Z]{2,5}:)", "\n", t)
    pairs = []
    for line in t.split("\n"):
        if ":" not in line:
            continue
        k, v = (x.strip() for x in line.split(":", 1))
        if k and v and len(k) < 30 and not k.lower().startswith(SKIP_SPEC):
            pairs.append((k, v))
    return pairs


def opis_iz_specifikacije(prod: dict) -> str:
    """Rezervni opis bez veštačke inteligencije: kratka rečenica + najvažnije stavke."""
    ime = prod["name"]
    lines = [f"Predstavljamo {ime} – proverenog kvaliteta, dostupan u G Store-u."]
    pairs = spec_pairs(prod.get("description", ""))[:4]
    if pairs:
        lines.append("")
        lines += [f"✅ {k}: {v}" for k, v in pairs]
    else:
        d = re.sub(r"\s+", " ", prod.get("description", "")).strip()
        if d and d.lower() not in ime.lower() and not re.search(r"[a-zčćšžđ][A-ZČĆŠŽĐ]", d):  # ne ponavljaj naziv, ne slepljen tekst
            lines.append("")
            lines.append(d[:250].rsplit(" ", 1)[0] + ("…" if len(d) > 250 else ""))
    return "\n".join(lines)


def ai_opis(prod: dict) -> str | None:
    """Kratak, zanimljiv opis proizvoda (Claude). Radi samo ako postoji ANTHROPIC_API_KEY."""
    if not os.environ.get("ANTHROPIC_API_KEY", "").strip():
        return None
    try:
        import anthropic
        client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"].strip())
        prompt = (
            "Napiši opis za Instagram post prodavnice tehnike G Store, na srpskom jeziku, latinicom.\n"
            "Proizvod: " + prod["name"] + "\n"
            "Podaci sa sajta (mogu biti slepljeni): " + (prod.get("description") or "")[:1500] + "\n\n"
            "Pravila: 2 do 4 kratke rečenice, prirodno i zanimljivo za kupce – čemu proizvod služi, "
            "šta je dobro kod njega, za koga je. Najviše 2 emodžija. Bez cene, bez heštega, bez linkova, "
            "bez naslova, bez reči 'novo' i bez stanja/garancije. Ne izmišljaj tehničke podatke kojih nema u opisu. "
            "Vrati samo tekst opisa."
        )
        r = client.beta.messages.create(
            model=os.environ.get("CLAUDE_MODEL", "claude-opus-5-5"),
            max_tokens=2000,
            output_config={"effort": "low"},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            messages=[{"role": "user", "content": prompt}],
        )
        if r.stop_reason == "refusal":
            return None
        text = "".join(b.text for b in r.content if b.type == "text").strip()
        return text[:900] or None
    except Exception as e:  # opis nikad ne sme da obori objavu
        log(f"AI opis nije uspeo ({e}), koristim rezervni opis.")
        return None


def build_caption(cfg: dict, prod: dict) -> str:
    if prod.get("_opis"):  # jednokratni opis za ovaj post
        desc = prod["_opis"].strip()
    else:
        desc = ai_opis(prod) or opis_iz_specifikacije(prod)
    if prod.get("_dodatak"):
        desc += "\n\n" + prod["_dodatak"].strip()
    tags = []
    if prod.get("brand"):
        tags.append(hashtag(prod["brand"]))
    tags += cfg.get("hashtagovi_uvek", [])
    tags = list(dict.fromkeys(t for t in tags if t))[:25]
    if show_price(prod) and prod.get("old_price"):
        cena = f"🔥 AKCIJA: {fmt_price(prod['price'])} (umesto {fmt_price(prod['old_price'])})"
    elif show_price(prod):
        cena = f"💰 Cena: {fmt_price(prod['price'])}"
    elif prod.get("old_price"):
        cena = "🔥 AKCIJA! Pogledajte akcijsku cenu na www.gstore.rs"
    else:
        cena = ""
    caption = cfg["opis_template"].format(
        naziv=prod["name"], opis=desc, hashtagovi=" ".join(tags), link=prod["url"], cena=cena
    )
    caption = re.sub(r"\n{3,}", "\n\n", caption)
    return caption[:2200]  # Instagram limit


# ---------------------------------------------------------------- slike (G Store dizajn)

FONTS = ROOT / "fonts"
RED_CENTER = (247, 84, 94)   # boje uzete sa G Store primera
RED_EDGE = (228, 8, 22)
GREEN = (8, 236, 2)
DARK = (17, 17, 17)
PILL = (252, 252, 252)
LOGO = ROOT / "assets" / "logo.png"


def font(weight: str, size: int):
    f = FONTS / f"Poppins-{weight}.ttf"
    if f.exists():
        return ImageFont.truetype(str(f), size)
    for c in FONT_BOLD_CANDIDATES if weight in ("Bold", "SemiBold") else FONT_REG_CANDIDATES:
        if Path(c).exists():
            return ImageFont.truetype(c, size)
    return ImageFont.load_default(size=size)


def download_image(url: str) -> Image.Image:
    r = requests.get(url, headers=UA, timeout=60)
    r.raise_for_status()
    return Image.open(io.BytesIO(r.content)).convert("RGBA")


PLACEHOLDER_WORDS = ("no-image", "noimage", "no_image", "no-product", "noproduct", "no_product", "placeholder",
                     "default", "nema-slike", "nema_slike", "logo", "missing", "coming-soon", "dummy", "blank")


def load_valid_image(url: str) -> Image.Image | None:
    """Vrati sliku proizvoda ili None ako slike nema / nije prava slika proizvoda."""
    if not url or any(w in url.lower().rsplit("/", 1)[-1] for w in PLACEHOLDER_WORDS):
        log(f"Nema prave slike (zamenska slika): {url}")
        return None
    # na gstore.rs prave slike proizvoda su uvek u /images/products/ ; sve ostalo je zamenska slika sajta
    if "gstore.rs" in url and "/images/products/" not in url:
        log(f"Nema prave slike (nije slika proizvoda): {url}")
        return None
    try:
        img = download_image(url)
    except Exception:
        return None
    if min(img.size) < 300:
        return None  # premala slika
    rgb = Image.new("RGB", img.size, "white")
    rgb.paste(img, mask=img.getchannel("A"))
    r_, g_, b_ = rgb.split()
    mn = ImageChops.darker(ImageChops.darker(r_, g_), b_)
    content = sum(mn.point(lambda v: 255 if v < 235 else 0).histogram()[255:]) / (img.width * img.height)
    if content < 0.03:
        return None  # skoro prazna (bela) slika
    return img


def ai_slika_odgovara(name: str, img: Image.Image) -> bool:
    """Proverava (Claude) da li slika zaista prikazuje proizvod iz naziva.
    Sajt ponekad ima pogrešnu sliku (npr. laptop kod filtera za prečišćivač).
    Bez ključa ili ako provera ne uspe, vraća True da ne blokira objavu."""
    if not os.environ.get("ANTHROPIC_API_KEY", "").strip():
        return True
    try:
        import base64
        import anthropic
        small = img.convert("RGB")
        small.thumbnail((512, 512))
        buf = io.BytesIO()
        small.save(buf, "JPEG", quality=85)
        client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"].strip())
        r = client.beta.messages.create(
            model=os.environ.get("CLAUDE_MODEL", "claude-opus-5-5"),
            max_tokens=1000,
            output_config={"effort": "low"},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            messages=[{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                             "data": base64.standard_b64encode(buf.getvalue()).decode()}},
                {"type": "text", "text": (
                    f"Ovo je slika iz web prodavnice za artikal: \"{name}\".\n"
                    "Da li slika prikazuje taj artikal (ili njegovo pakovanje)? Ako prikazuje neki potpuno drugi "
                    "proizvod, zamensku sliku, logo ili tekst umesto proizvoda, odgovor je NE. "
                    "Odgovori samo jednom rečju: DA ili NE.")},
            ]}],
        )
        text = "".join(b.text for b in r.content if b.type == "text").strip().upper()
        if r.stop_reason != "refusal" and text.startswith("NE"):
            return False
        return True
    except Exception as e:
        log(f"AI provera slike nije uspela ({e}), nastavljam.")
        return True


def _ai_zvanicna_stranica(prod: dict) -> str | None:
    """Claude sa web pretragom nalazi zvaničnu stranicu proizvoda kod proizvođača."""
    import anthropic
    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"].strip())
    prompt = (
        f"Proizvod iz naše prodavnice: \"{prod['name']}\" (brend: {prod.get('brand') or 'nepoznat'}).\n"
        "Pronađi stranicu baš ovog proizvoda (isti model) na ZVANIČNOM sajtu proizvođača/brenda. "
        "Ne prodavnice, ne marketplace, ne gstore.rs. Regionalna verzija zvaničnog sajta je u redu.\n"
        "Na kraju napiši tačno jedan red JSON: {\"stranica\": \"<link ili prazno>\", \"sigurno\": true/false}. "
        "sigurno=true samo ako je to zvanični sajt proizvođača i stranica je za ovaj model."
    )
    messages = [{"role": "user", "content": prompt}]
    tools = [{"type": "web_search_20260318", "name": "web_search", "max_uses": 3}]
    r = None
    for _ in range(3):  # pause_turn: nastavi dok ne završi
        r = client.beta.messages.create(
            model=os.environ.get("CLAUDE_MODEL", "claude-opus-5-5"),
            max_tokens=6000,
            output_config={"effort": "low"},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            tools=tools,
            messages=messages,
        )
        if r.stop_reason != "pause_turn":
            break
        messages.append({"role": "assistant", "content": r.content})
    if r is None or r.stop_reason == "refusal":
        return None
    text = "".join(b.text for b in r.content if b.type == "text")
    found = re.findall(r"\{[^{}]*\"stranica\"[^{}]*\}", text)
    if not found:
        log(f"AI nije vratio stranicu: {text[-200:]!r}")
        return None
    data = json.loads(found[-1])
    page = (data.get("stranica") or "").strip()
    if not data.get("sigurno") or not page.startswith("http") or "gstore.rs" in page:
        log(f"Nema sigurne zvanične stranice ({page or '-'}).")
        return None
    return page


def _slike_sa_stranice(page: str) -> list[str]:
    """og:image pa ostale velike slike sa stranice proizvođača."""
    from urllib.parse import urljoin
    r = requests.get(page, headers=UA, timeout=30)
    r.raise_for_status()
    t = r.text
    urls: list[str] = []
    for pat in (r'<meta[^>]+(?:property|name)=["\'](?:og:image(?::secure_url)?|twitter:image)["\'][^>]*content=["\']([^"\']+)',
                r'<meta[^>]+content=["\']([^"\']+)["\'][^>]*(?:property|name)=["\'](?:og:image|twitter:image)["\']',
                r'(?:src|data-src|data-original|href)=["\']([^"\'\s]+?\.(?:jpe?g|png|webp)(?:\?[^"\'\s]*)?)["\']'):
        for u in re.findall(pat, t, re.I):
            u = urljoin(page, html.unescape(u.strip()))
            low = u.lower()
            if u.startswith("http") and u not in urls and not any(
                    w in low for w in ("icon", "sprite", "logo", "favicon", "banner", "share", "avatar", "flag")):
                urls.append(u)
    return urls


_ZVANICNE: dict = {}


def nadji_zvanicnu_sliku(prod: dict) -> tuple[str, Image.Image] | None:
    if prod["url"] not in _ZVANICNE:  # ista pretraga se ne plaća dva puta u istom pokretanju
        _ZVANICNE[prod["url"]] = _nadji_zvanicnu_sliku(prod)
    return _ZVANICNE[prod["url"]]


def _nadji_zvanicnu_sliku(prod: dict) -> tuple[str, Image.Image] | None:
    """Zvanična slika proizvoda: AI nađe stranicu proizvođača, mi sa nje uzmemo slike
    i prva koja prođe AI proveru (prikazuje baš ovaj artikal) se koristi. Inače None."""
    if not os.environ.get("ANTHROPIC_API_KEY", "").strip():
        return None
    try:
        page = _ai_zvanicna_stranica(prod)
        if not page:
            return None
        cands = _slike_sa_stranice(page)
        log(f"Zvanična stranica: {page} ({len(cands)} slika)")
        for u in cands[:6]:
            img = load_valid_image(u)
            if img is not None and ai_slika_odgovara(prod["name"], img):
                log(f"Zvanična slika: {u}")
                return u, img
        log("Na zvaničnoj stranici nema slike koja sigurno prikazuje ovaj artikal.")
    except Exception as e:
        log(f"Pretraga zvanične slike nije uspela ({e}).")
    return None

_REMBG = None


def ml_cutout(img: Image.Image) -> Image.Image | None:
    """Uklanjanje pozadine pomoću AI modela (rembg). None ako nije dostupno."""
    global _REMBG
    try:
        from rembg import new_session, remove
        if _REMBG is None:
            _REMBG = new_session("isnet-general-use")
        rgb = Image.new("RGB", img.size, "white")
        rgb.paste(img, mask=img.getchannel("A"))
        return remove(rgb, session=_REMBG).convert("RGBA")
    except Exception as e:  # model nije instaliran ili je pukao
        log(f"Napomena: AI uklanjanje pozadine nije uspelo ({e}).")
        return None


def fill_small_holes(alpha: Image.Image, max_frac: float = 0.02) -> Image.Image:
    """Popuni male providne rupe unutar proizvoda (da se crvena ne vidi kroz proizvod)."""
    w, h = alpha.size
    m = alpha.point(lambda v: 255 if v > 128 else 0)
    outside = m.copy()
    for x in range(0, w, 3):
        for y in (0, h - 1):
            if outside.getpixel((x, y)) == 0:
                ImageDraw.floodfill(outside, (x, y), 128)
    for y in range(0, h, 3):
        for x in (0, w - 1):
            if outside.getpixel((x, y)) == 0:
                ImageDraw.floodfill(outside, (x, y), 128)
    holes = outside.point(lambda v: 255 if v == 0 else 0)  # providno, a nije spolja
    box = m.getbbox()
    if not box or not holes.getbbox():
        return alpha
    obj_area = (box[2] - box[0]) * (box[3] - box[1])
    # popuni svaku rupu manju od max_frac površine proizvoda
    filled = alpha.copy()
    hp = holes.load()
    for y in range(0, h, 2):
        for x in range(0, w, 2):
            if hp[x, y] == 255:
                before = holes.histogram()[255]
                ImageDraw.floodfill(holes, (x, y), 100)
                area = before - holes.histogram()[255]
                if area < max_frac * obj_area:
                    region = holes.point(lambda v: 255 if v == 100 else 0)
                    filled.paste(255, mask=region)
                ImageDraw.floodfill(holes, (x, y), 50)  # obeleži kao obrađeno
    return filled


def cutout(img: Image.Image) -> tuple[Image.Image, bool]:
    """Ukloni pozadinu sa slike proizvoda. Vraća (RGBA slika, uspelo)."""
    img = img.convert("RGBA")
    a = img.getchannel("A")
    if a.getextrema()[0] < 250:  # već ima providnu pozadinu
        return img.crop(img.getbbox() or (0, 0, *img.size)), True
    w, h = img.size
    out = ml_cutout(img)
    if out is not None:
        alpha = out.getchannel("A")
        hist = alpha.histogram()
        solid = sum(hist[200:])
        unsure = sum(hist[30:200])
        cover = solid / (w * h)
        if 0.03 < cover < 0.97 and unsure < 0.25 * max(solid, 1):
            alpha = fill_small_holes(alpha)
            res = img.copy()
            res.putalpha(alpha)
            return res.crop(alpha.point(lambda v: 255 if v > 20 else 0).getbbox() or (0, 0, w, h)), True
        log("AI maska nije pouzdana, proizvod ide na belu karticu.")
        return img, False
    # rezerva bez AI: ukloni samo čisto belo povezano sa ivicom
    rgb = img.convert("RGB")
    r_, g_, b_ = rgb.split()
    mn = ImageChops.darker(ImageChops.darker(r_, g_), b_)
    mask = mn.point(lambda v: 255 if v >= 250 else 0)
    for x in list(range(0, w, 4)) + [w - 1]:
        for y in (0, h - 1):
            if mask.getpixel((x, y)) == 255:
                ImageDraw.floodfill(mask, (x, y), 128)
    for y in range(0, h, 4):
        for x in (0, w - 1):
            if mask.getpixel((x, y)) == 255:
                ImageDraw.floodfill(mask, (x, y), 128)
    bg = mask.point(lambda v: 255 if v == 128 else 0)
    if sum(bg.histogram()[255:]) / (w * h) < 0.08:
        return img, False
    alpha = fill_small_holes(Image.eval(bg, lambda v: 255 - v)).filter(ImageFilter.GaussianBlur(1.0))
    img.putalpha(alpha)
    return img.crop(alpha.point(lambda v: 255 if v > 20 else 0).getbbox() or (0, 0, w, h)), True


def red_background(W: int, H: int, cy: int | None = None, R: int = 640) -> Image.Image:
    """Crvena pozadina sa svetlijim sjajem u sredini (kao na G Store objavama)."""
    cy = H // 2 if cy is None else cy
    k = 4
    w, h = W // k, H // k
    g = Image.new("L", (w, h))
    px = g.load()
    for yy in range(h):
        for xx in range(w):
            dist = ((xx * k - W / 2) ** 2 + (yy * k - cy) ** 2) ** 0.5 / R
            px[xx, yy] = int(255 * min(1.0, dist) ** 0.8)
    g = g.resize((W, H), Image.BICUBIC)
    return Image.composite(Image.new("RGB", (W, H), RED_EDGE), Image.new("RGB", (W, H), RED_CENTER), g)


_BRAND_LOGOS: dict[str, str] | None = None


def brand_logo_url(brand: str) -> str | None:
    """Nađe logo brenda na gstore.rs/brendovi."""
    global _BRAND_LOGOS
    if _BRAND_LOGOS is None:
        _BRAND_LOGOS = {}
        try:
            t = requests.get(SITE + "/brendovi", headers=UA, timeout=30).text
            for tag in re.findall(r"<img[^>]+>", t):
                src = re.search(r'src="([^"]*/manufacturer/[^"]*)"', tag)
                alt = re.search(r'alt="([^"]*)"', tag)
                if src and alt:
                    _BRAND_LOGOS[html.unescape(alt.group(1)).strip().lower()] = src.group(1).strip()
        except requests.RequestException:
            pass
    return _BRAND_LOGOS.get(brand.strip().lower())


def white_logo(brand: str) -> Image.Image | None:
    """Logo brenda kao bela silueta (kao na G Store objavama). None ako ne može."""
    slug = re.sub(r"[^a-z0-9]+", "-", brand.lower()).strip("-")
    own = ROOT / "assets" / "brendovi" / f"{slug}.png"  # ručno ubačen logo ima prednost
    try:
        if own.exists():
            img = Image.open(own).convert("RGBA")
        else:
            url = brand_logo_url(brand)
            if not url or url.lower().endswith(".svg"):
                return None
            r = requests.get(url, headers=UA, timeout=30)
            r.raise_for_status()
            img = Image.open(io.BytesIO(r.content))
            img.seek(0)
            img = img.convert("RGBA")
    except Exception:
        return None
    if max(img.size) > 1600:
        img.thumbnail((1600, 1600), Image.LANCZOS)
    w, h = img.size
    alpha = img.getchannel("A")
    transparent = sum(alpha.histogram()[:20]) / (w * h)
    if transparent > 0.05:
        mask = alpha
    else:
        rgb = img.convert("RGB")
        border = [rgb.getpixel((x, y)) for x in range(0, w, max(1, w // 40)) for y in (0, h - 1)]
        border += [rgb.getpixel((x, y)) for y in range(0, h, max(1, h // 40)) for x in (0, w - 1)]
        bc = tuple(sorted(c[i] for c in border)[len(border) // 2] for i in range(3))
        diff = ImageChops.difference(rgb, Image.new("RGB", (w, h), bc))
        r_, g_, b_ = diff.split()
        mask = ImageChops.lighter(ImageChops.lighter(r_, g_), b_).point(lambda v: 0 if v < 40 else min(255, (v - 40) * 3))
    box = mask.point(lambda v: 255 if v > 40 else 0).getbbox()
    if not box:
        return None
    mask = mask.crop(box)
    if sum(mask.point(lambda v: 255 if v > 40 else 0).histogram()[255:]) / (mask.width * mask.height) > 0.9:
        return None  # izgleda kao pun pravougaonik, ne kao logo
    white = Image.new("RGBA", mask.size, (255, 255, 255, 255))
    white.putalpha(mask)
    return white


def split_name(prod: dict) -> tuple[str, str, str]:
    name = re.sub(r"\s+-\s+G Store.*$", "", prod["name"]).strip()
    brand = (prod.get("brand") or "").strip()
    if brand:
        i = name.lower().find(brand.lower())
        if i >= 0:
            cat, model = name[:i].strip(" -,"), name[i + len(brand):].strip(" -,")
            return brand.upper(), cat, model or name
        return brand.upper(), "", name
    return "", "", name


def wrap(draw, text: str, fnt, max_w: int, max_lines: int) -> list[str]:
    words, lines, cur = text.split(), [], ""
    for wd in words:
        t = (cur + " " + wd).strip()
        if draw.textlength(t, font=fnt) <= max_w:
            cur = t
        else:
            if cur:
                lines.append(cur)
            cur = wd
    if cur:
        lines.append(cur)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        while draw.textlength(lines[-1] + "…", font=fnt) > max_w and " " in lines[-1]:
            lines[-1] = lines[-1].rsplit(" ", 1)[0]
        lines[-1] += "…"
    return lines


def paste_product(canvas: Image.Image, prod_img: Image.Image, box: tuple[int, int, int, int]) -> int:
    """Postavlja proizvod u box i vraca y gornje ivice vidljivog proizvoda."""
    x0, y0, x1, y1 = box
    p, ok = cutout(prod_img)
    if not ok:  # fotografija bez bele pozadine -> bela kartica
        p = p.convert("RGB")
        p.thumbnail((x1 - x0 - 60, y1 - y0 - 60), Image.LANCZOS)
        cw, ch = p.width + 60, p.height + 60
        cx, cy = x0 + (x1 - x0 - cw) // 2, y0 + (y1 - y0 - ch) // 2
        ImageDraw.Draw(canvas).rounded_rectangle([cx, cy, cx + cw, cy + ch], 36, fill="white")
        canvas.paste(p, (cx + 30, cy + 30))
        return cy
    scale = min((x1 - x0) / p.width, (y1 - y0) / p.height)
    p = p.resize((max(1, int(p.width * scale)), max(1, int(p.height * scale))), Image.LANCZOS)
    px, py = x0 + (x1 - x0 - p.width) // 2, y0 + (y1 - y0 - p.height) // 2
    # senka
    sh = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    sa = p.getchannel("A").point(lambda v: int(v * 0.35))
    sh.paste(Image.new("RGBA", p.size, (60, 0, 0, 255)), (px + 18, py + 28), sa)
    sh = sh.filter(ImageFilter.GaussianBlur(28))
    canvas.alpha_composite(sh)
    canvas.alpha_composite(p, (px, py))
    bb = p.getchannel("A").getbbox()
    return py + (bb[1] if bb else 0)


def render(prod: dict, prod_img: Image.Image, cfg: dict, story: bool) -> Image.Image:
    W, H = (1080, 1920) if story else (1080, 1350)
    M = 80
    canvas = red_background(W, H, cy=int(H * 0.5)).convert("RGBA")
    d = ImageDraw.Draw(canvas)
    y = 80
    # logo G Store gore desno, na beloj kartici
    logo_box = 150
    if LOGO.exists():
        lx, ly = W - M - logo_box, (170 if story else 80)
        d.rounded_rectangle([lx, ly, lx + logo_box, ly + logo_box], 30, fill=PILL)
        lg = Image.open(LOGO).convert("RGBA")
        lg.thumbnail((logo_box - 34, logo_box - 34), Image.LANCZOS)
        canvas.alpha_composite(lg, (lx + (logo_box - lg.width) // 2, ly + (logo_box - lg.height) // 2))
    if story:
        y = 170
        bf = font("Bold", 64)
        t = cfg.get("story_naslov", "NOVI POST")
        tw = d.textlength(t, font=bf)
        d.rounded_rectangle([M, y, M + tw + 80, y + 110], 55, fill="white")
        d.text((M + 40, y + 55), t, font=bf, fill=RED_EDGE, anchor="lm")
        d.text((M, y + 150), cfg.get("story_podnaslov", ""), font=font("Medium", 44), fill="white", anchor="lm")
        y += 240

    brand, cat, model = split_name(prod)
    logo = None  # logotipovi brendova se ne koriste: ime brenda uvek BOLD velikim slovima
    if logo:
        max_w, max_h = W - 2 * M - logo_box - 60, 105
        sc = min(max_w / logo.width, max_h / logo.height)
        logo = logo.resize((max(1, int(logo.width * sc)), max(1, int(logo.height * sc))), Image.LANCZOS)
        canvas.alpha_composite(logo, (M, y + 10))
        d = ImageDraw.Draw(canvas)
        y += logo.height + 40
    elif brand:
        bfont = font("Bold", 104)
        while d.textlength(brand, font=bfont) > W - 2 * M - logo_box - 30 and bfont.size > 50:
            bfont = font("Bold", bfont.size - 6)
        d.text((M, y), brand, font=bfont, fill="white")
        y += int(bfont.size * 1.25)
    if cat:
        cf = font("Medium", 42)
        for line in wrap(d, cat, cf, 560, 1):
            d.text((M, y), line, font=cf, fill="white")
            y += 56
    mf = font("Medium", 42) if brand else font("SemiBold", 56)
    for line in wrap(d, model, mf, 560 if brand else W - 2 * M - logo_box - 30, 3):
        d.text((M, y), line, font=mf, fill="white")
        y += int(mf.size * 1.3)

    bottom = H - (330 if story else 70)  # dno pilule
    pill_h = 96
    price_h = 110 if show_price(prod) else 0
    badge = prod.get("_natpis") or (cfg.get("akcija_natpis", "AKCIJA") if prod.get("old_price") else "")
    badge_h, badge_gap = 84, 25
    top = y + 50 + (badge_h + badge_gap if badge else 0)  # mesto za oznaku iznad proizvoda
    prod_top = paste_product(canvas, prod_img, (M, top, W - M, bottom - pill_h - 40 - price_h))

    d = ImageDraw.Draw(canvas)
    # AKCIJA (ili jednokratni natpis) centrirano, odmah iznad slike proizvoda
    if badge:
        af = font("Bold", 50)
        t = badge
        while d.textlength(t, font=af) > 700 and af.size > 24:
            af = font("Bold", af.size - 4)
        tw = d.textlength(t, font=af)
        ay0 = max(y + 50, prod_top - badge_gap - badge_h)
        ax0, ax1 = W / 2 - tw / 2 - 40, W / 2 + tw / 2 + 40
        d.rounded_rectangle([ax0, ay0, ax1, ay0 + badge_h], 18, fill=PILL)
        d.text((W / 2, ay0 + badge_h / 2), t, font=af, fill=RED_EDGE, anchor="mm")
    # cena iznad donje trake (samo za artikle koji nisu na akciji)
    if show_price(prod):
        pfont = font("Bold", 78)
        base = bottom - pill_h - 30
        d.text((M, base), fmt_price(prod["price"]), font=pfont, fill="white", anchor="ls")
        if prod.get("old_price"):
            of = font("Medium", 40)
            ox = M + d.textlength(fmt_price(prod["price"]), font=pfont) + 28
            ot = fmt_price(prod["old_price"])
            d.text((ox, base - 6), ot, font=of, fill=(255, 215, 218), anchor="ls")
            ow = d.textlength(ot, font=of)
            d.line([ox, base - 20, ox + ow, base - 20], fill=(255, 215, 218), width=4)

    d = ImageDraw.Draw(canvas)
    pf = font("Medium", 31)
    label = cfg.get("oznaka_dostupnosti", "Dostupno za poručivanje")
    pw = int(d.textlength(label, font=pf)) + 170
    py0 = bottom - pill_h
    d.rounded_rectangle([M, py0, M + pw, bottom], pill_h // 2, fill=PILL)
    d.ellipse([M + 40, py0 + pill_h // 2 - 13, M + 66, py0 + pill_h // 2 + 13], fill=GREEN)
    d.text((M + 92, py0 + pill_h // 2), label, font=pf, fill=DARK, anchor="lm")
    d.text((W - M, py0 + pill_h // 2), cfg.get("story_dno", "gstore.rs"), font=font("Medium", 50),
           fill="white", anchor="rm")
    return canvas.convert("RGB")


def save_jpeg(img: Image.Image, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, "JPEG", quality=90, optimize=True)


# ---------------------------------------------------------------- git (javni link za slike)

def git(*args: str) -> str:
    if args and args[0] == "push":  # povuci eventualne novije izmene pre slanja
        subprocess.run(["git", "pull", "--rebase", "-q"], cwd=ROOT, check=False, capture_output=True)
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
    params["access_token"] = os.environ["IG_ACCESS_TOKEN"].strip()
    r = requests.request(method, f"{GRAPH}/{path}", data=params if method == "POST" else None,
                         params=params if method == "GET" else None, timeout=60)
    data = r.json()
    if "error" in data:
        raise SystemExit(f"Instagram API greška: {json.dumps(data['error'], ensure_ascii=False)}")
    return data


def fb_publish(cfg: dict, image_url: str, caption: str, story_url: str | None) -> tuple[str | None, str | None]:
    """Isti post (i story) na Facebook stranicu. Greška ovde ne ruši Instagram objavu."""
    page = str(cfg.get("facebook_page_id", "")).strip()
    if not page or not cfg.get("objavi_i_na_facebook", True) or IG_API != "facebook":
        return None, None
    post_id = story_id = None
    try:
        post_id = graph("POST", f"{page}/photos", url=image_url, caption=caption).get("post_id")
        log(f"Facebook post objavljen (id {post_id}).")
    except SystemExit as e:
        log(f"UPOZORENJE: Facebook post nije objavljen: {e}")
    if story_url and cfg.get("facebook_story", True):
        try:
            photo = graph("POST", f"{page}/photos", url=story_url, published="false")["id"]
            story_id = graph("POST", f"{page}/photo_stories", photo_id=photo).get("post_id")
            log(f"Facebook story objavljen (id {story_id}).")
        except SystemExit as e:
            log(f"UPOZORENJE: Facebook story nije objavljen: {e}")
    return post_id, story_id


def ig_publish(**container_params) -> str:
    ig = os.environ["IG_USER_ID"].strip()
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

JOBS_DIR = ROOT / "jednokratno"


def to_int(v) -> int | None:
    if v in (None, ""):
        return None
    digits = re.sub(r"[^0-9]", "", str(v).split(",")[0])
    return int(digits) if digits else None


def apply_overrides(prod: dict, job: dict) -> dict:
    """Jednokratne izmene koje važe samo za ovaj post."""
    if job.get("opis"):
        prod["_opis"] = job["opis"]
    if job.get("dodatak"):
        prod["_dodatak"] = job["dodatak"]
    if job.get("natpis"):
        prod["_natpis"] = job["natpis"]
    if to_int(job.get("cena")):
        prod["_force_price"] = True
        prod["price"] = to_int(job["cena"])
        prod["old_price"] = to_int(job.get("stara_cena"))
    elif to_int(job.get("stara_cena")):
        prod["old_price"] = to_int(job["stara_cena"])
    if job.get("naziv"):
        prod["name"] = job["naziv"]
    return prod


def load_product(url: str, image_url: str = "") -> dict:
    prod = fetch_product(url)
    if not prod:
        raise SystemExit(f"Ne mogu da pročitam proizvod: {url}")
    if image_url:  # jednokratno: slika sa drugog mesta (npr. kad je slika na sajtu pogrešna)
        prod["image"] = image_url.strip()
    elif load_json(CONFIG_FILE, {}).get("zvanicna_slika", True):
        found = nadji_zvanicnu_sliku(prod)
        if found:
            prod["image"] = found[0]
    prod["_img"] = load_valid_image(prod["image"])
    if prod["_img"] is None:
        raise SystemExit(f"Proizvod nema pravu sliku, ne objavljujem: {url}")
    if not ai_slika_odgovara(prod["name"], prod["_img"]):
        raise SystemExit(f"Slika na sajtu ne odgovara artiklu ({prod['image']}), ne objavljujem: {url}")
    prod["kind"] = "akcija" if prod["old_price"] else "novo"
    return prod


def publish(prod: dict, cfg: dict, state: dict, dry_run: bool, kind: str, extra_files: list[Path] = ()) -> bool:
    caption = build_caption(cfg, prod)
    img = prod["_img"]
    slug = re.sub(r"[^a-z0-9-]", "", prod["url"].rstrip("/").rsplit("/", 1)[-1].lower())[:60] or "proizvod"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    # slike ovog pokretanja idu u izlaz/ (samo one se vide u Artifacts -> slike)
    OUT_DIR.mkdir(exist_ok=True)
    for old in OUT_DIR.glob("*.jpg"):
        old.unlink()
    feed_out = OUT_DIR / f"{stamp}-{slug}-post.jpg"
    story_out = OUT_DIR / f"{stamp}-{slug}-story.jpg"
    save_jpeg(render(prod, img, cfg, story=False), feed_out)
    save_jpeg(render(prod, img, cfg, story=True), story_out)

    log("\n--- OPIS POSTA ---\n" + caption + "\n------------------")
    if dry_run:
        log(f"Probni rad: slike su u {feed_out.name} i {story_out.name} (Artifacts -> slike). Ništa nije objavljeno.")
        return True

    check_secrets()
    MEDIA_DIR.mkdir(exist_ok=True)
    feed_path, story_path = MEDIA_DIR / feed_out.name, MEDIA_DIR / story_out.name
    shutil.copy(feed_out, feed_path)
    shutil.copy(story_out, story_path)
    urls = publish_media_to_repo([feed_path, story_path], f"Slike za Instagram: {prod['name']}")
    post_id = ig_publish(image_url=urls[feed_path], caption=caption)
    log(f"Post objavljen (id {post_id}).")
    story_id = None
    try:
        story_id = ig_publish(image_url=urls[story_path], media_type="STORIES")
        log(f"Story objavljen (id {story_id}).")
    except SystemExit as e:  # post je već gore; ne ponavljaj ga zbog greške na Story-ju
        log(f"UPOZORENJE: post je objavljen, ali Story nije: {e}")

    fb_post, fb_story = fb_publish(cfg, urls[feed_path], caption, urls[story_path])

    state["objave"].append({
        "vreme": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "url": prod["url"],
        "naziv": prod["name"],
        "tip": kind,
        "kategorija": prod.get("kategorija", ""),
        "podkategorija": prod.get("podkategorija", ""),
        "post_id": post_id,
        "story_id": story_id,
        "fb_post_id": fb_post,
        "fb_story_id": fb_story,
    })
    save_state(state)
    git("add", STATE_FILE.name)
    git("commit", "-m", f"Objavljeno: {prod['name']}")
    git("push")
    fb_ok = fb_post is not None or not cfg.get("objavi_i_na_facebook", True) or IG_API != "facebook"
    return story_id is not None and fb_ok


def run_jobs(cfg: dict, state: dict, dry_run: bool) -> bool:
    """Obradi jednokratne zahteve iz foldera jednokratno/ (svaki .json je jedan post)."""
    all_ok = True
    for f in sorted(JOBS_DIR.glob("*.json")):
        job = json.loads(f.read_text(encoding="utf-8"))
        log(f"Jednokratni post: {f.name} -> {job.get('url')}")
        test = dry_run or bool(job.get("proba"))
        try:
            prod = apply_overrides(load_product(job["url"], job.get("slika", "")), job)
            ok = publish(prod, cfg, state, test, "jednokratno")
            if ok and test and not dry_run:  # proba: slike u folder proba/ da se pregledaju
                pdir = ROOT / "proba"
                pdir.mkdir(exist_ok=True)
                for old in pdir.glob("*.jpg"):
                    old.unlink()
                for m in OUT_DIR.glob("*.jpg"):
                    shutil.copy(m, pdir / m.name)
                git("add", "-A", "proba")
                git("commit", "-q", "-m", f"Proba slike: {prod['name']}")
        except SystemExit as e:
            log(f"GREŠKA za {f.name}: {e}")
            ok = False
        all_ok &= ok
        if not dry_run and ok:  # uspešno obrađen zahtev se briše da se nikad ne ponovi
            git("rm", "-q", str(f.relative_to(ROOT)))
            git("commit", "-q", "-m", f"Jednokratni post obrađen: {f.name}")
            git("push")
    return all_ok


def check_secrets() -> None:
    missing = [n for n in ("IG_USER_ID", "IG_ACCESS_TOKEN") if not os.environ.get(n, "").strip()]
    if missing:
        raise SystemExit(
            "NEDOSTAJE PODEŠAVANJE: " + ", ".join(missing) + " je prazno. "
            "Na GitHub-u: Settings -> Secrets and variables -> Actions -> tab 'Secrets' "
            "(ne 'Variables') i proverite da se secret zove TAČNO tako (velika slova, donja crta) "
            "i da ima vrednost.")
    if not os.environ["IG_USER_ID"].strip().isdigit():
        raise SystemExit("IG_USER_ID treba da bude samo broj (npr. 17841451619278987), bez razmaka i navodnika.")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="objavi odmah, ignoriši razmak")
    ap.add_argument("--dry-run", action="store_true", help="ne objavljuj ništa, samo napravi slike i tekst")
    ap.add_argument("--url", default=os.environ.get("URL") or None,
                    help="objavi baš ovaj proizvod (URL sa gstore.rs)")
    ap.add_argument("--jednokratno", action="store_true", help="obradi zahteve iz foldera jednokratno/")
    args = ap.parse_args()

    if not args.dry_run and not args.jednokratno:
        check_secrets()
        refresh_instagram_token()

    cfg = load_json(CONFIG_FILE, {})
    state = load_json(STATE_FILE, {"objave": []})
    posted = {o["url"] for o in state["objave"]}
    regular = [o for o in state["objave"] if o.get("tip") != "jednokratno"]

    if args.jednokratno:
        if not run_jobs(cfg, state, args.dry_run):
            sys.exit(1)
        return

    if args.url:  # ručno pokretanje sa linkom i (opciono) jednokratnim detaljima
        job = {k: os.environ.get(e, "") for k, e in
               (("opis", "OPIS"), ("dodatak", "DODATAK"), ("natpis", "NATPIS"),
                ("cena", "CENA"), ("stara_cena", "STARA_CENA"))}
        prod = apply_overrides(load_product(args.url), job)
        if not publish(prod, cfg, state, args.dry_run, "jednokratno"):
            sys.exit(1)
        return

    if regular and not (args.force or args.dry_run):
        last = datetime.fromisoformat(regular[-1]["vreme"])
        # racuna se po danima, ne po satima: post u nedelju u bilo koje doba -> sledeci u utorak
        days = int(cfg.get("razmak_dana", 2))
        if (datetime.now(timezone.utc).date() - last.astimezone(timezone.utc).date()).days < days:
            log(f"Poslednja objava {last:%d.%m. %H:%M} UTC, sledeća za {days} dana od tog datuma. Preskačem.")
            return

    last_kind = regular[-1].get("tip") if regular else "akcija"
    kind = "novo" if last_kind == "akcija" else "akcija"
    log(f"Ovaj put biram: {'AKCIJA' if kind == 'akcija' else 'najnoviji artikli'}")
    # Rotacija kategorija: svaki post iz krajnje kategorije koja nije bila u ovom krugu,
    # i nikad ista glavna kategorija kao prethodni post. Krug = postovi unazad dok se kategorija ne ponovi.
    round_cats: list[str] = []
    for o in reversed(regular):
        c = o.get("podkategorija")
        if not c:
            continue
        if c in round_cats:
            break
        round_cats.append(c)
    last_top = regular[-1].get("kategorija", "") if regular else ""
    last_leaf = {round_cats[0]} if round_cats else set()
    log(f"Prethodna glavna kategorija: {last_top or '-'}; krajnje kategorije u ovom krugu: {len(round_cats)}")
    # Redosled važnosti: 1) naizmenično akcija / sa cenom, 2) rotacija kategorija.
    prod = None
    seen = set()
    for strict, avoid, top, note in (
            (True, set(round_cats), last_top, ""),
            (True, set(), last_top, "Sve kategorije su prođene – krećem novi krug kategorija."),
            (True, last_leaf, "", "Nema artikla iz druge glavne kategorije – samo ne ista krajnja kategorija."),
            (False, set(round_cats), last_top, "Za ovaj tip nema nijednog artikla – uzimam drugi tip."),
            (False, set(), "", "Bilo koji artikal.")):
        key = (strict, frozenset(avoid), top)
        if key in seen:
            continue
        seen.add(key)
        if note:
            log(note)
        prod = pick_product(cfg, posted, kind, randomize=args.dry_run, avoid_cats=avoid,
                            strict_kind=strict, avoid_top=top)
        if prod:
            break
    if not prod:
        raise SystemExit("Nisam našao odgovarajući proizvod (na stanju, sa slikom, neobjavljen).")
    log(f"Kategorija: {prod.get('kategorija_naziv') or '?'}")
    if not publish(prod, cfg, state, args.dry_run, prod.get("kind", kind)):
        sys.exit(1)


if __name__ == "__main__":
    main()
