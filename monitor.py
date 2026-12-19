#!/usr/bin/env python3
"""
Realitný monitor – sleduje nové inzeráty na realitných portáloch
a posiela ich na Telegram.

Použitie:
  python3 monitor.py            beží nonstop (kontrola každých X minút)
  python3 monitor.py --raz      jedna kontrola a koniec (napr. pre cron)
  python3 monitor.py --test     ukáže, čo nájde, nič neuloží + pošle testovaciu správu
  python3 monitor.py --chat-id  vypíše tvoje Telegram chat_id
"""
import argparse
import html
import json
import os
import random
import re
import smtplib
import sqlite3
import sys
import time
import tomllib
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

import okresy
from cena import vytiahni_cenu

LOK = None  # Lokator okresov – nastaví sa v main()

# Predaj a nájom sa nikdy nemiešajú – každý má vlastné správy, súhrny aj e-maily
TYPY = {"predaj": ("🏠", "PREDAJ"), "najom": ("🔑", "NÁJOM")}


# Druhy nehnuteľností – kľúč = časť adresy na Bazoši (reality.bazos.sk/predam/<druh>/)
DRUHY = {  # názvy podľa hlavných kategórií Nehnutelnosti.sk
    "byt": "Byty", "dom": "Domy", "pozemok": "Pozemky", "chata": "Rekreačné nehnuteľnosti",
    "garaz": "Garáže", "kancelaria": "Priestory a objekty", "priestor": "Priestory a objekty",
    "ostatne": "Iné priestory a objekty",
}

# Presné druhy, ako ich píše Nehnutelnosti.sk (hľadá sa v texte detailu inzerátu)
NEHN_DRUHY = [
    "Garsónka", "Dvojgarsónka", "1 izbový byt", "2 izbový byt", "3 izbový byt", "4 izbový byt",
    "5 a viac izbový byt", "Mezonet", "Apartmán", "Loft", "Iný byt",
    "Rodinný dom", "Radový dom", "Vila", "Chata, drevenica, zrub", "Chalupa, rekreačný domček",
    "Záhradná chatka", "Pozemok pre rodinné domy", "Pozemok pre bytovú výstavbu", "Rekreačný pozemok",
    "Komerčná zóna", "Záhrada", "Sad", "Orná pôda", "Lúka, pasienok", "Les", "Vinica",
    "Garáž", "Parkovacie miesto", "Kancelárie, administratívne priestory", "Obchodné priestory",
    "Objekt pre obchod", "Polyfunkčný objekt", "Administratívny objekt", "Priestor pre výrobu",
    "Skladové priestory", "Výrobné priestory", "Reštauračné priestory", "Ubytovacie zariadenie",
]
_NEHN_RE = re.compile("|".join(re.escape(d) for d in sorted(NEHN_DRUHY, key=len, reverse=True)))


def druh_z_textu(text):
    m = _NEHN_RE.search(text or "")
    return m.group(0) if m else ""



# Ako sa druh volá v adrese na jednotlivých portáloch (čo tu nie je = rovnaký názov ako kľúč)
DRUH_SLUGY = {
    "nehnutelnosti.sk": {
        "byt": "byty", "dom": "domy", "pozemok": "pozemky", "chata": "rekreacne-nehnutelnosti",
        "garaz": "garaze", "kancelaria": "priestory-a-objekty", "priestor": "priestory-a-objekty",
        "ostatne": "ine-priestory-a-objekty",
    },
}


DRUH_SLOVA = [  # odhad druhu z nadpisu (keď ho portál v adrese nemá)
    ("garaz", r"gar[aá][zž]|parkovac|st[aá]tie"), ("chata", r"chat|chalup|rekrea|drevenic|zrub"),
    ("pozemok", r"pozem|parcel|stavebn[ýy] poz"), ("dom", r"rodinn[ýy] dom|\bdom\b|\bvil|\brd\b|radov"),
    ("byt", r"byt|garz[oó]n|apartm|mezonet|izb"),
    ("priestor", r"kancel|priestor|obchod|sklad|hal[ae]|objekt"),
]


def odhad_druhu(nazov, kluc=False):
    t = (nazov or "").lower()
    for d, pat in DRUH_SLOVA:
        if re.search(pat, t):
            return d if kluc else DRUHY[d]
    return ""


def rozbal_hladania(cfg):
    """Hľadanie s {druh} v adrese sa rozbalí na jedno hľadanie pre každý zvolený druh."""
    out, videne_url = [], set()
    default = cfg["nastavenia"].get("druhy", ["byt"])
    for h in cfg["hladanie"]:
        url = h.get("url", "")
        if "{druh}" not in url:
            out.append(h)
            continue
        slugy = DRUH_SLUGY.get(base_domain(urlparse(url).netloc), {})
        for d in h.get("druhy", default):
            u = url.replace("{druh}", slugy.get(d, d))
            if u in videne_url:
                continue
            videne_url.add(u)
            out.append({**h, "url": u, "druh": d, "nazov": f"{h.get('nazov', '?')} – {DRUHY.get(d, d)}"})
    return out


def typ_hladania(search):
    t = str(search.get("typ", "")).lower().replace("á", "a")
    if t in TYPY:
        return t
    return "najom" if re.search(r"prenaj|najom|/prenajom|prenajmu", search.get("url", ""), re.I) else "predaj"

