# ikea-circular-watch - advanced guide

**English** | [Polski](zaawansowane.md)

The quick start is in the [README](../README.md). This page covers all
settings, ways of running the script (cron, systemd, Windows), what it does
when IKEA blocks it, and troubleshooting.

## How it works

The "Okazje na okrągło" page (IKEA's Polish name for its Circular hub /
second-hand section) is an SPA. The script queries IKEA's private API
(`web-api.ikea.com/circular/circular-asis/...`) directly. The API is not
publicly documented and may disappear or change without warning.
This is a private tool for personal use, not a commercial scraper. It only
automates the occasional check of the page that you would otherwise do by
hand.

The endpoint is protected by TLS fingerprinting (Cloudflare/Akamai), not
just by headers, so the script uses `curl_cffi` with `impersonate="chrome"`
(an alias for the newest Chrome profile in the installed version of the
library). The library then sets `User-Agent` and `sec-ch-ua` to match the
fingerprint, so after `pip install -U curl_cffi` the script switches to a
newer Chrome without code changes. All requests of one check go through one
session (one connection and shared cookies); the next check starts with a
new session.

## Requirements

```
python3 -m pip install -r requirements.txt
```

This section is about Linux. For Windows (native or in WSL) see the section
"Windows: Task Scheduler or WSL".

The only dependency is `curl_cffi`, minimum version `0.7.0` (needed for
Chrome 124 impersonation - do not go below this version).
Python 3.10+ is recommended (tested in CI on 3.10, 3.12 and 3.13): the
current `curl_cffi` requires 3.10, and Python 3.8 and 3.9 are no longer
supported (end-of-life).

## Configuration

```
mkdir -p ~/.config
cp .env.example ~/.config/ikea-okazje.env
chmod 600 ~/.config/ikea-okazje.env
nano ~/.config/ikea-okazje.env
```

You can safely update `ikea_okazje.py` from GitHub (`git pull`): this `.env`
file lives outside the repo and is never overwritten.

`.env` fields (full description and examples in `.env.example`):

| Field | Description | Default |
|---|---|---|
| `UI_LANGUAGE` | language of bot replies, notifications (Telegram, e-mail), alerts and configuration errors: `en` (English) or `pl` (Polish). Logs are always in English. Without this entry the script runs in English and says so once in the log (on the first start) | `en` |
| `SMTP_MODE` | `gmail`, `local587`, `exim` or `disabled` | `gmail` |
| `SMTP_USER`, `SMTP_PASS` | SMTP login/password - required for `gmail`/`local587`, not used for `exim` (no authentication) | - |
| `EMAIL_TO` | recipient - required when e-mail is enabled. If you do not set `EMAIL_TO`, the `gmail`/`local587` modes use `SMTP_USER`; in `exim` mode `EMAIL_TO` must be set explicitly | - |
| `SMTP_HOST` | `local587`/`exim` only - SMTP server address (`gmail` always uses `smtp.gmail.com`) | `localhost` |
| `EMAIL_FROM` | `exim` only - sender address (in `gmail`/`local587` the sender is `SMTP_USER`) | `ikea-watch@localhost` |
| `VERIFY_TLS` | `gmail`/`local587` only - `false` turns off verification of the SMTP server certificate (e.g. a local MTA with an expired certificate) | `true` |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | second notification channel + commands - both or neither; the token in the format from `@BotFather` (`123456789:ABC-def_ghi`), any other format (e.g. with a space) stops the startup with an error | disabled |
| `STORE_IDS` | IKEA store numbers, comma-separated - first run only; a store from another country as `country:number`, e.g. `294,de:324` (see "Stores in other countries") | `294` (Wrocław) |
| `COUNTRY` | country of stores given without a prefix (two-letter code, e.g. `de`); set it once, before the first run | `pl` |
| `COUNTRY_LANGUAGES` | a different IKEA website language for a country, or a country outside the built-in list, format `country:language,...`, e.g. `ch:fr,be:fr` | built-in list |
| `STORE_URL_SLUGS` | override/extension of the built-in store map for reservation links, format `ID:slug,country:ID:slug` (see below) | none |
| `SEARCH_TERMS`, `SEARCH_ARTICLE_NUMBERS` | search phrases / article numbers - first run only; a keyword may have its own price limit, e.g. `sofa<=1500` (see "Search and notifications") | `Stall` / none |
| `MIN_DISCOUNT_PERCENT`, `MAX_PRICE`, `KEYWORDS_EXCLUDE` | filters, off by default; `MIN_DISCOUNT_PERCENT`/`MAX_PRICE` must be a number >= 0 (e.g. `299.99` or `299,99`; `MIN_DISCOUNT_PERCENT` may have `%`, e.g. `30%`) | none |
| `MAX_PRICE_<CURRENCY>` | price limit for one currency, e.g. `MAX_PRICE_EUR=80`, `MAX_PRICE_CZK=2000`; `MAX_PRICE` then applies to the other currencies | none |
| `MATCH_WHOLE_WORDS` | `true` - keywords match only as whole words/phrases (see "Search and notifications") | `false` |
| `ALERT_EXISTING_ON_FIRST_RUN` | `true` - the first run sends an alert about offers that are already visible (see "Search and notifications") | `false` |
| `RUN_MODE` | `cron` or `daemon` | `cron` |
| `CHECK_INTERVAL_SECONDS` | in `daemon`, how often to check offers; in both modes also the length of the backoff after 403/429 (in `cron` the pause in requests to IKEA after a block lasts at least this long, see "Behaviour on HTTP 403/429"); minimum `300` (a smaller value is raised to 300 with a warning in the log, `0` means the default value) | `2700` (45 min) |
| `CHECK_HOURS` | during which hours to check offers, format `H-H` (e.g. `8-22`, `22-6`, `0-24`), server local time (see "Check hours window (CHECK_HOURS)") | no restrictions |
| `TELEGRAM_LONG_POLL_SECONDS` | `daemon` only - how many seconds one request to Telegram waits for new commands (long polling); integer `0`-`50`, `0` turns long polling off | `25` |
| `TELEGRAM_POLL_INTERVAL_SECONDS` | `daemon` only - how often to check commands with `TELEGRAM_LONG_POLL_SECONDS=0`; with long polling it is the pause after a Telegram error; `0` means the default value | `15` |
| `HEALTH_ALERT_AFTER_CYCLES` | after how many consecutive failed cycles to send a monitor failure alert; `0` turns the alert off (see "Monitor failure alert") | `3` |

