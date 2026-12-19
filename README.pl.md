# ikea-circular-watch

[English](README.md) | **Polski**

Skrypt sprawdza dział "Okazje na okrągło" (second-hand) w wybranych
sklepach IKEA i wysyła powiadomienie e-mailem albo na Telegramie, gdy
pojawi się produkt, którego szukasz. Działa ze sklepami w Polsce i w
innych krajach, także z kilkoma krajami naraz. Przez Telegrama zmienisz
listę szukanych produktów i sklepów bez edycji plików.

To prywatne narzędzie do własnego użytku. Korzysta z nieoficjalnego API
IKEA, które może się zmienić bez ostrzeżenia.

Szczegóły, wszystkie ustawienia, Windows i rozwiązywanie problemów:
[docs/zaawansowane.md](docs/zaawansowane.md).

## Szybki start (Linux)

Potrzebujesz Pythona 3.10 lub nowszego.

**1. Pobierz skrypt i zainstaluj zależność:**

```
git clone https://github.com/pawelstecki/ikea-circular-watch.git
cd ikea-circular-watch
python3 -m pip install -r requirements.txt
```

**2. Utwórz plik ustawień** z polskiego przykładu `.env.example.pl`
(wersja angielska to `.env.example`):

```
mkdir -p ~/.config
cp .env.example.pl ~/.config/ikea-okazje.env
chmod 600 ~/.config/ikea-okazje.env
nano ~/.config/ikea-okazje.env
```

**3. Wpisz w nim minimum**, np. tylko z Telegramem (jak założyć bota:
niżej):

```
SMTP_MODE=disabled
TELEGRAM_BOT_TOKEN=123456789:TWOJ-TOKEN-Z-BOTFATHER
TELEGRAM_CHAT_ID=987654321
STORE_IDS=294
SEARCH_TERMS=kallax,billy
```

- `STORE_IDS` to numery sklepów, np. `294` (Wrocław). Lista polskich
  sklepów jest w `.env.example.pl` i pod komendą `/sklepy`.
- `SEARCH_TERMS` to słowa z nazwy albo opisu produktu, po przecinku.
- Zamiast Telegrama możesz użyć e-maila (np. Gmaila) - instrukcja jest
  w komentarzach w `.env.example.pl`.

**4. Uruchom raz ręcznie:**

```
python3 ikea_okazje.py
```

Pierwsze uruchomienie zapisuje oferty, które już są, i nie wysyła
powiadomień. Kolejne powiadomią tylko o nowych ofertach.

**5. Ustaw automatyczne sprawdzanie co 30 minut** (`crontab -e`, popraw
ścieżki na swoje):

```
*/30 * * * * /usr/bin/flock -n /home/YOUR_USER/.ikea_okazje.lock /usr/bin/python3 /home/YOUR_USER/ikea-circular-watch/ikea_okazje.py >> /home/YOUR_USER/ikea_okazje.log 2>&1
```

