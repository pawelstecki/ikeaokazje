# ikea-circular-watch

**English** | [Polski](README.pl.md)

The script checks the IKEA Circular hub (the second-hand section, called
"Okazje na okrągło" in Poland) in the IKEA stores you choose and sends you a notification by e-mail or on
Telegram when a product you are looking for shows up. It works with
stores in Poland and in other countries, also with several countries at
once. Through Telegram you can change the list of wanted products and
stores without editing any files.

It is a private tool for personal use. It uses an unofficial IKEA API,
which may change without notice.

Details, all settings, Windows and troubleshooting:
[docs/advanced.md](docs/advanced.md).

## Quick start (Linux)

You need Python 3.10 or newer.

**1. Get the script and install the dependency:**

```
git clone https://github.com/pawelstecki/ikea-circular-watch.git
cd ikea-circular-watch
python3 -m pip install -r requirements.txt
```

**2. Create the settings file:**

```
mkdir -p ~/.config
cp .env.example ~/.config/ikea-okazje.env
chmod 600 ~/.config/ikea-okazje.env
nano ~/.config/ikea-okazje.env
```

**3. Fill in the minimum**, e.g. Telegram only (how to create a bot:
see below):

```
SMTP_MODE=disabled
TELEGRAM_BOT_TOKEN=123456789:YOUR-TOKEN-FROM-BOTFATHER
TELEGRAM_CHAT_ID=987654321
STORE_IDS=294
SEARCH_TERMS=kallax,billy
```

- `STORE_IDS` are store numbers, e.g. `294` (Wrocław, Poland). The
  `/stores` command shows the stores with their numbers (`/stores de`
  for Germany and so on). Polish stores are also listed in `.env.example`.
- `SEARCH_TERMS` are words from the product name or description,
  separated by commas.
- Instead of Telegram you can use e-mail (e.g. Gmail) - instructions are
  in the comments in `.env.example`.

**4. Run it once by hand:**

```
python3 ikea_okazje.py
```

The first run saves the offers that are already there and sends no
notifications. Later runs notify you only about new offers.

**5. Set up an automatic check every 30 minutes** (`crontab -e`, adjust
the paths to yours):

```
*/30 * * * * /usr/bin/flock -n /home/YOUR_USER/.ikea_okazje.lock /usr/bin/python3 /home/YOUR_USER/ikea-circular-watch/ikea_okazje.py >> /home/YOUR_USER/ikea_okazje.log 2>&1
```

Done. Prefer a systemd service, where the bot replies right away, or use
Windows? See [Running](docs/advanced.md#running-cron-or-systemd-never-both)
and [Windows](docs/advanced.md#windows-task-scheduler-or-wsl).

## Setting up a Telegram bot

1. In Telegram, write to `@BotFather` and send `/newbot`.
2. Give it a name and a username ending in `bot` - you get a token
   (`TELEGRAM_BOT_TOKEN`).
3. Send anything to your bot (you have to start the conversation).
4. Open `https://api.telegram.org/bot<TOKEN>/getUpdates` and find
   `"chat":{"id": ...}` - that is `TELEGRAM_CHAT_ID`. An empty
   `result: []` means you have not written to the bot yet.

## Telegram commands

```
/add <keyword>        - add a keyword; with its own price limit: /add sofa<=1500
/remove <keyword>     - remove a keyword
/number <no>          - add an article number
/removenumber <no>    - remove an article number
/stores [country]     - show stores, e.g. /stores or /stores de
/addstore <ID>        - add a store, e.g. /addstore 1224 or de:324
/removestore <ID>     - remove a store
/maxprice <price>     - price limit, e.g. /maxprice 300 or /maxprice EUR 80
/mindiscount <%>      - minimum discount, e.g. /mindiscount 30
/status               - what is monitored and when the last check was
/offers               - matches from the last check
/check                - check offers now
/help                 - list of commands
```

Bot replies and notifications are in English by default. Set
`UI_LANGUAGE=pl` in the settings file for Polish. The Polish command
names (`/dodaj`, `/sklepy`, `/sprawdz` and so on) work too, whatever the
language ([full list](docs/advanced.md#telegram-commands)).

After the first run you change the lists of words and stores with
commands. `STORE_IDS` and `SEARCH_TERMS` in the settings file are used
only on the first start.

## Stores in other countries

Add a store from another country as `country:number`, e.g. Wrocław and
one store in Germany:

```
STORE_IDS=294,de:324
```

You can find the store number in Telegram: `/stores de` shows the
stores in Germany with their numbers (`/stores de berlin` only the ones
in Berlin), and `/addstore de:324` adds the one you pick.
It works in Germany (`de`), Czechia (`cz`), Slovakia (`sk`), Austria
(`at`), Sweden (`se`) and more than 20 other countries where IKEA sells
Circular hub items online
([list of countries](docs/advanced.md#countries-with-online-offers)).

Reservation links work abroad too, with no extra settings.

Live outside Poland? Add `COUNTRY=de` (or your country code), then the
store number alone is enough. Price limit in another currency and other
details: [Stores in other countries](docs/advanced.md#stores-in-other-countries).

## Common settings

All of them are optional. The full list with descriptions is in
`.env.example` and in [Configuration](docs/advanced.md#configuration).

| Setting | What it does |
|---|---|
| `SEARCH_ARTICLE_NUMBERS=90557419` | searches by article number |
| `MAX_PRICE=300` | skips more expensive offers (from Telegram: `/maxprice 300`) |
| `SEARCH_TERMS=kallax,sofa<=1500` | own price limit for one keyword |
| `MIN_DISCOUNT_PERCENT=30` | skips offers with a smaller discount (from Telegram: `/mindiscount 30`) |
| `KEYWORDS_EXCLUDE=leg,front` | skips products with these words |
| `MATCH_WHOLE_WORDS=true` | `hem` then does not match `HEMNES` |
| `CHECK_HOURS=8-22` | checks only during these hours |

## Something not working?

- The script stops with `Configuration error: ...` (exit code 78) - the
  message names the field or the line number in the settings file that
  needs fixing.
- The bot does not reply - check that you write from the
  `TELEGRAM_CHAT_ID` chat. With cron, the command takes effect on the
  next run of the script.
- Everything else: [Troubleshooting](docs/advanced.md#troubleshooting).

Updating: `git pull`. The settings file lives outside the repository and
will not be overwritten. What changed between versions:
[Upgrading](docs/advanced.md#upgrading-from-an-earlier-version).

## Unofficial API and license

The IKEA API used here is not publicly documented and may change or
disappear without notice.

Apache License 2.0, © Paweł Stecki - full text in [LICENSE](LICENSE).
You may copy, modify and redistribute it (also commercially); keep the
copyright notice (LICENSE, and NOTICE when redistributing) and mark the
files you changed when you publish a fork.