BASE = Path(__file__).resolve().parent
CONFIG_PATH = BASE / "config.toml"
DB_PATH = BASE / "videne.db"
LEADY_PATH = BASE / "leady.json"  # zoznam nových inzerátov pre ABOS

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"
    ),
    "Accept-Language": "sk-SK,sk;q=0.9,cs;q=0.8,en;q=0.5",
}

# Ako vyzerá odkaz na detail inzerátu na jednotlivých portáloch.
# Pre portály, ktoré tu nie sú, sa použije všeobecné pravidlo nižšie.
DETAIL_PATTERNS = {
    "bazos.sk": [r"/inzerat/\d+/"],
    "nehnutelnosti.sk": [r"/detail/[^/?#]+", r"^/\d{6,}/"],
    "topreality.sk": [r"-r\d{5,}\.html$"],
}
GENERIC_PATTERNS = [r"/detail/", r"/inzerat/", r"\d{6,}"]
SKIP_LINK = re.compile(
    r"(login|prihlas|registr|kontakt|cookie|gdpr|pridat|pridaj|oblubene|favorit|"
    r"javascript:|mailto:|tel:|facebook\.com|instagram\.com|google\.)",
    re.I,
)

# Heuristika súkromník / realitka (hľadá sa v texte detailu inzerátu)
PRIVATE_WORDS = [
    "súkromná osoba", "sukromna osoba", "súkromný predaj", "sukromny predaj",
    "nie rk", "rk nevolať", "rk nevolat", "rk prosím nevolať", "realitky nevolať",
    "realitky nevolat", "bez rk", "bez realitky", "bez realitnej", "priamo od majiteľa",
    "priamo od majitela", "od majiteľa", "od majitela", "nie som realitka",
    "nie som rk", "realitným kanceláriám ďakujem", "realitné kancelárie nevolať",
]
AGENCY_WORDS = [
    "realitná kancelária", "realitna kancelaria", "realitnej kancelárie",
    "realitný maklér", "realitny makler", "maklér", "makler", "provízia",
    "provizia", "provízie", "rezervačná zmluva", "exkluzívne ponúkame",
    "exkluzivne ponukame", "ponúkame na predaj", "ponukame na predaj",
    "v zastúpení", "zastupujeme",
]
NEXT_TEXT = re.compile(r"^(ďalšia|dalsia|ďalej|dalej|ďalšie|ďalších|další|next|›|»|>|→)", re.I)


# ---------------------------------------------------------------- pomocné

def log(msg):
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


def load_config():
    if not CONFIG_PATH.exists():
        sys.exit(f"Chýba súbor {CONFIG_PATH.name} – musí byť v rovnakom priečinku ako monitor.py")
    with open(CONFIG_PATH, "rb") as f:
        cfg = tomllib.load(f)
    cfg.setdefault("nastavenia", {})
    cfg.setdefault("hladanie", [])
    return cfg


def base_domain(netloc):
    parts = netloc.lower().split(":")[0].split(".")
    return ".".join(parts[-2:])


def fetch(url, session):
    r = session.get(url, headers=HEADERS, timeout=25)
    r.raise_for_status()
    r.encoding = r.apparent_encoding if not r.encoding or r.encoding.lower() == "iso-8859-1" else r.encoding
    return r.text


def polite_pause():
    time.sleep(random.uniform(2.0, 5.0))


# ---------------------------------------------------------------- databáza

def db_connect():
    con = sqlite3.connect(DB_PATH)
    con.execute(
        "CREATE TABLE IF NOT EXISTS videne ("
        " kluc TEXT PRIMARY KEY, hladanie TEXT, nazov TEXT, url TEXT, prvykrat TEXT)"
    )
    con.execute("CREATE TABLE IF NOT EXISTS hladania (nazov TEXT PRIMARY KEY, od TEXT)")
    con.execute(
        "CREATE TABLE IF NOT EXISTS odtlacky ("
        " url TEXT PRIMARY KEY, typ TEXT, okres TEXT, cena INTEGER, slova TEXT, kedy TEXT)"
    )
    stlpce = {r[1] for r in con.execute("PRAGMA table_info(odtlacky)")}
    if "cena_zdroj" not in stlpce:  # staršie záznamy majú cenu zo starého (nespoľahlivého) čítania
        con.execute("ALTER TABLE odtlacky ADD COLUMN cena_zdroj TEXT")
    return con


SPOLAHLIVA_CENA = ("meta", "json-ld", "stitok")


# ---------------------------------------------------------------- duplicity (odtlačky)

STOP_SLOVA = set("""a aj na v vo s so z zo k ku do pre pri od o u za po pod nad
predaj predam predám predáme prenajom prenájom prenajmem prenajmeme ponuka ponukam ponúkam ponúkame
na predaj na prenajom novy nova nove novinka top super krasny krasna pekny pekna exkluzivne
cena znizena nova cena eur m2 m""".split())


def _slova(text):
    t = okresy.norm(text or "").lower()
    t = re.sub(r"(\d)\s*-?\s*(i|izb|izbovy|izbovy byt|izb\.)\b", r"\1izb", t)
    return {w for w in re.findall(r"[a-z0-9]+", t) if len(w) > 1 and w not in STOP_SLOVA}