Gotowe. Wolisz usługę systemd, w której bot odpowiada od razu, albo masz
Windowsa? Zobacz [Uruchamianie](docs/zaawansowane.md#uruchamianie-cron-albo-systemd-nigdy-oba-naraz)
i [Windows](docs/zaawansowane.md#windows-harmonogram-zadań-albo-wsl).

## Jak założyć bota Telegrama

1. W Telegramie napisz do `@BotFather`, wyślij `/newbot`.
2. Podaj nazwę i login kończący się na `bot` - dostaniesz token
   (`TELEGRAM_BOT_TOKEN`).
3. Napisz cokolwiek do swojego bota (musisz zacząć rozmowę pierwszy).
4. Wejdź na `https://api.telegram.org/bot<TOKEN>/getUpdates` i znajdź
   `"chat":{"id": ...}` - to `TELEGRAM_CHAT_ID`. Puste `result: []`
   znaczy, że jeszcze nie napisałeś do bota.

## Komendy Telegrama

```
/dodaj <słowo>        - dodaj słowo kluczowe; z własnym limitem ceny: /dodaj sofa<=1500
/usun <słowo>         - usuń słowo kluczowe
/numer <nr>           - dodaj numer artykułu
/usunnumer <nr>       - usuń numer artykułu
/sklepy [kraj]        - pokaż sklepy, np. /sklepy albo /sklepy de
/dodajsklep <ID>      - dodaj sklep, np. /dodajsklep 1224 albo de:324
/usunsklep <ID>       - usuń sklep
/maxcena <cena>       - limit ceny, np. /maxcena 300 albo /maxcena EUR 80
/minrabat <%>         - minimalny rabat, np. /minrabat 30
/status               - co jest monitorowane i kiedy było ostatnie sprawdzenie
/oferty               - dopasowania z ostatniego sprawdzenia
/sprawdz              - sprawdź oferty teraz
/pomoc                - lista komend
```

Bot odpowiada po polsku, gdy w pliku ustawień jest `UI_LANGUAGE=pl`
(tak jest w `.env.example.pl`). Bez tego wpisu odpowiada po angielsku.
Każda komenda ma też angielską nazwę, np. `/add`, `/stores`, `/check`
([pełna lista](docs/zaawansowane.md#komendy-telegrama)).

Po pierwszym uruchomieniu listy słów i sklepów zmieniasz komendami.
`STORE_IDS` i `SEARCH_TERMS` w pliku ustawień działają tylko przy
pierwszym starcie.

## Sklepy w innych krajach

Sklep z innego kraju dopisz jako `kraj:numer`, np. Wrocław i jeden
sklep w Niemczech:

```
STORE_IDS=294,de:324
```

Numer sklepu znajdziesz w Telegramie: `/sklepy de` pokaże sklepy
w Niemczech z numerami (`/sklepy de berlin` tylko te z Berlina),
a `/dodajsklep de:324` doda wybrany.
Działa m.in. w Niemczech (`de`), Czechach (`cz`), na Słowacji (`sk`),
w Austrii (`at`), Szwecji (`se`) i w ponad 20 innych krajach, w których
IKEA sprzedaje "Okazje na okrągło" online
([lista krajów](docs/zaawansowane.md#kraje-z-ofertami-online)).

Linki do rezerwacji działają także za granicą, bez dodatkowych ustawień.

Mieszkasz poza Polską? Dodaj `COUNTRY=de` (albo kod swojego kraju), wtedy
wystarczy sam numer sklepu. Limit ceny w innej walucie i inne szczegóły: [Sklepy w innych krajach](docs/zaawansowane.md#sklepy-w-innych-krajach).

## Najczęstsze ustawienia

Wszystkie są opcjonalne. Pełna lista z opisem jest w `.env.example.pl`
i w [Konfiguracji](docs/zaawansowane.md#konfiguracja).

| Ustawienie | Co robi |
|---|---|
| `SEARCH_ARTICLE_NUMBERS=90557419` | szuka po numerze artykułu |
| `MAX_PRICE=300` | pomija droższe oferty (z Telegrama: `/maxcena 300`) |
| `SEARCH_TERMS=kallax,sofa<=1500` | własny limit ceny dla jednego słowa |
| `MIN_DISCOUNT_PERCENT=30` | pomija oferty z mniejszym rabatem (z Telegrama: `/minrabat 30`) |
| `KEYWORDS_EXCLUDE=noga,front` | pomija produkty z tymi słowami |
| `MATCH_WHOLE_WORDS=true` | `hem` nie pasuje wtedy do `HEMNES` |
| `CHECK_HOURS=8-22` | sprawdza tylko w tych godzinach |

## Coś nie działa?

- Skrypt kończy się wpisem w logu `Configuration error: ...` (logi są
  po angielsku, opis błędu - w języku `UI_LANGUAGE`) - komunikat podaje
  pole albo numer linii w pliku ustawień, które trzeba poprawić.
- Bot nie odpowiada - sprawdź, czy piszesz z czatu `TELEGRAM_CHAT_ID`.
  Przy cronie komenda zadziała przy następnym uruchomieniu skryptu.
- Pozostałe przypadki: [Diagnozowanie problemów](docs/zaawansowane.md#diagnozowanie-problemów).

Aktualizacja: `git pull`. Plik ustawień leży poza repozytorium i nie
zostanie nadpisany. Co się zmieniło między wersjami:
[Aktualizacja](docs/zaawansowane.md#aktualizacja-z-wcześniejszej-wersji).

## Nieoficjalne API i licencja

API IKEA użyte tutaj nie jest publicznie dokumentowane i może się zmienić
albo zniknąć bez ostrzeżenia.

Apache License 2.0, © Paweł Stecki - pełny tekst w [LICENSE](LICENSE).
Możesz kopiować, modyfikować i redystrybuować (także komercyjnie);
zachowaj notatkę o prawach autorskich (LICENSE, przy redystrybucji też
NOTICE) i oznacz zmienione pliki przy publikowaniu forka.
