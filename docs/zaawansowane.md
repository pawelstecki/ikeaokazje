# ikea-circular-watch - szczegóły dla zaawansowanych

[English](advanced.md) | **Polski**

Szybki start jest w [README](../README.pl.md). Tutaj są wszystkie
ustawienia, sposoby uruchamiania (cron, systemd, Windows), zachowanie
przy blokadzie IKEA i diagnozowanie problemów.

## Jak to działa

Strona "Okazje na okrągło" to SPA - skrypt odpytuje bezpośrednio prywatne
API IKEA (`web-api.ikea.com/circular/circular-asis/...`), które nie jest
publicznie dokumentowane i może zniknąć albo się zmienić bez ostrzeżenia.
To prywatne narzędzie do własnego użytku, nie scraper komercyjny - ma
tylko zautomatyzować sporadyczne sprawdzanie strony, które i tak
robiłbyś ręcznie.

Endpoint jest chroniony fingerprintem TLS (Cloudflare/Akamai), nie tylko
nagłówkami, więc skrypt używa `curl_cffi` z `impersonate="chrome"` (alias
na najnowszy profil Chrome w zainstalowanej wersji biblioteki). Biblioteka
sama ustawia wtedy `User-Agent` i `sec-ch-ua` zgodne z fingerprintem, więc
po `pip install -U curl_cffi` skrypt przechodzi na nowszego Chrome bez zmian
w kodzie. Wszystkie zapytania jednego sprawdzenia idą jedną sesją (jedno
połączenie i wspólne cookies); kolejne sprawdzenie zaczyna z nową sesją.

## Wymagania

```
python3 -m pip install -r requirements.txt
```

Ta sekcja dotyczy systemu Linux, dla Windowsa (natywnie albo w WSL) zobacz sekcję "Windows: Harmonogram
zadań albo WSL".

Jedyna zależność to `curl_cffi`, minimalna wymagana wersja `0.7.0`
(potrzebna do impersonacji Chrome 124 - nie schodź poniżej tej wersji).
Zalecany Python 3.10+ (testowany w CI na 3.10, 3.12 i 3.13): aktualny
`curl_cffi` wymaga 3.10, a Python 3.8 i 3.9 nie mają już wsparcia
(end-of-life).

## Konfiguracja

Polski przykład ustawień to `.env.example.pl` (wersja angielska:
`.env.example`).

```
mkdir -p ~/.config
cp .env.example.pl ~/.config/ikea-okazje.env
chmod 600 ~/.config/ikea-okazje.env
nano ~/.config/ikea-okazje.env
```

`ikea_okazje.py` możesz spokojnie aktualizować z GitHuba (`git pull`) -
ten plik `.env` żyje poza repo i nigdy nie jest nadpisywany.

Pola `.env` (pełny opis i przykłady w `.env.example.pl`):

| Pole | Opis | Domyślnie |
|---|---|---|
| `UI_LANGUAGE` | język odpowiedzi bota, powiadomień i błędów konfiguracji: `en` albo `pl`. Logi są zawsze po angielsku. Bez wpisu skrypt działa po angielsku i pisze o tym raz w logu (przy pierwszym starcie) | `en` |
| `SMTP_MODE` | `gmail`, `local587`, `exim` albo `disabled` | `gmail` |
| `SMTP_USER`, `SMTP_PASS` | login/hasło SMTP - wymagane dla `gmail`/`local587`, nieużywane dla `exim` (brak autentykacji) | - |
| `EMAIL_TO` | odbiorca - wymagany, gdy e-mail jest włączony. Jeśli nie podasz `EMAIL_TO`, w trybach `gmail`/`local587` skrypt użyje `SMTP_USER`; w trybie `exim` `EMAIL_TO` trzeba podać jawnie | - |
| `SMTP_HOST` | tylko `local587`/`exim` - adres serwera SMTP (w `gmail` zawsze `smtp.gmail.com`) | `localhost` |
| `EMAIL_FROM` | tylko `exim` - adres nadawcy (w `gmail`/`local587` nadawcą jest `SMTP_USER`) | `ikea-watch@localhost` |
| `VERIFY_TLS` | tylko `gmail`/`local587` - `false` wyłącza weryfikację certyfikatu serwera SMTP (np. lokalny MTA z przeterminowanym certyfikatem) | `true` |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | drugi kanał powiadomień + komendy - oba naraz albo żaden; token w formacie od `@BotFather` (`123456789:ABC-def_ghi`), inny (np. ze spacją) kończy start błędem | wyłączone |
| `STORE_IDS` | numery sklepów IKEA, po przecinku - tylko na pierwszym starcie; sklep z innego kraju jako `kraj:numer`, np. `294,de:324` (patrz "Sklepy w innych krajach") | `294` (Wrocław) |
| `COUNTRY` | kraj sklepów podanych bez przedrostka (dwuliterowy kod, np. `de`); ustaw raz, przed pierwszym startem | `pl` |
| `COUNTRY_LANGUAGES` | inny język strony IKEA dla kraju albo kraj spoza wbudowanej listy, format `kraj:język,...`, np. `ch:fr,be:fr` | wbudowana lista |
| `STORE_URL_SLUGS` | nadpisanie/rozszerzenie wbudowanej mapy sklepów dla linków rezerwacji, format `ID:slug,kraj:ID:slug` (patrz niżej) | brak |
| `SEARCH_TERMS`, `SEARCH_ARTICLE_NUMBERS` | szukane frazy / numery artykułu - tylko na pierwszym starcie; słowo może mieć własny limit ceny, np. `sofa<=1500` (patrz "Wyszukiwanie i powiadomienia") | `Stall` / brak |
| `MIN_DISCOUNT_PERCENT`, `MAX_PRICE`, `KEYWORDS_EXCLUDE` | filtry, domyślnie wyłączone; `MIN_DISCOUNT_PERCENT`/`MAX_PRICE` muszą być liczbą >= 0 (np. `299.99` albo `299,99`; `MIN_DISCOUNT_PERCENT` może mieć `%`, np. `30%`) | brak |
| `MAX_PRICE_<WALUTA>` | limit ceny dla jednej waluty, np. `MAX_PRICE_EUR=80`, `MAX_PRICE_CZK=2000`; `MAX_PRICE` dotyczy wtedy pozostałych walut | brak |
| `MATCH_WHOLE_WORDS` | `true` - słowa kluczowe pasują tylko jako całe słowa/frazy (patrz "Wyszukiwanie i powiadomienia") | `false` |
| `ALERT_EXISTING_ON_FIRST_RUN` | `true` - pierwsze uruchomienie wysyła alert o ofertach już widocznych (patrz "Wyszukiwanie i powiadomienia") | `false` |
| `RUN_MODE` | `cron` albo `daemon` | `cron` |
| `CHECK_INTERVAL_SECONDS` | w `daemon` jak często sprawdzać oferty; w obu trybach także długość backoffu po 403/429 (w `cron` tyle co najmniej trwa przerwa w zapytaniach do IKEA po blokadzie, patrz "Zachowanie przy HTTP 403/429"); minimum `300` (mniejsza wartość jest podnoszona do 300 z ostrzeżeniem w logu, `0` oznacza wartość domyślną) | `2700` (45 min) |
| `CHECK_HOURS` | w jakich godzinach sprawdzać oferty, format `H-H` (np. `8-22`, `22-6`, `0-24`), czas lokalny serwera (patrz "Okno godzinowe") | bez ograniczeń |
| `TELEGRAM_LONG_POLL_SECONDS` | tylko `daemon` - ile sekund jedno zapytanie do Telegrama czeka na nowe komendy (long polling); liczba całkowita `0`-`50`, `0` wyłącza long polling | `25` |
| `TELEGRAM_POLL_INTERVAL_SECONDS` | tylko `daemon` - jak często sprawdzać komendy przy `TELEGRAM_LONG_POLL_SECONDS=0`; przy long pollingu to przerwa po błędzie Telegrama; `0` oznacza wartość domyślną | `15` |
| `HEALTH_ALERT_AFTER_CYCLES` | po ilu kolejnych nieudanych cyklach wysłać alert o awarii monitora; `0` wyłącza alert (patrz "Alert o awarii monitora") | `3` |

Nieprawidłowa wartość pola liczbowego, `RUN_MODE`, `CHECK_HOURS`,
`COUNTRY`, `COUNTRY_LANGUAGES` albo nieznany kraj w `STORE_IDS`
(literówka, tekst zamiast liczby, liczba ujemna) kończy start skryptu
błędem z nazwą pola i ścieżką pliku (kod wyjścia 78), zamiast cicho
wyłączyć filtr albo wrócić do wartości domyślnej. Liczby można pisać
z przecinkiem dziesiętnym (`299,99`), a `MIN_DISCOUNT_PERCENT` także ze
znakiem `%` (`30%`). `0` w `CHECK_INTERVAL_SECONDS`
i `TELEGRAM_POLL_INTERVAL_SECONDS` oznacza wartość domyślną (z ostrzeżeniem
w logu), jak w starszych wersjach.