def najdi_duplicitu(con, item, dni=30):
    """Nájde rovnakú nehnuteľnosť videnú za posledných `dni` dní pod iným odkazom."""
    slova = _slova(item.get("nazov", ""))
    if len(slova) < 2:
        return None
    od = (datetime.now() - timedelta(days=dni)).isoformat()
    best, best_sc = None, 0.0
    for url, okres, cena, sl, zdroj in con.execute(
        "SELECT url, okres, cena, slova, cena_zdroj FROM odtlacky WHERE typ=? AND kedy>=? AND url<>?",
        (item.get("typ", "predaj"), od, item["url"]),
    ):
        if item.get("okres") and okres and okres != item["okres"]:
            continue
        stare = set(sl.split())
        if not stare:
            continue
        sc = len(slova & stare) / len(slova | stare)
        c1, c2 = cena or 0, item.get("cena") or 0
        if c1 and c2:
            if abs(c1 - c2) / max(c1, c2) > 0.15:
                continue
            sc += 0.15  # podobná cena zvyšuje istotu
        if sc > best_sc:
            best, best_sc = (url, cena if zdroj in SPOLAHLIVA_CENA else None), sc
    return best if best_sc >= 0.6 else None


def uloz_odtlacok(con, item):
    con.execute(
        "INSERT OR REPLACE INTO odtlacky (url, typ, okres, cena, slova, kedy, cena_zdroj) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (item["url"], item.get("typ", "predaj"), item.get("okres", ""), item.get("cena") or 0,
         " ".join(sorted(_slova(item.get("nazov", "")))), datetime.now().isoformat(), item.get("cena_zdroj", "")),
    )


def poznamka_k_duplicite(item, dup):
    stara_url, stara_cena = dup
    portal = "iný portál" if base_domain(urlparse(stara_url).netloc) != base_domain(urlparse(item["url"]).netloc) else ""
    nova = (item.get("cena") or 0) if item.get("cena_zdroj") in SPOLAHLIVA_CENA else 0
    if stara_cena and nova and nova < stara_cena * 0.99:
        p = lambda x: f"{x:,}".replace(",", " ") + " €"
        return f"💶 ZNÍŽENÁ CENA: {p(stara_cena)} → {p(nova)} (pôvodný inzerát: {stara_url})"
    if portal:
        return f"♻️ Rovnaká nehnuteľnosť už bola na inom portáli: {stara_url}"
    return f"♻️ ZNOVU PRIDANÝ inzerát (pôvodný: {stara_url})"


def is_initialized(con, name):
    return con.execute("SELECT 1 FROM hladania WHERE nazov=?", (name,)).fetchone() is not None


def mark_initialized(con, name):
    con.execute("INSERT OR IGNORE INTO hladania VALUES (?, ?)", (name, datetime.now().isoformat()))
    con.commit()


def is_seen(con, key):
    return con.execute("SELECT 1 FROM videne WHERE kluc=?", (key,)).fetchone() is not None


def mark_seen(con, key, search, title, url):
    con.execute(
        "INSERT OR IGNORE INTO videne VALUES (?, ?, ?, ?, ?)",
        (key, search, title, url, datetime.now().isoformat()),
    )


# ---------------------------------------------------------------- parsovanie

def listing_key(url):
    p = urlparse(url)
    return (p.netloc.lower().removeprefix("www.") + p.path.rstrip("/")).lower()


def is_detail_link(abs_url, search_domain):
    p = urlparse(abs_url)
    if p.scheme not in ("http", "https"):
        return False
    if base_domain(p.netloc) != search_domain:
        return False
    if SKIP_LINK.search(abs_url) or "developersky-projekt" in abs_url:
        return False
    patterns = None
    for dom, pats in DETAIL_PATTERNS.items():
        if base_domain(p.netloc) == dom:
            patterns = pats
            break
    patterns = patterns or GENERIC_PATTERNS
    return any(re.search(pat, p.path) for pat in patterns)


def _vyzera_ako_cena(text):
    t = text.strip()
    return bool(t) and (t[0].isdigit() or t.lower().startswith("cena")) and ("€" in t or "eur" in t.lower())


def nadpis_z_adresy(url):
    """Záložný nadpis z adresy: .../detail/ID/kompletne-zrekonstruovany-3-izbovy-byt → Kompletne zrekonstruovany 3 izbovy byt"""
    slug = urlparse(url).path.rstrip("/").split("/")[-1].removesuffix(".php")
    return slug.replace("-", " ").capitalize() if slug and not slug.isdigit() else ""


def extract_listings(page_html, page_url):
    """Vráti {kluc: {"url", "nazov"}} všetkých inzerátov na stránke výsledkov."""
    soup = BeautifulSoup(page_html, "html.parser")
    domain = base_domain(urlparse(page_url).netloc)
    found = {}
    for a in soup.find_all("a", href=True):
        abs_url = urljoin(page_url, a["href"]).split("#")[0]
        if not is_detail_link(abs_url, domain):
            continue
        key = listing_key(abs_url)
        text = " ".join(a.get_text(" ", strip=True).split()) or a.get("title", "")
        item = found.setdefault(key, {"url": abs_url.split("?")[0] if "bazos" in domain else abs_url, "nazov": ""})
        if _vyzera_ako_cena(text):  # text odkazu s cenou nie je nadpis
            text = ""
        if len(text) > len(item["nazov"]):
            item["nazov"] = text[:200]
    for item in found.values():
        if not item["nazov"]:
            item["nazov"] = nadpis_z_adresy(item["url"])
    return found


def find_next_page(page_html, page_url):
    """Nájde odkaz na ďalšiu stranu výsledkov (rel=next alebo text „Ďalšia“, „»“...)."""
    soup = BeautifulSoup(page_html, "html.parser")
    link = soup.find("a", rel="next") or soup.find("link", rel="next")
    if not link:
        for a in soup.find_all("a", href=True):
            t = a.get_text(" ", strip=True) or a.get("aria-label", "") or a.get("title", "")
            if t and len(t) < 25 and NEXT_TEXT.match(t):
                link = a
                break
    if link and link.get("href"):
        nxt = urljoin(page_url, link["href"]).split("#")[0]
        if nxt != page_url:
            return nxt
    return None