An invalid value of a numeric field, `RUN_MODE`, `CHECK_HOURS`, `COUNTRY`,
`COUNTRY_LANGUAGES`, `UI_LANGUAGE` or an unknown country in `STORE_IDS`
(a typo, text instead of a number, a negative number) stops the startup with
an error that names the field and the file path (exit code 78), instead of
silently turning the filter off or falling back to the default value.
Numbers can be written with a decimal comma (`299,99`), and
`MIN_DISCOUNT_PERCENT` also with a `%` sign (`30%`). `0` in
`CHECK_INTERVAL_SECONDS` and `TELEGRAM_POLL_INTERVAL_SECONDS` means the
default value (with a warning in the log), as in older versions.
Configuration error messages are in the `UI_LANGUAGE` language; `.env`
syntax errors (e.g. an unclosed quote) are always in English.

File format: `KEY=value`, optionally with the `export ` prefix.
An inline comment starts with `#` preceded by a space
(`MAX_PRICE=300 # zł` gives `300`, while `abc#def` stays unchanged).
Put a value that contains ` #` or leading/trailing spaces (e.g. a password)
in quotes (`SMTP_PASS='ab #cd'`): the quoted content is taken literally, and
an unclosed quote stops the startup with an error that gives the line number.
When a comment is cut off an unquoted value in `SMTP_PASS`, `SMTP_USER` or
`TELEGRAM_BOT_TOKEN`, the script logs a warning (field name and line
number, without the value).

**At least one fully configured notification channel** is required: e-mail
or Telegram, one of them is enough. If neither is fully configured, the
startup stops with a clear error that lists the missing fields. For details
of the SMTP modes and the Telegram requirements (both fields or neither),
see the comments in `.env.example`.

**`SEARCH_TERMS`/`SEARCH_ARTICLE_NUMBERS`/`STORE_IDS` work only on the first
run**: they seed the file `~/.ikea_okazje_dynamic.json`, which is the source
of truth from then on. After that you manage the lists with Telegram
commands, which is safer than editing the file by hand. If you edit it
directly, make a copy first. Deleting this file resets not only the
stores/keywords/numbers to the values from `.env`, but also the backoff
state, the state of the access lost/restored alert and of the monitor
failure alert, and the start time of the last check (the `/check` limit) -
see below. Treat it as a full reset, not just a change of the search list.

The script has a built-in map of all IKEA stores in Poland (`KNOWN_STORES`
in the code, shown in Telegram by `/stores`), so the number alone is enough
in `STORE_IDS` and the reservation link is picked automatically.
`STORE_URL_SLUGS` in `.env` is only for overriding/extending this map (a new
store or a routing change by IKEA). Stores from other countries are covered
in the section "Stores in other countries".


## Stores in other countries

The script can watch stores from several countries at once, e.g. Wrocław
and a store in Germany. You write a store from another country as
`country:number` (`/stores <country>` shows the numbers; `324` in the
examples is only an example):

```
STORE_IDS=294,de:324
```

or in Telegram: `/stores de` (list of stores in Germany),
`/stores de berlin` (only those matching the phrase), `/addstore de:324`.
Letter case and the separator do not matter (`DE:324`, `de 324`),
and leading zeros are added automatically (`de:66` is `de:066`, Augsburg).
You add a Polish store that is not on the built-in list the same way, e.g.
`/addstore 1322` (Białystok): the script checks it against the list from
ikea.com. `/stores warszawa` without a country code searches in the
`COUNTRY` country.

### Countries with online offers

Checked live on 18 December 2026: for each country, the store list from
ikea.com, the offers of the first store with offers in both IKEA endpoints
(`offers/public` and `grouped/search`) and the form of the offer links.
The first language is the default. Languages marked "also" work too; you
enable them with `COUNTRY_LANGUAGES` (see below).

| Country | Code | Website language |
|---|---|---|
| Australia | `au` | en |
| Austria | `at` | de |
| Belgium | `be` | nl, also fr |
| Canada | `ca` | en, also fr |
| Croatia | `hr` | hr |
| Czechia | `cz` | cs |
| Denmark | `dk` | da |
| Finland | `fi` | fi (sv works, but without offer links) |
| France | `fr` | fr |
| Germany | `de` | de |
| Hungary | `hu` | hu |
| India | `in` | en |
| Ireland | `ie` | en |
| Italy | `it` | it |
| Japan | `jp` | ja |
| Netherlands | `nl` | nl |
| New Zealand | `nz` | en |
| Norway | `no` | no |
| Poland | `pl` | pl |
| Portugal | `pt` | pt |
| Romania | `ro` | ro |
| Serbia | `rs` | sr |
| Slovakia | `sk` | sk |
| Slovenia | `si` | sl |
| South Korea | `kr` | ko |
| Spain | `es` | es, also ca |
| Sweden | `se` | sv |
| Switzerland | `ch` | de, also fr, it |
| United Kingdom | `gb` | en |
| United States | `us` | en |

In the United States the checked store (Arcadia) had only one offer.
Online sales there probably cover only some stores.

**No online offers on the day of the check:** Estonia (`ee`, et), Latvia
(`lv`, lv) and Lithuania (`lt`, lt). Each of these countries has one store
and the script knows them, but IKEA had no online offers there. `/addstore`
adds such a store with a warning. It gives the same warning for a country
added through `COUNTRY_LANGUAGES`.

**Other markets.** IKEA has a store list on ikea.com, but no online offers,
in Ukraine, Mexico, Chile, Colombia, the Gulf countries, Egypt, Jordan,
Morocco, Israel, Singapore, Malaysia, Thailand and the Philippines. These
countries are not on the built-in list. Markets with their own domain
(e.g. Greece, Turkey, Bulgaria, China, Luxembourg) do not work with this
script.

The second-hand ("Okazje na okrągło") page has different addresses in
different countries, e.g.
`ikea.com/de/de/second-hand/buy-from-ikea/`,
`ikea.com/ch/de/circular/second-hand/buy-from-ikea/`,
`ikea.com/nl/nl/circular/second-hand/`, or a campaign page in India.
The script knows the address for every country on the list (the
`SECOND_HAND_PAGE_PATHS` constant).

### Details

**How it works.** The offers API receives only the store number and the
language of its country (`languageCode` and the `accept-language` header),
so product names and descriptions come in that country's language (e.g. in
German). The currency in the notification comes from the offer (PLN, EUR,
CZK...). Each store gets its own requests, as before. A store outside
`COUNTRY` has the country code in notifications, e.g. `Berlin (DE)`.