Format pliku: `KLUCZ=wartość`, opcjonalnie z przedrostkiem `export `.
Komentarz w linii zaczyna się od `#` poprzedzonego spacją
(`MAX_PRICE=300 # zł` daje `300`, a `abc#def` zostaje bez zmian).
Wartość zawierającą ` #` albo spacje na początku/końcu (np. hasło) wpisz
w cudzysłowie (`SMTP_PASS='ab #cd'`) - treść w cudzysłowie jest brana
dosłownie, a niezamknięty cudzysłów kończy start błędem z numerem linii.
Gdy komentarz zostanie ucięty z wartości bez cudzysłowu w `SMTP_PASS`,
`SMTP_USER` albo `TELEGRAM_BOT_TOKEN`, skrypt ostrzega w logu (nazwa pola
i numer linii, bez wartości).

Wymagany jest **przynajmniej jeden w pełni skonfigurowany kanał
powiadomień** - e-mail albo Telegram, może być tylko jeden z nich. Brak
kompletnej konfiguracji obu kończy start skryptu czytelnym błędem z listą
brakujących pól. Szczegóły trybów SMTP i wymogi Telegrama (oba pola albo
żadne) - patrz komentarze w `.env.example.pl`.

**`SEARCH_TERMS`/`SEARCH_ARTICLE_NUMBERS`/`STORE_IDS` działają tylko przy
pierwszym uruchomieniu** - zasiewają plik `~/.ikea_okazje_dynamic.json`,
który od tej pory jest źródłem prawdy. Dalej zarządzasz listami komendami
Telegrama - to bezpieczniejsza opcja niż ręczna edycja pliku. Jeśli
edytujesz go wprost, zrób najpierw kopię. Usunięcie tego pliku resetuje
nie tylko sklepy/słowa/numery do wartości z `.env`, ale też stan backoffu,
stan alertu o utracie/odzyskaniu dostępu i alertu o awarii monitora oraz
czas startu ostatniego sprawdzenia (limit `/sprawdz`) - patrz niżej.
Traktuj to jako pełny reset, nie tylko zmianę listy wyszukiwania.

Skrypt ma wbudowaną mapę wszystkich sklepów IKEA w Polsce (`KNOWN_STORES`
w kodzie, dostępna w Telegramie pod `/sklepy`) - do `STORE_IDS` wystarczy
sam numer, link do rezerwacji dobierze się automatycznie. `STORE_URL_SLUGS`
w `.env` służy tylko do nadpisania/rozszerzenia tej mapy (nowy sklep albo
zmiana routingu przez IKEA). Sklepy z innych krajów opisuje sekcja
"Sklepy w innych krajach".


## Sklepy w innych krajach

Skrypt może jednocześnie pilnować sklepów z kilku krajów, np. Wrocławia
i sklepu w Niemczech. Sklep z innego kraju zapisujesz jako `kraj:numer`
(numery pokazuje `/sklepy <kraj>`; `324` w przykładach to tylko przykład):

```
STORE_IDS=294,de:324
```

albo w Telegramie: `/sklepy de` (lista sklepów w Niemczech),
`/sklepy de berlin` (tylko pasujące do frazy), `/dodajsklep de:324`.
Wielkość liter i separator nie mają znaczenia (`DE:324`, `de 324`),
a zera wiodące uzupełniają się same (`de:66` to `de:066`, Augsburg).
Tak samo dodasz polski sklep spoza wbudowanej listy, np. `/dodajsklep 1322`
(Białystok): skrypt sprawdzi go na liście z ikea.com.
`/sklepy warszawa` bez kodu kraju szuka w kraju `COUNTRY`.

### Kraje z ofertami online

Sprawdzone na żywo 18 grudnia 2026: dla każdego kraju lista sklepów
z ikea.com, oferty pierwszego sklepu z ofertami w obu endpointach IKEA
(`offers/public` i `grouped/search`) oraz postać linków do ofert.
Pierwszy język jest domyślny. Języki z dopiskiem „też” też działają,
włączysz je przez `COUNTRY_LANGUAGES` (patrz niżej).

| Kraj | Kod | Język strony |
|---|---|---|
| Australia | `au` | en |
| Austria | `at` | de |
| Belgia | `be` | nl, też fr |
| Chorwacja | `hr` | hr |
| Czechy | `cz` | cs |
| Dania | `dk` | da |
| Finlandia | `fi` | fi (sv działa, ale bez linków do ofert) |
| Francja | `fr` | fr |
| Hiszpania | `es` | es, też ca |
| Holandia | `nl` | nl |
| Indie | `in` | en |
| Irlandia | `ie` | en |
| Japonia | `jp` | ja |
| Kanada | `ca` | en, też fr |
| Korea Płd. | `kr` | ko |
| Niemcy | `de` | de |
| Norwegia | `no` | no |
| Nowa Zelandia | `nz` | en |
| Polska | `pl` | pl |
| Portugalia | `pt` | pt |
| Rumunia | `ro` | ro |
| Serbia | `rs` | sr |
| Słowacja | `sk` | sk |
| Słowenia | `si` | sl |
| Stany Zjednoczone | `us` | en |
| Szwajcaria | `ch` | de, też fr, it |
| Szwecja | `se` | sv |
| Węgry | `hu` | hu |
| Wielka Brytania | `gb` | en |
| Włochy | `it` | it |

W Stanach Zjednoczonych sprawdzony sklep (Arcadia) miał tylko jedną
ofertę. Sprzedaż online obejmuje tam pewnie tylko część sklepów.

**Bez ofert online w dniu sprawdzenia:** Estonia (`ee`, et), Łotwa
(`lv`, lv) i Litwa (`lt`, lt). Każdy z tych krajów ma jeden sklep
i skrypt je zna, ale IKEA nie miała tam ofert online. `/dodajsklep`
doda taki sklep z ostrzeżeniem. Tak samo ostrzega przy kraju dodanym
przez `COUNTRY_LANGUAGES`.

**Inne rynki.** IKEA ma listę sklepów na ikea.com, ale bez ofert online,
w Ukrainie, Meksyku, Chile, Kolumbii, krajach Zatoki Perskiej, Egipcie,
Jordanii, Maroku, Izraelu, Singapurze, Malezji, Tajlandii i na
Filipinach. Tych krajów nie ma na wbudowanej liście. Rynki z własną
domeną (np. Grecja, Turcja, Bułgaria, Chiny, Luksemburg) nie działają
z tym skryptem.

Strona "Okazji na okrągło" ma w różnych krajach różne adresy, np.
`ikea.com/de/de/second-hand/buy-from-ikea/`,
`ikea.com/ch/de/circular/second-hand/buy-from-ikea/`,
`ikea.com/nl/nl/circular/second-hand/` czy w Indiach strona kampanii.
Skrypt zna adres każdego kraju z listy (stała `SECOND_HAND_PAGE_PATHS`).

### Szczegóły

**Jak to działa.** Do API ofert idzie sam numer sklepu i język jego
kraju (`languageCode` i nagłówek `accept-language`), więc nazwy i opisy
produktów przychodzą w języku tego kraju (np. po niemiecku). Waluta
w powiadomieniu pochodzi z oferty (PLN, EUR, CZK...). Każdy sklep to
osobne zapytania, tak jak dotąd. Sklep spoza `COUNTRY` ma w powiadomieniach
kod kraju, np. `Berlin (DE)`.

**Lista sklepów kraju** (`/sklepy de`, sprawdzanie numeru w
`/dodajsklep`) pochodzi z ikea.com
(`https://www.ikea.com/<kraj>/<język>/meta-data/informera/stores-suggested-detailed.json`,
ten sam plik, z którego korzysta strona IKEA). Skrypt pobiera ją tylko na
komendę z Telegrama, najwyżej raz na 7 dni na kraj, i zapisuje
w `~/.ikea_okazje_stores.json`; w trakcie backoffu po 403/429 nie pyta
IKEA wcale. Gdy listy nie da się pobrać, `/dodajsklep` dodaje sklep
z ostrzeżeniem - jeśli numer jest błędny, kolejne sprawdzenie zgłosi
błąd tego sklepu, a usuniesz go przez `/usunsklep de:324`. Polskie
sklepy są sprawdzane z wbudowanej listy, bez zapytania do IKEA.

