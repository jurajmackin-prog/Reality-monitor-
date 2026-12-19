"""Test: vytiahni_cenu() oproti starému parse_price() na vymyslených stránkach (živé portály odtiaľto nie sú dostupné)."""
import os
import re
import sys

from bs4 import BeautifulSoup

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cena import vytiahni_cenu  # noqa: E402

# starý kód z monitor.py (PR #10): prvé „€“ kdekoľvek v texte stránky
OLD_RE = re.compile(r"(\d{1,3}(?:[\s\u00a0\u202f.]\d{3})+|\d{3,7})\s*(?:€|eur\b)", re.I)


def stary(text):
    m = OLD_RE.search(text)
    return int(re.sub(r"\D", "", m.group(1))) if m else None


def text_stranky(html):
    """Rovnako ako analyze_detail(): zmaž script/style/header/footer/nav/aside/form, potom text."""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "header", "footer", "nav", "aside", "form"]):
        tag.decompose()
    main = soup.find("main") or soup.find("article") or soup.body or soup
    return " ".join(main.get_text(" ", strip=True).split())


def stranka(telo, hlava=""):
    return f"<html><head>{hlava}</head><body><main>{telo}</main></body></html>"


LD1 = '<script type="application/ld+json">{"@type":"Product","offers":{"@type":"Offer","price":"189000","priceCurrency":"EUR"}}</script>'
LD_VIAC = ('<script type="application/ld+json">{"@type":"ItemList","itemListElement":['
           '{"offers":{"price":"120000","priceCurrency":"EUR"}},{"offers":{"price":"95000","priceCurrency":"EUR"}}]}</script>')

# (názov, html, očakávaná cena, očakávaný zdroj)
PRIPADY = [
    ("Bazoš: Cena: 189 000 €", stranka("<h1>Predám 2i byt Senec</h1><table><tr><td>Lokalita:</td><td>903 01 Senec</td></tr>"
                                      "<tr><td>Cena:</td><td><b>189 000 €</b></td></tr></table><div>Pekný byt.</div>"), 189000, "stitok"),
    ("Cena: 150 000,- €", stranka("<h1>Dom</h1><p>Cena: 150 000,- €</p>"), 150000, "stitok"),
    ("Cena: 189.000,- Eur", stranka("<h1>Dom</h1><p>Cena: 189.000,- Eur</p>"), 189000, "stitok"),
    ("Cena: Dohodou", stranka("<h1>Dom</h1><p>Cena: Dohodou</p><p>Poštovné 180 €</p>"), None, "stitok-bez-sumy"),
    ("Reklama 180 € pred cenou", stranka("<div>Topovať inzerát za 180 €</div><h1>Byt</h1><p>Cena: 249 000 €</p>"), 249000, "stitok"),
    ("Cena za m² je pred celkovou", stranka("<h1>Byt</h1><p>Cena za m² 2 429 €</p><p>Cena: 189 000 €</p>"), 189000, "stitok"),
    ("Prenájom 850 €/mesiac", stranka("<h1>Prenájom 2i</h1><p>Cena: 850 €/mesiac</p>"), 850, "stitok"),
    ("Nájomné: 850,- € + energie", stranka("<h1>Prenájom</h1><p>Nájomné: 850,- € + energie</p>"), 850, "stitok"),
    ("JSON-LD jedna cena", stranka("<h1>Byt</h1>", LD1), 189000, "json-ld"),
    ("JSON-LD viac cien (podobné inzeráty) a štítok", stranka("<h1>Byt</h1><p>Cena: 99 000 €</p>", LD_VIAC), 99000, "stitok"),
    ("JSON-LD viac cien a žiadny štítok", stranka("<h1>Byt</h1><p>Odmena 180 €</p>", LD_VIAC), None, "nenajdena"),
    ("Meta cena", stranka("<h1>Byt</h1>", '<meta property="product:price:amount" content="175000">'), 175000, "meta"),
    ("Žiadna cena, v texte len 180 €", stranka("<h1>Dom Pezinok</h1><p>Odmena za nájdenie 180 € .</p>"), None, "nenajdena"),
    ("Cena: 1 250,50 €", stranka("<h1>Byt</h1><p>Cena: 1 250,50 €</p>"), 1250.5, "stitok"),
    ("Cena: v texte", stranka("<h1>Byt</h1><p>Cena: v texte</p>"), None, "stitok-bez-sumy"),
    ("Pevná medzera 189 000 €", stranka("<h1>Byt</h1><p>Cena: 189\u00a0000\u00a0€</p>"), 189000, "stitok"),
    ("Cena: 189000€", stranka("<h1>Byt</h1><p>Cena: 189000€</p>"), 189000, "stitok"),
    ("Cena: 189 000 EUR", stranka("<h1>Byt</h1><p>Cena: 189 000 EUR</p>"), 189000, "stitok"),
    ("Cena nehnuteľnosti: 189 000 €", stranka("<h1>Byt</h1><p>Cena nehnuteľnosti: 189 000 €</p>"), 189000, "stitok"),
    ("Prvý štítok vyhráva (popis až potom)", stranka("<h1>Pozemok</h1><p>Cena: 89 000 €</p><p>Cena 180 € za m² pozemku</p>"), 89000, "stitok"),
    ("Len cena za m², bez celkovej", stranka("<h1>Byt</h1><p>Cena za m²: 2 429 €</p>"), None, "nenajdena"),
    ("Cena je 189 000 €", stranka("<h1>Byt</h1><p>Cena je 189 000 €</p>"), 189000, "stitok"),
    ("Cena na mesiac: 850 €", stranka("<h1>Prenájom</h1><p>Cena na mesiac: 850 €</p>"), 850, "stitok"),
    ("Dohodou, ale suma v popise (nehádať)", stranka("<h1>Dom</h1><p>Cena dohodou</p><p>Podobný dom sa predal za 150 000 €</p>"), None, "stitok-bez-sumy"),
]

chyby = 0
print(f"{'prípad':52} {'starý kód':>10} {'nový kód':>10}  zdroj")
for nazov, html, ocak_cena, ocak_zdroj in PRIPADY:
    text = text_stranky(html)
    r = vytiahni_cenu(html, text)
    ok = (r["cena"] == ocak_cena) and (r["cena_zdroj"] == ocak_zdroj)
    chyby += 0 if ok else 1
    print(f"{nazov[:52]:52} {str(stary(text)):>10} {str(r['cena']):>10}  {r['cena_zdroj']:<16} {'OK' if ok else 'CHYBA (čakal som ' + str(ocak_cena) + ' / ' + ocak_zdroj + ')'}  {r['cena_text']!r}")

print()
print("CHYBY:", chyby, "z", len(PRIPADY))
sys.exit(1 if chyby else 0)