**A country's store list** (`/stores de`, checking the number in
`/addstore`) comes from ikea.com
(`https://www.ikea.com/<country>/<language>/meta-data/informera/stores-suggested-detailed.json`,
the same file the IKEA website uses). The script fetches it only on a
Telegram command, at most once every 7 days per country, and saves it in
`~/.ikea_okazje_stores.json`; during the backoff after 403/429 it does not
query IKEA at all. When the list cannot be fetched, `/addstore` adds the
store with a warning; if the number is wrong, the next check reports an
error for that store, and you remove it with `/removestore de:324`. Polish
stores are checked against the built-in list, without a request to IKEA.

**Price limits in several currencies.** `MAX_PRICE=300` applies to every
currency, so with stores in Poland and Germany it would mean 300 zł and
300 EUR. Set a separate limit for a currency:

```
MAX_PRICE=300
MAX_PRICE_EUR=80
```

An offer in EUR must then cost at most 80, and any other (e.g. PLN) at most
300. `MIN_DISCOUNT_PERCENT` is a percentage, so it works the same in all
currencies. `/status` shows all limits.

**The reservation link** is built automatically, also abroad. The offer
address is
`https://www.ikea.com/<country>/<language>/<second-hand page>#/<store>/<offer number>`,
where `<second-hand page>` depends on the country (see above).
For Polish stores on the built-in list the `<store>` part is in the
code. For the others (foreign stores and new Polish ones, e.g. Białystok)
the script asks the second IKEA endpoint (`offers/public`) once, which
returns ready links with the offers, and stores the result in
`~/.ikea_okazje_store_slugs.json`. This is one extra request per store,
only when the store has offers and only when IKEA blocked nothing in that
cycle. For a store without offers the attempt is repeated no sooner than
after a day. Until then the notification gives the offer number, and the
e-mail also the address of the country's second-hand page.

If IKEA changes the address, you can override it by hand (the part of the
address after `#/` once you pick the store on the second-hand page):

```
STORE_URL_SLUGS=de:324:store+name
```

**A different default country.** If you live outside Poland, set e.g.
`COUNTRY=de` before the first run. Then the number alone (`324`) is enough
in `STORE_IDS` and in commands, and you enter Polish stores as `pl:294`.
`COUNTRY` also changes the meaning of numbers without a prefix in an
already saved `~/.ikea_okazje_dynamic.json`, so do not change it later.

**A different website language.** In countries with several languages
(e.g. Switzerland, Belgium, Canada) the default is the first one in the list
above. You change it with `COUNTRY_LANGUAGES=ch:fr,be:fr` (or `es:ca` for
the Catalan version of the Spanish site). The same field adds a country
outside the list, e.g. `COUNTRY_LANGUAGES=xx:en`.

**Checked live** on 18 December 2026 for all countries in the table above:
the store list from ikea.com, offers from `grouped/search` in the country's
language, and links from `offers/public`. If a store from another country
returns an error or zero offers even though the page shows offers, open an
issue with the log entry and the file `~/.ikea_okazje_last_raw.json`.

## Upgrading from an earlier version

After `git pull`, run the script once by hand (see "Running manually") and
check that it starts without an error. What has changed:

- **Repository renamed to `ikea-circular-watch`** (formerly `ikeaokazje`). Nothing
  to do for an existing copy: the old GitHub address redirects, so `git pull`
  keeps working, and the old directory name, cron/systemd paths, settings file
  and state files stay valid. To switch the remote anyway: `git remote
  set-url origin https://github.com/pawelstecki/ikea-circular-watch.git`.
  New installs clone into the directory `ikea-circular-watch`.

- **Filters from Telegram and a price limit per keyword:** `/maxprice`,
  `/mindiscount` and `/add sofa<=1500` - see "Search and notifications".
  `MAX_PRICE`/`MIN_DISCOUNT_PERCENT` from `.env` work as before until you
  change them from Telegram.

- **Bot and notification language (`UI_LANGUAGE`).** The script now runs in
  English by default. To keep Polish, add the line `UI_LANGUAGE=pl` to
  `~/.config/ikea-okazje.env`. Polish texts now use Polish diacritics. Logs
  (`journalctl`, cron) are always in English. Commands work in Polish and in
  English (`/add` and `/dodaj` etc.).
- **Stores from other countries** (`de:324`, `/stores de`), `COUNTRY`,
  `COUNTRY_LANGUAGES` and `MAX_PRICE_<CURRENCY>` - see "Stores in other
  countries". The existing configuration works unchanged: numbers without
  a prefix still mean Polish stores. New files:
  `~/.ikea_okazje_stores.json` (after `/stores <country>`) and
  `~/.ikea_okazje_store_slugs.json` (reservation links for stores outside
  the built-in list).
- **Fixed reservation links in countries with a different second-hand page
  address** (among others the Netherlands, Norway, Czechia, Switzerland,
  Spain, Sweden, Canada, the USA), new countries `in` and `nz`, and a
  warning in `/addstore` for countries without online offers - see
  "Countries with online offers".

- **Stricter `.env` validation.** Values that the older version silently
  ignored or replaced with defaults now stop the startup with an error that
  names the field or the line number, with exit code 78, e.g. a typo in
  `RUN_MODE` (`RUN_MODE=systemd`), an unclosed or mismatched quote
  (`SMTP_PASS='abc"`), text after the closing quote
  (`SMTP_PASS="abc"def`), a negative number (`CHECK_INTERVAL_SECONDS=-60`),
  text instead of a number (`MAX_PRICE=300zl`), a Telegram token in the
  wrong format (e.g. with a space). With cron the error shows up in the log
  or in the mail from cron; under systemd the service stays in the `failed`
  state.
- **A decimal comma works** (`MAX_PRICE=299,99`), and so does `%` in
  `MIN_DISCOUNT_PERCENT` (`30%`). `0` in `CHECK_INTERVAL_SECONDS` and
  `TELEGRAM_POLL_INTERVAL_SECONDS` still means the default value.
- **Inline comments:** ` #` in an unquoted value starts a comment
  (`SMTP_PASS=abc #def` gives `abc`). Put a value with ` #` in quotes:
  `SMTP_PASS='abc #def'`. Entries such as `MAX_PRICE=300 # zł` or
  `RUN_MODE=daemon # systemd` now work according to the value before the
  `#` (previously the filter was off and the mode was `cron`).
- **`CHECK_INTERVAL_SECONDS` has a minimum of 300 s**: a smaller value is
  raised to 300 with a warning in the log.