**Limity ceny w kilku walutach.** `MAX_PRICE=300` obowiązuje każdą
walutę, więc przy sklepach w Polsce i Niemczech oznaczałby 300 zł
i 300 EUR. Ustaw osobny limit dla waluty:

```
MAX_PRICE=300
MAX_PRICE_EUR=80
```

Oferta w EUR musi wtedy kosztować najwyżej 80, a każda inna (np. PLN)
najwyżej 300. `MIN_DISCOUNT_PERCENT` jest w procentach, więc działa tak
samo we wszystkich walutach. `/status` pokazuje wszystkie limity.

**Link do rezerwacji** buduje się sam, także za granicą. Adres oferty to
`https://www.ikea.com/<kraj>/<język>/<strona second-hand>#/<sklep>/<numer oferty>`,
gdzie `<strona second-hand>` zależy od kraju (patrz wyżej).
Dla polskich sklepów z wbudowanej listy fragment `<sklep>` jest w kodzie.
Dla pozostałych (zagraniczne i nowe polskie, np. Białystok) skrypt pyta
raz drugi endpoint IKEA (`offers/public`), który podaje przy ofertach
gotowe linki, i zapamiętuje go w `~/.ikea_okazje_store_slugs.json`.
To jedno dodatkowe zapytanie na sklep, tylko gdy sklep ma oferty i tylko
wtedy, gdy IKEA w tym cyklu niczego nie zablokowała. Przy sklepie bez
ofert próba powtarza się najwcześniej po dobie. Do tego czasu
powiadomienie podaje numer oferty, a e-mail także adres strony
second-hand kraju.

Gdyby IKEA zmieniła adres, nadpiszesz go ręcznie (fragment adresu po
`#/` po wybraniu sklepu na stronie second-hand):

```
STORE_URL_SLUGS=de:324:nazwa+sklepu
```

**Inny kraj domyślny.** Jeśli mieszkasz poza Polską, ustaw np.
`COUNTRY=de` przed pierwszym startem - wtedy w `STORE_IDS` i komendach
wystarczy sam numer (`324`), a polskie sklepy wpisujesz jako `pl:294`.
`COUNTRY` zmienia znaczenie numerów bez przedrostka także w zapisanym
już `~/.ikea_okazje_dynamic.json`, więc nie zmieniaj go później.

**Inny język strony.** W krajach z kilkoma językami (np. Szwajcaria,
Belgia, Kanada) domyślny jest pierwszy z listy wyżej. Zmienisz go przez
`COUNTRY_LANGUAGES=ch:fr,be:fr` (albo `es:ca` dla katalońskiej strony
Hiszpanii). To samo pole dodaje kraj spoza listy,
np. `COUNTRY_LANGUAGES=xx:en`.

**Sprawdzone na żywo** 18 grudnia 2026 dla wszystkich krajów z tabeli
wyżej: lista sklepów z ikea.com, oferty z `grouped/search` w języku kraju
i linki z `offers/public`. Jeśli
sklep z innego kraju zwraca błąd albo zero ofert mimo ofert na stronie,
zgłoś issue z wpisem z logu i plikiem `~/.ikea_okazje_last_raw.json`.

## Aktualizacja z wcześniejszej wersji

Po `git pull` uruchom skrypt raz ręcznie (patrz "Ręczne uruchomienie")
i sprawdź, czy startuje bez błędu. Co się zmieniło:

- **Repozytorium nazywa się teraz `ikea-circular-watch`** (dawniej `ikeaokazje`).
  Istniejąca kopia nie wymaga żadnych zmian: stary adres GitHuba przekierowuje,
  więc `git pull` działa dalej, a nazwa katalogu, ścieżki w cronie i systemd,
  plik ustawień i pliki stanu zostają ważne. Żeby mimo to zmienić adres:
  `git remote set-url origin https://github.com/pawelstecki/ikea-circular-watch.git`.
  Nowe instalacje klonują się do katalogu `ikea-circular-watch`.

- **Filtry z Telegrama i limit ceny dla słowa:** `/maxcena`, `/minrabat`
  i `/dodaj sofa<=1500` - patrz "Wyszukiwanie i powiadomienia".
  `MAX_PRICE`/`MIN_DISCOUNT_PERCENT` z `.env` działają jak dotąd, dopóki
  nie zmienisz ich z Telegrama.

- **Język bota i powiadomień (`UI_LANGUAGE`).** Domyślnie skrypt działa
  teraz po angielsku. Żeby zostać przy polskim, dopisz do
  `~/.config/ikea-okazje.env` linię `UI_LANGUAGE=pl`. Polskie teksty mają
  teraz polskie znaki. Logi (`journalctl`, cron) są zawsze po angielsku.
  Komendy działają po polsku i po angielsku (`/dodaj` i `/add` itd.).
- **Sklepy z innych krajów** (`de:324`, `/sklepy de`), `COUNTRY`,
  `COUNTRY_LANGUAGES` i `MAX_PRICE_<WALUTA>` - patrz "Sklepy w innych
  krajach". Dotychczasowa konfiguracja działa bez zmian: numery bez
  przedrostka nadal oznaczają polskie sklepy. Nowe pliki:
  `~/.ikea_okazje_stores.json` (po `/sklepy <kraj>`) i
  `~/.ikea_okazje_store_slugs.json` (linki do rezerwacji sklepów spoza
  wbudowanej listy).
- **Poprawione linki do rezerwacji w krajach z innym adresem strony
  second-hand** (m.in. Holandia, Norwegia, Czechy, Szwajcaria, Hiszpania,
  Szwecja, Kanada, USA), nowe kraje `in` i `nz` oraz ostrzeżenie
  w `/dodajsklep` dla krajów bez ofert online - patrz "Kraje z ofertami
  online".

- **Ostrzejsza walidacja `.env`.** Wartości, które starsza wersja cicho
  ignorowała albo zamieniała na domyślne, kończą start błędem z nazwą pola
  albo numerem linii i kodem wyjścia 78, np. literówka w `RUN_MODE`
  (`RUN_MODE=systemd`), niezamknięty albo niepasujący cudzysłów
  (`SMTP_PASS='abc"`), tekst za cudzysłowem zamykającym
  (`SMTP_PASS="abc"def`), liczba ujemna (`CHECK_INTERVAL_SECONDS=-60`),
  tekst zamiast liczby (`MAX_PRICE=300zl`), token Telegrama w złym
  formacie (np. ze spacją). W cronie błąd widać w logu albo mailu
  z crona, pod systemd usługa zostaje w stanie `failed`.
- **Przecinek dziesiętny działa** (`MAX_PRICE=299,99`), podobnie `%`
  w `MIN_DISCOUNT_PERCENT` (`30%`). `0` w `CHECK_INTERVAL_SECONDS`
  i `TELEGRAM_POLL_INTERVAL_SECONDS` dalej oznacza wartość domyślną.
- **Komentarze w linii:** ` #` w wartości bez cudzysłowu zaczyna komentarz
  (`SMTP_PASS=abc #def` daje `abc`). Wartość z ` #` wpisz w cudzysłowie:
  `SMTP_PASS='abc #def'`. Wpisy w rodzaju `MAX_PRICE=300 # zł` albo
  `RUN_MODE=daemon # systemd` zaczynają działać zgodnie z wartością przed
  `#` (wcześniej filtr był wyłączony, a tryb był `cron`).
- **`CHECK_INTERVAL_SECONDS` ma minimum 300 s** - mniejsza wartość jest
  podnoszona do 300 z ostrzeżeniem w logu.
- **Cron respektuje backoff po 403/429:** po blokadzie odpalenia z crona
  kończą się bez zapytania do IKEA do zapisanego terminu (co najmniej
  `CHECK_INTERVAL_SECONDS`).
- **Nowe ustawienia domyślne:** alert o awarii monitora po 3 nieudanych
  cyklach (`HEALTH_ALERT_AFTER_CYCLES=3`, `0` wyłącza), long polling
  Telegrama w trybie `daemon` (`TELEGRAM_LONG_POLL_SECONDS=25`, `0`
  wyłącza).
- **Nowy plik stanu** `~/.ikea_okazje_last_matches.json` (dla `/oferty`);
  istniejące pliki stanu są uzupełniane automatycznie.
- **Plik usługi systemd:** `ExecStart=` wskazuje teraz
  `/home/YOUR_USER/ikea-circular-watch/ikea_okazje.py` (katalog repo),
  doszły m.in. `RestartPreventExitStatus=75 78` i `TimeoutStopSec=180`.
  Skopiuj plik ponownie (patrz "systemd"), popraw użytkownika i ścieżki,
  potem `sudo systemctl daemon-reload` i `sudo systemctl restart ikea-okazje`.
- **Cron:** przykład używa teraz `*/30` (co 30 minut) zamiast `*/15` -
  rozważ zmianę swojego wpisu.