KONTAKT_RE = re.compile(
    r"((?:\+|00)\d{3}[\d \u00a0/.-]{6,}\d|(?<![\d.,])0\d{1,3}[ \u00a0/.-]?\d{2,3}[ \u00a0/.-]?\d{2,3}(?:[ \u00a0/.-]?\d{2,3})?(?![\d.,]))|([\w.+-]+@[\w-]+\.[\w.]+)|(?<!\w)(tel\b\.?|telef[oó]n\b|mobil\b|kontakt\b)\s*:?", re.I)
PLOCHA_RE = re.compile(r"(\d{1,3}(?:[ \u00a0]\d{3})*(?:[.,]\d+)?|\d+(?:[.,]\d+)?)\s*(?:m²|m2|m\^2|㎡)", re.I)
IZBY_RE = re.compile(r"(\d)\s*[-–]?\s*(?:izb|izbov|i\b|-i\b)", re.I)


def _cislo(t):
    try:
        return float(re.sub(r"[ \u00a0]", "", t).replace(",", "."))
    except ValueError:
        return None


def bez_kontaktov(text):
    """Odstráni telefónne čísla a e-maily (do ABOS-u idú len údaje o nehnuteľnosti)."""
    return re.sub(r"\s{2,}", " ", KONTAKT_RE.sub(" ", text or "")).strip()


def analyze_detail(page_html):
    """Z detailu inzerátu vytiahne údaje o nehnuteľnosti a odhad, či ide o súkromníka."""
    soup = BeautifulSoup(page_html, "html.parser")
    meta = lambda prop: (soup.find("meta", property=prop) or soup.find("meta", attrs={"name": prop}) or {}).get("content", "")
    h1 = soup.find("h1")
    title = (h1.get_text(" ", strip=True) if h1 else "") or meta("og:title")
    foto = meta("og:image")
    popis_el = soup.select_one(".popisdetail, [class*='description'], [class*='Description'], [itemprop='description']")
    popis = popis_el.get_text(" ", strip=True) if popis_el else meta("og:description") or meta("description")
    popis_v_texte = " ".join(popis.split()) if popis_el else ""

    for tag in soup(["script", "style", "noscript", "header", "footer", "nav", "aside", "form"]):
        tag.decompose()
    main = soup.find("main") or soup.find("article") or soup.body or soup
    text = " ".join(main.get_text(" ", strip=True).split())
    low = text.lower()
    if not popis:
        popis = text[:800]

    if any(w in low for w in PRIVATE_WORDS):
        seller = "sukromnik"
    elif any(w in low for w in AGENCY_WORDS):
        seller = "rk"
    else:
        seller = "nezname"

    plocha = None
    for src in (title, popis, text):
        m = PLOCHA_RE.search(src or "")
        if m and (v := _cislo(m.group(1))) and 5 <= v <= 1_000_000:
            plocha = v
            break
    izby = None
    for src in (title, popis):
        if re.search(r"garz[oó]nk", src or "", re.I):
            izby = 1
            break
        m = IZBY_RE.search(src or "")
        if m:
            izby = int(m.group(1))
            break
    # Cena len z toho, čo je v inzeráte výslovne uvedené ako cena (cena.py); text popisu predajcu sa vynechá.
    text_cena = text.replace(popis_v_texte, " ") if popis_v_texte and len(popis_v_texte) > 20 else text
    try:
        c = vytiahni_cenu(page_html, text_cena)
    except Exception as e:  # beh monitora sa kvôli cene nesmie zastaviť
        log(f"  Chyba pri čítaní ceny: {e!r}")
        c = {"cena": None, "cena_text": "", "cena_zdroj": "chyba"}
    popis = bez_kontaktov(" ".join(popis.split()))
    return {"nazov": title, "cena": c["cena"], "cena_text": bez_kontaktov(c["cena_text"]), "cena_zdroj": c["cena_zdroj"],
            "predajca": seller, "text": low, "text_raw": text,
            "plocha": plocha, "izby": izby, "popis": popis[:1500], "foto": foto}


# ---------------------------------------------------------------- filtre

def passes_filters(item, st, typ="predaj"):
    # [nastavenia.predaj] / [nastavenia.najom] prepíšu spoločné nastavenia
    st = {**st, **(st.get(typ) or {})}
    text = (item.get("nazov", "") + " " + item.get("text", "")).lower()
    must = [w.lower() for w in st.get("musi_obsahovat", [])]
    must_not = [w.lower() for w in st.get("nesmie_obsahovat", [])]
    if must and not any(w in text for w in must):
        return False
    if any(w in text for w in must_not):
        return False
    price = item.get("cena")
    if price:
        if st.get("cena_od") and price < st["cena_od"]:
            return False
        if st.get("cena_do") and price > st["cena_do"]:
            return False
    if st.get("iba_sukromnici") and item.get("predajca") == "rk":
        return False
    povolene = st.get("okresy", [])
    if povolene:
        if item.get("okres"):
            if not okresy.okres_vyhovuje(item["okres"], povolene):
                return False
        elif not st.get("posielat_neznamy_okres", True):
            return False
    return True


# ---------------------------------------------------------------- Telegram