- **Cron respects the backoff after 403/429:** after a block, runs from cron
  finish without a request to IKEA until the saved deadline (at least
  `CHECK_INTERVAL_SECONDS`).
- **New defaults:** a monitor failure alert after 3 failed cycles
  (`HEALTH_ALERT_AFTER_CYCLES=3`, `0` turns it off), Telegram long polling
  in `daemon` mode (`TELEGRAM_LONG_POLL_SECONDS=25`, `0` turns it off).
- **New state file** `~/.ikea_okazje_last_matches.json` (for `/offers`);
  existing state files are filled in automatically.
- **systemd service file:** `ExecStart=` now points to
  `/home/YOUR_USER/ikea-circular-watch/ikea_okazje.py` (the repo directory), and
  among others `RestartPreventExitStatus=75 78` and `TimeoutStopSec=180`
  were added. Copy the file again (see "systemd (RUN_MODE=daemon)"), fix the
  user and paths, then run `sudo systemctl daemon-reload` and
  `sudo systemctl restart ikea-okazje`.
- **Cron:** the example now uses `*/30` (every 30 minutes) instead of
  `*/15` - consider changing your entry.

## Running: cron or systemd (never both)

Do not run cron and systemd at the same time for the same script: two
independent processes can interfere with each other (e.g. duplicate
notifications or duplicate replies to the same Telegram commands). Pick one
mechanism.

Whatever you choose, **every way of starting the script (cron, systemd,
manual run) must use the same script path and the same lock file** through
`flock -n`. `-n` means that `flock` does not wait: if the lock is taken,
this copy of the process simply exits, so cycles never queue up and two
copies never run at once.

The examples below assume the repository is cloned to
`/home/YOUR_USER/ikea-circular-watch` and the lock file is
`/home/YOUR_USER/.ikea_okazje.lock`. Replace both paths with your real ones
(the script does not have to live directly in the home directory), but use
**the same** paths in all three places (cron, systemd, manual run).

### cron (RUN_MODE=cron, default)

One pass and exit; offers are checked on every run from cron (every 30
minutes in the example below). Exception: after a 403/429 block, runs
before the saved backoff deadline finish immediately (exit code 0, a log
entry, no request to IKEA) - see "Behaviour on HTTP 403/429".

The example uses 30 minutes because this is a tool for infrequent, private
checks (the daemon checks every 45 min by default), and each run queries
all configured stores.

```
crontab -e
```

```
*/30 * * * * /usr/bin/flock -n /home/YOUR_USER/.ikea_okazje.lock /usr/bin/python3 /home/YOUR_USER/ikea-circular-watch/ikea_okazje.py >> /home/YOUR_USER/ikea_okazje.log 2>&1
```

Simpler, but the reaction to Telegram commands and new offers is limited to
the cron interval.

### systemd (RUN_MODE=daemon)

Runs in the background: offers are checked every `CHECK_INTERVAL_SECONDS`
(45 min by default), Telegram commands through long polling - a request
waits up to `TELEGRAM_LONG_POLL_SECONDS` (25 s by default) for a new
message, so the bot replies right away, and there are about 3500 requests to
Telegram per day instead of 5760. Long polling does not delay offer checks
by more than about 1 s. `TELEGRAM_LONG_POLL_SECONDS=0` brings back checking
commands every `TELEGRAM_POLL_INTERVAL_SECONDS` (15 s by default). `cron`
mode always checks commands with one short request.

In `.env` (**not** in the service file: `Environment=` there does not take
precedence over `.env`, so it would change nothing):

```
RUN_MODE=daemon
```

If you forget this entry, the script under systemd does one "cron" pass and
exits with status 0. systemd may treat this as a normal exit and not
restart the service (you get a warning in the logs).

Installation (in the service file replace `YOUR_USER` with your user; if
the repo is cloned somewhere other than `/home/YOUR_USER/ikea-circular-watch`, also
fix the paths in `ExecStart=`):

```
sudo cp ikea-okazje.service /etc/systemd/system/
sudo nano /etc/systemd/system/ikea-okazje.service
sudo systemctl daemon-reload
sudo systemctl enable --now ikea-okazje
journalctl -u ikea-okazje -f
```

`ikea-okazje.service` uses `flock -n -E 75 ...` with the same lock file as
cron. `-E 75` gives a dedicated exit code for "lock taken", and
`RestartPreventExitStatus=75 78` tells systemd NOT to restart the service
in that case (it is an intended, "someone else's" cycle, not a failure).
Code 78 is a configuration error (e.g. a typo in `.env`): the service ends
in the `failed` state instead of restarting every 15 s. Fix `.env` and run
`sudo systemctl restart ikea-okazje`. Real script errors (codes 1-3) are
restarted normally. The service also has basic hardening
(`NoNewPrivileges=true`, `PrivateTmp=true`, `ProtectSystem=full`), which
does not get in the script's way: it writes files only in the home
directory, and apart from that it only needs network access.

`systemctl stop`/`restart` sends `SIGTERM`. The daemon does not start a new
cycle, waits for what it is doing right now to finish, and exits cleanly
(without damaging the state files):

- an ongoing long polling request: up to `TELEGRAM_LONG_POLL_SECONDS`
  (25 s by default; at the maximum of 50 s and with a slow network up to
  about 65 s);
- an ongoing IKEA offer check (including sending notifications): usually a
  few seconds, but with problems on IKEA's side (retries after 5xx,
  timeouts) even a few minutes - up to about 80 s for each such store.

The service has `TimeoutStopSec=180`; if even that is not enough, systemd
kills the process (`SIGKILL`). State files are written atomically, so they
stay valid, but notifications sent just before the kill may arrive a second
time after the restart. If you shorten `TimeoutStopSec`, also reduce
`TELEGRAM_LONG_POLL_SECONDS`.

### Check hours window (CHECK_HOURS)

`CHECK_HOURS=8-22` in `.env` limits offer checks to the hours from 8:00
(inclusive) to 22:00 (exclusive), server local time. The window may cross
midnight (`22-6` = from 22:00 to 6:00), `0-24` means the whole day, and an
empty field means no restrictions. Hours are integers from 0 to 24; any
other format, a number out of range, or the same start and end (e.g. `8-8`)
stops the startup with an error.

- `cron`: a run outside the window handles Telegram commands, logs when the
  window opens, and exits with code 0 without a request to IKEA. Such a run
  does not count towards the monitor failure alert.
- `daemon`: a check whose scheduled time falls outside the window waits for
  the window to open and starts right after that; the log has one entry
  each time the window closes. Telegram commands work around the clock.
