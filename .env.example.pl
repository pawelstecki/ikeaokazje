# Polski przyklad ustawien (wersja angielska: .env.example).
# Skopiuj ten plik do ~/.config/ikea-okazje.env i wypelnij, potem:
#   chmod 600 ~/.config/ikea-okazje.env
# Na Windowsie (bez WSL): %USERPROFILE%\.config\ikea-okazje.env, bez chmod
# (docs/zaawansowane.md, sekcja "Windows: Harmonogram zadan albo WSL").
#
# NA START wystarczy czesc "PODSTAWY": kanal powiadomien (Telegram albo
# e-mail), sklepy i szukane slowa. Czesc "ZAAWANSOWANE" nizej mozesz
# pominac - wszystko ma tam rozsadne wartosci domyslne. Opis: README.pl.md
# i docs/zaawansowane.md.
#
# To jest jedyne miejsce, w ktorym powinienes zmieniac swoje ustawienia.
# ikea_okazje.py aktualizuj spokojnie z GitHuba (np. git pull) - ten
# plik nigdy nie jest przez to nadpisywany, bo zyje poza repozytorium.
#
# Format: KLUCZ=wartosc, opcjonalnie z przedrostkiem "export ".
# Komentarz w linii zaczyna sie od "#" poprzedzonego spacja, np.
# MAX_PRICE=300 # zl (bez spacji, np. abc#def, "#" jest czescia wartosci).
# Wartosc zawierajaca " #" albo spacje na poczatku/koncu (np. haslo)
# wpisz w cudzyslowie: SMTP_PASS='ab #cd' - tresc w cudzyslowie jest
# brana doslownie, za cudzyslowem moze byc tylko komentarz. Gdy komentarz
# zostanie uciety z SMTP_PASS, SMTP_USER albo TELEGRAM_BOT_TOKEN bez
# cudzyslowu, skrypt ostrzega w logu.
# Blad w tym pliku konczy start komunikatem z nazwa pola albo numerem
# linii i kodem wyjscia 78 (systemd nie restartuje wtedy uslugi).

# =============================== PODSTAWY ===============================
# --- Jezyk odpowiedzi bota, powiadomien i bledow konfiguracji: pl albo en.
#     Bez tego wpisu skrypt dziala po angielsku (en) i pisze o tym
#     raz w logu. Komendy bota dzialaja w obu jezykach (/dodaj i /add itd.). ---
UI_LANGUAGE='pl'
#

# --- Powiadomienia: e-mail i/albo Telegram - potrzebujesz PRZYNAJMNIEJ
#     JEDNEGO w pelni skonfigurowanego kanalu, patrz README.pl.md ---
#
# "gmail" (domyslnie), "local587", "exim" albo "disabled" - patrz docs/zaawansowane.md.
# Inna wartosc (literowka, np. "smtp") powoduje czytelny blad przy
# starcie, a NIE jest traktowana jako "exim".
# SMTP_MODE='gmail'

# --- E-mail (wymagane, JESLI SMTP_MODE nie jest 'disabled') ---
SMTP_USER='twoj_email@gmail.com'
SMTP_PASS='haslo_aplikacji_16_znakow'
EMAIL_TO='twoj_email@gmail.com'

# Potrzebne tylko dla SMTP_MODE = "local587" lub "exim", jesli Twoj
# lokalny serwer pocztowy nie nazywa sie "localhost":
# SMTP_HOST='twoja-domena.pl'

# Tylko dla SMTP_MODE = "exim": adres nadawcy (dla gmail/local587
# nadawca jest SMTP_USER). Domyslnie ikea-watch@localhost.
# EMAIL_FROM='ikea-watch@twoja-domena.pl'

# Ustaw na 'false', jesli lokalny MTA ma przeterminowany/zly certyfikat,
# a i tak ufasz temu polaczeniu (bo nie wychodzi poza Twoj serwer).
# Dotyczy STARTTLS w trybach gmail/local587 (exim laczy sie bez TLS):
# VERIFY_TLS='true'