## Uruchamianie: cron albo systemd (nigdy oba naraz)

Nie uruchamiaj cron i systemd równocześnie dla tego samego skryptu - dwa
niezależne procesy mogą ze sobą kolidować (np. podwójne powiadomienia
albo podwójne odpowiedzi na te same komendy Telegrama). Wybierz jeden
mechanizm.

Niezależnie od wyboru, **każdy sposób odpalania (cron, systemd, ręczne
uruchomienie) musi używać tej samej ścieżki skryptu i tego samego pliku
blokady** przez `flock -n`. `-n` oznacza, że `flock` nie czeka - jeśli
blokada jest zajęta, ta kopia procesu po prostu wychodzi, więc cykle
nigdy się nie kolejkują i dwie kopie nigdy nie działają naraz.

Przykłady poniżej zakładają repozytorium sklonowane do
`/home/YOUR_USER/ikea-circular-watch` i plik blokady
`/home/YOUR_USER/.ikea_okazje.lock` - podmień obie ścieżki na
swoje rzeczywiste (skrypt nie musi leżeć bezpośrednio w katalogu
domowym), ale użyj **tych samych** we wszystkich trzech miejscach
(cron, systemd, ręczne uruchomienie).

### cron (RUN_MODE=cron, domyślny)

Jedno przejście i wyjście, sprawdzanie ofert przy każdym uruchomieniu
z crona (w przykładzie poniżej co 30 minut). Wyjątek: po blokadzie
403/429 odpalenia przed zapisanym terminem backoffu kończą się od razu
(kod 0, wpis w logu, bez zapytania do IKEA) - patrz "Zachowanie przy
HTTP 403/429".

Przykład używa 30 minut, bo to narzędzie do rzadkiego, prywatnego
sprawdzania (daemon domyślnie sprawdza co 45 min), a każde uruchomienie
odpytuje wszystkie skonfigurowane sklepy.

```
crontab -e
```

```
*/30 * * * * /usr/bin/flock -n /home/YOUR_USER/.ikea_okazje.lock /usr/bin/python3 /home/YOUR_USER/ikea-circular-watch/ikea_okazje.py >> /home/YOUR_USER/ikea_okazje.log 2>&1
```

Prostsze, ale reakcja na komendy Telegrama i nowe oferty ograniczona do
interwału crona.

### systemd (RUN_MODE=daemon)

Działa w tle: oferty sprawdzane co `CHECK_INTERVAL_SECONDS` (domyślnie
45 min), komendy Telegrama przez long polling - zapytanie czeka do
`TELEGRAM_LONG_POLL_SECONDS` (domyślnie 25 s) na nową wiadomość, więc bot
odpowiada od razu, a zapytań do Telegrama jest ok. 3500 na dobę zamiast
5760. Long polling nie opóźnia sprawdzania ofert o więcej niż ok. 1 s.
`TELEGRAM_LONG_POLL_SECONDS=0` przywraca sprawdzanie komend co
`TELEGRAM_POLL_INTERVAL_SECONDS` (domyślnie 15 s). Tryb `cron` zawsze
sprawdza komendy jednym krótkim zapytaniem.

W `.env` (**nie** w pliku usługi - `Environment=` tam nie ma
pierwszeństwa nad `.env`, więc niczego by nie zmieniło):

```
RUN_MODE=daemon
```

Jeśli zapomnisz o tym wpisie, skrypt pod systemd wykona jedno przejście
"cron" i wyjdzie ze statusem 0 - systemd może to uznać za normalne
zakończenie i nie zrestartować usługi (dostaniesz ostrzeżenie w logach).

Instalacja (w pliku usługi podmień `YOUR_USER` na swojego
użytkownika; jeśli repo jest sklonowane gdzie indziej niż
`/home/YOUR_USER/ikea-circular-watch`, popraw też ścieżki w `ExecStart=`):

```
sudo cp ikea-okazje.service /etc/systemd/system/
sudo nano /etc/systemd/system/ikea-okazje.service
sudo systemctl daemon-reload
sudo systemctl enable --now ikea-okazje
journalctl -u ikea-okazje -f
```

`ikea-okazje.service` używa `flock -n -E 75 ...` z tym samym plikiem
blokady co cron. `-E 75` daje dedykowany kod wyjścia dla "blokada zajęta",
a `RestartPreventExitStatus=75 78` mówi systemd, żeby w tym przypadku NIE
restartował usługi (to zamierzony, "cudzy" cykl, nie awaria). Kod 78 to
błąd konfiguracji (np. literówka w `.env`): usługa kończy się w stanie
`failed` zamiast restartu co 15 s - popraw `.env` i uruchom
`sudo systemctl restart ikea-okazje`. Prawdziwe błędy skryptu (kody 1-3)
są restartowane normalnie. Usługa ma też
podstawowe utwardzenie (`NoNewPrivileges=true`, `PrivateTmp=true`,
`ProtectSystem=full`), które nie przeszkadza skryptowi: zapisuje on
pliki tylko w katalogu domowym, a poza tym potrzebuje dostępu do sieci.

`systemctl stop`/`restart` wysyła `SIGTERM` - daemon nie zaczyna nowego
cyklu, czeka na koniec tego, co właśnie robi, i wychodzi czysto (bez
naruszania plików stanu):

- trwające zapytanie long pollingu: do `TELEGRAM_LONG_POLL_SECONDS`
  (domyślnie 25 s; przy maksimum 50 s i wolnej sieci do ok. 65 s);
- trwające sprawdzanie ofert IKEA (razem z wysyłką powiadomień): zwykle
  kilka sekund, ale przy problemach po stronie IKEA (ponowienia po 5xx,
  timeouty) nawet kilka minut - do ok. 80 s na każdy taki sklep.

Usługa ma `TimeoutStopSec=180`; gdy i to nie wystarczy, systemd zabija
proces (`SIGKILL`). Pliki stanu są zapisywane atomowo, więc zostają
poprawne, ale powiadomienia wysłane tuż przed zabiciem mogą po restarcie
przyjść drugi raz. Jeśli skracasz `TimeoutStopSec`, zmniejsz też
`TELEGRAM_LONG_POLL_SECONDS`.

### Okno godzinowe (CHECK_HOURS)

`CHECK_HOURS=8-22` w `.env` ogranicza sprawdzanie ofert do godzin od
8:00 (włącznie) do 22:00 (bez 22:00) czasu lokalnego serwera. Okno może
przechodzić przez północ (`22-6` = od 22:00 do 6:00), `0-24` oznacza
całą dobę, a puste pole - brak ograniczeń. Godziny to liczby całkowite
od 0 do 24; inny format, liczba spoza zakresu albo ten sam początek
i koniec (np. `8-8`) kończą start błędem.

- `cron`: uruchomienie poza oknem obsługuje komendy Telegrama, zapisuje
  w logu, kiedy okno się otworzy, i kończy się kodem 0 bez zapytania do
  IKEA. Taki przebieg nie liczy się do alertu o awarii monitora.
- `daemon`: sprawdzenie, którego termin wypada poza oknem, czeka na jego
  otwarcie i rusza zaraz po nim; w logu jest jeden wpis na każde
  zamknięcie okna. Komendy Telegrama działają przez całą dobę.
- `/sprawdz` działa także poza oknem (z tymi samymi limitami co zawsze).
  `/status` pokazuje okno i to, czy jest teraz otwarte.

### Ręczne uruchomienie

Samo `python3 ikea_okazje.py` nie przechodzi przez `flock` i może
kolidować z cronem/systemd. Użyj tej samej blokady:

```
/usr/bin/flock -n /home/YOUR_USER/.ikea_okazje.lock \
  /usr/bin/python3 /home/YOUR_USER/ikea-circular-watch/ikea_okazje.py
```

## Windows: Harmonogram zadań albo WSL

Na Windowsie są dwie drogi. Obie używają Harmonogramu zadań (Task
Scheduler) zamiast crona, w trybie `RUN_MODE=cron`:

- **Natywnie** - Python dla Windows, zadanie uruchamia
  `windows\ikea-okazje.cmd`. Mniej elementów, nie trzeba WSL.
- **WSL** - skrypt działa w Linuksie (np. Ubuntu w WSL), a Harmonogram
  zadań co 30 minut wywołuje go przez `wsl.exe`
  (`windows/ikea-okazje-wsl.sh`). Wybierz tę drogę, jeśli i tak masz WSL
  albo wolisz konfigurację identyczną jak na serwerze z Linuksem.

Obie drogi naraz (albo któraś z nich razem z cronem/systemd w WSL) to dwie
kopie skryptu z tym samym botem - patrz "Uruchamianie: cron albo systemd
(nigdy oba naraz)". Zadanie i tak działa tylko wtedy, gdy komputer jest
włączony i nie śpi; opcja "uruchom jak najszybciej po pominięciu" nadrabia
jedno przegapione uruchomienie po wybudzeniu.