def tg_credentials(cfg, typ=None):
    """Token a chat_id: najprv z premenných prostredia (GitHub Secrets), potom z config.toml.
    Voliteľne TELEGRAM_CHAT_ID_PREDAJ / TELEGRAM_CHAT_ID_NAJOM = iný chat pre daný typ."""
    tg = cfg.get("telegram", {})
    token = os.environ.get("TELEGRAM_TOKEN") or tg.get("token", "")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID") or str(tg.get("chat_id", ""))
    if typ:
        chat_id = (os.environ.get(f"TELEGRAM_CHAT_ID_{typ.upper()}") or str(tg.get(f"chat_id_{typ}", ""))
                   or chat_id)
    return token.strip(), chat_id.strip()


def tg_send(cfg, text, typ=None):
    token, chat_id = tg_credentials(cfg, typ)
    if not token or "SEM_" in token or not chat_id:
        if not email_enabled(cfg):
            log("  (Telegram ani e-mail nie sú nastavené – správa len tu):\n" + text)
        return
    for pokus in range(1, 5):
        try:
            r = requests.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                data={"chat_id": chat_id, "text": text, "parse_mode": "HTML"},
                timeout=(10, 60),  # 10 s na pripojenie, 60 s na odpoveď
            )
        except requests.exceptions.ReadTimeout:
            # požiadavka odišla, len odpoveď neprišla → správa takmer isto doručená,
            # znovu ju neposielame (inak by prišla dvakrát a Telegram by nás pribrzdil)
            log("  Telegram odpovedal pomaly – správa pravdepodobne doručená.")
            break
        except requests.RequestException as e:
            log(f"  Telegram nedostupný (pokus {pokus}/4): {e}")
            time.sleep(10 * pokus)
            continue
        if r.ok:
            ciel = {"predaj": "chat PREDAJ", "najom": "chat NÁJOM"}.get(typ, "chat")
            log(f"  ✓ Telegram doručil ({ciel}, …{chat_id[-4:]}): {text.splitlines()[0][:60]}")
            break
        if r.status_code == 429:  # príliš veľa správ → počkať, koľko Telegram žiada
            try:
                wait = int(r.json().get("parameters", {}).get("retry_after", 30))
            except ValueError:
                wait = 30
            log(f"  Telegram žiada pauzu {wait} s.")
            time.sleep(min(wait, 120) + 1)
            continue
        log(f"  Telegram chyba {r.status_code}: {r.text[:200]}")
        if r.status_code < 500:
            break  # zlý token/chat_id – opakovanie nepomôže
        time.sleep(10 * pokus)
    time.sleep(1.2)


BADGE_SHORT = {"sukromnik": "🟢", "rk": "🏢", "nezname": "❔"}


def format_price(item):
    if not item.get("cena"):
        return ""
    p = f"{item['cena']:,} €".replace(",", " ")
    return p + " / mes." if item.get("typ") == "najom" and item["cena"] < 10000 else p


def send_digest(cfg, typ, items):
    """Veľa nových naraz → jeden súhrn pre daný typ (rozdelený podľa limitu Telegramu)."""
    emoji, label = TYPY[typ]
    header = f"{emoji} <b>{label}: {len(items)} nových inzerátov</b>\n"
    order = {"sukromnik": 0, "nezname": 1, "rk": 2}
    items = sorted(items, key=lambda i: (i.get("okres") or "~", order.get(i.get("predajca"), 1)))
    chunk, current = header, None
    for it in items:
        okres = it.get("okres") or "okres neurčený"
        if okres != current:
            current = okres
            kraj = LOK.kraj(okres) if LOK else ""
            head = f"\n📍 <b>{html.escape(okres)}</b>" + (f" · {kraj}" if kraj else "") + "\n"
            if len(chunk) + len(head) > 3800:
                tg_send(cfg, chunk, typ)
                chunk = header.replace("nových", "nových (pokr.)")
            chunk += head
        price = format_price(it)
        znacka = ("💶 " if "ZNÍŽENÁ" in it.get("poznamka", "") else "♻️ ") if it.get("poznamka") else ""
        line = (f"\n{znacka}{BADGE_SHORT.get(it.get('predajca'), '•')} "
                f"{('[' + html.escape(it['druh']) + '] ') if it.get('druh') else ''}"
                f"{html.escape((it.get('nazov') or '(bez názvu)')[:90])}"
                f"{' – ' + price if price else ''}\n{it['url']}\n")
        if len(chunk) + len(line) > 3800:
            tg_send(cfg, chunk, typ)
            chunk = header.replace("nových", "nových (pokr.)")
        chunk += line
    tg_send(cfg, chunk, typ)


# ---------------------------------------------------------------- E-mail

EMAIL_BUFFER = []   # (hladanie, item) – všetko nové z jednej kontroly → jeden e-mail
EMAIL_WARN = []     # varovania do e-mailu


def email_credentials(cfg):
    em = cfg.get("email", {})
    user = (os.environ.get("EMAIL_USER") or em.get("od", "")).strip()
    pwd = (os.environ.get("EMAIL_APP_PASSWORD") or em.get("heslo_aplikacie", "")).replace(" ", "").strip()
    to = (os.environ.get("EMAIL_TO") or em.get("komu", "") or user).strip()
    return user, pwd, to


def email_enabled(cfg):
    user, pwd, _ = email_credentials(cfg)
    return bool(user and pwd)