# --- Telegram (opcjonalny drugi kanal + komendy) - instrukcja w README.pl.md.
#     Jesli chcesz uzywac TYLKO Telegrama (bez e-maila), ustaw
#     SMTP_MODE='disabled' powyzej i wypelnij OBA pola nizej - pola SMTP
#     powyzej (SMTP_USER/SMTP_PASS/EMAIL_TO/SMTP_HOST) staja sie wtedy
#     niepotrzebne. Token bez chat_id (albo odwrotnie) jest odrzucany
#     jako niepelna konfiguracja - patrz docs/zaawansowane.md. Token musi miec format
#     od @BotFather (<liczba>:<litery, cyfry, _ i ->); inny, np. ze
#     spacja, konczy start bledem.
#     Komendy bota (pelna lista: /pomoc) to m.in. /status (stan monitora:
#     ostatnie sprawdzenie, backoff, alert), /oferty (dopasowania z
#     ostatniego sprawdzenia, zapisane w ~/.ikea_okazje_last_matches.json)
#     i /sprawdz (sprawdzenie od razu; nie w trakcie backoffu po 403/429 i
#     najczesciej co 5 minut od startu poprzedniego sprawdzenia). ---
TELEGRAM_BOT_TOKEN=''
TELEGRAM_CHAT_ID=''

# Przyklad konfiguracji "tylko Telegram" (bez e-maila) - odkomentuj i
# wypelnij prawdziwymi wartosciami, jesli nie chcesz uzywac e-maila:
# SMTP_MODE=disabled
# TELEGRAM_BOT_TOKEN=123456789:TWOJ-TOKEN-Z-BOTFATHER
# TELEGRAM_CHAT_ID=987654321

# --- Co monitorowac (uzywane TYLKO przy pierwszym uruchomieniu - potem
#     zarzadzaj lista komendami /dodaj, /usun, /numer, /usunnumer,
#     /dodajsklep, /usunsklep w Telegramie, albo edytuj
#     ~/.ikea_okazje_dynamic.json recznie) ---

# Numery sklepow IKEA, ktore chcesz monitorowac, oddzielone przecinkami.
# Domyslnie 294 (Wroclaw). WPISZ TYLKO SKLEPY, KTORE FAKTYCZNIE CHCESZ
# SLEDZIC - nie ma potrzeby (ani sensu) ustawiac tu wszystkich sklepow na
# raz, bo kazdy dodatkowy sklep to dodatkowe zapytania do API IKEA przy
# kazdym sprawdzeniu.
STORE_IDS=294

# Pelna, potwierdzona mapa wszystkich obslugiwanych sklepow IKEA w Polsce
# (storeId - nazwa) - do wpisania w STORE_IDS powyzej. Ta sama mapa jest
# wbudowana w kod (KNOWN_STORES) i dostepna w Telegramie pod komenda
# /sklepy, wiec NIE musisz recznie uzupelniac STORE_URL_SLUGS ponizej dla
# tych sklepow - wystarczy sam numer ID.
#   1224 - Bielsko-Biala
#   429  - IKEA Bydgoszcz
#   203  - IKEA Gdansk
#   306  - IKEA Katowice
#   204  - IKEA Krakow
#   329  - IKEA Lodz
#   311  - IKEA Lublin
#   205  - IKEA Poznan
#   583  - IKEA Szczecin
#   188  - IKEA Warszawa Janki
#   307  - IKEA Warszawa Targowek
#   294  - IKEA Wroclaw
#
# Sklep z innego kraju: <kraj>:<numer>, np. STORE_IDS=294,de:324 (numery
# pokazuje komenda /sklepy de w Telegramie). Wiecej w czesci ZAAWANSOWANE.

# Slowo moze miec wlasny limit ceny zamiast MAX_PRICE, np. sofa<=1500 albo
# sofa<=80 EUR (tutaj czesc dziesietna po kropce: lampa<=49.90).
SEARCH_TERMS=Stall,poscie
# Numery artykulu sa normalizowane do samych cyfr - mozesz wpisywac je z
# kropkami albo spacjami (np. "905.574.19" lub "905 574 19"), to i tak
# ten sam numer, co "90557419".
# SEARCH_ARTICLE_NUMBERS=90557419

# ============================= ZAAWANSOWANE =============================

# --- Sklepy w innych krajach (docs/zaawansowane.md, "Sklepy w innych
#     krajach") ---
# Kraj sklepow wpisanych bez przedrostka (sam numer). Domyslnie pl. Jesli
# mieszkasz w innym kraju, ustaw jego kod PRZED pierwszym startem, np. de -
# wtedy polskie sklepy wpisujesz jako pl:294. Nie zmieniaj go pozniej:
# zmienia tez znaczenie numerow zapisanych w ~/.ikea_okazje_dynamic.json.
# COUNTRY=pl
#
# Inny jezyk strony IKEA dla kraju z kilkoma jezykami (np. Szwajcaria,
# Belgia) albo kraj spoza wbudowanej listy. Format kraj:jezyk po przecinku.
# COUNTRY_LANGUAGES=ch:fr,be:fr