- `/check` also works outside the window (with the usual limits).
  `/status` shows the window and whether it is open now.

### Running manually

Plain `python3 ikea_okazje.py` does not go through `flock` and may clash
with cron/systemd. Use the same lock:

```
/usr/bin/flock -n /home/YOUR_USER/.ikea_okazje.lock \
  /usr/bin/python3 /home/YOUR_USER/ikea-circular-watch/ikea_okazje.py
```

## Windows: Task Scheduler or WSL

On Windows there are two ways. Both use Task Scheduler instead of cron, in
`RUN_MODE=cron` mode:

- **Native** - Python for Windows; the task runs
  `windows\ikea-okazje.cmd`. Fewer moving parts, no WSL needed.
- **WSL** - the script runs in Linux (e.g. Ubuntu in WSL), and Task
  Scheduler calls it every 30 minutes through `wsl.exe`
  (`windows/ikea-okazje-wsl.sh`). Choose this way if you already have WSL
  or prefer a setup identical to a Linux server.

Both ways at once (or either of them together with cron/systemd in WSL)
means two copies of the script with the same bot - see "Running: cron or
systemd (never both)". The task only runs when the computer is on and not
asleep; the "run as soon as possible after a missed start" option catches
up on one missed run after wake-up.

### Native (Python for Windows)