def email_send(cfg, subject, body_html, body_text=""):
    user, pwd, to = email_credentials(cfg)
    if not (user and pwd):
        return
    msg = MIMEMultipart("alternative")
    msg["Subject"], msg["From"], msg["To"] = subject, f"Realitný monitor <{user}>", to
    msg.attach(MIMEText(body_text or subject, "plain", "utf-8"))
    msg.attach(MIMEText(body_html, "html", "utf-8"))
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as smtp:
            smtp.login(user, pwd)
            smtp.sendmail(user, [a.strip() for a in to.split(",") if a.strip()], msg.as_string())
        log(f"  E-mail odoslaný: {subject}")
    except Exception as e:  # noqa
        log(f"  E-mail sa nepodarilo odoslať: {e}")


def flush_email(cfg):
    """Pošle e-maily z tejto kontroly – zvlášť PREDAJ a zvlášť NÁJOM."""
    global EMAIL_BUFFER, EMAIL_WARN
    if not email_enabled(cfg) or not (EMAIL_BUFFER or EMAIL_WARN):
        EMAIL_BUFFER, EMAIL_WARN = [], []
        return
    all_items = EMAIL_BUFFER
    if not all_items:
        _email_one(cfg, None, [])
    for typ in TYPY:
        group = [(n, it) for n, it in all_items if it.get("typ", "predaj") == typ]
        if group:
            _email_one(cfg, typ, group)
            EMAIL_WARN = []
    EMAIL_BUFFER, EMAIL_WARN = [], []



def _email_one(cfg, typ, items):
    prefix = f"{TYPY[typ][0]} [{TYPY[typ][1]}] " if typ else ""
    n_priv = sum(1 for _, it in items if it.get("predajca") == "sukromnik")
    if len(items) == 1:
        _, it = items[0]
        subject = (prefix + (it.get('nazov') or 'Nový inzerát'))[:120]
        if it.get("okres"):
            subject += f" – {it['okres']}"
    elif items:
        subject = prefix + f"{len(items)} nových inzerátov" + (f" ({n_priv}× súkromník)" if n_priv else "")
    else:
        subject = "⚠️ Realitný monitor – upozornenie"

    order = {"sukromnik": 0, "nezname": 1, "rk": 2}
    items = sorted(items, key=lambda x: (x[1].get("okres") or "~", order.get(x[1].get("predajca"), 1)))
    badge = {"sukromnik": "🟢 súkromník", "rk": "🏢 realitka", "nezname": "❔ predajca neznámy"}
    parts = ['<div style="font-family:Arial,sans-serif;font-size:15px;max-width:640px">']
    for w in EMAIL_WARN:
        parts.append(f'<p style="background:#fff3cd;padding:8px">{w}</p>')
    current, lines_txt = None, []
    for search_name, it in items:
        okres = it.get("okres") or "okres neurčený"
        if okres != current:
            current = okres
            kraj = LOK.kraj(okres) if LOK else ""
            parts.append(f'<h3 style="margin:18px 0 6px">📍 {html.escape(okres)}'
                         + (f' <span style="color:#777;font-weight:normal">· {kraj}</span>' if kraj else "") + "</h3>")
            lines_txt.append(f"\n== {okres} ==")
        price = format_price(it) or "cena neuvedená"
        title = html.escape(it.get("nazov") or "(bez názvu)")
        parts.append(
            f'<p style="margin:0 0 12px"><a href="{html.escape(it["url"])}" style="font-weight:bold">{title}</a><br>'
            f'💶 {price} &nbsp; {badge.get(it.get("predajca"), "")}<br>'
            f'<span style="color:#777;font-size:13px">{html.escape(search_name)}</span></p>')
        lines_txt.append(f"{it.get('nazov','')} | {price} | {it['url']}")
    parts.append("</div>")
    email_send(cfg, subject, "".join(parts), "\n".join(lines_txt))



def format_message(item):
    typ = item.get("typ", "predaj")
    emoji, label = TYPY[typ]
    badge = {"sukromnik": "🟢 SÚKROMNÍK", "rk": "🏢 realitka", "nezname": "❔ predajca neznámy"}
    druh = f" · {html.escape(item['druh'])}" if item.get("druh") else ""
    stav = "nový inzerát" if not item.get("poznamka") else ("znížená cena" if "ZNÍŽENÁ" in item["poznamka"] else "znovu pridaný")
    lines = [f"{emoji} <b>{label}{druh}</b> – {stav}"]
    if item.get("poznamka"):
        lines.append(html.escape(item["poznamka"]))
    lines.append(html.escape(item.get("nazov") or "(bez názvu)"))
    if item.get("cena"):
        lines.append(f"💶 {format_price(item)}")
    if item.get("predajca"):
        lines.append(badge.get(item["predajca"], ""))
    if item.get("okres"):
        kraj = LOK.kraj(item["okres"]) if LOK else ""
        lines.append(f"📍 okres {html.escape(item['okres'])}" + (f" · {kraj}" if kraj else ""))
    else:
        lines.append("📍 okres neurčený")
    lines.append(item["url"])
    return "\n".join(lines)


