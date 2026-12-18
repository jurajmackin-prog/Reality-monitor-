# Realitný monitor – poznámky pre Claude

- Majiteľ: Juraj (komunikácia po slovensky, často z mobilu).
- Beží na GitHub Actions (`.github/workflows/monitor.yml`), cron každých 10 min, `python monitor.py --raz`.
- Pamäť videných inzerátov: `videne.db` (SQLite) – workflow ju commituje späť do repozitára. Nemazať.
- `obce_sk.tsv` = GeoNames PSČ/obce/okresy, stiahne sa automaticky pri prvom behu.
- Nastavenia pre používateľa sú v `config.toml` (portály = URL vyhľadávaní). Tajomstvá (TELEGRAM_TOKEN, TELEGRAM_CHAT_ID, EMAIL_USER, EMAIL_APP_PASSWORD, EMAIL_TO) sú v GitHub Secrets – nikdy ich nepísať do súborov.
- `okresy.py` = určenie okresu z textu inzerátu.
- Pri zmenách over syntax a ak sa dá, otestuj `python monitor.py --test`.
- Každé [[hladanie]] má `typ = "predaj" | "najom"`; predaj a nájom sa posielajú oddelene (vlastné súhrny, e-maily, voliteľne vlastné chaty TELEGRAM_CHAT_ID_PREDAJ / _NAJOM). Ceny per typ v [nastavenia.predaj] / [nastavenia.najom].
- URL s `{druh}` sa rozbalí podľa `druhy` v [nastavenia] (byt, dom, pozemok, chata, garaz, ...) – Bazoš kategórie reality.bazos.sk/predam/<druh>/.
- Duplicity: tabuľka `odtlacky` vo videne.db (slová nadpisu + cena + okres, 30 dní); znovu pridaný / iný portál / znížená cena → správa s poznámkou ♻️/💶.
- Nové inzeráty (po filtroch) sa zapisujú do `leady.json` (60 dní) pre import do ABOS; Telegram/e-mail len ak `telegram_spravy`/`email_spravy = true`.
- Cena: `cena.py` → `vytiahni_cenu(page_html, text)` – len výslovne uvedená cena (meta, JSON-LD, štítok „Cena/Nájomné“), inak `null`; text popisu predajcu sa pri hľadaní ceny vynecháva. Test: `python test_cena.py` (musí prejsť). `cena_zdroj` ∈ meta | json-ld | stitok | stitok-bez-sumy | nenajdena | chyba. Na konci behu log „Cena – súhrn podľa portálu“.
- leady.json je verejný: bez popisu a fotky, `nazov` a `cena_text` prechádzajú `bez_kontaktov()`. „Znížená cena“ len keď je cena spoľahlivá (meta/json-ld/stitok) na oboch stranách.