# --- Filtry (domyslnie wylaczone - zostaw puste, jesli nie potrzebujesz) ---
# MIN_DISCOUNT_PERCENT i MAX_PRICE musza byc liczba >= 0 (np. 300, 299.99
# albo 299,99; MIN_DISCOUNT_PERCENT moze miec '%', np. 30%); inna wartosc
# (np. "300zl") konczy start czytelnym bledem.
# MIN_DISCOUNT_PERCENT=30
# MAX_PRICE=300
# Limit ceny dla jednej waluty (MAX_PRICE_<WALUTA>) - przy sklepach z kilku
# krajow. MAX_PRICE dotyczy wtedy pozostalych walut, np. 300 zl i 80 EUR:
# MAX_PRICE_EUR=80
# MIN_DISCOUNT_PERCENT i MAX_PRICE(_<WALUTA>) zmienisz tez z Telegrama
# (/minrabat, /maxcena); taka zmiana ma pierwszenstwo przed tym plikiem
# do /minrabat reset albo /maxcena reset.
# KEYWORDS_EXCLUDE=front,uchwyt,noga,sruba

# Jesli 'true', slowo kluczowe pasuje tylko jako cale slowo/fraza (tuz
# przed nim i tuz za nim nie moze byc litery ani cyfry): "hem" pasuje do
# "HEM komoda", ale nie do "HEMNES". Domyslnie 'false' - wystarczy
# fragment tekstu, wiec "hem" pasuje tez do "HEMNES". Dotyczy tylko slow
# kluczowych: KEYWORDS_EXCLUDE dalej dziala na fragmentach (np. "front"
# wyklucza tez "frontowy"), numery artykulow bez zmian. KEYWORDS_EXCLUDE
# odsiewa tylko trafienia po slowach kluczowych - produkt dopasowany po
# numerze artykulu jest zglaszany nawet z wykluczonym slowem w opisie.
# MATCH_WHOLE_WORDS=false

# Jesli 'true', pierwsze uruchomienie wysle alert dla wszystkiego, co
# jest juz widoczne. Domyslnie 'false'.
# ALERT_EXISTING_ON_FIRST_RUN=false

# --- Alert o awarii monitora ---
# Po tylu kolejnych nieudanych cyklach (blad sklepu inny niz pelna
# blokada 403/429, zmieniony format API, blad pliku stanu ofert) skrypt
# wysyla JEDEN alert, a po pierwszym udanym cyklu jedno powiadomienie, ze
# znow dziala - patrz docs/zaawansowane.md, "Alert o awarii monitora". Liczba calkowita
# >= 0, domyslnie 3; 0 wylacza te powiadomienia.
# HEALTH_ALERT_AFTER_CYCLES=3

# --- Linki do rezerwacji ofert ---
# Opcjonalne mapowanie storeId na slug uzywany w adresie strony "Okazje na
# Okraglo", gdy chcesz NADPISAC albo ROZSZERZYC wbudowana mape
# KNOWN_STORES (np. IKEA zmieni routing, albo chcesz dodac sklep spoza
# powyzszej listy). Dla sklepow z listy powyzej nic tu wpisywac nie musisz
# - link zostanie zbudowany automatycznie z KNOWN_STORES.
# Format: STORE_ID:slug-sklepu,STORE_ID:slug-drugiego-sklepu, a dla sklepu
# z innego kraju kraj:STORE_ID:slug (slug to fragment adresu po "#/" na
# stronie second-hand danego kraju po wybraniu sklepu). Zwykle niepotrzebne:
# adres sklepu spoza listy powyzej skrypt sam pobiera z API IKEA.
# STORE_URL_SLUGS=294:wrocław,de:324:nazwa+sklepu

# --- Tryb pracy ---
# "cron" (domyslny) - jedno przejscie i wyjscie, uzywane z crona.
# "daemon" - dziala w petli w tle (uzyj z systemd, patrz ikea-okazje.service).
# Inna wartosc konczy start czytelnym bledem.
# RUN_MODE=cron

