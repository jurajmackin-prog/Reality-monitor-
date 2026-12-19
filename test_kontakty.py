"""Test: bez_kontaktov() maže telefóny a e-maily, ale nesmie rozbíjať bežné slová (Mobilný, Hotel, Ateliér ...).
Všetky čísla sú vymyslené."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from monitor import bez_kontaktov  # noqa: E402

# (vstup, očakávaný výstup)
PRIPADY = [
    # bežné slová ostávajú CELÉ
    ("Rekreačný pozemok 783 m² – Modra, Šnaudy | Mobilný dom", "Rekreačný pozemok 783 m² – Modra, Šnaudy | Mobilný dom"),
    ("Mobilheim 2 izby, záhrada", "Mobilheim 2 izby, záhrada"),
    ("Hotel pri jazere, 12 izieb", "Hotel pri jazere, 12 izieb"),
    ("Pozemok pri hoteli v Senci", "Pozemok pri hoteli v Senci"),
    ("Telocvičňa a motel na predaj", "Telocvičňa a motel na predaj"),
    ("Ateliér v centre Bratislavy", "Ateliér v centre Bratislavy"),
    ("Kontaktný bod, bezkontaktné odovzdanie", "Kontaktný bod, bezkontaktné odovzdanie"),
    # kontakty sa mažú aj so štítkom
    ("Tel.: 0900 000 000", ""),
    ("tel. 0900000000 volať večer", "volať večer"),
    ("Mobil: +421 900 000 000 alebo e-mail jan@example.sk", "alebo e-mail"),
    ("Telefón 02/123 456 78", ""),
    ("Kontakt: 0900 000 000", ""),
    ("Predaj domu, volať 0900 000 000 po 18:00", "Predaj domu, volať po 18:00"),
    ("Cena: 14 500 €", "Cena: 14 500 €"),
]

chyby = 0
for vstup, ocakavane in PRIPADY:
    vysledok = bez_kontaktov(vstup)
    ok = vysledok == ocakavane
    chyby += 0 if ok else 1
    print(("OK    " if ok else "CHYBA ") + repr(vstup) + " -> " + repr(vysledok) + ("" if ok else "  (čakal som " + repr(ocakavane) + ")"))
print()
print("CHYBY:", chyby, "z", len(PRIPADY))
sys.exit(1 if chyby else 0)
