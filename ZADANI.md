# Klikuj – zadání (v1.1)

## Cíl
Webová aplikace pro malou skupinu kamarádů (3–10 lidí) s klikovací výzvou.
Denní cíl je **50 kliků** (víc se počítá). Každý vidí, jak je na tom on i ostatní.
Nejde o soutěžení – žádné pořadí, série ani rekordy. Jde jen o to, jestli má kdo dnes splněno.

## Uživatelé a přihlášení
- Účty zakládá pouze admin (žádná veřejná registrace).
- Přihlášení **jménem a heslem** přímo v aplikaci, dlouhá session (telefon si pamatuje přihlášení).
- Admin může uživateli resetovat heslo nebo ho deaktivovat. Uživatel si může heslo změnit sám.
- Při prvním startu se vytvoří admin účet (z proměnných prostředí, jinak s náhodným heslem vypsaným do logu).

## Funkce
1. **Dnes (úvodní stránka)** – v tomto pořadí:
   - Stav party: všichni s průběhem k cíli (např. „35 / 50“, „✓ 72“), ty první, ostatní abecedně.
   - Tvoje kliky: kolečko s dnešním průběhem a pod ním zápis.
   - Živá aktualizace: stránka každých 5 s stahuje `/api/dnes` (JSON) a sama přepíše stav party, bez reloadu. Jen když je karta viditelná.
2. **Zápis kliků**
   - Rychlá tlačítka +5 / +10 / +20 / +25 / +50 a pole na vlastní číslo.
   - Víc sérií za den, sčítají se.
   - Zápis možný za dnešek a **až 3 dny zpět**.
   - Pod formulářem štítky s vlastními zápisy vybraného dne (např. „+20 ×“) – jen kvůli opravě překlepu, smazat jde v okně 3 dnů.
3. **Přehled (týden)**
   - Tabulka lidé × dny týdne: splněno / rozpracováno / nic, bez pořadí.
   - Listování po týdnech zpět.
   - Společný souhrn: kolik dní splnila celá parta dohromady.
   - Aktuální týden se při změně sám obnoví.
4. **Profil**
   - Dnes, splněných dní (X z Y), kliků celkem.
   - Kalendář po dnech: splněno / rozpracováno / nic.
   - Graf denních počtů za posledních 30 dní s čarou cíle.
5. **Večerní připomínka (web push přes PWA)**
   - Když nemáš splněno, v nastavený čas přijde notifikace („Dneska máš 20/50, ještě 30 💪“).
   - Čas si nastaví každý sám (výchozí 20:00), lze vypnout.
   - Volitelná druhá připomínka „poslední šance“ ve 22:00.
   - Kdo má splněno, tomu nic nechodí.
   - iPhone: funguje jen po přidání na plochu (iOS 16.4+) – v aplikaci je návod.

## Pravidla
- Den = časové pásmo **Europe/Prague**, končí o půlnoci.
- Splněný den = součet kliků za den ≥ cíl (výchozí 50, nastavitelný adminem).
- Začátek výzvy nastavuje admin, výzva běží bez konce. Statistiky se počítají od začátku výzvy.
- Změna cíle platí od dneška dál; uplynulé dny se hodnotí podle cíle, který tehdy platil.

## Mimo rozsah (zatím)
- Odznaky, žebříčky, série a rekordy – neřešit.
- Historie / feed jednotlivých záznamů – neřešit.
- Reakce/komentáře, žolíky, postupné navyšování cíle – možná později.

## Vzhled
- Světlý moderní minimalismus: šedé pozadí, bílé karty, pastelové barvy (šalvějová = splněno), žádný tmavý režim.
- Primárně pro mobil.

## Technické řešení
- Python 3.12 + FastAPI, server-side šablony (Jinja2) + trocha vanilla JS.
- SQLite v jednom souboru ve volume.
- PWA: manifest + service worker, web push (VAPID klíče se vygenerují při prvním startu do `./data`).
- Plánovač připomínek běží uvnitř aplikace (jeden proces).
- Docker: jeden kontejner bez publikovaného portu, ve společné síti s cloudflared (`http://klikuj:8080`), data v named volume `klikuj-data`. Ven přes cloudflared tunel (HTTPS).
- Bezpečnost viz README (limity přihlášení, CSRF, CSP, push jen na známé služby).