### Natywnie (Python dla Windows)

Zainstaluj Pythona 3.10+ z [python.org](https://www.python.org/downloads/windows/)
(razem z launcherem `py`) i Git dla Windows. W PowerShellu (zwykłym, nie
jako administrator):

```powershell
cd $HOME
git clone https://github.com/pawelstecki/ikea-circular-watch.git
cd ikea-circular-watch
py -3 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt

New-Item -ItemType Directory -Force "$HOME\.config" | Out-Null
Copy-Item .env.example.pl "$HOME\.config\ikea-okazje.env"
notepad "$HOME\.config\ikea-okazje.env"
```

Plik konfiguracji jest w tym samym miejscu co na Linuksie, tylko
względem katalogu profilu: `C:\Users\YOUR_USER\.config\ikea-okazje.env`.
Pliki stanu (`.ikea_okazje_*.json`) też trafiają do
`C:\Users\YOUR_USER`. `chmod 600` na Windowsie nie istnieje
i skrypt go nie sprawdza: katalog profilu domyślnie jest dostępny tylko
dla Ciebie i administratorów. W `.env` zostaw `RUN_MODE=cron` (domyślny).
Notatnik może zapisać plik jako UTF-8 z BOM - skrypt to obsługuje.

`windows\ikea-okazje.cmd` uruchamia skrypt Pythonem z `.venv` w repo
(bez `.venv` - przez `py -3`) i dopisuje całe wyjście do
`C:\Users\YOUR_USER\ikea_okazje.log`, bo Harmonogram zadań nie
zapisuje wyjścia programów. Inny interpreter albo plik logu ustawisz
zmiennymi `IKEA_OKAZJE_PYTHON` i `IKEA_OKAZJE_LOG` (opis na początku
pliku `.cmd`). Pierwszy test:

```powershell
.\windows\ikea-okazje.cmd
Get-Content $HOME\ikea_okazje.log -Tail 20
```

Rejestracja zadania co 30 minut (w PowerShellu, z katalogu repo):

```powershell
$repo = (Get-Location).Path
$action = New-ScheduledTaskAction -Execute "cmd.exe" `
    -Argument "/c `"$repo\windows\ikea-okazje.cmd`"" -WorkingDirectory $repo
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes 30)
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew `
    -StartWhenAvailable -RunOnlyIfNetworkAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 25)
Register-ScheduledTask -TaskName "IKEA Okazje" -Action $action `
    -Trigger $trigger -Settings $settings `
    -Description "ikea-circular-watch: sprawdzanie Okazji na okraglo (RUN_MODE=cron)"
```

Co robią ustawienia:

- `-MultipleInstances IgnoreNew` zastępuje `flock -n`: gdy poprzednie
  uruchomienie jeszcze trwa, nowe jest pomijane, więc dwie kopie nie
  działają naraz.
- `-StartWhenAvailable` - uruchomienie przegapione przez uśpienie albo
  wyłączenie komputera rusza zaraz po jego włączeniu.
- `-RunOnlyIfNetworkAvailable` - bez sieci zadanie nie startuje, zamiast
  kończyć się błędem i liczyć do alertu o awarii monitora.
- `-ExecutionTimeLimit 25 min` - jedno przejście trwa zwykle kilka
  sekund, przy ponowieniach i timeoutach po stronie IKEA do ok. 80 s na
  sklep. Po limicie Windows zabija proces; pliki stanu są zapisywane
  atomowo, więc zostają poprawne.

Tak zarejestrowane zadanie działa tylko wtedy, gdy jesteś zalogowany (także
przy zablokowanym ekranie) i co 30 minut na chwilę pokazuje okno konsoli.
Żeby działało bez logowania i bez okna, zarejestruj je w PowerShellu
uruchomionym jako administrator, z dodatkowym parametrem (Windows nie
zapisuje wtedy hasła, a zadanie ma dostęp do internetu, tylko nie do
udziałów sieciowych):

```powershell
    -Principal (New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType S4U)
```

Obsługa zadania:

```powershell
Start-ScheduledTask -TaskName "IKEA Okazje"      # uruchom teraz
Get-ScheduledTaskInfo -TaskName "IKEA Okazje"    # LastTaskResult = kod wyjscia
Unregister-ScheduledTask -TaskName "IKEA Okazje" # usun zadanie
```

Ręcznie uruchamiaj skrypt przez `Start-ScheduledTask`, a nie przez
`ikea-okazje.cmd` albo `python ikea_okazje.py`: tylko wtedy obowiązuje
`IgnoreNew` i ręczny przebieg nie nałoży się na zaplanowany.
`LastTaskResult` to kod wyjścia skryptu: `0` - OK, `1`-`3` - błąd
sprawdzania, wysyłki albo pliku stanu (szczegóły w logu), `78` (w GUI `0x4E`) - błąd
konfiguracji w `.env`. `267009` (`0x41301`) znaczy, że zadanie właśnie
działa.

To samo w GUI (`taskschd.msc`): "Utwórz zadanie...", karta "Wyzwalacze" -
"Jednorazowo", "Powtarzaj zadanie co: 30 minut" na czas
nieokreślony; "Akcje" - program `cmd.exe`, argumenty
`/c "C:\Users\YOUR_USER\ikea-circular-watch\windows\ikea-okazje.cmd"`;
"Warunki" - "Uruchom tylko wtedy, gdy jest dostępne połączenie sieciowe",
odznacz "Uruchom zadanie tylko wtedy, gdy komputer jest zasilany
z sieci"; "Ustawienia" - "Uruchom zadanie jak najszybciej po pominięciu
zaplanowanego uruchomienia", "Zatrzymaj zadanie, jeśli działa dłużej niż"
(np. 1 godzina) i "Jeśli zadanie jest już uruchomione: Nie uruchamiaj nowego
wystąpienia".

Aktualizacja: `git pull`, potem
`.venv\Scripts\python.exe -m pip install -U -r requirements.txt`.

`RUN_MODE=daemon` na Windowsie też działa (zadanie z wyzwalaczem "Przy
logowaniu" i bez limitu czasu, `-ExecutionTimeLimit (New-TimeSpan)`),
ale go nie polecam: "Zakończ" w Harmonogramie zadań zabija proces od razu
zamiast łagodnego zatrzymania jak `SIGTERM` pod systemd, więc
powiadomienie wysłane tuż przed tym może przyjść drugi raz, a Harmonogram
zadań nie ma odpowiednika `Restart=on-failure` z
`RestartPreventExitStatus`.

### WSL

WSL zatrzymuje dystrybucję chwilę po zamknięciu ostatniego terminala
i cron ani usługa systemd w środku nie trzymają jej przy życiu. Dlatego
skrypt w WSL uruchamia Harmonogram zadań Windows: `wsl.exe` startuje
dystrybucję na jedno przejście (`RUN_MODE=cron`), a po nim WSL sam ją
zatrzymuje. W WSL **nie** dodawaj wpisu do crona ani usługi systemd.

W terminalu WSL (np. Ubuntu) zainstaluj skrypt jak na Linuksie, w katalogu
domowym WSL, a nie na dysku Windows (`/mnt/c/...`: tam dostęp do plików
jest wolniejszy, a `chmod` i bit wykonywania zależą od opcji montowania):

```
sudo apt install python3-venv git
cd ~
git clone https://github.com/pawelstecki/ikea-circular-watch.git
cd ikea-circular-watch
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
mkdir -p ~/.config
cp .env.example.pl ~/.config/ikea-okazje.env
chmod 600 ~/.config/ikea-okazje.env
nano ~/.config/ikea-okazje.env
```

`.venv` omija blokadę `pip install` w systemowym Pythonie nowszych
Ubuntu/Debiana (PEP 668). `windows/ikea-okazje-wsl.sh` używa go
automatycznie (bez `.venv` - `/usr/bin/python3`), bierze tę samą blokadę
`flock -n ~/.ikea_okazje.lock` co cron i systemd i dopisuje wyjście do
`~/ikea_okazje.log`. Ścieżki zmienisz zmiennymi `IKEA_OKAZJE_PYTHON`,
`IKEA_OKAZJE_LOCK` i `IKEA_OKAZJE_LOG`. Test w WSL:

```
~/ikea-circular-watch/windows/ikea-okazje-wsl.sh
tail -n 20 ~/ikea_okazje.log
```

Skrypt `.sh` przechodzi przez `flock`, więc ręczne uruchomienie w WSL
nie nałoży się na zaplanowane.

Rejestracja zadania - w PowerShellu po stronie Windows. Nazwę dystrybucji
sprawdzisz przez `wsl -l -v`, a ścieżkę katalogu domowego WSL przez
`echo $HOME` w WSL:

```powershell
$distro = "Ubuntu"
$script = "/home/YOUR_USER/ikea-circular-watch/windows/ikea-okazje-wsl.sh"
$action = New-ScheduledTaskAction -Execute "wsl.exe" `
    -Argument "-d $distro --exec $script"
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes 30)
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew `
    -StartWhenAvailable -RunOnlyIfNetworkAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 25)