Install Python 3.10+ from [python.org](https://www.python.org/downloads/windows/)
(together with the `py` launcher) and Git for Windows. In PowerShell (a
normal one, not as administrator):

```powershell
cd $HOME
git clone https://github.com/pawelstecki/ikea-circular-watch.git
cd ikea-circular-watch
py -3 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt

New-Item -ItemType Directory -Force "$HOME\.config" | Out-Null
Copy-Item .env.example "$HOME\.config\ikea-okazje.env"
notepad "$HOME\.config\ikea-okazje.env"
```

The configuration file is in the same place as on Linux, only relative to
the profile directory: `C:\Users\YOUR_USER\.config\ikea-okazje.env`.
State files (`.ikea_okazje_*.json`) also go to `C:\Users\YOUR_USER`.
`chmod 600` does not exist on Windows and the script does not check it: by
default the profile directory is accessible only to you and to
administrators. Leave `RUN_MODE=cron` (the default) in `.env`.
Notepad may save the file as UTF-8 with a BOM; the script handles that.

`windows\ikea-okazje.cmd` runs the script with the Python from `.venv` in
the repo (without `.venv`, through `py -3`) and appends all output to
`C:\Users\YOUR_USER\ikea_okazje.log`, because Task Scheduler does not save
program output. You can set a different interpreter or log file with the
`IKEA_OKAZJE_PYTHON` and `IKEA_OKAZJE_LOG` variables (described at the top
of the `.cmd` file). First test:

```powershell
.\windows\ikea-okazje.cmd
Get-Content $HOME\ikea_okazje.log -Tail 20
```

Registering a task that runs every 30 minutes (in PowerShell, from the repo
directory):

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
    -Description "ikea-circular-watch: checking IKEA second-hand offers (RUN_MODE=cron)"
```

What the settings do:

- `-MultipleInstances IgnoreNew` replaces `flock -n`: while the previous
  run is still going, the new one is skipped, so two copies never run at
  once.
- `-StartWhenAvailable` - a run missed because the computer was asleep or
  off starts right after it is turned on.
- `-RunOnlyIfNetworkAvailable` - without a network the task does not
  start, instead of failing and counting towards the monitor failure alert.
- `-ExecutionTimeLimit 25 min` - one pass usually takes a few seconds, with
  retries and timeouts on IKEA's side up to about 80 s per store. After the
  limit Windows kills the process; state files are written atomically, so
  they stay valid.

A task registered this way runs only while you are logged in (also with the
screen locked) and briefly shows a console window every 30 minutes. To make
it run without logging in and without a window, register it in PowerShell
run as administrator, with an extra parameter (Windows then does not store
the password, and the task has internet access, only not to network
shares):

```powershell
    -Principal (New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType S4U)
```

Managing the task:

```powershell
Start-ScheduledTask -TaskName "IKEA Okazje"      # run now
Get-ScheduledTaskInfo -TaskName "IKEA Okazje"    # LastTaskResult = exit code
Unregister-ScheduledTask -TaskName "IKEA Okazje" # delete the task
```

Run the script by hand with `Start-ScheduledTask`, not with
`ikea-okazje.cmd` or `python ikea_okazje.py`: only then does `IgnoreNew`
apply, so a manual run does not overlap with a scheduled one.
`LastTaskResult` is the exit code of the script: `0` - OK, `1`-`3` - an
error while checking, sending or with a state file (details in the log),
`78` (`0x4E` in the GUI) - a configuration error in `.env`. `267009`
(`0x41301`) means that the task is running right now.

The same in the GUI (`taskschd.msc`): "Create Task...", "Triggers" tab -
"One time", "Repeat task every: 30 minutes" for a duration of
"Indefinitely"; "Actions" - program `cmd.exe`, arguments
`/c "C:\Users\YOUR_USER\ikea-circular-watch\windows\ikea-okazje.cmd"`;
"Conditions" - "Start only if the following network connection is
available", uncheck "Start the task only if the computer is on AC power";
"Settings" - "Run task as soon as possible after a scheduled start is
missed", "Stop the task if it runs longer than" (e.g. 1 hour) and "If the
task is already running, then the following rule applies: Do not start a
new instance".

Updating: `git pull`, then
`.venv\Scripts\python.exe -m pip install -U -r requirements.txt`.

`RUN_MODE=daemon` also works on Windows (a task with an "At log on" trigger
and no time limit, `-ExecutionTimeLimit (New-TimeSpan)`), but I do not
recommend it: "End" in Task Scheduler kills the process immediately instead
of stopping it gracefully like `SIGTERM` under systemd, so a notification
sent just before that may arrive a second time, and Task Scheduler has no
equivalent of `Restart=on-failure` with `RestartPreventExitStatus`.

### WSL

WSL stops the distribution shortly after the last terminal is closed, and
neither cron nor a systemd service inside keeps it alive. That is why the
script in WSL is started by Windows Task Scheduler: `wsl.exe` starts the
distribution for one pass (`RUN_MODE=cron`), and WSL stops it on its own
afterwards. In WSL do **not** add a cron entry or a systemd service.

In a WSL terminal (e.g. Ubuntu) install the script as on Linux, in the WSL
home directory, not on the Windows drive (`/mnt/c/...`: file access there is
slower, and `chmod` and the executable bit depend on the mount options):

```
sudo apt install python3-venv git
cd ~
git clone https://github.com/pawelstecki/ikea-circular-watch.git
cd ikea-circular-watch
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
mkdir -p ~/.config
cp .env.example ~/.config/ikea-okazje.env
chmod 600 ~/.config/ikea-okazje.env
nano ~/.config/ikea-okazje.env
```

`.venv` gets around the `pip install` block in the system Python of newer
Ubuntu/Debian (PEP 668). `windows/ikea-okazje-wsl.sh` uses it automatically
(without `.venv`, `/usr/bin/python3`), takes the same lock
`flock -n ~/.ikea_okazje.lock` as cron and systemd, and appends the output
to `~/ikea_okazje.log`. You can change the paths with the
`IKEA_OKAZJE_PYTHON`, `IKEA_OKAZJE_LOCK` and `IKEA_OKAZJE_LOG` variables.
Test in WSL:

```
~/ikea-circular-watch/windows/ikea-okazje-wsl.sh
tail -n 20 ~/ikea_okazje.log
```

The `.sh` script goes through `flock`, so a manual run in WSL does not
overlap with a scheduled one.

Registering the task is done in PowerShell on the Windows side. You can
find the distribution name with `wsl -l -v`, and the WSL home directory
path with `echo $HOME` in WSL:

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
    -Description "ikea-circular-watch in WSL: checking IKEA second-hand offers (RUN_MODE=cron)"
```

The settings mean the same as in the native variant. Leave the WSL task
with the default "Run only when user is logged on" (no `S4U`): WSL runs per
user and often does not start from tasks that run without a logged-in user
(e.g. [microsoft/WSL#9271](https://github.com/microsoft/WSL/issues/9271)).
A locked screen does not matter, logging out does. Every 30 minutes a
`wsl.exe` window briefly appears.

`LastTaskResult` (`Get-ScheduledTaskInfo`) is the exit code of the script
from WSL, as in the native variant; `1` without a log entry usually means
that the `flock` lock was taken (another copy is running). When `wsl.exe`
does not start, the code is large (e.g. `0xFFFFFFFF`); in that case run
`wsl -d Ubuntu --exec /bin/true` in PowerShell to see the message.

A systemd service in WSL (`RUN_MODE=daemon`, section "systemd
(RUN_MODE=daemon)") is also possible after enabling systemd in
`/etc/wsl.conf`, but it requires keeping WSL alive (idle settings in
`.wslconfig` or a permanently open `wsl.exe` session) and stops together
with WSL. The Task Scheduler variant has fewer such pitfalls.

## Search and notifications

The first run does not send a notification: it saves the current state as
"already known". Set `ALERT_EXISTING_ON_FIRST_RUN=true` if you want an alert
right away.

Keywords are searched for in the product name and description, ignoring
letter case and Polish diacritics (`łóżko` = `LOZKO`). By default a
fragment of text is enough: `hem` also matches `HEMNES`. With
`MATCH_WHOLE_WORDS=true` the word must stand on its own - there must be no
letter or digit right before or right after it: `hem` then matches
"HEM komoda" or "seria hem, biała", but not "HEMNES". Multi-word keywords
(e.g. `szafka nocna`) are searched for as a whole phrase, with boundaries
only at its start and end. The setting applies only to keywords:
`KEYWORDS_EXCLUDE` still works on fragments (e.g. `front` also excludes
"frontowy"), and article numbers are compared as before.
`/status` shows the active mode.

`KEYWORDS_EXCLUDE` filters out only keyword matches. A product matched by
article number (`SEARCH_ARTICLE_NUMBERS`, `/number`) gets a notification
even when its title or description contains an excluded word, because you
enter the number on purpose. The `MIN_DISCOUNT_PERCENT` and `MAX_PRICE`
filters apply in both cases.

**Price limit for one keyword.** Add `<=price` to a keyword, e.g.
`SEARCH_TERMS=kallax,sofa<=1500` or `/add sofa<=1500`. A product found by
that keyword uses its own limit instead of `MAX_PRICE`, so you can look for
a cheap KALLAX (`MAX_PRICE=150`) and a sofa up to 1500 at the same time.
With a currency (`/add sofa<=80 EUR`) the limit applies only to offers in
that currency; other currencies use `MAX_PRICE_<CURRENCY>`/`MAX_PRICE`.
When a product matches several keywords, the most permissive limit wins (a
keyword without its own limit counts as `MAX_PRICE`). A product found by
article number uses `MAX_PRICE`. `/add sofa<=1200` for a keyword that is
already on the list changes its limit, `/add sofa` removes the limit and
`/remove sofa` removes the keyword. In `.env` write decimals with a dot
(`lampa<=49.90`), because the comma separates keywords; in Telegram both
work. `MIN_DISCOUNT_PERCENT` applies as before.

**Filters from Telegram.** `/maxprice 300` sets `MAX_PRICE`, `/maxprice EUR
80` (or `/maxprice 80 EUR`) sets `MAX_PRICE_EUR`, and `/mindiscount 30` sets
`MIN_DISCOUNT_PERCENT`. `off` disables a filter (`/maxprice off`,
`/maxprice EUR off` - EUR offers then use the general limit,
`/mindiscount off`). `reset` goes back to the values from `.env`
(`/maxprice reset`, `/maxprice EUR reset`, `/mindiscount reset`). Without an
argument the command shows the current values. The change applies from the
next check and is saved in `~/.ikea_okazje_dynamic.json` (key
`"filter_overrides"`), so it survives a restart. A filter that was not
changed from Telegram still follows `.env`; `/status` notes when filters
were changed from Telegram.

Each offer notification contains the price, discount, product condition,
article number, offer number and reservation link (if the offer has a
number and the script knows the store slug; otherwise you get the offer
number to look up by hand instead of a link).

In Telegram the link preview under the message shows a product photo (of
the first product in the message) if the IKEA API gives its `https://`
address; without a photo Telegram shows the normal preview of the first
link. Replies to commands and messages about the monitor state (access,
failure) are sent without a preview.

When IKEA lists several items of the same product (identical name, store,
price, condition), the notification contains one shared description and a
list of separate reservation links, one for each item. If the total text of
a Telegram notification exceeds the API limit, the alert is automatically
split into several messages, so no item is left out. The following messages
of such a series are sent 1 s apart (Telegram's limit), also while the
service is stopping. If Telegram still answers HTTP 429 (too many
messages), the script waits for the time Telegram gives and retries the
message once. If Telegram asks to wait longer than 60 s, sending fails
right away, and the offers go out in the next cycle.
E-mail messages use the same grouping.

### Telegram commands

```
/add <keyword>[<=price]   /dodaj       - add a keyword, optionally with its own price limit
/remove <keyword>         /usun        - remove a keyword
/number <no>              /numer       - add an article number (dots/spaces are ignored)
/removenumber <no>        /usunnumer   - remove an article number
/stores [country] [city]  /sklepy      - show active and available stores (e.g. /stores de)
/addstore <ID>            /dodajsklep  - add a store to monitoring (from another country: de:324)
/removestore <ID>         /usunsklep   - remove a store from monitoring
/maxprice [CUR] <price>   /maxcena     - price limit; off, reset (see "Search and notifications")
/mindiscount <percent>    /minrabat    - minimum discount; off, reset
/status                   /status      - stores/keywords/numbers/filters and check status
/offers                   /oferty      - matches from the last check
/check                    /sprawdz     - check offers now (at most every 5 min)
/help                     /pomoc       - list of commands
```

The English and Polish command names work the same, regardless of
`UI_LANGUAGE`. `UI_LANGUAGE` sets the language of the replies and which
names `/help` lists.

Besides stores, keywords and filters, `/status` shows the time of the last
successful check, the number of matches from the last check, an active
backoff after 403/429 (until when and after which HTTP code) and an active
monitor failure alert together with the last error.

`/offers` shows all matches saved at the last offer check (including those
you have already been notified about), grouped as in notifications: name,
store, price and discount, number of items and "Reserve" links (or the
offer number when there is no link). The list reflects the keywords and
numbers at the time of that check: after `/add` or `/remove` it changes only
after the next one. If some store did not respond then, the reply says so.
Everything fits in one message: products that do not fit are only counted
("... and N more products"), and a product with many items shows at most
10 links.

`/check` (or `/sprawdz`) checks offers right away, without waiting for the
next cycle. The bot replies right away, and after the check it sends one
short message with the result (the number of matches and new offers, or an
error); notifications about new offers are sent separately, as usual. To
avoid increasing traffic to IKEA:

- during the backoff after 403/429 the command starts nothing and only says
  until when the backoff lasts;
- at least 5 minutes must pass since the start of the previous check
  (regular or on demand) (`MIN_CHECK_INTERVAL_SECONDS` in the code);
  otherwise the bot says from when it will be possible; the start time of
  every check is saved in `~/.ikea_okazje_dynamic.json`, so the limit also
  works between runs from cron;
- another `/check` sent before the first one has run does not schedule a
  second check.

In `daemon` mode the check starts right after the command is received, and
the next regular check is scheduled from that moment (every
`CHECK_INTERVAL_SECONDS`). In `cron` mode the command takes effect at the
next run of the script; the check would happen then anyway, `/check` only
adds the message with the result.

The bot responds only to messages from the `TELEGRAM_CHAT_ID` chat in
`.env`; other chats are ignored. If `TELEGRAM_CHAT_ID` is a group chat, any
group member can use the commands (including `/check` and list changes).
A command with the bot name (e.g. `/status@MyBot`, which is how Telegram
sends it in groups) works only when it is the name of this bot (case does
not matter); commands for other bots are ignored. The script fetches the
bot name from Telegram (`getMe`) on the first such command; if that fails,
the command is skipped with a log entry - send it again.
Editing a command sent earlier does not run it again - send it as a new
message.

## State on disk

- `~/.ikea_okazje_dynamic.json` - active stores, keywords and article
  numbers (the source of truth after the first run, see above), plus the
  state of the backoff, the access alert and the monitor failure alert
  (described below), filters changed from Telegram (`"filter_overrides"`)
  and the start time of the last check
  (`"last_check_started_at"`, the limit for `/check`).
- `~/.ikea_okazje_seen_offers.json` - offer delivery state per channel:
  `seen` (offers delivered by all enabled channels, not reported again) and
  `pending` (`{uuid: [channels that have already delivered it]}`). When one
  channel fails (e.g. SMTP with an expired certificate), the working
  channel gets the offer only once, and later cycles retry sending only to
  the missing channel. An offer moves to `seen` when all currently enabled
  channels have delivered it, so turning off the failing channel ends the
  retries. A channel counts as successful only after the whole series of
  messages has been sent; after an error in the middle of a Telegram
  series, the whole series is sent again, so its beginning may arrive a
  second time (no exactly-once guarantee). A file from an older version,
  without `pending`, works unchanged.
- `~/.ikea_okazje_telegram_offset.json` - offset of the last processed
  Telegram message.
- `~/.ikea_okazje_last_matches.json` - matches from the last check (for
  `/offers` and `/status`) and the list of stores that could not be fetched
  then. Overwritten after every check in which at least one store was
  fetched. You can safely delete it; a write error only goes to the log and
  does not affect notifications or the monitor failure alert.
- `~/.ikea_okazje_stores.json` - store lists of other countries fetched
  from ikea.com (see "Stores in other countries"). You can safely delete
  it; it will be fetched again on the next stores command.
- `~/.ikea_okazje_store_slugs.json` - store addresses for reservation links
  learned from the API (see "Stores in other countries"). You can safely
  delete it; the script will learn them again.
- `~/.ikea_okazje_last_raw.json` - the raw first page of the API response
  from the most recently fetched store, for diagnosis (see
  "Troubleshooting"). You can safely delete it.

Changing `STORE_IDS`/`SEARCH_TERMS`/`SEARCH_ARTICLE_NUMBERS` in `.env` **has
no effect** if `~/.ikea_okazje_dynamic.json` already exists. Edit the lists
through Telegram (safer) or make a copy and edit the file directly.
Deleting the file seeds it again from `.env`, but also resets the state of
the backoff, the access alert and the monitor failure alert, and
`last_check_started_at` - see "Configuration" above.

## Behaviour on HTTP 403/429

All stores are queried through **one shared** IKEA API endpoint, so a block
(403, Akamai) or a rate limit (429) affects the whole process, not a single
store, and the backoff is calculated **globally**, not per store. The
backoff applies in both modes: `daemon` schedules the next cycle according
to it, and in `cron` mode every run before the saved deadline only handles
Telegram commands, logs until when the backoff lasts, and exits with code 0
without a request to IKEA. With the current default settings the local
interval between attempts after a block is at least 45 minutes
(`CHECK_INTERVAL_SECONDS`) and **does not grow** after consecutive blocks:
the maximum interval (cap) is the same value as the first backoff step.
One-sided jitter (upwards only) and a `Retry-After` header from the server
(if valid) can make this time longer; the larger of these values wins.
The backoff counter resets after every cycle without a 403/429 error, even
if another fetch error happened in that cycle (e.g. a timeout or HTTP 5xx
for one of the stores): only the absence of a block/rate limit counts.
The access restored notification (see below) follows a different rule and
still requires a fully successful cycle, with no errors at all. The
computed time of the next attempt is saved on disk and survives a restart
of the process or the service: after a restart the script waits until the
same deadline instead of starting over. A corrupted value in the
`"blocking_backoff"` key of `~/.ikea_okazje_dynamic.json` (e.g. text or
`NaN` instead of a number) is treated as a missing value: the script keeps
running instead of exiting with an error.

Separately from the backoff, the script sends a **loss of access**
notification only after two consecutive, fully failed cycles in a row (all
stores, only 403/429); a single, temporary block sends nothing. If the next
cycle after the first such failure succeeds, no notification is sent. If
the loss of access alert has already gone out, on the first later fully
successful cycle the script tries to send one access restored notification.

## Monitor failure alert

Independently of the 403/429 alert, the script checks whether it works
correctly at all. A cycle is **failed** when any store returns an error
other than a full 403/429 block (e.g. HTTP 404 or 5xx, a timeout, a changed
API response format - also when the other stores responded), when the file
`~/.ikea_okazje_seen_offers.json` cannot be read or written, or when an
unexpected exception happens in the cycle (the daemon logs it and keeps
running). A cycle in which all stores got only 403/429 counts neither as
successful nor as failed; it has its own alert described above. While the
loss of access alert is waiting for confirmation or is active, the failure
alert is not sent (the counter and the last error are still saved), so a
403/429 block that alternates between partial and full gives one alert and
one recovery notification. An error sending an offer notification does not
make the cycle fail (such an alert would not get through anyway; the error
is in the log).

After `HEALTH_ALERT_AFTER_CYCLES` (3 by default) failed cycles in a row the
script sends **one** alert "IKEA Okazje: monitor is not working correctly"
through the same channels as offers: the number of failed cycles, the time
of the last successful check, the last error and a hint where to find the
logs. Further failed cycles send nothing. The first fully successful cycle
sends one notification that the monitor is working again. If sending fails
on all channels, the script retries in the next such cycle.
`HEALTH_ALERT_AFTER_CYCLES=0` turns these notifications off (the counter and
the last error are still saved). The state is kept in the `"health"` key of
`~/.ikea_okazje_dynamic.json`, so a restart neither resets the counter nor
repeats the alert.

## Troubleshooting

**You got the alert "monitor is not working correctly".** Look at the last
error in the alert text and at the full logs: `journalctl -u ikea-okazje`
(systemd) or the cron log file (e.g. `~/ikea_okazje.log`). The most common
causes are described below. The last error and the counter are also in the
`"health"` key of `~/.ikea_okazje_dynamic.json`.

**`Unexpected API response format`.** IKEA changed the response format
(e.g. field names). The script deliberately treats this as an error instead
of silently finding no offers. The raw response of the first page is in
`~/.ikea_okazje_last_raw.json`; the script needs an update.

**`State file read error`.** The file `~/.ikea_okazje_seen_offers.json` is
corrupted. Fix it or delete it; after deleting it, the next cycle saves the
current offers as known without sending notifications (as on the first
run, unless `ALERT_EXISTING_ON_FIRST_RUN=true`).

**`reached the MAX_PAGES=20 page limit`.** The store has more pages of
offers than the `MAX_PAGES` limit in the code; results from further pages
are skipped.

**`Configuration error` (exit code 78).** The script did not start because
of an error in `~/.config/ikea-okazje.env`; the message gives the field or
the line number. With cron you see it in the log or in the mail from cron,
under systemd in `journalctl -u ikea-okazje` (the service is then in the
`failed` state). After fixing it, run `sudo systemctl restart ikea-okazje`.

**The systemd service exits immediately with status 0.** Check
`RUN_MODE=daemon` in `~/.config/ikea-okazje.env` - see "systemd
(RUN_MODE=daemon)".

**Duplicate replies in Telegram.** Cron, systemd and/or a manual run are
running at the same time. Pick one mechanism and check that all of them use
the same `flock` lock file.

**403/429.** Update `curl_cffi` (`python3 -m pip install -U curl_cffi`),
because the `chrome` alias picks the newest profile available in the
installed version. Otherwise this is intended behaviour (see "Behaviour on
HTTP 403/429" above): the script does not try to get around it, it only
waits out the backoff/`Retry-After`.

**`Size must be less than or equal to 64`.** `PAGE_SIZE` is already `64`;
this is an API error unrelated to this setting.

**Telegram does not send / no `chat_id`.** Message the bot first: Telegram
requires a human to start the conversation. The error in the log contains
the HTTP code and Telegram's description (e.g.
`Telegram API (sendMessage) returned HTTP 400: Bad Request: chat not found`),
without the bot token.

**`Telegram API (getUpdates) returned HTTP 409`.** Telegram delivers
commands to only one consumer. Usually a second copy of the script is
running with the same bot (cron and systemd at once, a manual run without
`flock`, another server) or the bot has a webhook set; remove it by opening
`https://api.telegram.org/bot<TOKEN>/deleteWebhook`.

**Telegram commands do not work.** Check that you are writing from the
account with the `chat_id` from `.env`. In `cron` mode the command takes
effect at the next run of the script. A command with `@name` works only
with the name of this bot; when the log shows
`could not determine the bot username (getMe)`, send it again or without
the `@name`.

**No reservation link.** The store is not in `KNOWN_STORES`: add it in
`STORE_URL_SLUGS` or check `/stores` in Telegram. For stores outside the
built-in list the link appears after the first cycle in which the store has
offers - see "Stores in other countries". The log entry
`Failed to learn the address of store` means that the script will try again
in the next cycle.

**`Could not fetch the IKEA store list`.** The country's store list from
ikea.com is unavailable (a block, an address change, a country without this
list). The log then shows `Failed to fetch the store list`. You can still
add the store by number (`/addstore de:324`); you find the number on the
IKEA website of that country.

## Tests

```
python3 -m unittest tests/test_ikea_okazje.py
```

Standard `unittest`, no network, no user `.env` (the tests isolate `HOME`
in their own temporary directory). GitHub Actions
(`.github/workflows/tests.yml`) runs them on every push and pull request on
Python 3.10, 3.12 and 3.13.
