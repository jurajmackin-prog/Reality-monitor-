"""Cena z inzerátu: berie sa len to, čo je v inzeráte výslovne uvedené ako cena.

Poradie zdrojov:
 1. strojovo čitateľný údaj stránky (meta product:price:amount, JSON-LD), ak je jednoznačný,
 2. riadok so štítkom „Cena“ alebo „Nájomné“ v texte stránky,
 3. inak žiadna cena (None). Nehádame podľa prvého „€“ na stránke.

vytiahni_cenu(page_html, text) -> {"cena": číslo | None, "cena_text": str, "cena_zdroj": str}
  page_html = pôvodné HTML stránky (pred mazaním značiek script/style),
  text      = text stránky tak, ako ho už skladá analyze_detail().
cena_zdroj: "meta" | "json-ld" | "stitok" | "stitok-bez-sumy" | "nenajdena".
"""
import json
import re

from bs4 import BeautifulSoup

# 189 000 | 189000 | 189.000 | 189 000,- | 189 000,00 | 1 250,50   +   €, EUR, euro
SUMA_RE = re.compile(
    r"(?<!\d)"
    r"(?P<cele>\d{1,3}(?:[\s\u00a0\u202f.]\d{3})+|\d{3,8})"
    r"(?P<des>[.,]\d{1,2}(?!\d))?"
    r"\s*(?:[.,]\s*[-–—]+)?"
    r"\s*(?:€|eur\b|euro\b)",
    re.I,
)
STITOK_RE = re.compile(r"\b(?:cena|n[aá]jomn[eé])\b", re.I)
BEZ_SUMY_RE = re.compile(
    r"(?:dohod\w*|info\s+v\s+rk|v\s+texte|pon[uú]knite|na\s+vy[zž]iadanie|nezadan\w*|neuveden\w*)",
    re.I,
)
# „cena za m²“ nie je cena nehnuteľnosti
ZA_M2_RE = re.compile(r"\s*(?:za\s*(?:1\s*)?m(?:2|²|etr)|/\s*m(?:2|²)|na\s*m(?:2|²))", re.I)


def _hodnota(m):
    cele = int(re.sub(r"\D", "", m.group("cele")))
    des = m.group("des")
    if des and int(des[1:]):
        return round(cele + int(des[1:]) / (10 ** len(des[1:])), 2)
    return cele


def _cislo(x):
    try:
        v = float(str(x).replace("\u00a0", "").replace(" ", "").replace(",", "."))
    except ValueError:
        return None
    return int(v) if v == int(v) else round(v, 2)


def _meta_cena(soup):
    for prop in ("product:price:amount", "og:price:amount"):
        el = soup.find("meta", property=prop) or soup.find("meta", attrs={"name": prop})
        if el and el.get("content"):
            v = _cislo(el["content"])
            if v and v > 0:
                return v
    return None


def _json_ld_cena(soup):
    """Cena z JSON-LD len vtedy, keď je v celej stránke práve jedna (inak by mohla byť z podobných inzerátov)."""
    ceny = set()
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or tag.get_text() or "")
        except ValueError:
            continue
        zasobnik = [data]
        while zasobnik:
            x = zasobnik.pop()
            if isinstance(x, dict):
                if "price" in x and str(x.get("priceCurrency", "EUR")).upper() in ("EUR", "€"):
                    v = _cislo(x["price"])
                    if v and v > 0:
                        ceny.add(v)
                zasobnik.extend(x.values())
            elif isinstance(x, list):
                zasobnik.extend(x)
    return next(iter(ceny)) if len(ceny) == 1 else None


def vytiahni_cenu(page_html, text):
    soup = BeautifulSoup(page_html or "", "html.parser")

    v = _meta_cena(soup)
    if v:
        return {"cena": v, "cena_text": f"{v} € (údaj stránky)", "cena_zdroj": "meta"}
    v = _json_ld_cena(soup)
    if v:
        return {"cena": v, "cena_text": f"{v} € (údaj stránky)", "cena_zdroj": "json-ld"}

    text = " ".join((text or "").split())
    for m in STITOK_RE.finditer(text):
        okno = text[m.end(): m.end() + 45]
        if ZA_M2_RE.match(okno):
            continue
        zvysok = re.sub(r"^[\s:\-–—]+", "", okno)
        b = BEZ_SUMY_RE.match(zvysok)
        if b:
            koniec = m.end() + (len(okno) - len(zvysok)) + b.end()
            return {"cena": None, "cena_text": text[m.start(): koniec], "cena_zdroj": "stitok-bez-sumy"}
        s = SUMA_RE.search(okno)
        if s and len(okno[: s.start()]) <= 30 and not re.search(r"\d|[.!?]\s", okno[: s.start()]):
            return {"cena": _hodnota(s), "cena_text": text[m.start(): m.end() + s.end()], "cena_zdroj": "stitok"}
    return {"cena": None, "cena_text": "", "cena_zdroj": "nenajdena"}