Register-ScheduledTask -TaskName "IKEA Okazje (WSL)" -Action $action `
    -Trigger $trigger -Settings $settings `
    -Description "ikea-circular-watch w WSL: sprawdzanie Okazji na okraglo (RUN_MODE=cron)"
```

Ustawienia znaczą to samo co w wariancie natywnym. Zadanie WSL zostaw
z domyślnym "Uruchom tylko wtedy, gdy użytkownik jest zalogowany" (bez
`S4U`): WSL działa per użytkownik i z zadań uruchamianych bez
zalogowania często nie startuje (np.
[microsoft/WSL#9271](https://github.com/microsoft/WSL/issues/9271)).
Zablokowany ekran nie przeszkadza, wylogowanie tak. Co 30 minut na chwilę
pojawi się okno `wsl.exe`.

`LastTaskResult` (`Get-ScheduledTaskInfo`) to kod wyjścia skryptu
z WSL, jak w wariancie natywnym; `1` bez wpisu w logu oznacza zwykle, że
blokada `flock` była zajęta (działa inna kopia). Gdy `wsl.exe` nie
wystartuje, kod jest duży (np. `0xFFFFFFFF`) - uruchom wtedy
`wsl -d Ubuntu --exec /bin/true` w PowerShellu, żeby zobaczyć komunikat.

Usługa systemd w WSL (`RUN_MODE=daemon`, sekcja "systemd") też jest
możliwa po włączeniu systemd w `/etc/wsl.conf`, ale wymaga utrzymywania
WSL przy życiu (ustawienia bezczynności w `.wslconfig` albo stale
otwarta sesja `wsl.exe`) i zatrzymuje się razem z WSL. Wariant
z Harmonogramem zadań ma mniej takich pułapek.

## Wyszukiwanie i powiadomienia

Pierwsze uruchomienie nie wysyła powiadomienia - zapisuje aktualny stan
jako "już znany". Ustaw `ALERT_EXISTING_ON_FIRST_RUN=true`, jeśli chcesz
alert od razu.

Słowa kluczowe są szukane w nazwie i opisie produktu bez względu na
wielkość liter i polskie znaki (`łóżko` = `LOZKO`). Domyślnie wystarczy
fragment tekstu: `hem` pasuje też do `HEMNES`. Z
`MATCH_WHOLE_WORDS=true` słowo musi stać osobno - tuż przed nim i tuż za
nim nie może być litery ani cyfry: `hem` pasuje wtedy do „HEM komoda”
albo „seria hem, biała”, ale nie do „HEMNES”. Słowa kluczowe z kilku
wyrazów (np. `szafka nocna`) są szukane jako cała fraza, z granicami
tylko na jej początku i końcu. Ustawienie dotyczy wyłącznie słów
kluczowych: `KEYWORDS_EXCLUDE` dalej działa na fragmentach (np. `front`
wyklucza też „frontowy”), a numery artykułów porównywane są jak dotąd.
`/status` pokazuje aktywny tryb.

`KEYWORDS_EXCLUDE` odsiewa tylko trafienia po słowach kluczowych. Produkt
dopasowany po numerze artykułu (`SEARCH_ARTICLE_NUMBERS`, `/numer`) dostaje
powiadomienie także wtedy, gdy jego tytuł albo opis zawiera wykluczone
słowo, bo numer wpisujesz celowo. Filtry `MIN_DISCOUNT_PERCENT` i
`MAX_PRICE` obowiązują w obu przypadkach.

**Limit ceny dla jednego słowa.** Dopisz do słowa `<=cena`, np.
`SEARCH_TERMS=kallax,sofa<=1500` albo `/dodaj sofa<=1500`. Produkt
znaleziony po tym słowie ma własny limit zamiast `MAX_PRICE`, więc możesz
jednocześnie szukać taniego KALLAXA (`MAX_PRICE=150`) i sofy do 1500 zł.
Z walutą (`/dodaj sofa<=80 EUR`) limit dotyczy tylko ofert w tej walucie,
pozostałe mają `MAX_PRICE_<WALUTA>`/`MAX_PRICE`. Gdy produkt pasuje do
kilku słów, wygrywa najłagodniejszy limit (słowo bez własnego limitu
liczy się jako `MAX_PRICE`). Produkt znaleziony po numerze artykułu ma
`MAX_PRICE`. `/dodaj sofa<=1200` dla słowa, które już jest na liście,
zmienia jego limit, `/dodaj sofa` usuwa limit, a `/usun sofa` usuwa słowo.
W `.env` część dziesiętną pisz po kropce (`lampa<=49.90`), bo przecinek
rozdziela słowa; w Telegramie działa i kropka, i przecinek.
`MIN_DISCOUNT_PERCENT` działa jak dotąd.

**Filtry z Telegrama.** `/maxcena 300` ustawia `MAX_PRICE`, `/maxcena EUR
80` (albo `/maxcena 80 EUR`) - `MAX_PRICE_EUR`, a `/minrabat 30` -
`MIN_DISCOUNT_PERCENT`. `wyłącz` (albo `off`) wyłącza filtr (`/maxcena
wyłącz`, `/maxcena EUR wyłącz` - oferty w EUR mają wtedy ogólny limit,
`/minrabat wyłącz`). `reset` wraca do wartości z `.env` (`/maxcena reset`,
`/maxcena EUR reset`, `/minrabat reset`). Bez argumentu komenda pokazuje
aktualne wartości. Zmiana działa od następnego sprawdzenia i jest zapisana
w `~/.ikea_okazje_dynamic.json` (klucz `"filter_overrides"`), więc
przetrwa restart. Filtr, którego nie zmieniałeś z Telegrama, dalej idzie
z `.env`; `/status` pokazuje, że filtry zmieniono z Telegrama.

Każde powiadomienie o ofercie zawiera cenę, rabat, stan produktu, numer
artykułu, numer oferty i link do rezerwacji (jeśli oferta ma numer
i skrypt zna slug sklepu - w przeciwnym razie zamiast linku dostajesz
numer oferty do ręcznego wyszukania).

W Telegramie podgląd linku pod wiadomością pokazuje zdjęcie produktu
(pierwszego produktu w danej wiadomości), jeśli API IKEA podaje jego
adres `https://`; bez zdjęcia Telegram pokazuje zwykły podgląd pierwszego
linku. Odpowiedzi na komendy i komunikaty o stanie monitora (dostęp,
awaria) idą bez podglądu.

Gdy IKEA wystawia kilka egzemplarzy tego samego produktu (identyczna
nazwa, sklep, cena, stan), powiadomienie zawiera jeden wspólny opis
i listę osobnych linków do rezerwacji każdego egzemplarza. Jeśli łączna
treść powiadomienia Telegrama przekracza limit API, alert jest
automatycznie dzielony na wiele wiadomości — żaden egzemplarz nie zostaje
pominięty. Kolejne wiadomości takiej serii idą co 1 s (limit Telegrama),
także w trakcie zatrzymywania usługi. Gdy Telegram mimo to odpowie
HTTP 429 (za dużo wiadomości), skrypt czeka wskazany przez niego czas
i ponawia wiadomość raz. Jeśli Telegram każe czekać dłużej niż 60 s,
wysyłka od razu kończy się błędem, a oferty pójdą w następnym cyklu.
Wiadomości e-mail używają analogicznego grupowania.

### Komendy Telegrama

```
/dodaj <słowo>[<=cena]   /add           - dodaj słowo kluczowe, opcjonalnie z własnym limitem ceny
/usun <słowo>            /remove        - usuń słowo kluczowe
/numer <nr>              /number        - dodaj numer artykułu (kropki/spacje są ignorowane)
/usunnumer <nr>          /removenumber  - usuń numer artykułu
/sklepy [kraj] [miasto]  /stores        - pokaż aktywne i dostępne sklepy (np. /sklepy de)
/dodajsklep <ID>         /addstore      - dodaj sklep do monitoringu (z innego kraju: de:324)
/usunsklep <ID>          /removestore   - usuń sklep z monitoringu
/maxcena [waluta] <cena> /maxprice      - limit ceny; wyłącz, reset (patrz "Wyszukiwanie i powiadomienia")
/minrabat <procent>      /mindiscount   - minimalny rabat; wyłącz, reset
/status                  /status        - sklepy/słowa/numery/filtry i stan sprawdzania
/oferty                  /offers        - dopasowania z ostatniego sprawdzenia
/sprawdz                 /check         - sprawdź oferty teraz (najczęściej co 5 min)
/pomoc                   /help          - lista komend
```