def print_chat_id(cfg):
    """Vypíše všetky chaty a skupiny, kde je bot (aj keď mu tam nikto nepísal)."""
    token, _ = tg_credentials(cfg)
    if not token or "SEM_" in token:
        sys.exit("Chýba TELEGRAM_TOKEN.")
    r = requests.get(f"https://api.telegram.org/bot{token}/getUpdates",
                     params={"allowed_updates": '["message","my_chat_member","channel_post"]'},
                     timeout=30).json()
    chats = {}
    for u in r.get("result", []):
        for key in ("message", "my_chat_member", "channel_post", "edited_message"):
            c = (u.get(key) or {}).get("chat")
            if c:
                chats[c["id"]] = (c.get("type", ""), c.get("title") or c.get("first_name") or "")
    if not chats:
        print("Nič som nenašiel. Napíš do skupiny správu (napr. /start@juraj_reality_bot) a spusti znova.")
    print("===== CHATY, KDE JE BOT =====")
    for cid, (typ, name) in chats.items():
        print(f"chat_id = {cid}   typ: {typ}   názov: {name}")
    print("=============================")


# ---------------------------------------------------------------- hlavná logika

zero_counter = {}


def check_search(search, cfg, con, session, test=False):
    name, url = search.get("nazov", "?"), search.get("url", "")
    if not url.startswith("http") or search.get("vypnute"):
        return []
    st = cfg["nastavenia"]
    typ = typ_hladania(search)
    max_pages = int(search.get("strany", st.get("strany", 3)))
    initialized = is_initialized(con, name)
    log(f"Kontrolujem: {name}")

    listings, page_url, page_no = {}, url, 0
    while page_url and page_no < max_pages:
        page_no += 1
        try:
            page_html = fetch(page_url, session)
        except requests.RequestException as e:
            log(f"  Chyba pri načítaní strany {page_no}: {e}")
            break
        page_items = extract_listings(page_html, page_url)
        listings.update(page_items)
        # zoradené od najnovších → keď je celá strana už videná, ďalej nemusíme
        if initialized and page_items and all(is_seen(con, k) for k in page_items):
            break
        nxt = find_next_page(page_html, page_url)
        if not nxt and page_items and "nehnutelnosti.sk" in url:
            sep = "&" if "?" in url else "?"
            nxt = f"{url}{sep}page={page_no + 1}"
        page_url = nxt
        if page_url and page_no < max_pages:
            polite_pause()

    log(f"  Na {page_no} stranách {len(listings)} inzerátov")
    if not listings:
        zero_counter[name] = zero_counter.get(name, 0) + 1
        if zero_counter[name] == 3 and not test:
            EMAIL_WARN.append(f"⚠️ „{html.escape(name)}“ 3× za sebou nenašiel žiadne inzeráty – skontroluj URL.")
            tg_send(cfg, f"⚠️ Monitor: „{html.escape(name)}“ 3× za sebou nenašiel žiadne inzeráty. "
                         "Skontroluj URL alebo sa zmenil web.")
        return []
    zero_counter[name] = 0

    if test:
        for i, item in enumerate(list(listings.values())[:5]):
            extra = ""
            if i < 2:  # pri dvoch skúsi otvoriť detail a určiť okres, cenu, predajcu
                polite_pause()
                try:
                    d = analyze_detail(fetch(item["url"], session))
                    okres = LOK.najdi(d["nazov"] or item["nazov"], d["text_raw"]) if LOK else ""
                    extra = f"   [okres: {okres or '?'}, cena: {d['cena'] or '?'}, predajca: {d['predajca']}]"
                except requests.RequestException as e:
                    extra = f"   [detail chyba: {e}]"
            print(f"    • {item['nazov'][:70]}  →  {item['url']}{extra}")
        return []

    if not initialized:
        for key, item in listings.items():
            mark_seen(con, key, name, item["nazov"], item["url"])
        mark_initialized(con, name)
        con.commit()
        log("  Prvé spustenie – súčasné inzeráty si zapamätám, upozorním až na nové.")
        return []

    new = [(k, it) for k, it in listings.items() if not is_seen(con, k)]
    to_send = []
    for key, item in new:
        item.update({"cena": None, "cena_text": "", "cena_zdroj": "chyba"})
        if st.get("otvarat_detail", True):
            polite_pause()
            try:
                detail = analyze_detail(fetch(item["url"], session))
                item.update({k: v for k, v in detail.items() if v and not (k == "nazov" and len(v) < len(item["nazov"]) // 2)})
                item.update({k: detail[k] for k in ("cena", "cena_text", "cena_zdroj")})
            except requests.RequestException as e:
                log(f"  Detail sa nenačítal ({e}), posielam bez neho")
        CENA_STAT[base_domain(urlparse(item["url"]).netloc)][item["cena_zdroj"]] += 1
        item["okres"] = LOK.najdi(item.get("nazov", ""), item.get("text_raw", "")) if LOK else ""
        mark_seen(con, key, name, item["nazov"], item["url"])
        con.commit()
        item["typ"], item["hladanie"] = typ, name
        if search.get("druh"):
            item["druh"] = DRUHY.get(search["druh"], search["druh"])
        else:  # druh tak, ako ho uvádza portál
            item["druh"] = druh_z_textu(item.get("text_raw", "")) or odhad_druhu(item.get("nazov", ""))
        dup = najdi_duplicitu(con, item)
        uloz_odtlacok(con, item)
        con.commit()
        if dup:
            item["poznamka"] = poznamka_k_duplicite(item, dup)
            log(f"  Duplicita: {item.get('nazov','')[:50]} ~ {dup[0]}")
        if passes_filters(item, st, typ):
            to_send.append(item)

    log(f"  Nových: {len(new)}, na odoslanie po filtroch: {len(to_send)}")
    return to_send


def dispatch(cfg, typ, items):
    """Pošle nové inzeráty jedného typu – pár samostatne, viac ako súhrn."""
    if not items:
        return
    limit = int(cfg["nastavenia"].get("max_samostatnych_sprav", 5))
    if len(items) > limit:
        send_digest(cfg, typ, items)
    else:
        for item in items:
            tg_send(cfg, format_message(item), typ)


def zapis_leady(items, dni=60):
    """Pridá nové inzeráty do leady.json (načíta si ich ABOS). Staršie ako `dni` sa zmažú."""
    try:
        data = json.loads(LEADY_PATH.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        data = {"leady": []}
    existujuce = {l["id"] for l in data.get("leady", [])}
    teraz = datetime.now()
    pridane = 0
    for it in items:
        lid = listing_key(it["url"])
        if lid in existujuce:
            continue
        existujuce.add(lid)
        pridane += 1
        data["leady"].append({
            "id": lid,
            "datum": teraz.strftime("%Y-%m-%d %H:%M"),
            "typ": "Predaj" if it.get("typ", "predaj") == "predaj" else "Nájom",
            "druh": it.get("druh", ""),
            "okres": it.get("okres", ""),
            "kraj": LOK.kraj(it["okres"]) if LOK and it.get("okres") else "",
            "obec": LOK.najdi_obec(it.get("nazov", ""), it.get("text_raw", "")) if LOK else "",
            "nazov": bez_kontaktov(it.get("nazov", "")),
            "cena": it.get("cena") if it.get("cena") else None,
            "cena_text": it.get("cena_text", ""),
            "cena_zdroj": it.get("cena_zdroj", "nenajdena"),
            "plocha_m2": it.get("plocha"),
            "izby": it.get("izby"),
            "cena_m2": round(it["cena"] / it["plocha"])
            if it.get("cena") and it.get("plocha") and it.get("typ") == "predaj"
            and it.get("cena_zdroj") in SPOLAHLIVA_CENA else None,
            "predajca": {"sukromnik": "súkromník", "rk": "realitka"}.get(it.get("predajca"), "neznámy"),
            "poznamka": it.get("poznamka", ""),
            "portal": base_domain(urlparse(it["url"]).netloc),
            "url": it["url"],
        })
    hranica = (teraz - timedelta(days=dni)).strftime("%Y-%m-%d")
    data["leady"] = [l for l in data["leady"] if l["datum"][:10] >= hranica]
    data["aktualizovane"] = teraz.strftime("%Y-%m-%d %H:%M")
    data["pocet"] = len(data["leady"])
    LEADY_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"leady.json: +{pridane} nových, spolu {data['pocet']}")


CENA_STAT = defaultdict(Counter)  # portál → {cena_zdroj: počet} za tento beh


def log_cena_stat():
    if not CENA_STAT:
        log("Cena – súhrn: žiadne nové inzeráty.")
        return
    casti = [f"{portal}: " + ", ".join(f"{z} {n}" for z, n in c.most_common()) for portal, c in sorted(CENA_STAT.items())]
    log("Cena – súhrn podľa portálu: " + " | ".join(casti))


def run_once(cfg, con, session, test=False):
    CENA_STAT.clear()
    searches = rozbal_hladania(cfg)
    if not searches:
        log("V config.toml nie je žiadne [[hladanie]].")
    nove = {t: [] for t in TYPY}
    for s_ in searches:
        found = check_search(s_, cfg, con, session, test=test) or []
        for it in found:
            nove[it.get("typ", "predaj")].append(it)
        polite_pause()
    log_cena_stat()
    if test:
        return
    st = cfg["nastavenia"]
    zapis_leady([it for items in nove.values() for it in items])
    if st.get("telegram_spravy", False):
        for typ, items in nove.items():
            dispatch(cfg, typ, items)
    if st.get("email_spravy", False):
        for typ, items in nove.items():
            EMAIL_BUFFER.extend((it["hladanie"], it) for it in items)
        flush_email(cfg)


def main():
    ap = argparse.ArgumentParser(description="Realitný monitor")
    ap.add_argument("--raz", action="store_true", help="jedna kontrola a koniec")
    ap.add_argument("--test", action="store_true", help="skúšobné spustenie bez ukladania")
    ap.add_argument("--chat-id", action="store_true", help="zistiť Telegram chat_id")
    args = ap.parse_args()

    cfg = load_config()
    if args.chat_id:
        print_chat_id(cfg)
        return

    global LOK
    LOK = okresy.Lokator(log=log)
    con = db_connect()
    session = requests.Session()

    if args.test:
        tg_send(cfg, "✅ Realitný monitor: testovacia správa – Telegram funguje.")
        if email_enabled(cfg):
            email_send(cfg, "✅ Realitný monitor – testovací e-mail",
                       "<p>E-mailové upozornenia fungujú. Nové inzeráty ti budú chodiť sem.</p>")
        else:
            log("E-mail nie je nastavený (EMAIL_USER / EMAIL_APP_PASSWORD) – posielam len Telegram.")
        run_once(cfg, con, session, test=True)
        return
    if args.raz:
        run_once(cfg, con, session)
        return

    interval = max(3, int(cfg["nastavenia"].get("interval_minut", 10)))
    log(f"Monitor beží, kontrola každých ~{interval} min. Zastavíš Ctrl+C.")
    while True:
        try:
            run_once(cfg, con, session)
        except Exception as e:  # monitor nesmie spadnúť kvôli jednej chybe
            log(f"Neočakávaná chyba: {e!r}")
        time.sleep(interval * 60 + random.uniform(-30, 60))


if __name__ == "__main__":
    main()