# RUN_MODE=daemon: jak czesto sprawdzac oferty IKEA (sekundy), w
# przyblizeniu - patrz CHECK_INTERVAL_JITTER_PERCENT nizej. W OBU trybach
# (takze cron) to tez pierwszy krok i cap backoffu po HTTP 403/429: w cron
# przez co najmniej tyle sekund po blokadzie odpalenia koncza sie bez
# zapytania do IKEA (patrz docs/zaawansowane.md, "Zachowanie przy HTTP 403/429"). Domyslnie
# 2700 sekund = 45 minut - to narzedzie sluzy do RZADKIEGO, prywatnego
# sprawdzania, nie do czestego odpytywania. Jesli masz juz ustawiona
# wlasna wartosc (np. starsze 900 = 15 minut albo poprzednie domyslne
# 3600 = 1 godzina), zostaje ona bez zmian - ta wartosc z .env ma zawsze
# pierwszenstwo przed nowym domyslnym 2700. Minimum to 300 sekund:
# mniejsza wartosc jest podnoszona do 300 (z ostrzezeniem w logu), 0
# oznacza wartosc domyslna (tez z ostrzezeniem), a liczba ujemna albo
# tekst koncza start bledem.
# CHECK_INTERVAL_SECONDS=2700

# Okno godzinowe sprawdzania ofert (oba tryby), czas lokalny serwera.
# Format H-H z pelnymi godzinami od 0 do 24: 8-22 = od 8:00 do 22:00 (bez
# 22:00), 22-6 = przez polnoc, 0-24 = cala doba; puste = bez ograniczen.
# Poza oknem cron konczy sie bez zapytania do IKEA, a daemon czeka na
# otwarcie okna; komendy Telegrama i /sprawdz dzialaja zawsze. Zly format,
# liczba spoza zakresu albo ten sam poczatek i koniec (np. 8-8) koncza
# start bledem.
# CHECK_HOURS=8-22

# RUN_MODE=daemon dodaje losowy jitter +/-25% wokol CHECK_INTERVAL_SECONDS
# przy kazdym rzeczywistym sprawdzeniu ofert (rozbija sztywny, przewidywalny
# rytm requestow) - ten jitter jest SYMETRYCZNY, wiec pojedynczy odstep
# moze wypadac i krocej, i dluzej niz CHECK_INTERVAL_SECONDS (w dlugim
# okresie srednia wypada blisko wartosci bazowej).
#
# GLOBALNY (nie per sklep) wykladniczy backoff po HTTP 403/429 (blokada
# Akamai / rate limit wspolnego endpointu/API IKEA) uzywa INNEGO,
# jednostronnego jitteru, ktory nigdy nie skraca oczekiwania - pierwszy
# krok tego backoffu jest zawsze >= CHECK_INTERVAL_SECONDS, a jesli serwer
# zwroci naglowek Retry-After, skrypt czeka co najmniej tyle, ile on
# wskazuje. Stan backoffu jest trwale zapisywany w
# ~/.ikea_okazje_dynamic.json (klucz "blocking_backoff") i przetrwa
# restart procesu/uslugi systemd. RUN_MODE=cron tez go respektuje:
# odpalenie przed terminem konczy sie bez zapytania do IKEA - patrz
# docs/zaawansowane.md, "Zachowanie przy HTTP 403/429". Parametry jitteru i backoffu
# (BACKOFF_BASE_SECONDS, BACKOFF_CAP_SECONDS, BACKOFF_JITTER_PERCENT,
# CHECK_INTERVAL_JITTER_PERCENT) sa stalymi w kodzie, nie w .env - jesli
# chcesz je zmienic, patrz komentarze w ikea_okazje.py.

# Tylko dla RUN_MODE=daemon: long polling komend Telegrama - jedno
# zapytanie czeka do tylu sekund na nowa wiadomosc, wiec bot odpowiada od
# razu. Liczba calkowita od 0 do 50, domyslnie 25; 0 wylacza long polling
# (komendy co TELEGRAM_POLL_INTERVAL_SECONDS). Zatrzymanie uslugi
# (SIGTERM) czeka na koniec biezacego zapytania (do tylu sekund) albo
# trwajacego sprawdzania IKEA - patrz docs/zaawansowane.md.
# TELEGRAM_LONG_POLL_SECONDS=25

# Tylko dla RUN_MODE=daemon: jak czesto sprawdzac nowe komendy Telegrama
# przy TELEGRAM_LONG_POLL_SECONDS=0, a przy long pollingu - przerwa po
# bledzie Telegrama (sekundy, liczba wieksza od zera; 0 = domyslne 15).
# TELEGRAM_POLL_INTERVAL_SECONDS=15