Polska i angielska nazwa komendy działają tak samo, niezależnie od
`UI_LANGUAGE`. Od `UI_LANGUAGE` zależy język odpowiedzi i to, które
nazwy pokazuje `/pomoc`.

`/status` poza sklepami, słowami i filtrami pokazuje czas ostatniego
udanego sprawdzenia, liczbę dopasowań z ostatniego sprawdzenia, aktywny
backoff po 403/429 (do kiedy i po jakim kodzie HTTP) oraz aktywny alert
o awarii monitora razem z ostatnim błędem.

`/oferty` pokazuje wszystkie dopasowania zapisane przy ostatnim
sprawdzeniu ofert (także te, o których powiadomienie już przyszło),
pogrupowane jak w powiadomieniach: nazwa, sklep, cena i rabat, liczba
sztuk i linki „Rezerwuj” (albo numer oferty, gdy linku nie ma). Lista
odpowiada słowom kluczowym i numerom z chwili tamtego sprawdzenia - po
`/dodaj` albo `/usun` zmieni się dopiero po kolejnym. Jeśli któryś sklep
wtedy nie odpowiedział, odpowiedź o tym uprzedza. Wszystko mieści się
w jednej wiadomości: produkty, które się nie zmieszczą, są tylko
policzone („... i jeszcze N produktów”), a przy produkcie z wieloma
sztukami widać najwyżej 10 linków.

`/sprawdz` (albo `/check`) sprawdza oferty od razu, bez czekania na
kolejny cykl. Bot odpowiada od razu, a po sprawdzeniu wysyła jedną
krótką wiadomość z wynikiem (liczba dopasowań i nowych ofert albo błąd);
powiadomienia o nowych ofertach idą osobno, jak zwykle. Żeby nie
zwiększać ruchu do IKEA:

- w trakcie backoffu po 403/429 komenda niczego nie uruchamia, tylko
  podaje, do kiedy trwa backoff;
- od startu poprzedniego sprawdzenia (zwykłego albo na żądanie) musi
  minąć co najmniej 5 minut (`MIN_CHECK_INTERVAL_SECONDS` w kodzie) -
  inaczej bot podaje, od kiedy będzie można; czas startu każdego
  sprawdzenia jest zapisywany w `~/.ikea_okazje_dynamic.json`, więc
  limit działa też między uruchomieniami z crona;
- kolejne `/sprawdz`, zanim pierwsze się wykona, nie planuje drugiego
  sprawdzenia.

W trybie `daemon` sprawdzenie rusza zaraz po odebraniu komendy, a kolejne
zwykłe sprawdzenie jest planowane od tej chwili (co
`CHECK_INTERVAL_SECONDS`). W trybie `cron` komenda zadziała przy
najbliższym uruchomieniu skryptu - sprawdzenie i tak by się wtedy
odbyło, `/sprawdz` dodaje tylko wiadomość z wynikiem.

Bot reaguje tylko na wiadomości z czatu `TELEGRAM_CHAT_ID` z `.env` -
inne czaty są ignorowane. Jeśli `TELEGRAM_CHAT_ID` to czat grupowy,
komend (także `/sprawdz` i zmian list) może używać każdy członek grupy.
Komenda z nazwą bota (np. `/status@MojBot`, tak wysyła ją Telegram
w grupach) działa tylko wtedy, gdy to nazwa tego bota (wielkość liter bez
znaczenia) - komendy do innych botów są ignorowane. Nazwę bota skrypt
pobiera z Telegrama (`getMe`) przy pierwszej takiej komendzie; jeśli to
się nie uda, komenda jest pomijana z wpisem w logu - wyślij ją ponownie.
Edycja wysłanej wcześniej komendy nie wykonuje jej ponownie - wyślij ją
jako nową wiadomość.

## Stan na dysku

- `~/.ikea_okazje_dynamic.json` - aktywne sklepy, słowa i numery
  artykułów (źródło prawdy po pierwszym starcie, patrz wyżej), plus stan
  backoffu, alertu dostępu i alertu o awarii monitora (opisane niżej),
  filtry zmienione z Telegrama (`"filter_overrides"`)
  oraz czas startu ostatniego sprawdzenia (`"last_check_started_at"`,
  limit dla `/sprawdz`).
- `~/.ikea_okazje_seen_offers.json` - stan dostawy ofert per kanał:
  `seen` (oferty dostarczone wszystkimi włączonymi kanałami, nie są
  zgłaszane ponownie) i `pending` (`{uuid: [kanały, które już
  dostarczyły]}`). Gdy jeden kanał zawiedzie (np. SMTP z wygasłym
  certyfikatem), sprawny kanał dostaje ofertę tylko raz, a kolejne cykle
  ponawiają wysyłkę tylko do brakującego kanału. Oferta trafia do `seen`,
  gdy dostarczą ją wszystkie aktualnie włączone kanały, więc wyłączenie
  zawodzącego kanału kończy ponawianie. Kanał liczy się jako udany
  dopiero po wysłaniu całej serii wiadomości; po błędzie w środku serii
  Telegrama cała seria idzie ponownie, więc jej początek może przyjść
  drugi raz (brak gwarancji exactly-once). Plik ze starszej wersji, bez
  `pending`, działa bez zmian.
- `~/.ikea_okazje_telegram_offset.json` - offset ostatnio przetworzonej
  wiadomości Telegrama.
- `~/.ikea_okazje_last_matches.json` - dopasowania z ostatniego
  sprawdzenia (dla `/oferty` i `/status`) i lista sklepów, których wtedy
  nie udało się pobrać. Nadpisywany po każdym sprawdzeniu, w którym
  udało się pobrać co najmniej jeden sklep. Można go bezpiecznie usunąć;
  błąd zapisu trafia tylko do logu i nie wpływa na powiadomienia ani na
  alert o awarii monitora.
- `~/.ikea_okazje_stores.json` - listy sklepów innych krajów pobrane
  z ikea.com (patrz "Sklepy w innych krajach"). Można go bezpiecznie
  usunąć - zostanie pobrany ponownie przy następnej komendzie sklepów.
- `~/.ikea_okazje_store_slugs.json` - adresy sklepów do linków
  rezerwacji poznane z API (patrz "Sklepy w innych krajach"). Można go
  bezpiecznie usunąć - skrypt pozna je ponownie.
- `~/.ikea_okazje_last_raw.json` - surowa pierwsza strona odpowiedzi API
  z ostatnio pobranego sklepu, do diagnozy (patrz "Diagnozowanie
  problemów"). Można go bezpiecznie usunąć.

Zmiana `STORE_IDS`/`SEARCH_TERMS`/`SEARCH_ARTICLE_NUMBERS` w `.env` **nie
ma efektu**, jeśli `~/.ikea_okazje_dynamic.json` już istnieje - edytuj
listy przez Telegrama (bezpieczniej) albo zrób kopię i edytuj plik wprost.
Usunięcie pliku zasieje go na nowo z `.env`, ale zresetuje też stan
backoffu, alertu dostępu i alertu o awarii monitora oraz
`last_check_started_at` - patrz "Konfiguracja" wyżej.

## Zachowanie przy HTTP 403/429

Wszystkie sklepy są odpytywane przez **jeden, wspólny endpoint** API
IKEA - blokada (403, Akamai) albo rate limit (429) dotyczy więc całego
procesu, nie pojedynczego sklepu, i backoff jest liczony **globalnie**,
nie per sklep. Backoff obowiązuje w obu trybach: `daemon` planuje według
niego następny cykl, a w trybie `cron` każde odpalenie przed zapisanym
terminem obsługuje tylko komendy Telegrama, loguje, do kiedy trwa
backoff, i kończy się kodem 0 bez zapytania do IKEA. Przy aktualnych
domyślnych ustawieniach lokalny odstęp między
próbami po blokadzie wynosi co najmniej 45 minut (`CHECK_INTERVAL_SECONDS`)
i **nie wydłuża się** po kolejnych blokadach z rzędu - maksymalny odstęp
(cap) wypada na tę samą wartość co pierwszy krok backoffu. Jednostronny
jitter (tylko w górę) i nagłówek `Retry-After` z serwera (jeśli poprawny)
mogą ten czas dodatkowo wydłużyć - liczy się większa z tych wartości.
Licznik backoffu resetuje się po każdym cyklu bez błędu 403/429, nawet
jeśli w tym cyklu wystąpił inny błąd pobierania (np. timeout czy HTTP
5xx na jednym ze sklepów) - liczy się tylko brak blokady/rate limitu.
Powiadomienie o odzyskaniu dostępu (patrz niżej) to inna zasada i wciąż
wymaga w pełni udanego cyklu, bez żadnych błędów. Wyliczony termin
kolejnej próby jest zapisywany na dysku i przetrwa restart procesu albo
usługi - po restarcie skrypt czeka do tego samego terminu, a nie zaczyna
od nowa. Uszkodzona wartość w kluczu `"blocking_backoff"` pliku
`~/.ikea_okazje_dynamic.json` (np. tekst albo `NaN` zamiast liczby) jest
traktowana jak brak wartości - skrypt działa dalej, zamiast kończyć się
błędem.

Osobno od backoffu, skrypt wysyła powiadomienie o **utracie dostępu**
dopiero po dwóch kolejnych, w pełni nieudanych cyklach z rzędu (wszystkie
sklepy, wyłącznie 403/429) - pojedyncza, przejściowa blokada nic nie
wysyła. Jeśli po pierwszej takiej porażce kolejny cykl się powiedzie,
żadne powiadomienie nie idzie. Jeśli alert o utracie już wyszedł, przy
pierwszym późniejszym w pełni udanym cyklu skrypt próbuje wysłać jedno
powiadomienie o odzyskaniu dostępu.

## Alert o awarii monitora

Niezależnie od alertu o 403/429 skrypt pilnuje, czy w ogóle działa
poprawnie. Cykl jest **nieudany**, gdy którykolwiek sklep zwróci błąd
inny niż pełna blokada 403/429 (np. HTTP 404 albo 5xx, timeout, zmieniony
format odpowiedzi API - także gdy pozostałe sklepy odpowiedziały), gdy
nie da się odczytać albo zapisać pliku `~/.ikea_okazje_seen_offers.json`
albo gdy w cyklu wystąpi nieoczekiwany wyjątek (daemon go loguje
i działa dalej). Cykl, w którym wszystkie sklepy dostały wyłącznie
403/429, nie liczy się ani jako udany, ani jako nieudany - ma własny
alert opisany wyżej. Dopóki alert o utracie dostępu czeka na
potwierdzenie albo jest aktywny, alert o awarii nie jest wysyłany
(licznik i ostatni błąd dalej się zapisują), więc blokada 403/429, która
przechodzi między częściową a pełną, daje jeden alert i jedno
powiadomienie o odzyskaniu. Błąd wysyłki powiadomienia o ofercie nie psuje
cyklu (taki alert i tak by nie doszedł; błąd jest w logu).

Po `HEALTH_ALERT_AFTER_CYCLES` (domyślnie 3) nieudanych cyklach z rzędu
skrypt wysyła **jeden** alert "IKEA Okazje: monitor nie działa
poprawnie" tymi samymi kanałami co oferty: liczbę nieudanych cykli, czas
ostatniego udanego sprawdzenia, ostatni błąd i podpowiedź, gdzie szukać
logów. Kolejne nieudane cykle nic nie wysyłają. Pierwszy w pełni udany
cykl wysyła jedno powiadomienie, że monitor znów działa. Jeśli wysyłka
zawiedzie na wszystkich kanałach, skrypt ponowi ją w następnym takim
cyklu. `HEALTH_ALERT_AFTER_CYCLES=0` wyłącza te powiadomienia (licznik
i ostatni błąd są dalej zapisywane). Stan trzyma klucz `"health"`
w `~/.ikea_okazje_dynamic.json`, więc restart nie zeruje licznika ani nie
powtarza alertu.

## Diagnozowanie problemów

**Dostałeś alert "monitor nie działa poprawnie".** Zobacz ostatni błąd
w treści alertu i pełne logi: `journalctl -u ikea-okazje` (systemd) albo
plik logu z crona (np. `~/ikea_okazje.log`). Najczęstsze przyczyny są
opisane niżej. Ostatni błąd i licznik są też w kluczu `"health"`
w `~/.ikea_okazje_dynamic.json`.

**`Unexpected API response format`.** IKEA zmieniła format
odpowiedzi (np. nazwy pól) - skrypt celowo traktuje to jako błąd, zamiast
po cichu nie znajdować żadnych ofert. Surowa odpowiedź pierwszej strony
jest w `~/.ikea_okazje_last_raw.json`; potrzebna jest aktualizacja
skryptu.

**`State file read error`.** Plik `~/.ikea_okazje_seen_offers.json`
jest uszkodzony. Popraw go albo usuń - po usunięciu następny cykl
zapisze aktualne oferty jako znane bez wysyłania powiadomień (jak przy
pierwszym uruchomieniu, chyba że `ALERT_EXISTING_ON_FIRST_RUN=true`).

**`reached the MAX_PAGES=20 page limit`.** Sklep ma więcej stron ofert niż limit
`MAX_PAGES` w kodzie - wyniki z dalszych stron są pomijane.

**`Configuration error` (kod wyjścia 78).** Skrypt nie wystartował przez
błąd w `~/.config/ikea-okazje.env` - komunikat podaje pole albo numer
linii. W cronie widać go w logu albo mailu z crona, pod systemd
w `journalctl -u ikea-okazje` (usługa jest wtedy w stanie `failed`). Po
poprawce uruchom `sudo systemctl restart ikea-okazje`.

**Usługa systemd wychodzi natychmiast ze statusem 0.** Sprawdź
`RUN_MODE=daemon` w `~/.config/ikea-okazje.env` - patrz "systemd
(RUN_MODE=daemon)".

**Zdublowane odpowiedzi na Telegramie.** Cron, systemd i/albo ręczne
uruchomienie działają równocześnie - wybierz jeden mechanizm i sprawdź,
że wszystkie używają tego samego pliku blokady `flock`.

**403/429.** Zaktualizuj `curl_cffi` (`python3 -m pip install -U curl_cffi`),
bo alias `chrome` wybiera najnowszy profil dostępny w zainstalowanej wersji.
Poza tym to zamierzone zachowanie (patrz "Zachowanie przy HTTP 403/429"
wyżej) - skrypt nie próbuje tego obchodzić, tylko odczekuje
backoff/`Retry-After`.

**`Size must be less than or equal to 64`.** `PAGE_SIZE` już jest `64` -
to błąd API niezależny od tego ustawienia.

**Telegram nie wysyła / brak `chat_id`.** Napisz najpierw do bota -
Telegram wymaga, żeby rozmowę zaczynał człowiek. Błąd w logu zawiera kod
HTTP i opis od Telegrama (np. `HTTP 400: Bad Request: chat not found`),
bez tokenu bota.

**`Telegram API (getUpdates) returned HTTP 409`.** Telegram oddaje
komendy tylko jednemu odbiorcy. Zwykle działa druga kopia skryptu z tym
samym botem (cron i systemd naraz, ręczne uruchomienie bez `flock`, inny
serwer) albo bot ma ustawiony webhook - usuń go, otwierając
`https://api.telegram.org/bot<TOKEN>/deleteWebhook`.

**Komendy Telegrama nie działają.** Sprawdź, czy piszesz z konta o
`chat_id` z `.env`. W trybie `cron` komenda zadziała przy następnym
przebiegu skryptu. Komenda z `@nazwą` działa tylko z nazwą tego bota;
gdy w logu jest `could not determine the bot username (getMe)`, wyślij ją
ponownie albo bez `@nazwy`.

**Brak linku do rezerwacji.** Sklep nie jest w `KNOWN_STORES` - dodaj go
w `STORE_URL_SLUGS` albo sprawdź `/sklepy` w Telegramie. Dla sklepów
spoza wbudowanej listy link pojawi się po pierwszym cyklu, w którym sklep
ma oferty - patrz "Sklepy w innych krajach". Wpis `Failed to learn the address of store`
w logu znaczy, że skrypt spróbuje w kolejnym cyklu.

**`Nie udało się pobrać listy sklepów IKEA`** (odpowiedź bota; w logu
`Failed to fetch the store list`). Lista sklepów kraju
z ikea.com jest niedostępna (blokada, zmiana adresu, kraj bez tej listy).
Sklep dodasz i tak po numerze (`/dodajsklep de:324`), a numer znajdziesz
na stronie IKEA danego kraju.

## Testy

```
python3 -m unittest tests/test_ikea_okazje.py
```

Standardowy `unittest`, bez sieci, bez `.env` użytkownika (testy izolują
`HOME` we własnym tymczasowym katalogu). GitHub Actions
(`.github/workflows/tests.yml`) uruchamia je przy każdym pushu i pull
requeście na Pythonie 3.10, 3.12 i 3.13.
