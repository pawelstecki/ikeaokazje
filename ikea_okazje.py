#!/usr/bin/env python3
"""
ikea_okazje.py

Checks the IKEA "Okazje na okraglo" section (second-hand / buy-from-ikea) in
selected IKEA stores and sends a notification (e-mail and/or Telegram)
when a wanted product shows up.

Telegram commands (only from the TELEGRAM_CHAT_ID chat); the Polish
aliases in parentheses work regardless of UI_LANGUAGE:
    /add <keyword>[<=price] (/dodaj) - add a keyword, optionally with its own
                                       price limit (e.g. /add sofa<=1500)
    /remove <keyword> (/usun)        - remove a keyword
    /number <no> (/numer)            - add an article number
    /removenumber <no> (/usunnumer)  - remove an article number
    /stores [country] (/sklepy)      - show active and available stores
                                       (e.g. /stores de)
    /addstore <ID> (/dodajsklep)     - add a store to monitoring
                                       (other country: de:324)
    /removestore <ID> (/usunsklep)   - remove a store from monitoring
    /maxprice [CUR] <price|off|reset> (/maxcena)
                                     - price limit, e.g. /maxprice EUR 80
    /mindiscount <percent|off|reset> (/minrabat)
                                     - minimum discount
    /status                          - show monitored keywords/numbers/stores
                                       and check state (last check, backoff,
                                       alert)
    /offers (/oferty)                - matches from the last check
    /check (/sprawdz)                - check offers now (not during backoff and
                                       not more often than every
                                       MIN_CHECK_INTERVAL_SECONDS)
    /help (/pomoc)                   - list of commands

UI language (UI_LANGUAGE in .env): "en" (default) or "pl". It selects the
language of bot replies, notifications and configuration error messages;
logs are always in English.

Run modes (RUN_MODE):
    "cron"   (default) - a single pass, then exit; during backoff after
               403/429 the pass ends without a request to IKEA.
    "daemon" - background loop (e.g. systemd): Telegram via long polling
               (TELEGRAM_LONG_POLL_SECONDS; 0 = every
               TELEGRAM_POLL_INTERVAL_SECONDS), offers every
               CHECK_INTERVAL_SECONDS; graceful shutdown on SIGTERM/SIGINT.
    In both modes CHECK_HOURS (e.g. 8-22, local time) limits regular
    offer checks to those hours; /check also works outside the window.

User configuration lives in ~/.config/ikea-okazje.env (see
.env.example), not in the code - updating the script will not overwrite it.

Importing the module has no side effects (it does not read .env or touch
state files); the application is started by initialize_runtime(), called from main().

Requirements: pip install curl_cffi
"""

from __future__ import annotations

import json
import math
import os
import random
import re
import signal
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import smtplib
import ssl
import sys
import time
import traceback
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from email.message import EmailMessage
from email.utils import parsedate_to_datetime

from curl_cffi import requests

# ---------------- TECHNICAL CONFIGURATION (do not change this via .env) ----------------
API_URL = "https://web-api.ikea.com/circular/circular-asis/offers/grouped/search"

PAGE_SIZE = "64"   # the API limits the max page size to 64
MAX_PAGES = 20      # safeguard against endless pagination

MAX_RETRIES = 3
RETRY_BASE_DELAY = 2.0
# Within a single request we retry only transient 5xx. 403/429 means a
# block/rate limit: no in-place retry, straight to BlockedByServerError
# and the global backoff.
RETRYABLE_STATUS_CODES = {500, 502, 503, 504}
BLOCKING_STATUS_CODES = {403, 429}
STORE_JITTER_RANGE = (1.0, 3.0)

# Default offer check interval (45 min) - infrequent, private
# checking. CHECK_INTERVAL_SECONDS from .env takes precedence.
DEFAULT_CHECK_INTERVAL_SECONDS = 2700
# Lower bound for CHECK_INTERVAL_SECONDS; a smaller value from .env is
# raised with a warning (frequent polling of a private API).
MIN_CHECK_INTERVAL_SECONDS = 300
DEFAULT_TELEGRAM_POLL_INTERVAL_SECONDS = 15
# getUpdates long polling in daemon mode (TELEGRAM_LONG_POLL_SECONDS from
# .env; 0 = short polling every TELEGRAM_POLL_INTERVAL_SECONDS). Max 50:
# together with REQUEST_TIMEOUT that gives 65 s per request, below the
# systemd default TimeoutStopSec=90s.
DEFAULT_TELEGRAM_LONG_POLL_SECONDS = 25
MAX_TELEGRAM_LONG_POLL_SECONDS = 50
# Minimum gap between long polling requests - avoids a loop without
# waiting when Telegram responds immediately.
TELEGRAM_LONG_POLL_MIN_INTERVAL_SECONDS = 1.0

# After this many consecutive failed cycles a monitor failure alert is sent
# (HEALTH_ALERT_AFTER_CYCLES from .env takes precedence; 0 disables the alert).
DEFAULT_HEALTH_ALERT_AFTER_CYCLES = 3
# Limit for the error description in the state and in the alert.
HEALTH_LAST_ERROR_MAX_CHARS = 300

# Symmetric jitter (+/- %) of the check interval - breaks up a rigid rhythm.
CHECK_INTERVAL_JITTER_PERCENT = 25

# Exponential backoff after a cycle with 403/429. It is GLOBAL, not per store:
# all stores go through one endpoint, so a block affects the whole
# client. The state is persistent (DYNAMIC_STATE_FILE, "blocking_backoff"), so
# a restart does not reset the schedule.
# - first step = max(CHECK_INTERVAL_SECONDS, BACKOFF_BASE_SECONDS), so that
#   backoff never increases traffic compared to the normal interval;
# - cap = max(first step, BACKOFF_CAP_SECONDS);
# - backoff jitter only upwards - it does not shorten max(backoff, Retry-After).
BACKOFF_BASE_SECONDS = 60.0
BACKOFF_CAP_SECONDS = 1800.0
BACKOFF_JITTER_PERCENT = 20

# "chrome" is a curl_cffi alias for the NEWEST Chrome profile in the installed
# library version (works since 0.7.0). The library then sets the
# user-agent and sec-ch-ua* to match the TLS fingerprint itself, so we do not
# set them by hand - a manual set would drift from the fingerprint after an update.
IMPERSONATE_TARGET = "chrome"

# Headers of the XHR request to the API, overriding the browser's default
# navigation headers. Deliberately without user-agent and sec-ch-ua* (see above).
REQUEST_HEADERS = {
    "accept": "application/json, text/plain, */*",
    "accept-language": "pl-PL,pl;q=0.8",
    "origin": "https://www.ikea.com",
    "priority": "u=1, i",
    "referer": "https://www.ikea.com/",
    "sec-fetch-dest": "empty",
    "sec-fetch-mode": "cors",
    "sec-fetch-site": "same-site",
    "sec-gpc": "1",
}


# Persistent state of the global backoff after 403/429 ("blocking_backoff" key).
# next_allowed_check_at is wall-clock time (time.time()), because it must survive
# a process restart; the daemon loop counts time with a monotonic clock.
@dataclass
class BackoffState:
    failure_count: int = 0
    last_status_code: "int | None" = None
    next_allowed_check_at: "float | None" = None
    retry_after_seconds: "float | None" = None

    def to_dict(self) -> dict:
        return {
            "failure_count": self.failure_count,
            "last_status_code": self.last_status_code,
            "next_allowed_check_at": self.next_allowed_check_at,
            "retry_after_seconds": self.retry_after_seconds,
        }

    @classmethod
    def from_dict(cls, data) -> "BackoffState":
        """Restores the state from JSON; tolerant of missing or invalid fields.
        A corrupted value (text, NaN, inf) must not crash the daemon or the
        backoff check in cron - it becomes None (no value)."""
        if not isinstance(data, dict):
            return cls()
        try:
            failure_count = int(data.get("failure_count") or 0)
        except (TypeError, ValueError, OverflowError):
            failure_count = 0
        status_code = _finite_float_or_none(data.get("last_status_code"))
        return cls(
            failure_count=max(0, failure_count),
            last_status_code=int(status_code) if status_code is not None else None,
            next_allowed_check_at=_finite_float_or_none(data.get("next_allowed_check_at")),
            retry_after_seconds=_finite_float_or_none(data.get("retry_after_seconds")),
        )


def _finite_float_or_none(value) -> "float | None":
    """A finite number from JSON as float; bool, text, NaN and inf -> None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


STATE_FILE = os.path.expanduser("~/.ikea_okazje_seen_offers.json")
RAW_DUMP_FILE = os.path.expanduser("~/.ikea_okazje_last_raw.json")
CONFIG_FILE = os.path.expanduser("~/.config/ikea-okazje.env")
DYNAMIC_STATE_FILE = os.path.expanduser("~/.ikea_okazje_dynamic.json")
TELEGRAM_OFFSET_FILE = os.path.expanduser("~/.ikea_okazje_telegram_offset.json")
# Matches from the last check (for /offers and /status).
LAST_MATCHES_FILE = os.path.expanduser("~/.ikea_okazje_last_matches.json")
# Store lists fetched from ikea.com (for /stores <country> and /addstore).
STORE_CATALOG_FILE = os.path.expanduser("~/.ikea_okazje_stores.json")
# Store slugs for reservation links, learned from the API (see OFFERS_PUBLIC_URL).
STORE_SLUGS_FILE = os.path.expanduser("~/.ikea_okazje_store_slugs.json")

SMTP_TIMEOUT = 30
REQUEST_TIMEOUT = 15

# IKEA stores in Poland: storeId -> name + slug of the "Okazje na Okraglo" page.
# Used by the store commands and reservation links (when STORE_URL_SLUGS from
# .env has no entry). store_display_name() strips the "IKEA " prefix.
KNOWN_STORES = {
    "1224": {"name": "IKEA Bielsko-Biala", "slug": "bielsko+biala"},
    "429": {"name": "IKEA Bydgoszcz", "slug": "bydgoszcz"},
    "203": {"name": "IKEA Gdansk", "slug": "gdańsk"},
    "306": {"name": "IKEA Katowice", "slug": "katowice"},
    "204": {"name": "IKEA Krakow", "slug": "kraków"},
    "329": {"name": "IKEA Lodz", "slug": "łódź"},
    "311": {"name": "IKEA Lublin", "slug": "lublin"},
    "205": {"name": "IKEA Poznan", "slug": "poznań"},
    "583": {"name": "IKEA Szczecin", "slug": "szczecin"},
    "188": {"name": "IKEA Warszawa Janki", "slug": "warszawa+janki"},
    "307": {"name": "IKEA Warszawa Targowek", "slug": "warszawa+targówek"},
    "294": {"name": "IKEA Wroclaw", "slug": "wrocław"},
}

# Countries (IKEA markets): country code from the ikea.com/<country>/<language>/ address -> default
# page language. The language goes to the API (languageCode) and to page addresses.
# COUNTRY_LANGUAGES from .env overrides the language (e.g. ch:fr) or adds a country
# outside this list. A store without a country prefix (e.g. 294) belongs to COUNTRY
# from .env (default pl); a store from another country is <country>:<number>, e.g. de:324.
DEFAULT_COUNTRY = "pl"
IKEA_MARKET_LANGUAGES = {
    "at": "de", "au": "en", "be": "nl", "ca": "en", "ch": "de", "cz": "cs",
    "de": "de", "dk": "da", "ee": "et", "es": "es", "fi": "fi", "fr": "fr",
    "gb": "en", "hr": "hr", "hu": "hu", "ie": "en", "in": "en", "it": "it",
    "jp": "ja", "kr": "ko", "lt": "lt", "lv": "lv", "nl": "nl", "no": "no",
    "nz": "en", "pl": "pl", "pt": "pt", "ro": "ro", "rs": "sr", "se": "sv",
    "si": "sl", "sk": "sk", "us": "en",
}
# Countries in which IKEA had "Okazje na okraglo" offers online at the
# check on CIRCULAR_ONLINE_CHECKED_AT (store list, offers/public
# and grouped/search). Ee, lt and lv have a store list, but had zero offers then.
# /addstore adds a country outside this set with a warning.
CIRCULAR_ONLINE_CHECKED_AT = "2026-12-18"
CIRCULAR_ONLINE_COUNTRIES = frozenset({
    "at", "au", "be", "ca", "ch", "cz", "de", "dk", "es", "fi", "fr", "gb",
    "hr", "hu", "ie", "in", "it", "jp", "kr", "nl", "no", "nz", "pl", "pt",
    "ro", "rs", "se", "si", "sk", "us",
})
# Path of the "Okazje na okraglo" page after ikea.com/<country>/<language>/, when it differs
# from DEFAULT_SECOND_HAND_PAGE_PATH (from links in offers/public, checked on
# CIRCULAR_ONLINE_CHECKED_AT). A "<country>/<language>" key takes precedence
# over the country alone (Spain: es/es and es/ca have different paths).
DEFAULT_SECOND_HAND_PAGE_PATH = "second-hand/buy-from-ikea/"
SECOND_HAND_PAGE_PATHS = {
    "ch": "circular/second-hand/buy-from-ikea/",
    "es": "circular/second-hand/buy-from-ikea/",
    "se": "circular/second-hand/buy-from-ikea/",
    "es/ca": "circular/second-hand/",
    "ca": "circular/second-hand/", "cz": "circular/second-hand/",
    "hr": "circular/second-hand/", "hu": "circular/second-hand/",
    "jp": "circular/second-hand/", "kr": "circular/second-hand/",
    "nl": "circular/second-hand/", "no": "circular/second-hand/",
    "nz": "circular/second-hand/", "ro": "circular/second-hand/",
    "sk": "circular/second-hand/", "us": "circular/second-hand/",
    "in": "campaigns/circular-hub-store-pub85cf9260",
}
# Built-in store lists (no request to IKEA) - only Poland for now.
BUILTIN_STORES = {"pl": KNOWN_STORES}

# A country's store list from ikea.com (the same file the IKEA website
# uses). Fetched only by the Telegram store commands and kept in
# STORE_CATALOG_FILE, so it adds no requests to regular offer checks.
STORE_CATALOG_URL = (
    "https://www.ikea.com/{country}/{language}/meta-data/informera/"
    "stores-suggested-detailed.json"
)
# The store list changes rarely - we refresh it at most once a week.
STORE_CATALOG_MAX_AGE_SECONDS = 7 * 24 * 3600

# Second IKEA offers endpoint: returns a ready link with each offer
# (.../<second-hand page>#/<store slug>/<offer number>), but has
# different fields than API_URL. We use it only to learn once the slug of a store
# that is neither in STORE_URL_SLUGS nor in KNOWN_STORES - one request per
# store, remembered in STORE_SLUGS_FILE.
OFFERS_PUBLIC_URL = (
    "https://web-api.ikea.com/circular/circular-asis/offers/public/{country}/{language}"
)
# A store without offers (or without a link in the response) is checked again
# no sooner than after a day.
STORE_SLUG_RETRY_SECONDS = 24 * 3600
# The page path differs between countries (see SECOND_HAND_PAGE_PATHS),
# so we take the slug from the "#/<slug>/" fragment of any ikea.com/<country>/<language>/ page.
STORE_SLUG_FROM_URL_PATTERN = re.compile(
    r"^https://www\.ikea\.com/[a-z]{2}/[a-z]{2}/[^?#]*#/([^/?#]+)/"
)
# ------------------------------------------------------------------------


# ---------------- UI LANGUAGE (bot replies, notifications, config errors) ----------------
# Texts shown to the user live in MESSAGES (end of the module), one dict per
# language with the same keys. UI_LANGUAGE from .env picks the language;
# logs, comments and technical exception messages are always in English.
# A new language = a new dict in MESSAGES + an entry in PLURAL_RULES.
DEFAULT_UI_LANGUAGE = "en"
UI_LANGUAGE = DEFAULT_UI_LANGUAGE


def _plural_en(n: int) -> str:
    return "one" if n == 1 else "other"


def _plural_pl(n: int) -> str:
    if n == 1:
        return "one"
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return "few"
    return "many"


# Plural category of a number per language (suffix of the key in tr_n()).
PLURAL_RULES = {"en": _plural_en, "pl": _plural_pl}


def ui_languages() -> list:
    """Supported UI languages (those with texts in MESSAGES)."""
    return sorted(MESSAGES)


def tr(key: str, /, **params) -> str:
    """Text `key` in UI_LANGUAGE (missing key -> English), formatted with
    str.format(**params). Literal braces in templates are doubled ({{ }})."""
    template = MESSAGES.get(UI_LANGUAGE, {}).get(key)
    if template is None:
        template = MESSAGES[DEFAULT_UI_LANGUAGE][key]
    return template.format(**params)


def tr_n(key: str, n: int, /, **params) -> str:
    """Text with a plural form: key '<key>.<category>' for the number n
    (categories from PLURAL_RULES, e.g. en: one/other, pl: one/few/many).
    n is also available in the template as {n}."""
    rule = PLURAL_RULES.get(UI_LANGUAGE, _plural_en)
    full_key = f"{key}.{rule(abs(int(n)))}"
    if full_key not in MESSAGES.get(UI_LANGUAGE, {}):
        full_key = f"{key}.{_plural_en(abs(int(n)))}"
    return tr(full_key, n=n, **params)


def parse_ui_language(raw) -> str:
    """UI_LANGUAGE: empty -> DEFAULT_UI_LANGUAGE; unknown code -> ConfigError."""
    value = ("" if raw is None else raw).strip()
    language = value.lower() or DEFAULT_UI_LANGUAGE
    if language not in MESSAGES:
        raise ConfigError(tr(
            "config.ui_language_invalid", value=value, path=CONFIG_FILE,
            allowed=", ".join(ui_languages()),
        ))
    return language
# ------------------------------------------------------------------------


def log(message: str, to_stderr: bool = False) -> None:
    # flush: under systemd stdout is a block-buffered pipe; without this
    # entries reach journalctl with a long delay.
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{timestamp}] {message}"
    print(line, file=sys.stderr if to_stderr else sys.stdout, flush=True)


class ConfigError(RuntimeError):
    """Invalid configuration (.env, its permissions, environment variables).
    main() then ends the process with EXIT_CONFIG_ERROR instead of a traceback."""


# Exit code for a configuration error (EX_CONFIG from sysexits.h). It is in the
# service's RestartPreventExitStatus - systemd does not restart every 15 s.
EXIT_CONFIG_ERROR = 78

# Keys for which a stripped inline comment triggers a warning: '#' in an
# unquoted password/token is usually a mistake, not a comment.
INLINE_COMMENT_WARNING_KEYS = ("SMTP_PASS", "SMTP_USER", "TELEGRAM_BOT_TOKEN")


def load_env_file(path: str) -> dict:
    values = {}
    if not os.path.isfile(path):
        return values

    # On Windows POSIX permission bits say nothing about access (NTFS ACLs
    # decide, and os.stat() always returns 0o666/0o444), so we check them
    # only where chmod 600 is possible. Under WSL it is plain Linux.
    permissions = os.stat(path).st_mode & 0o777
    if os.name != "nt" and permissions & 0o077:
        raise ConfigError(tr(
            "config.env_permissions_too_broad", path=path, permissions=oct(permissions)
        ))

    # utf-8-sig: Windows Notepad may save UTF-8 with a BOM; without this the BOM
    # would stick to the first key and that entry would be silently skipped.
    with open(path, "r", encoding="utf-8-sig") as f:
        for line_number, line in enumerate(f, 1):
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, raw_value = line.split("=", 1)
            key = key.strip()
            if key.startswith("export ") or key.startswith("export\t"):
                key = key[len("export"):].strip()
            values[key] = _parse_env_value(raw_value, path, line_number, key)
    return values


def _parse_env_value(raw_value: str, path: str, line_number: int, key: str) -> str:
    """Value from a .env line. In quotes ('...' or "...") taken literally
    (may contain '#' and spaces); without quotes a comment starts with '#' after
    whitespace. Errors do not show the value - it may be a password."""
    value = raw_value.strip()
    if value[:1] in ("'", '"'):
        quote = value[0]
        end = value.find(quote, 1)
        if end == -1:
            raise ConfigError(tr(
                "config.env_unclosed_quote", path=path, line=line_number, setting=key
            ))
        rest = value[end + 1:].strip()
        if rest and not rest.startswith("#"):
            raise ConfigError(tr(
                "config.env_unexpected_after_quote", path=path, line=line_number, setting=key
            ))
        return value[1:end]
    comment = re.search(r"\s#", raw_value)
    if comment:
        if key in INLINE_COMMENT_WARNING_KEYS:
            log(
                f"WARNING: {path}, line {line_number} (key {key}): unquoted value "
                "contains ' #' - the rest of the line from '#' was skipped "
                "as a comment. If '#' is part of the value, put the value "
                f"in quotes, e.g. {key}='...'.",
                to_stderr=True,
            )
        return raw_value[:comment.start()].strip()
    return value


def parse_list(raw, default):
    if raw is None or raw.strip() == "":
        return default
    return [item.strip() for item in raw.split(",") if item.strip()]


def _parse_config_number(raw, key: str, allow_percent: bool = False):
    """Number from .env (int, or float if that fails) or None for an empty
    value. A decimal comma (299,99) is accepted, and with
    allow_percent also a trailing '%'. Text that is not a finite
    number aborts startup with ConfigError instead of silently disabling the filter."""
    if raw is None or raw.strip() == "":
        return None
    text = raw.strip()
    number_text = text
    if allow_percent and number_text.endswith("%"):
        number_text = number_text[:-1].rstrip()
    # In Polish numbers are written with a decimal comma (299,99).
    number_text = number_text.replace(",", ".")
    try:
        return int(number_text)
    except ValueError:
        pass
    try:
        value = float(number_text)
    except ValueError:
        value = None
    if value is None or not math.isfinite(value):
        raise ConfigError(tr(
            "config.number_invalid", setting=key, path=CONFIG_FILE, value=text
        ))
    return value


def parse_optional_non_negative_number(raw, key: str, allow_percent: bool = False):
    """Numeric filter (MIN_DISCOUNT_PERCENT, MAX_PRICE): empty -> None
    (disabled), negative or not a number -> ConfigError."""
    value = _parse_config_number(raw, key, allow_percent=allow_percent)
    if value is not None and value < 0:
        raise ConfigError(tr(
            "config.number_negative", setting=key, path=CONFIG_FILE, value=raw.strip()
        ))
    return value


def parse_positive_number(raw, key: str, default, zero_means_default: bool = False):
    """Positive number from .env; empty -> default, < 0 or not a number ->
    ConfigError. 0 -> ConfigError, or with zero_means_default -> default with
    a warning (that is how intervals worked in older versions)."""
    value = _parse_config_number(raw, key)
    if value is None:
        return default
    if value == 0 and zero_means_default:
        log(
            f"WARNING: {key}=0 in {CONFIG_FILE} - using the default value "
            f"{default}s. Remove the entry or set a number greater than zero.",
            to_stderr=True,
        )
        return default
    if value <= 0:
        raise ConfigError(tr(
            "config.number_not_positive", setting=key, path=CONFIG_FILE, value=raw.strip()
        ))
    return value


def parse_check_interval_seconds(raw):
    """CHECK_INTERVAL_SECONDS: empty or 0 -> DEFAULT_CHECK_INTERVAL_SECONDS.
    A value below MIN_CHECK_INTERVAL_SECONDS is raised with a
    warning instead of an error, so existing installations still start."""
    value = parse_positive_number(
        raw, "CHECK_INTERVAL_SECONDS", DEFAULT_CHECK_INTERVAL_SECONDS, zero_means_default=True
    )
    if value < MIN_CHECK_INTERVAL_SECONDS:
        log(
            f"WARNING: CHECK_INTERVAL_SECONDS={value} in {CONFIG_FILE} is below "
            f"the minimum {MIN_CHECK_INTERVAL_SECONDS}s - using {MIN_CHECK_INTERVAL_SECONDS}s.",
            to_stderr=True,
        )
        return MIN_CHECK_INTERVAL_SECONDS
    return value


def parse_non_negative_int(raw, key: str, default: int, max_value: "int | None" = None) -> int:
    """Integer >= 0 (and <= max_value, if given) from .env; empty ->
    default, any other value -> ConfigError."""
    if raw is None or raw.strip() == "":
        return default
    text = raw.strip()
    try:
        value = int(text)
    except ValueError:
        value = -1
    if value < 0 or (max_value is not None and value > max_value):
        if max_value is None:
            message = tr("config.int_invalid", setting=key, path=CONFIG_FILE, value=text)
        else:
            message = tr(
                "config.int_out_of_range", setting=key, path=CONFIG_FILE, value=text,
                max_value=max_value,
            )
        raise ConfigError(message)
    return value


def parse_run_mode(raw) -> str:
    """Validates RUN_MODE (like parse_smtp_mode()): empty -> 'cron', a typo
    aborts startup with ConfigError instead of silently enabling cron mode."""
    value = ("" if raw is None else raw).strip()
    mode = value.lower() or "cron"
    if mode not in ("cron", "daemon"):
        raise ConfigError(tr("config.run_mode_invalid", path=CONFIG_FILE, value=value))
    return mode


def parse_check_hours(raw) -> "tuple | None":
    """CHECK_HOURS 'H-H' (hours 0..24, from the full start hour to the
    full end hour, exclusive; start > end - window across midnight).
    Empty -> None (no limits); bad format, range or empty window ->
    ConfigError."""
    if raw is None or raw.strip() == "":
        return None
    text = raw.strip()
    match = re.fullmatch(r"([0-9]{1,2})\s*-\s*([0-9]{1,2})", text)
    window = (int(match.group(1)), int(match.group(2))) if match else None
    if (
        window is None
        or not all(0 <= hour <= 24 for hour in window)
        or window[0] == window[1]
        or window == (24, 0)  # from midnight back to midnight - empty window
    ):
        raise ConfigError(tr("config.check_hours_invalid", path=CONFIG_FILE, value=text))
    return window


def parse_bool(raw, default):
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "tak")


def parse_store_url_slugs(raw: str, default: dict) -> dict:
    """Parses STORE_URL_SLUGS ("ID:slug,country:ID:slug") into {store key:
    slug}; key as in STORE_IDS (see store_key()). Invalid entries are
    skipped; if there is no valid one - default."""
    if not raw or not raw.strip():
        return default
    result = {}
    for entry in raw.split(","):
        entry = entry.strip()
        if not entry:
            continue
        if ":" not in entry:
            continue
        parts = [part.strip() for part in entry.split(":", 2)]
        if (
            len(parts) == 3
            and COUNTRY_CODE_PATTERN.fullmatch(parts[0])
            and parts[1].isdigit()
        ):
            # country:ID:slug, e.g. de:324:berlin+lichtenberg
            key = store_key(parts[0].lower(), parts[1])
            slug = parts[2]
        else:
            store_id, _, slug = entry.partition(":")
            key = store_id.strip()
            slug = slug.strip()
        if key and slug:
            result[key] = slug
    return result if result else default


COUNTRY_CODE_PATTERN = re.compile(r"[A-Za-z]{2}")
LANGUAGE_CODE_PATTERN = re.compile(r"[A-Za-z]{2}")


def parse_country(raw) -> str:
    """COUNTRY: country of stores given without a prefix (e.g. 294). Empty -> pl;
    country outside IKEA_MARKET_LANGUAGES and COUNTRY_LANGUAGES -> ConfigError."""
    value = ("" if raw is None else raw).strip()
    country = value.lower() or DEFAULT_COUNTRY
    if not COUNTRY_CODE_PATTERN.fullmatch(country) or market_language(country) is None:
        raise ConfigError(tr(
            "config.country_invalid", path=CONFIG_FILE, value=value,
            countries=supported_countries_text(),
        ))
    return country


def parse_country_languages(raw) -> dict:
    """COUNTRY_LANGUAGES ("ch:fr,be:fr") -> {country: language}. Empty -> {}; bad
    entry -> ConfigError (skipping it silently would query in the wrong language)."""
    if raw is None or raw.strip() == "":
        return {}
    result = {}
    for entry in raw.split(","):
        entry = entry.strip()
        if not entry:
            continue
        country, _, language = (part.strip() for part in entry.partition(":"))
        if not (
            COUNTRY_CODE_PATTERN.fullmatch(country)
            and LANGUAGE_CODE_PATTERN.fullmatch(language)
        ):
            raise ConfigError(tr(
                "config.country_languages_invalid", path=CONFIG_FILE, value=entry
            ))
        result[country.lower()] = language.lower()
    return result


# MAX_PRICE_<CURRENCY> (e.g. MAX_PRICE_EUR=80): price limit for a single currency.
MAX_PRICE_CURRENCY_KEY_PATTERN = re.compile(r"MAX_PRICE_([A-Za-z]{3})")


def parse_max_prices_by_currency(env: dict) -> dict:
    """{CURRENCY: limit} from MAX_PRICE_<CURRENCY> keys; empty values are
    skipped, a bad value aborts startup with ConfigError (like MAX_PRICE)."""
    result = {}
    for key, raw in env.items():
        match = MAX_PRICE_CURRENCY_KEY_PATTERN.fullmatch(key)
        if not match:
            continue
        value = parse_optional_non_negative_number(raw, key)
        if value is not None:
            result[match.group(1).upper()] = value
    return result


def parse_search_terms_setting(raw) -> list:
    """SEARCH_TERMS from .env -> keyword entries in canonical form (see
    parse_search_term()); a bad price limit aborts startup with ConfigError."""
    result = []
    for entry in parse_list(raw, ["Stall"]):
        parsed = parse_search_term(entry)
        if parsed is None:
            raise ConfigError(tr("config.search_term_invalid", value=entry, path=CONFIG_FILE))
        result.append(format_search_term(*parsed))
    return result


def parse_store_ids_setting(raw) -> list:
    """STORE_IDS from .env -> list of store keys (see store_key()). An entry
    with an unknown country aborts startup with ConfigError."""
    result = []
    for entry in parse_list(raw, ["294"]):
        ref = parse_store_ref(entry)
        if ref is None:
            key = entry  # unusual entry as in older versions - unchanged
        else:
            country, store_id = ref
            if market_language(country) is None:
                raise ConfigError(tr(
                    "config.store_ids_unknown_country", path=CONFIG_FILE, value=entry,
                    country=country, countries=supported_countries_text(),
                ))
            key = store_key(country, store_id)
        if key not in result:
            result.append(key)
    return result


def normalize_article_number(value) -> str:
    """Keeps digits only ('905.574.19', '905 574 19', 90557419 ->
    '90557419'), to compare numbers from .env, Telegram and the API."""
    return "".join(char for char in str(value) if char.isdigit())


def normalize_article_numbers(values) -> list:
    """Normalizes a list of numbers; removes duplicates (keeping order) and
    entries without digits."""
    result = []
    for value in values:
        normalized = normalize_article_number(value)
        if normalized and normalized not in result:
            result.append(normalized)
    return result


def parse_smtp_mode(raw) -> str:
    """Validates SMTP_MODE. An unknown value (e.g. a typo) aborts startup with
    ConfigError instead of silently falling into some mode. 'disabled' turns off
    e-mail."""
    value = ("" if raw is None else raw).strip()
    mode = value.lower()
    if mode not in ("gmail", "local587", "exim", "disabled"):
        raise ConfigError(tr("config.smtp_mode_invalid", value=value))
    return mode


# Token format from @BotFather: <bot id>:<secret>. The token goes into the URL, so
# a space or another character would cause an error with the token in its text (http.client).
TELEGRAM_BOT_TOKEN_PATTERN = re.compile(r"[0-9]+:[A-Za-z0-9_-]+")


def validate_telegram_bot_token(token) -> None:
    """Empty token -> Telegram disabled; other than <number>:<chars> ->
    ConfigError. The message never contains the token."""
    if token and not TELEGRAM_BOT_TOKEN_PATTERN.fullmatch(token):
        raise ConfigError(tr("config.telegram_token_invalid", path=CONFIG_FILE))


def validate_notification_config(
    smtp_mode: str,
    smtp_user,
    smtp_pass,
    use_smtp_auth: bool,
    email_to,
    telegram_bot_token,
    telegram_chat_id,
) -> None:
    """At startup requires at least one complete notification channel
    (instead of an error on the first send) and rejects an incomplete
    enabled e-mail or a half-configured Telegram. Receives the effective
    values (after fallbacks); use_smtp_auth must match USE_AUTH."""
    has_token = bool(telegram_bot_token)
    has_chat_id = bool(telegram_chat_id)

    if has_token != has_chat_id:
        raise ConfigError(tr(
            "config.telegram_incomplete",
            setting="TELEGRAM_BOT_TOKEN" if has_token else "TELEGRAM_CHAT_ID",
        ))

    telegram_enabled = has_token and has_chat_id

    if smtp_mode == "disabled":
        if not telegram_enabled:
            raise ConfigError(tr("config.no_notification_channel"))
        return

    missing = []
    if use_smtp_auth:
        if not smtp_user:
            missing.append("SMTP_USER")
        if not smtp_pass:
            missing.append("SMTP_PASS")
    if not email_to:
        missing.append("EMAIL_TO")

    if missing:
        raise ConfigError(tr(
            "config.smtp_fields_missing", mode=smtp_mode, path=CONFIG_FILE,
            fields=", ".join(missing),
        ))


# ---------------- USER SETTINGS (from ~/.config/ikea-okazje.env) ----------------
# Harmless defaults; the real values are assigned by initialize_runtime().
ENV: dict = {}

BASE_STORE_IDS = ["294"]
BASE_SEARCH_TERMS = ["Stall"]
BASE_SEARCH_ARTICLE_NUMBERS: list = []

MIN_DISCOUNT_PERCENT = None
MAX_PRICE = None
KEYWORDS_EXCLUDE: list = []
# True: keywords match only as whole words/phrases (KEYWORDS_EXCLUDE still
# matches as a text fragment).
MATCH_WHOLE_WORDS = False

ALERT_EXISTING_ON_FIRST_RUN = False

SMTP_MODE = "gmail"
VERIFY_TLS = True

RUN_MODE = "cron"
CHECK_INTERVAL_SECONDS = DEFAULT_CHECK_INTERVAL_SECONDS
TELEGRAM_POLL_INTERVAL_SECONDS = DEFAULT_TELEGRAM_POLL_INTERVAL_SECONDS
TELEGRAM_LONG_POLL_SECONDS = DEFAULT_TELEGRAM_LONG_POLL_SECONDS
HEALTH_ALERT_AFTER_CYCLES = DEFAULT_HEALTH_ALERT_AFTER_CYCLES
# Check hours window for offers (start, end) or None - no restrictions.
CHECK_HOURS = None

STORE_URL_SLUGS: dict = {}

# Country of stores without a prefix (COUNTRY) and country language overrides.
COUNTRY = DEFAULT_COUNTRY
COUNTRY_LANGUAGES: dict = {}
# Price limits for individual currencies (MAX_PRICE_<CURRENCY>); MAX_PRICE applies
# to currencies without their own limit.
MAX_PRICE_BY_CURRENCY: dict = {}

SMTP_HOST = None
SMTP_PORT = None
SMTP_USER = None
SMTP_PASS = None
EMAIL_FROM = None
USE_AUTH = False
EMAIL_ENABLED = False
EMAIL_TO = None

TELEGRAM_BOT_TOKEN = None
TELEGRAM_CHAT_ID = None
TELEGRAM_ENABLED = False
# This bot's name from getMe (without '@'); fetched only on the first
# command with @name and kept in process memory.
TELEGRAM_BOT_USERNAME = None

DYNAMIC_STATE: dict = {}
SEARCH_TERMS: list = []
SEARCH_ARTICLE_NUMBERS: list = []
STORE_IDS: list = []
NORMALIZED_TERMS: list = []
# Own price limit of each keyword, parallel to NORMALIZED_TERMS: (limit or None,
# currency of the limit or None) - see parse_search_term().
SEARCH_TERM_LIMITS: list = []
# Filters from .env; MAX_PRICE, MAX_PRICE_BY_CURRENCY and MIN_DISCOUNT_PERCENT
# are these values with the Telegram overrides applied (apply_filter_overrides()).
ENV_MAX_PRICE = None
ENV_MAX_PRICE_BY_CURRENCY: dict = {}
ENV_MIN_DISCOUNT_PERCENT = None
# Compiled NORMALIZED_TERMS patterns for MATCH_WHOLE_WORDS.
WHOLE_WORD_TERM_PATTERNS: list = []
NORMALIZED_EXCLUDE: list = []
# ----------------------------------------------------------------------------------------

# Shutdown signal for daemon mode; signal handlers are installed only by run_daemon().
SHUTDOWN_EVENT = threading.Event()
# Request to check offers right away (/check): set by handle_command(),
# consumed by run_daemon() and by main() in cron mode.
FORCE_CHECK_REQUESTED = threading.Event()


# ---------------- COUNTRIES AND STORE KEYS ----------------
# Store key in STORE_IDS: just the number for a store in COUNTRY (e.g. "294"),
# "<country>:<number>" for another country (e.g. "de:324"). The API gets just the number.

# "294", "de:324", "DE:324", "de 324"
STORE_REF_PATTERN = re.compile(r"(?:([A-Za-z]{2})\s*[:\s]\s*)?([0-9]+)")


def market_language(country) -> "str | None":
    """Language of the IKEA site for the given country (COUNTRY_LANGUAGES takes
    precedence) or None for an unknown country."""
    country = str(country).lower()
    return COUNTRY_LANGUAGES.get(country) or IKEA_MARKET_LANGUAGES.get(country)


def supported_countries() -> list:
    """Sorted codes of known countries (built-in + COUNTRY_LANGUAGES)."""
    return sorted(set(IKEA_MARKET_LANGUAGES) | set(COUNTRY_LANGUAGES))


def supported_countries_text() -> str:
    return ", ".join(supported_countries())


def parse_store_ref(text) -> "tuple | None":
    """'294' -> (COUNTRY, '294'), 'de:324' or 'DE 324' -> ('de', '324');
    text in any other format -> None. Does not check whether the country is known."""
    match = STORE_REF_PATTERN.fullmatch(str(text).strip())
    if not match:
        return None
    country = (match.group(1) or COUNTRY).lower()
    return country, match.group(2)


def store_key(country, store_id) -> str:
    """Store key in STORE_IDS (see the section description)."""
    country = str(country).lower()
    store_id = str(store_id)
    return store_id if country == COUNTRY else f"{country}:{store_id}"


def store_ref_parts(ref) -> tuple:
    """(country, number) of a STORE_IDS key; unusual entry -> (COUNTRY, entry)."""
    parsed = parse_store_ref(ref)
    return parsed if parsed is not None else (COUNTRY, str(ref))


def canonical_store_ids(store_ids) -> list:
    """Store keys in a single form (e.g. 'PL:294' -> '294' with
    COUNTRY=pl), without duplicates, in the same order."""
    result = []
    for ref in store_ids:
        parsed = parse_store_ref(ref)
        key = store_key(*parsed) if parsed is not None else str(ref)
        if key not in result:
            result.append(key)
    return result


def ikea_site_path(country) -> str:
    """'pl/pl', 'de/de', 'ch/fr' - the start of the country's IKEA site address."""
    country = str(country).lower()
    return f"{country}/{market_language(country) or 'en'}"


def second_hand_page_path(country) -> str:
    """Path of the second-hand page after ikea.com/<country>/<language>/ (see
    SECOND_HAND_PAGE_PATHS); a country/language pair takes precedence over the country."""
    country = str(country).lower()
    site = ikea_site_path(country)
    return (
        SECOND_HAND_PAGE_PATHS.get(site)
        or SECOND_HAND_PAGE_PATHS.get(country)
        or DEFAULT_SECOND_HAND_PAGE_PATH
    )


def second_hand_page_url(country=None) -> str:
    """The "Okazje na okraglo" (second-hand) page of the given country."""
    country = country or COUNTRY
    return f"https://www.ikea.com/{ikea_site_path(country)}/{second_hand_page_path(country)}"


def accept_language_header(country) -> str:
    """accept-language header like a browser from the given country sends."""
    country = str(country).lower()
    language = market_language(country) or "en"
    return f"{language}-{country.upper()},{language};q=0.8"


def country_for_api_store_id(store_id) -> str:
    """Country of a store from the API response (storeId is just the number):
    from STORE_IDS, or COUNTRY when the store is not there. IKEA store numbers
    are unique across countries, so the number is enough."""
    store_id = str(store_id)
    for ref in STORE_IDS:
        country, ref_id = store_ref_parts(ref)
        if same_store_number(ref_id, store_id):
            return country
    return COUNTRY


def same_store_number(a, b) -> bool:
    """'066' and '66' are the same store (IKEA gives some numbers with zeros)."""
    a, b = str(a), str(b)
    if a == b:
        return True
    return a.isdigit() and b.isdigit() and int(a) == int(b)


def store_key_for_api_store_id(store_id) -> str:
    """STORE_IDS key for a store number from the API (see country_for_api_store_id())."""
    for ref in STORE_IDS:
        if same_store_number(store_ref_parts(ref)[1], store_id):
            return str(ref)
    return store_key(COUNTRY, store_id)


def max_price_for_currency(currency):
    """Price limit for the offer's currency: MAX_PRICE_<CURRENCY>, otherwise MAX_PRICE."""
    if currency is not None:
        limit = MAX_PRICE_BY_CURRENCY.get(str(currency).upper())
        if limit is not None:
            return limit
    return MAX_PRICE


def normalize_text(s: str) -> str:
    if not s:
        return ""
    s = s.replace("\u0142", "l").replace("\u0141", "L")
    decomposed = unicodedata.normalize("NFKD", s)
    without_marks = "".join(c for c in decomposed if not unicodedata.combining(c))
    return without_marks.casefold()


# ---------------- DYNAMIC LIST (modified by Telegram commands) ----------------

def default_access_notification_state() -> dict:
    """Empty state of the 'ikea_access_notification' block. pending_outage=True:
    one fully blocked cycle (403/429 on all stores) without an alert,
    waiting for confirmation by the next such cycle."""
    return {"outage_active": False, "last_status_code": None, "pending_outage": False}


def migrate_access_notification_state(raw) -> dict:
    """Fills in missing fields of the 'ikea_access_notification' block from disk,
    keeping the existing ones; an invalid entry -> empty state. Missing
    pending_outage -> False (outage_active=True means the alert was already
    sent, so there is nothing to confirm)."""
    if not isinstance(raw, dict):
        return default_access_notification_state()
    return {
        "outage_active": bool(raw.get("outage_active", False)),
        "last_status_code": raw.get("last_status_code"),
        "pending_outage": bool(raw.get("pending_outage", False)),
    }


def default_blocking_backoff_state_dict() -> dict:
    """Empty state of the 'blocking_backoff' block (global backoff schedule,
    independent of the 'ikea_access_notification' alert state)."""
    return BackoffState().to_dict()


def default_health_state() -> dict:
    """Empty state of the 'health' block (monitor failure alert for a longer
    outage, independent of the 403/429 access alert)."""
    return {
        "consecutive_failed_cycles": 0,
        "alert_active": False,
        "last_error": None,
        "last_successful_check_at": None,
    }


def migrate_health_state(raw) -> dict:
    """Rebuilds the 'health' block from JSON; invalid fields -> default values.
    alert_active only for exactly true, so that e.g. "false" does not turn on
    permanent alert muting."""
    if not isinstance(raw, dict):
        return default_health_state()
    try:
        failed_cycles = int(raw.get("consecutive_failed_cycles") or 0)
    except (TypeError, ValueError, OverflowError):
        # OverflowError: e.g. 1e999 from JSON is inf.
        failed_cycles = 0
    last_error = raw.get("last_error")
    if not isinstance(last_error, str):
        last_error = None
    last_success = raw.get("last_successful_check_at")
    if (
        isinstance(last_success, bool)
        or not isinstance(last_success, (int, float))
        or not math.isfinite(last_success)
    ):
        last_success = None
    return {
        "consecutive_failed_cycles": max(0, failed_cycles),
        "alert_active": raw.get("alert_active") is True,
        "last_error": last_error,
        "last_successful_check_at": last_success,
    }


def load_dynamic_state() -> dict:
    """Loads the dynamic state (keywords, numbers, stores, alerts, backoff).
    The first run seeds it from .env; after that the file is the source of truth
    (changed by Telegram commands). Missing keys of older files are filled in
    and saved in place, without data loss."""
    if os.path.exists(DYNAMIC_STATE_FILE):
        with open(DYNAMIC_STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        had_store_ids = "store_ids" in data
        had_access_notification = "ikea_access_notification" in data
        had_blocking_backoff = "blocking_backoff" in data
        had_health = "health" in data
        had_last_check_started = "last_check_started_at" in data
        raw_access_notification = data.get("ikea_access_notification")
        had_pending_outage_field = (
            isinstance(raw_access_notification, dict)
            and "pending_outage" in raw_access_notification
        )
        raw_article_numbers = data.get("search_article_numbers", list(BASE_SEARCH_ARTICLE_NUMBERS))
        normalized_article_numbers = normalize_article_numbers(raw_article_numbers)
        access_notification = migrate_access_notification_state(raw_access_notification)
        blocking_backoff = data.get("blocking_backoff") or default_blocking_backoff_state_dict()
        state = {
            "search_terms": data.get("search_terms", list(BASE_SEARCH_TERMS)),
            "search_article_numbers": normalized_article_numbers,
            "store_ids": data.get("store_ids", list(BASE_STORE_IDS)),
            "ikea_access_notification": access_notification,
            "blocking_backoff": blocking_backoff,
            "health": migrate_health_state(data.get("health")),
            "last_check_started_at": _finite_float_or_none(data.get("last_check_started_at")),
            "ui_language_hint_shown": data.get("ui_language_hint_shown") is True,
            "filter_overrides": sanitize_filter_overrides(data.get("filter_overrides")),
        }
        if (
            not had_store_ids
            or not had_access_notification
            or not had_pending_outage_field
            or not had_blocking_backoff
            or not had_health
            or not had_last_check_started
            or normalized_article_numbers != raw_article_numbers
        ):
            save_dynamic_state(state)
        return state
    state = {
        "search_terms": list(BASE_SEARCH_TERMS),
        "search_article_numbers": list(BASE_SEARCH_ARTICLE_NUMBERS),
        "store_ids": list(BASE_STORE_IDS),
        "ikea_access_notification": default_access_notification_state(),
        "blocking_backoff": default_blocking_backoff_state_dict(),
        "health": default_health_state(),
        "last_check_started_at": None,
        "ui_language_hint_shown": False,
        "filter_overrides": {},
    }
    save_dynamic_state(state)
    return state


def log_ui_language_hint_once() -> None:
    """Without UI_LANGUAGE in .env: one log line about the default language,
    only on the first start (remembered in DYNAMIC_STATE, so cron runs do
    not repeat it). A write error is only logged - the hint may then repeat."""
    if (ENV.get("UI_LANGUAGE") or "").strip() or DYNAMIC_STATE.get("ui_language_hint_shown"):
        return
    log(
        f"UI_LANGUAGE is not set in {CONFIG_FILE} - bot replies and notifications "
        "are in English. Add UI_LANGUAGE=pl for Polish. This message is shown only once."
    )
    DYNAMIC_STATE["ui_language_hint_shown"] = True
    try:
        save_dynamic_state(DYNAMIC_STATE)
    except OSError as exc:
        log(f"Error writing {DYNAMIC_STATE_FILE}: {exception_text(exc)}", to_stderr=True)


def get_access_notification_state() -> dict:
    """The 'ikea_access_notification' block from DYNAMIC_STATE (or an empty state)."""
    return DYNAMIC_STATE.get("ikea_access_notification") or default_access_notification_state()


def set_access_notification_state(
    outage_active: bool, last_status_code, pending_outage: bool = False
) -> None:
    """Saves the alert state to disk so that a restart during a block neither
    repeats the alert nor loses an unconfirmed failure. Callers never set
    pending_outage and outage_active at the same time."""
    DYNAMIC_STATE["ikea_access_notification"] = {
        "outage_active": outage_active,
        "last_status_code": last_status_code,
        "pending_outage": pending_outage,
    }
    save_dynamic_state(DYNAMIC_STATE)


def get_blocking_backoff_state() -> BackoffState:
    """Persistent global backoff state ('blocking_backoff') as a BackoffState."""
    return BackoffState.from_dict(DYNAMIC_STATE.get("blocking_backoff"))


def set_blocking_backoff_state(state: BackoffState) -> None:
    """Saves the backoff state to disk so that a restart does not reset the schedule."""
    DYNAMIC_STATE["blocking_backoff"] = state.to_dict()
    save_dynamic_state(DYNAMIC_STATE)


def get_health_state() -> dict:
    """Copy of the 'health' block from DYNAMIC_STATE (or an empty state)."""
    return migrate_health_state(DYNAMIC_STATE.get("health"))


def set_health_state(state: dict) -> None:
    """Saves the 'health' block to disk so that a restart neither resets the
    failed cycle counter nor repeats an already sent alert."""
    DYNAMIC_STATE["health"] = migrate_health_state(state)
    save_dynamic_state(DYNAMIC_STATE)


def get_last_check_started_at() -> "float | None":
    """Start of the last real IKEA check (wall-clock time) or None."""
    return _finite_float_or_none(DYNAMIC_STATE.get("last_check_started_at"))


def record_check_started(now=None) -> None:
    """Saves the start of a real check - the minimum /check interval
    also applies between cron runs. A write error is only logged:
    the in-memory value still protects this process."""
    DYNAMIC_STATE["last_check_started_at"] = time.time() if now is None else now
    try:
        save_dynamic_state(DYNAMIC_STATE)
    except OSError as exc:
        log(f"ERROR saving check start time: {exception_text(exc)}", to_stderr=True)


def atomic_write_json(path: str, data) -> None:
    """Writes data as JSON atomically: first a .tmp file (with fsync), then
    os.replace(), so a reader sees either the old or the new file in full, and
    a sudden power loss does not leave a half-written file."""
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, path)


def save_dynamic_state(state: dict) -> None:
    atomic_write_json(DYNAMIC_STATE_FILE, state)


def compile_whole_word_patterns(normalized_terms) -> list:
    """'Whole word/phrase' patterns: right before and right after the match there
    must be no letter or digit ([^\\W_] is a word character without '_'). The
    inside of a multi-word phrase is compared literally."""
    return [
        re.compile(r"(?<![^\W_])" + re.escape(term) + r"(?![^\W_])")
        for term in normalized_terms
    ]


# Keyword with its own price limit: "sofa<=1500", "sofa <= 80 EUR", "lampa<=49,90".
SEARCH_TERM_LIMIT_PATTERN = re.compile(
    r"(.*?)\s*<=\s*([0-9]+(?:[.,][0-9]+)?)\s*([A-Za-z]{3})?\s*"
)


def parse_search_term(raw) -> "tuple | None":
    """'kallax' -> ('kallax', None, None); 'sofa<=1500' -> ('sofa', 1500, None);
    'sofa <= 80 eur' -> ('sofa', 80, 'EUR'). Empty text, or '<=' with a bad
    limit or without a word -> None."""
    text = str(raw).strip()
    if "<=" not in text:
        return (text, None, None) if text else None
    match = SEARCH_TERM_LIMIT_PATTERN.fullmatch(text)
    if not match or not match.group(1).strip():
        return None
    limit = float(match.group(2).replace(",", "."))
    if limit.is_integer():
        limit = int(limit)
    currency = match.group(3).upper() if match.group(3) else None
    return match.group(1).strip(), limit, currency


def format_search_term(text, limit=None, currency=None) -> str:
    """One canonical form of a keyword entry: 'sofa', 'sofa<=1500', 'sofa<=80 EUR'."""
    if limit is None:
        return text
    return f"{text}<={limit}" + (f" {currency}" if currency else "")


def search_term_text(raw) -> str:
    """The keyword itself, without its price limit."""
    parsed = parse_search_term(raw)
    return parsed[0] if parsed else str(raw).strip()


def refresh_normalized_terms() -> None:
    """Call after every change of SEARCH_TERMS (startup, Telegram commands)."""
    global NORMALIZED_TERMS, WHOLE_WORD_TERM_PATTERNS, SEARCH_TERM_LIMITS
    parsed_terms = [
        parse_search_term(raw) or (str(raw).strip(), None, None) for raw in SEARCH_TERMS
    ]
    NORMALIZED_TERMS = [normalize_text(text) for text, _, _ in parsed_terms]
    WHOLE_WORD_TERM_PATTERNS = compile_whole_word_patterns(NORMALIZED_TERMS)
    SEARCH_TERM_LIMITS = [(limit, currency) for _, limit, currency in parsed_terms]


# ---------------- FILTERS CHANGED FROM TELEGRAM (/maxprice, /mindiscount) ----------------
# DYNAMIC_STATE["filter_overrides"]: a key that is present overrides the .env
# value (None = filter disabled); a missing key means "as in .env".
#   {"max_price": 300 | None, "min_discount_percent": 30 | None,
#    "max_price_by_currency": {"EUR": 80 | None}}
# None for a currency removes its separate limit (it then uses the general one).
CURRENCY_CODE_PATTERN = re.compile(r"[A-Za-z]{3}")


def _valid_filter_value(value) -> bool:
    return value is None or (_finite_float_or_none(value) is not None and value >= 0)


def sanitize_filter_overrides(data) -> dict:
    """Overrides from the state file with safe types; bad entries are dropped."""
    result = {}
    if not isinstance(data, dict):
        return result
    for key in ("max_price", "min_discount_percent"):
        if key in data and _valid_filter_value(data[key]):
            result[key] = data[key]
    raw = data.get("max_price_by_currency")
    if isinstance(raw, dict):
        currencies = {
            currency.upper(): value for currency, value in raw.items()
            if isinstance(currency, str) and CURRENCY_CODE_PATTERN.fullmatch(currency)
            and _valid_filter_value(value)
        }
        if currencies:
            result["max_price_by_currency"] = currencies
    return result


def apply_filter_overrides() -> None:
    """Sets MAX_PRICE, MAX_PRICE_BY_CURRENCY and MIN_DISCOUNT_PERCENT from the
    .env values (ENV_*) and DYNAMIC_STATE["filter_overrides"]."""
    global MAX_PRICE, MAX_PRICE_BY_CURRENCY, MIN_DISCOUNT_PERCENT
    overrides = DYNAMIC_STATE.get("filter_overrides") or {}
    MAX_PRICE = overrides["max_price"] if "max_price" in overrides else ENV_MAX_PRICE
    MIN_DISCOUNT_PERCENT = (
        overrides["min_discount_percent"] if "min_discount_percent" in overrides
        else ENV_MIN_DISCOUNT_PERCENT
    )
    by_currency = dict(ENV_MAX_PRICE_BY_CURRENCY)
    for currency, value in (overrides.get("max_price_by_currency") or {}).items():
        if value is None:
            by_currency.pop(currency, None)
        else:
            by_currency[currency] = value
    MAX_PRICE_BY_CURRENCY = by_currency


def update_filter_overrides(change) -> None:
    """change(overrides) edits a copy of the overrides in place; the result is
    saved in DYNAMIC_STATE and applied."""
    overrides = sanitize_filter_overrides(DYNAMIC_STATE.get("filter_overrides"))
    change(overrides)
    if not overrides.get("max_price_by_currency"):
        overrides.pop("max_price_by_currency", None)
    DYNAMIC_STATE["filter_overrides"] = overrides
    save_dynamic_state(DYNAMIC_STATE)
    apply_filter_overrides()


def initialize_runtime() -> None:
    """Application startup: reads .env, validates the configuration and notification
    channels, loads the dynamic state and sets the global settings.
    Called by main() before anything else; tests may call it with their
    own HOME. Every call builds the globals from scratch (no appending)."""
    global ENV, UI_LANGUAGE
    global BASE_STORE_IDS, BASE_SEARCH_TERMS, BASE_SEARCH_ARTICLE_NUMBERS
    global MIN_DISCOUNT_PERCENT, MAX_PRICE, KEYWORDS_EXCLUDE, MATCH_WHOLE_WORDS
    global ALERT_EXISTING_ON_FIRST_RUN, SMTP_MODE, VERIFY_TLS
    global RUN_MODE, CHECK_INTERVAL_SECONDS, TELEGRAM_POLL_INTERVAL_SECONDS
    global TELEGRAM_LONG_POLL_SECONDS, HEALTH_ALERT_AFTER_CYCLES, CHECK_HOURS
    global STORE_URL_SLUGS, COUNTRY, COUNTRY_LANGUAGES, MAX_PRICE_BY_CURRENCY
    global SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASS, EMAIL_FROM, USE_AUTH
    global EMAIL_ENABLED, EMAIL_TO
    global TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, TELEGRAM_ENABLED, TELEGRAM_BOT_USERNAME
    global DYNAMIC_STATE, SEARCH_TERMS, SEARCH_ARTICLE_NUMBERS, STORE_IDS
    global NORMALIZED_TERMS, WHOLE_WORD_TERM_PATTERNS, NORMALIZED_EXCLUDE
    global ENV_MAX_PRICE, ENV_MAX_PRICE_BY_CURRENCY, ENV_MIN_DISCOUNT_PERCENT

    # Errors before UI_LANGUAGE is known (e.g. in .env itself) use the default language.
    UI_LANGUAGE = DEFAULT_UI_LANGUAGE
    ENV = load_env_file(CONFIG_FILE)

    # First, so that the following configuration errors are in the chosen language.
    UI_LANGUAGE = parse_ui_language(ENV.get("UI_LANGUAGE"))
    # Country before stores: it defines the meaning of a number without a prefix.
    COUNTRY_LANGUAGES = parse_country_languages(ENV.get("COUNTRY_LANGUAGES"))
    COUNTRY = parse_country(ENV.get("COUNTRY"))

    # BASE_* only seed the dynamic state on the first run.
    BASE_STORE_IDS = parse_store_ids_setting(ENV.get("STORE_IDS"))
    BASE_SEARCH_TERMS = parse_search_terms_setting(ENV.get("SEARCH_TERMS"))
    BASE_SEARCH_ARTICLE_NUMBERS = normalize_article_numbers(
        parse_list(ENV.get("SEARCH_ARTICLE_NUMBERS"), [])
    )

    # Effective filters (with Telegram overrides) are set after DYNAMIC_STATE is loaded.
    ENV_MIN_DISCOUNT_PERCENT = parse_optional_non_negative_number(
        ENV.get("MIN_DISCOUNT_PERCENT"), "MIN_DISCOUNT_PERCENT", allow_percent=True
    )
    ENV_MAX_PRICE = parse_optional_non_negative_number(ENV.get("MAX_PRICE"), "MAX_PRICE")
    ENV_MAX_PRICE_BY_CURRENCY = parse_max_prices_by_currency(ENV)
    KEYWORDS_EXCLUDE = parse_list(ENV.get("KEYWORDS_EXCLUDE"), [])
    MATCH_WHOLE_WORDS = parse_bool(ENV.get("MATCH_WHOLE_WORDS"), False)

    ALERT_EXISTING_ON_FIRST_RUN = parse_bool(ENV.get("ALERT_EXISTING_ON_FIRST_RUN"), False)

    SMTP_MODE = parse_smtp_mode(ENV.get("SMTP_MODE", "gmail"))
    VERIFY_TLS = parse_bool(ENV.get("VERIFY_TLS"), True)

    RUN_MODE = parse_run_mode(ENV.get("RUN_MODE"))
    CHECK_INTERVAL_SECONDS = parse_check_interval_seconds(ENV.get("CHECK_INTERVAL_SECONDS"))
    TELEGRAM_POLL_INTERVAL_SECONDS = parse_positive_number(
        ENV.get("TELEGRAM_POLL_INTERVAL_SECONDS"),
        "TELEGRAM_POLL_INTERVAL_SECONDS",
        DEFAULT_TELEGRAM_POLL_INTERVAL_SECONDS,
        zero_means_default=True,
    )
    TELEGRAM_LONG_POLL_SECONDS = parse_non_negative_int(
        ENV.get("TELEGRAM_LONG_POLL_SECONDS"),
        "TELEGRAM_LONG_POLL_SECONDS",
        DEFAULT_TELEGRAM_LONG_POLL_SECONDS,
        max_value=MAX_TELEGRAM_LONG_POLL_SECONDS,
    )
    HEALTH_ALERT_AFTER_CYCLES = parse_non_negative_int(
        ENV.get("HEALTH_ALERT_AFTER_CYCLES"),
        "HEALTH_ALERT_AFTER_CYCLES",
        DEFAULT_HEALTH_ALERT_AFTER_CYCLES,
    )
    CHECK_HOURS = parse_check_hours(ENV.get("CHECK_HOURS"))

    # Takes precedence over KNOWN_STORES (new stores without code changes).
    STORE_URL_SLUGS = parse_store_url_slugs(ENV.get("STORE_URL_SLUGS", ""), {})

    if SMTP_MODE == "gmail":
        SMTP_HOST = "smtp.gmail.com"
        SMTP_PORT = 587
        SMTP_USER = ENV.get("SMTP_USER") or os.environ.get("SMTP_USER")
        SMTP_PASS = ENV.get("SMTP_PASS") or os.environ.get("SMTP_PASS")
        EMAIL_FROM = SMTP_USER
        USE_AUTH = True
    elif SMTP_MODE == "local587":
        SMTP_HOST = ENV.get("SMTP_HOST", "localhost")
        SMTP_PORT = 587
        SMTP_USER = ENV.get("SMTP_USER") or os.environ.get("SMTP_USER")
        SMTP_PASS = ENV.get("SMTP_PASS") or os.environ.get("SMTP_PASS")
        EMAIL_FROM = SMTP_USER
        USE_AUTH = True
    elif SMTP_MODE == "exim":
        # Hand-off to the local MTA, deliberately without authentication.
        SMTP_HOST = ENV.get("SMTP_HOST", "localhost")
        SMTP_PORT = 25
        SMTP_USER = None
        SMTP_PASS = None
        EMAIL_FROM = ENV.get("EMAIL_FROM", "ikea-watch@localhost")
        USE_AUTH = False
    else:  # "disabled"
        SMTP_HOST = None
        SMTP_PORT = None
        SMTP_USER = None
        SMTP_PASS = None
        EMAIL_FROM = None
        USE_AUTH = False

    EMAIL_ENABLED = SMTP_MODE != "disabled"
    # No EMAIL_TO -> EMAIL_FROM (for gmail/local587 it is the same mailbox).
    explicit_email_to = ENV.get("EMAIL_TO") or os.environ.get("EMAIL_TO")
    EMAIL_TO = explicit_email_to or EMAIL_FROM

    # For exim EMAIL_FROM is often a placeholder, so EMAIL_TO must be explicit.
    email_to_for_validation = explicit_email_to if SMTP_MODE == "exim" else EMAIL_TO

    TELEGRAM_BOT_TOKEN = ENV.get("TELEGRAM_BOT_TOKEN") or os.environ.get("TELEGRAM_BOT_TOKEN")
    TELEGRAM_CHAT_ID = ENV.get("TELEGRAM_CHAT_ID") or os.environ.get("TELEGRAM_CHAT_ID")
    TELEGRAM_ENABLED = bool(TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID)
    # The bot name (getMe) may change together with the token.
    TELEGRAM_BOT_USERNAME = None

    validate_notification_config(
        SMTP_MODE,
        SMTP_USER,
        SMTP_PASS,
        USE_AUTH,
        email_to_for_validation,
        TELEGRAM_BOT_TOKEN,
        TELEGRAM_CHAT_ID,
    )
    validate_telegram_bot_token(TELEGRAM_BOT_TOKEN)

    DYNAMIC_STATE = load_dynamic_state()
    log_ui_language_hint_once()
    SEARCH_TERMS = DYNAMIC_STATE["search_terms"]
    SEARCH_ARTICLE_NUMBERS = DYNAMIC_STATE["search_article_numbers"]
    STORE_IDS = DYNAMIC_STATE["store_ids"]
    if isinstance(STORE_IDS, list):
        canonical = canonical_store_ids(STORE_IDS)
        if canonical != STORE_IDS:
            # E.g. 'PL:294' typed by hand in the file - we save a single form.
            STORE_IDS = canonical
            DYNAMIC_STATE["store_ids"] = STORE_IDS
            save_dynamic_state(DYNAMIC_STATE)
    refresh_normalized_terms()
    apply_filter_overrides()
    NORMALIZED_EXCLUDE = [normalize_text(t) for t in KEYWORDS_EXCLUDE]


def _strip_ikea_prefix(name: str) -> str:
    return name[len("IKEA "):] if name.startswith("IKEA ") else name


def store_display_name(store_id, country=None) -> str:
    """Store name without the "IKEA " prefix, or "Store <number>"
    (store.fallback_name); a store outside
    COUNTRY gets the country code, e.g. "Berlin-Lichtenberg (DE)". store_id is
    a key from STORE_IDS ("de:324") or a number from the API together with country."""
    if country is None:
        country, number = store_ref_parts(store_id)
    else:
        country, number = str(country).lower(), str(store_id)
    info = BUILTIN_STORES.get(country, {}).get(number)
    if info:
        name = _strip_ikea_prefix(info["name"])
    else:
        name = (cached_store_catalog(country) or {}).get(number)
        name = _strip_ikea_prefix(name) if name else tr("store.fallback_name", number=number)
    if country != COUNTRY:
        name += f" ({country.upper()})"
    return name


# ---------------- STORE LISTS FROM IKEA.COM ----------------
# {country: {"fetched_at": time, "stores": {number: name}}} - in memory and in
# STORE_CATALOG_FILE. None = not loaded from disk yet.
STORE_CATALOG_CACHE = None


def parse_store_catalog(data) -> dict:
    """Store list from ikea.com -> {number: name}; skips hidden stores and
    entries without a number or name. Any format other than a list -> ValueError."""
    if not isinstance(data, list):
        raise ValueError("store list is not a JSON array")
    stores = {}
    for raw in data:
        if not isinstance(raw, dict) or raw.get("hideStore") is True:
            continue
        number = raw.get("id")
        if isinstance(number, int) and not isinstance(number, bool):
            number = str(number)
        if not isinstance(number, str) or not number.isdigit():
            continue
        name = next(
            (
                raw[field].strip() for field in ("name", "displayName", "displayNameAlternate")
                if isinstance(raw.get(field), str) and raw[field].strip()
            ),
            None,
        )
        if name:
            stores[number] = name[:100]
    return stores


def load_store_catalog_cache() -> dict:
    """STORE_CATALOG_FILE in memory (loaded once); an unreadable file or
    bad entries are skipped - the list will be fetched again."""
    global STORE_CATALOG_CACHE
    if STORE_CATALOG_CACHE is not None:
        return STORE_CATALOG_CACHE
    cache = {}
    try:
        with open(STORE_CATALOG_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError) as exc:
        log(f"Error reading {STORE_CATALOG_FILE}: {exception_text(exc)}", to_stderr=True)
        data = {}
    if isinstance(data, dict):
        for country, entry in data.items():
            if not isinstance(entry, dict) or not isinstance(entry.get("stores"), dict):
                continue
            stores = {
                str(number): name for number, name in entry["stores"].items()
                if str(number).isdigit() and isinstance(name, str)
            }
            cache[str(country).lower()] = {
                "fetched_at": _finite_float_or_none(entry.get("fetched_at")),
                "stores": stores,
            }
    STORE_CATALOG_CACHE = cache
    return cache


def cached_store_catalog(country) -> "dict | None":
    """Saved store list of the country (regardless of age) or None."""
    entry = load_store_catalog_cache().get(str(country).lower())
    return entry["stores"] if entry else None


def fetch_store_catalog(country) -> dict:
    """Fetches the country's store list from ikea.com (separate, short session).
    HTTP error, bad format or empty list -> RuntimeError."""
    url = STORE_CATALOG_URL.format(
        country=country, language=market_language(country) or "en"
    )
    headers = {
        "accept-language": accept_language_header(country),
        "referer": f"https://www.ikea.com/{ikea_site_path(country)}/",
        "sec-fetch-site": "same-origin",
    }
    with new_http_session() as session:
        resp = session.get(url, headers=headers, timeout=REQUEST_TIMEOUT)
    if resp.status_code != 200:
        raise RuntimeError(f"IKEA store list ({country.upper()}): HTTP {resp.status_code}")
    try:
        stores = parse_store_catalog(resp.json())
    except ValueError as exc:
        raise RuntimeError(
            f"IKEA store list ({country.upper()}): {exception_text(exc)}"
        ) from None
    if not stores:
        raise RuntimeError(f"IKEA store list ({country.upper()}) is empty")
    return stores


def get_store_catalog(country, now=None) -> tuple:
    """(stores, error): the country's store list from memory if it is younger
    than STORE_CATALOG_MAX_AGE_SECONDS, otherwise fetched from ikea.com and saved.
    If fetching fails (or a backoff after 403/429 is active - then no
    request is made), returns the older saved list or None and an error description."""
    country = str(country).lower()
    now = time.time() if now is None else now
    cache = load_store_catalog_cache()
    entry = cache.get(country)
    if entry and entry["fetched_at"] is not None and 0 <= now - entry["fetched_at"] < STORE_CATALOG_MAX_AGE_SECONDS:
        return entry["stores"], None
    stale = entry["stores"] if entry else None
    if blocking_backoff_active() is not None:
        return stale, tr("catalog.backoff_active")
    try:
        stores = fetch_store_catalog(country)
    except Exception as exc:
        log(f"Failed to fetch the store list ({country}): {exception_text(exc)}", to_stderr=True)
        return stale, sanitize_error_description(exception_text(exc))
    cache[country] = {"fetched_at": now, "stores": stores}
    try:
        atomic_write_json(STORE_CATALOG_FILE, cache)
    except OSError as exc:
        log(f"Error writing {STORE_CATALOG_FILE}: {exception_text(exc)}", to_stderr=True)
    return stores, None


# ---------------- HTTP SESSION (impersonate + headers) ----------------

# Session of the current check - set and closed by fetch_all_offers().
CURRENT_HTTP_SESSION = None


def new_http_session():
    """New curl_cffi session with Chrome impersonation and request headers.
    All pages of all stores in one cycle go through one session: one
    TLS connection and shared cookies, like in a browser. Each cycle gets
    a new session, so cookies from a rejected request do not carry over to
    the next cycle."""
    return requests.Session(impersonate=IMPERSONATE_TARGET, headers=REQUEST_HEADERS)


# ---------------- IKEA API ----------------

def dump_raw(data) -> None:
    try:
        with open(RAW_DUMP_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


class BlockedByServerError(RuntimeError):
    """HTTP 403/429 (block/rate limit). It is not retried in
    fetch_page_with_retry(); it only ends fetching, and the cycle reacts
    with a global backoff. retry_after_seconds is the parsed Retry-After
    header from the server (None if missing or invalid)."""

    def __init__(self, status_code: int, message: str, retry_after_seconds: "float | None" = None):
        super().__init__(message)
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds


def parse_retry_after_header(raw_value) -> "float | None":
    """Parses Retry-After (RFC 9110): seconds or an HTTP date. An invalid,
    empty, negative or past value -> None. Never raises, so as not to
    interrupt 403/429 handling."""
    if raw_value is None:
        return None
    value = str(raw_value).strip()
    if not value:
        return None

    # Format 1: number of seconds.
    try:
        seconds = float(value)
    except ValueError:
        pass
    else:
        if seconds >= 0 and math.isfinite(seconds):
            return seconds
        return None

    # Format 2: HTTP date.
    try:
        target_dt = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if target_dt is None:
        return None
    if target_dt.tzinfo is None:
        target_dt = target_dt.replace(tzinfo=timezone.utc)

    delta_seconds = (target_dt - datetime.now(timezone.utc)).total_seconds()
    if delta_seconds < 0 or not math.isfinite(delta_seconds):
        return None
    return delta_seconds


def fetch_page_with_retry(store_id: str, page: int) -> dict:
    """One page of a store's offers via the current cycle's session (see
    fetch_all_offers() and new_http_session()). store_id is a key from STORE_IDS
    ("294" or "de:324"): the API gets only the number and the store country's language."""
    session = CURRENT_HTTP_SESSION
    if session is None:
        raise RuntimeError(
            "No HTTP session - fetch_page_with_retry() works only within "
            "fetch_all_offers()."
        )
    country, number = store_ref_parts(store_id)
    params = {
        "languageCode": market_language(country) or "en",
        "size": PAGE_SIZE,
        "storeIds": number,
        "page": str(page),
    }
    request_kwargs = {"params": params, "timeout": REQUEST_TIMEOUT}
    accept_language = accept_language_header(country)
    if accept_language != REQUEST_HEADERS["accept-language"]:
        # Headers are set on the session; for a store in another country only the language changes.
        request_kwargs["headers"] = {"accept-language": accept_language}

    last_error = None
    for attempt in range(MAX_RETRIES + 1):
        try:
            resp = session.get(API_URL, **request_kwargs)
        except Exception as exc:
            last_error = exc
        else:
            if resp.status_code == 200:
                return resp.json()
            if resp.status_code in BLOCKING_STATUS_CODES:
                # No immediate retry (see BlockedByServerError).
                retry_after = parse_retry_after_header(resp.headers.get("retry-after"))
                raise BlockedByServerError(
                    resp.status_code,
                    f"HTTP {resp.status_code} (store {store_id}, page {page}): {resp.text[:300]}",
                    retry_after_seconds=retry_after,
                )
            if resp.status_code not in RETRYABLE_STATUS_CODES:
                raise RuntimeError(
                    f"HTTP {resp.status_code} (store {store_id}, page {page}): {resp.text[:300]}"
                )
            last_error = RuntimeError(f"HTTP {resp.status_code}, retrying")

        if attempt < MAX_RETRIES:
            delay = RETRY_BASE_DELAY * (2 ** attempt) + random.uniform(0, 1)
            time.sleep(delay)

    raise RuntimeError(
        f"Failed to fetch data after {MAX_RETRIES + 1} attempts "
        f"(store {store_id}, page {page}): {last_error}"
    )


def fetch_store_offers(store_id: str) -> list:
    all_content = []
    page = 0
    is_last = total_pages = None

    while page < MAX_PAGES:
        data = fetch_page_with_retry(store_id, page)

        if not isinstance(data, dict):
            raise RuntimeError(f"JSON response is not an object (store {store_id}, page {page}).")

        content = data.get("content")
        if not isinstance(content, list):
            raise RuntimeError(
                f"Missing 'content' list (store {store_id}, page {page}). "
                f"Keys: {list(data.keys())[:20]}"
            )

        # Dump before the format check - so after an API change there is
        # something to inspect in RAW_DUMP_FILE.
        if page == 0:
            meta = {k: v for k, v in data.items() if k != "content"}
            dump_raw({"store_id": store_id, "page0_metadata": meta, "content": content})

        # Without this, a schema change (e.g. different field names) would silently
        # give zero matches; as a store error it reaches the monitor failure alert.
        if content and not any(_looks_like_api_product(item) for item in content):
            first = content[0]
            first_keys = list(first.keys())[:10] if isinstance(first, dict) else type(first).__name__
            raise RuntimeError(
                f"Unexpected API response format (store {store_id}, page {page}): "
                "no 'content' element has a 'title' field and an 'offers' list. "
                f"Keys of the first element: {first_keys}"
            )

        all_content.extend(content)

        is_last = data.get("last")
        total_pages = data.get("totalPages")
        if is_last is True:
            break
        if total_pages is not None and page + 1 >= total_pages:
            break
        if not content or len(content) < int(PAGE_SIZE):
            break

        page += 1

    if page >= MAX_PAGES:
        # The loop hit the limit without an end signal from the API.
        log(
            f"WARNING: store {store_id}: reached the MAX_PAGES={MAX_PAGES} page limit, "
            f"but the API indicates more (last={is_last}, totalPages={total_pages}) - "
            "results are incomplete.",
            to_stderr=True,
        )

    return all_content


def _looks_like_api_product(item) -> bool:
    """A 'content' element in the known format: a dict with 'title' and an 'offers' list."""
    return isinstance(item, dict) and "title" in item and isinstance(item.get("offers"), list)


def fetch_all_offers() -> tuple:
    """Fetches offers from all STORE_IDS; an error in one store does not
    interrupt the cycle. Returns (content, store_errors), where store_errors is
    {store_id: exception} - the original exceptions, to recognise 403/429."""
    global CURRENT_HTTP_SESSION
    all_content = []
    store_errors = {}
    stores_with_offers = []
    with new_http_session() as session:
        CURRENT_HTTP_SESSION = session
        try:
            for i, store_id in enumerate(STORE_IDS):
                try:
                    store_content = fetch_store_offers(store_id)
                    all_content.extend(store_content)
                    if store_content:
                        stores_with_offers.append(store_id)
                except Exception as exc:
                    log(f"Error fetching store {store_id}: {exc}", to_stderr=True)
                    store_errors[store_id] = exc
                if i < len(STORE_IDS) - 1:
                    time.sleep(random.uniform(*STORE_JITTER_RANGE))
            # Only when IKEA is not blocking - otherwise more requests make things worse.
            if not any(isinstance(exc, BlockedByServerError) for exc in store_errors.values()):
                learn_store_slugs(stores_with_offers)
        finally:
            CURRENT_HTTP_SESSION = None
    return all_content, store_errors


# ---------------- STORE SLUGS FROM THE API (reservation links) ----------------
# {store key: {"slug": slug or None, "checked_at": time}} - in memory
# and in STORE_SLUGS_FILE. None = not loaded from disk yet.
STORE_SLUG_CACHE = None


def load_store_slug_cache() -> dict:
    """STORE_SLUGS_FILE in memory (loaded once); bad entries are skipped."""
    global STORE_SLUG_CACHE
    if STORE_SLUG_CACHE is not None:
        return STORE_SLUG_CACHE
    cache = {}
    try:
        with open(STORE_SLUGS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError) as exc:
        log(f"Error reading {STORE_SLUGS_FILE}: {exception_text(exc)}", to_stderr=True)
        data = {}
    if isinstance(data, dict):
        for key, entry in data.items():
            if not isinstance(entry, dict):
                continue
            slug = entry.get("slug")
            cache[str(key)] = {
                "slug": slug if isinstance(slug, str) and slug else None,
                "checked_at": _finite_float_or_none(entry.get("checked_at")),
            }
    STORE_SLUG_CACHE = cache
    return cache


def learned_store_slug(key) -> "str | None":
    entry = load_store_slug_cache().get(str(key))
    return entry["slug"] if entry else None


def store_needs_slug_lookup(key, now=None) -> bool:
    """Whether the store slug must be learned from the API: it is missing from
    STORE_URL_SLUGS, the built-in list and STORE_SLUGS_FILE, and the last attempt was long ago."""
    country, number = store_ref_parts(key)
    if resolve_store_slug(number, country):
        return False
    entry = load_store_slug_cache().get(str(key))
    if not entry or entry["checked_at"] is None:
        return True
    now = time.time() if now is None else now
    return not 0 <= now - entry["checked_at"] < STORE_SLUG_RETRY_SECONDS


def extract_store_slug(data) -> "str | None":
    """Store slug from the first offer link in the OFFERS_PUBLIC_URL response
    (without % encoding, e.g. 'wrocław'); no link -> None."""
    content = data.get("content") if isinstance(data, dict) else None
    if not isinstance(content, list):
        return None
    for item in content:
        url = item.get("url") if isinstance(item, dict) else None
        if not isinstance(url, str) or not url.startswith("https://www.ikea.com/"):
            continue
        match = STORE_SLUG_FROM_URL_PATTERN.search(url)
        if match:
            slug = urllib.parse.unquote(match.group(1)).strip()
            if slug and len(slug) <= 100:
                return slug
    return None


def fetch_store_slug(key) -> "str | None":
    """One request to OFFERS_PUBLIC_URL via the current cycle's session.
    HTTP or connection error -> RuntimeError."""
    session = CURRENT_HTTP_SESSION
    if session is None:
        raise RuntimeError("No HTTP session - fetch_store_slug() works only within fetch_all_offers().")
    country, number = store_ref_parts(key)
    url = OFFERS_PUBLIC_URL.format(country=country, language=market_language(country) or "en")
    kwargs = {"params": {"size": "5", "stores": number, "page": "0"}, "timeout": REQUEST_TIMEOUT}
    accept_language = accept_language_header(country)
    if accept_language != REQUEST_HEADERS["accept-language"]:
        kwargs["headers"] = {"accept-language": accept_language}
    resp = session.get(url, **kwargs)
    if resp.status_code != 200:
        raise RuntimeError(f"HTTP {resp.status_code}")
    return extract_store_slug(resp.json())


def learn_store_slugs(store_keys, now=None) -> None:
    """Learns the slugs of stores (with offers in this cycle) that the script
    does not know yet, and saves them in STORE_SLUGS_FILE. An add-on for links: an error is
    only logged, stops further attempts in this cycle and does not affect the
    result of the offer check."""
    now = time.time() if now is None else now
    pending = [key for key in store_keys if store_needs_slug_lookup(key, now)]
    if not pending:
        return
    cache = load_store_slug_cache()
    for key in pending:
        time.sleep(random.uniform(*STORE_JITTER_RANGE))
        try:
            slug = fetch_store_slug(key)
        except Exception as exc:
            log(
                f"Failed to learn the address of store {key} for reservation links: "
                f"{exception_text(exc)} - will retry in the next cycle.",
                to_stderr=True,
            )
            break
        cache[str(key)] = {"slug": slug, "checked_at": now}
        if slug:
            log(f"Store {key}: address for reservation links '{slug}'.")
    try:
        atomic_write_json(STORE_SLUGS_FILE, cache)
    except OSError as exc:
        log(f"Error writing {STORE_SLUGS_FILE}: {exception_text(exc)}", to_stderr=True)


def matching_term_rules(product: dict) -> list:
    """(limit, currency) of every keyword that occurs in the title + description
    (see SEARCH_TERM_LIMITS); empty list = no keyword matches."""
    haystack = normalize_text(f"{product.get('title', '')} {product.get('description', '')}")
    limits = SEARCH_TERM_LIMITS
    if len(limits) != len(NORMALIZED_TERMS):
        limits = [(None, None)] * len(NORMALIZED_TERMS)
    if MATCH_WHOLE_WORDS:
        hits = [bool(pattern.search(haystack)) for pattern in WHOLE_WORD_TERM_PATTERNS]
    else:
        hits = [term in haystack for term in NORMALIZED_TERMS]
    return [limit for limit, hit in zip(limits, hits) if hit]


def product_matches_text(product: dict) -> bool:
    """Match by keywords (title + description)."""
    return bool(matching_term_rules(product))


def product_max_price(currency, term_rules, matched_by_article_number: bool):
    """Price limit for a product: the most permissive limit of everything that
    matched it. A keyword with its own limit (in its currency, or in any
    currency when it has none) uses that limit; an article number and a keyword
    without one use MAX_PRICE_<CURRENCY>/MAX_PRICE. None = no limit."""
    general = max_price_for_currency(currency)
    offer_currency = str(currency).upper() if currency else None
    candidates = [general] if matched_by_article_number or not term_rules else []
    for limit, limit_currency in term_rules:
        if limit is not None and limit_currency in (None, offer_currency):
            candidates.append(limit)
        else:
            candidates.append(general)
    if any(candidate is None for candidate in candidates):
        return None
    return max(candidates)


def product_matches_article_number(product: dict) -> bool:
    """Match by article number from SEARCH_ARTICLE_NUMBERS."""
    raw_article_numbers = product.get("articleNumbers") or []
    normalized_article_numbers = {normalize_article_number(an) for an in raw_article_numbers}
    return any(an in normalized_article_numbers for an in SEARCH_ARTICLE_NUMBERS)


def product_matches(product: dict) -> bool:
    return product_matches_text(product) or product_matches_article_number(product)


def product_excluded(product: dict) -> bool:
    if not NORMALIZED_EXCLUDE:
        return False
    haystack = normalize_text(f"{product.get('title', '')} {product.get('description', '')}")
    return any(term in haystack for term in NORMALIZED_EXCLUDE)


def resolve_store_slug(store_id, country=None) -> str | None:
    """Store slug for the reservation link; STORE_URL_SLUGS takes precedence,
    then the country's built-in list (BUILTIN_STORES, for now only Poland),
    and finally the slug learned from the API (learn_store_slugs())."""
    country = COUNTRY if country is None else str(country).lower()
    key = store_key(country, store_id)
    slug = STORE_URL_SLUGS.get(key)
    if slug:
        return slug
    info = BUILTIN_STORES.get(country, {}).get(str(store_id))
    if info:
        return info["slug"]
    # The API may return the number without leading zeros ('66' instead of '066').
    return learned_store_slug(key) or learned_store_slug(store_key_for_api_store_id(store_id))


def build_offer_reservation_link(store_id, offer_number, country=None) -> str | None:
    """Link to the offer: <second_hand_page_url()>#/<slug>/<offerNumber>.
    "+" (space separator in the slug) stays unencoded, Polish characters are
    encoded. No offer_number or slug -> None (instead of a misleading link).
    store_id is the store number from the API, country - its country (default COUNTRY)."""
    if not offer_number:
        return None
    country = COUNTRY if country is None else str(country).lower()
    slug = resolve_store_slug(store_id, country)
    if not slug:
        return None
    encoded_slug = urllib.parse.quote(str(slug), safe="+")
    encoded_offer = urllib.parse.quote(str(offer_number), safe="+")
    return f"{second_hand_page_url(country)}#/{encoded_slug}/{encoded_offer}"


def offer_country(offer: dict) -> str:
    """Country of the offer; offers saved by an older version (without the field) - COUNTRY."""
    country = offer.get("country")
    if isinstance(country, str) and COUNTRY_CODE_PATTERN.fullmatch(country):
        return country.lower()
    return COUNTRY


def offer_store_name(offer: dict) -> str:
    """Store name of the offer (or of the shared fields of an offer group)."""
    return store_display_name(offer.get("store_id"), offer_country(offer))


def calc_discount_percent(price, original_price):
    if not price or not original_price or original_price <= 0:
        return None
    return round((original_price - price) / original_price * 100)


def flatten_matching_offers(content: list) -> list:
    result = []
    for product in content:
        # An article number is entered deliberately, so KEYWORDS_EXCLUDE (a filter for
        # accidental keyword hits) does not apply to it.
        matched_by_article_number = product_matches_article_number(product)
        term_rules = matching_term_rules(product)
        if not matched_by_article_number:
            if product_excluded(product) or not term_rules:
                continue

        original_price = product.get("originalPrice")
        article_numbers = product.get("articleNumbers")
        store_id = product.get("storeId")
        country = country_for_api_store_id(store_id)
        max_price = product_max_price(
            product.get("currency"), term_rules, matched_by_article_number
        )

        for offer in product.get("offers", []):
            price = offer.get("price")
            discount_percent = calc_discount_percent(price, original_price)

            if MIN_DISCOUNT_PERCENT is not None:
                if discount_percent is None or discount_percent < MIN_DISCOUNT_PERCENT:
                    continue
            if max_price is not None:
                if price is None or price > max_price:
                    continue

            offer_number = offer.get("offerNumber")
            reservation_link = build_offer_reservation_link(store_id, offer_number, country)

            result.append({
                "offer_uuid": offer.get("offerUuid"),
                "offer_number": offer_number,
                "title": product.get("title"),
                "description": product.get("description"),
                "article_numbers": article_numbers,
                "currency": product.get("currency"),
                "price": price,
                "original_price": original_price,
                "discount_percent": discount_percent,
                "condition": offer.get("productConditionTitle"),
                "condition_desc": offer.get("productConditionDescription"),
                "reason_discount": offer.get("reasonDiscount"),
                "additional_info": offer.get("additionalInfo"),
                "hero_image": product.get("heroImage"),
                "store_id": store_id,
                "country": country,
                "reservation_link": reservation_link,
            })
    return result


def _offer_group_key(o: dict) -> tuple:
    """Offers are in one group only if all shared fields are identical.
    article_numbers is sorted, because the order from the API may vary."""
    an = tuple(sorted(o.get("article_numbers") or []))
    return (
        o.get("title"),
        o.get("description"),
        an,
        o.get("currency"),
        o.get("price"),
        o.get("original_price"),
        o.get("discount_percent"),
        o.get("condition"),
        o.get("condition_desc"),
        o.get("reason_discount"),
        o.get("additional_info"),
        o.get("hero_image"),
        o.get("store_id"),
        o.get("country"),
    )


def group_offers_for_notification(offers: list) -> list:
    """Groups offers (only for the notification text), preserving
    order. Returns a list of {"shared": {shared fields}, "items": [{offer_uuid,
    offer_number, reservation_link}, ...]}."""
    groups: dict = {}
    for o in offers:
        key = _offer_group_key(o)
        if key not in groups:
            groups[key] = {
                "shared": {
                    "title": o.get("title"),
                    "description": o.get("description"),
                    "article_numbers": o.get("article_numbers"),
                    "currency": o.get("currency"),
                    "price": o.get("price"),
                    "original_price": o.get("original_price"),
                    "discount_percent": o.get("discount_percent"),
                    "condition": o.get("condition"),
                    "condition_desc": o.get("condition_desc"),
                    "reason_discount": o.get("reason_discount"),
                    "additional_info": o.get("additional_info"),
                    "hero_image": o.get("hero_image"),
                    "store_id": o.get("store_id"),
                    "country": o.get("country"),
                },
                "items": [],
            }
        groups[key]["items"].append({
            "offer_uuid": o.get("offer_uuid"),
            "offer_number": o.get("offer_number"),
            "reservation_link": o.get("reservation_link"),
        })
    return list(groups.values())


def load_seen_state() -> dict:
    """Per-channel offer delivery state: 'seen' (UUIDs delivered by all
    active channels) and 'pending' ({uuid: [channels that have already
    delivered]}). Old file without 'pending' -> empty dict."""
    if not os.path.exists(STATE_FILE):
        return {"seen": set(), "pending": {}}
    with open(STATE_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)
    return {
        "seen": set(data.get("seen", [])),
        "pending": {
            uuid: list(channels)
            for uuid, channels in (data.get("pending") or {}).items()
        },
    }


def save_seen_state(seen: set, pending: dict) -> None:
    """Atomically saves 'seen' and 'pending'."""
    _write_seen_state(seen, pending)


def _write_seen_state(seen: set, pending: dict) -> None:
    """Atomic write (see atomic_write_json()); an empty pending is omitted."""
    payload = {"seen": sorted(seen)}
    if pending:
        payload["pending"] = {
            uuid: sorted(channels)
            for uuid, channels in pending.items()
        }
    atomic_write_json(STATE_FILE, payload)


# Offer fields in LAST_MATCHES_FILE - only what /oferty needs.
LAST_MATCHES_TEXT_FIELDS = (
    "title", "description", "currency", "condition", "store_id",
    "offer_number", "reservation_link", "offer_uuid", "country",
)
LAST_MATCHES_NUMBER_FIELDS = ("price", "original_price", "discount_percent")


def save_last_matches(matching_offers: list, incomplete_store_ids, checked_at: float) -> None:
    """Atomic write of the last check's matches; incomplete_store_ids
    are the stores that could not be fetched in this cycle."""
    fields = LAST_MATCHES_TEXT_FIELDS + LAST_MATCHES_NUMBER_FIELDS
    payload = {
        "checked_at": checked_at,
        "incomplete_store_ids": [str(store_id) for store_id in incomplete_store_ids],
        "offers": [{field: offer.get(field) for field in fields} for offer in matching_offers],
    }
    atomic_write_json(LAST_MATCHES_FILE, payload)


def _sanitize_last_match_offer(raw: dict) -> dict:
    """Offer from LAST_MATCHES_FILE with safe types: text or None,
    a finite number or None - so that manual editing of the file cannot inject
    HTML or break /oferty."""
    offer = {}
    for field in LAST_MATCHES_TEXT_FIELDS:
        value = raw.get(field)
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            value = None
        offer[field] = None if value is None else str(value)
    for field in LAST_MATCHES_NUMBER_FIELDS:
        value = raw.get(field)
        if isinstance(value, int) and not isinstance(value, bool):
            offer[field] = value
        else:
            offer[field] = _finite_float_or_none(value)
    return offer


def load_last_matches() -> "dict | None":
    """Saved matches or None if the file does not exist. Unreadable file ->
    OSError/ValueError; invalid fields are skipped or reset."""
    if not os.path.exists(LAST_MATCHES_FILE):
        return None
    with open(LAST_MATCHES_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("file does not contain a JSON object")
    raw_offers = data.get("offers")
    raw_incomplete = data.get("incomplete_store_ids")
    return {
        "checked_at": _finite_float_or_none(data.get("checked_at")),
        "incomplete_store_ids": [
            str(store_id) for store_id in raw_incomplete
            if isinstance(store_id, (str, int)) and not isinstance(store_id, bool)
        ] if isinstance(raw_incomplete, list) else [],
        "offers": [
            _sanitize_last_match_offer(offer) for offer in raw_offers
            if isinstance(offer, dict)
        ] if isinstance(raw_offers, list) else [],
    }


def record_last_matches(matching_offers: list, incomplete_store_ids) -> None:
    """Saves the cycle's matches; an error goes only to the log - /oferty is an add-on and
    must not change the exit code or the cycle result for the 'health' block."""
    try:
        save_last_matches(matching_offers, incomplete_store_ids, time.time())
    except Exception as exc:
        log(
            f"Error saving the last matches ({LAST_MATCHES_FILE}): {exception_text(exc)}",
            to_stderr=True,
        )


def format_offer_group_email(group: dict) -> str:
    """Formats an offer group for e-mail: shared description + list of items."""
    s = group["shared"]
    discount_txt = f"{s['discount_percent']}%" if s.get("discount_percent") is not None else tr("notify.value.na")
    lines = [
        tr("notify.email.product", title=s["title"], description=s["description"]),
        tr(
            "notify.email.price",
            price=s["price"],
            currency=s["currency"],
            original_price=s["original_price"],
            discount=discount_txt,
        ),
        tr("notify.email.condition", condition=s["condition"], condition_desc=s.get("condition_desc", "")),
        tr("notify.email.reason_discount", reason=s.get("reason_discount", "")),
        tr("notify.email.additional_info", info=s.get("additional_info", "")),
        tr("notify.email.article_numbers", article_numbers=", ".join(s.get("article_numbers") or [])),
        tr("notify.email.store", store_id=s["store_id"], store_name=offer_store_name(s)),
        tr("notify.email.image", image=s.get("hero_image", "")),
    ]
    items = group["items"]
    if len(items) == 1:
        item = items[0]
        lines.append(tr("notify.email.offer_number", offer_number=item["offer_number"]))
        if item.get("reservation_link"):
            lines.append(tr("notify.email.reservation_link", link=item["reservation_link"]))
        else:
            lines.append(tr("notify.email.reservation_hint"))
    else:
        lines.append(tr_n("notify.email.items_count", len(items)))
        for item in items:
            if item.get("reservation_link"):
                lines.append("  - " + tr(
                    "notify.email.item_link",
                    offer_number=item["offer_number"],
                    link=item["reservation_link"],
                ))
            else:
                lines.append("  - " + tr("notify.email.item_no_link", offer_number=item["offer_number"]))
    return "\n".join(lines)


def deliver_email_message(subject: str, body: str) -> None:
    """Sends a single plain-text message via the configured SMTP (shared by
    offer notifications and access alerts)."""
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = EMAIL_FROM
    msg["To"] = EMAIL_TO
    msg.set_content(body)

    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=SMTP_TIMEOUT) as server:
        server.ehlo()
        if USE_AUTH:
            tls_context = ssl.create_default_context()
            if not VERIFY_TLS:
                tls_context.check_hostname = False
                tls_context.verify_mode = ssl.CERT_NONE
            server.starttls(context=tls_context)
            server.ehlo()
            server.login(SMTP_USER, SMTP_PASS)
        server.send_message(msg)


def send_email(new_offers) -> None:
    groups = group_offers_for_notification(new_offers)
    titles = ", ".join(sorted({g["shared"]["title"] for g in groups if g["shared"].get("title")}))
    subject = tr("notify.email.subject", titles=titles)

    blocks = [format_offer_group_email(g) for g in groups]
    countries = sorted({offer_country(o) for o in new_offers}) or [COUNTRY]
    body = (
        tr("notify.email.intro", search_terms=", ".join(SEARCH_TERMS)) + "\n\n"
        + "\n\n".join(blocks)
        + "\n\n" + tr("notify.email.check_page") + "\n"
        + "\n".join(second_hand_page_url(country) for country in countries)
    )

    deliver_email_message(subject, body)


def escape_html(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def escape_html_attr(text: str) -> str:
    """Like escape_html(), but also escapes quotes - for use in HTML
    attributes (e.g. href="...")."""
    return escape_html(text).replace('"', "&quot;").replace("'", "&#39;")


def _safe_truncate_html(raw_text: str, max_escaped_len: int) -> str:
    """Truncates raw text so that after escape_html() (with '…') it fits in
    max_escaped_len. Cutting before escaping never splits an entity or tag."""
    if not raw_text or max_escaped_len <= 0:
        return ""

    escaped = escape_html(raw_text)
    if len(escaped) <= max_escaped_len:
        return escaped

    ellipsis = "…"
    ellipsis_len = len(escape_html(ellipsis))  # len("…") == 1
    if max_escaped_len <= ellipsis_len:
        return ellipsis[:max_escaped_len]

    target_len = max_escaped_len - ellipsis_len

    # Binary search on the number of raw text characters
    low = 0
    high = len(raw_text)
    best_len = 0
    while low <= high:
        mid = (low + high) // 2
        candidate = raw_text[:mid]
        if len(escape_html(candidate)) <= target_len:
            best_len = mid
            low = mid + 1
        else:
            high = mid - 1

    return escape_html(raw_text[:best_len]) + ellipsis


def _format_meta_line_telegram(shared: dict) -> str:
    currency = escape_html(str(shared["currency"])) if shared.get("currency") is not None else ""
    not_available = escape_html(tr("notify.value.na"))
    condition = escape_html(str(shared["condition"])) if shared.get("condition") is not None else not_available
    price_txt = escape_html(str(shared["price"])) if shared.get("price") is not None else not_available
    original_price_txt = escape_html(str(shared["original_price"])) if shared.get("original_price") is not None else not_available
    discount_txt = f"{shared['discount_percent']}%" if shared.get("discount_percent") is not None else not_available
    if shared.get("store_id"):
        store_name = escape_html(offer_store_name(shared))
    else:
        store_name = escape_html(tr("notify.value.none"))

    return tr(
        "notify.telegram.meta_line",
        store_name=store_name,
        price=price_txt,
        currency=currency,
        original_price=original_price_txt,
        discount=discount_txt,
        condition=condition,
    )


def _minimal_group_header_telegram(shared: dict) -> str:
    """Shortest possible header (title '…', no description) - used to check
    whether a single offer fits in a message at all."""
    meta_line = _format_meta_line_telegram(shared)
    return f"<b>…</b>\n{meta_line}"


def _format_group_header_telegram(shared: dict, max_len: int = None) -> str:
    """Group header for Telegram. With max_len it shortens the description
    first and the title only as a last resort - always before HTML escaping."""
    raw_title = str(shared.get("title") or "")
    raw_desc = str(shared.get("description") or "")
    meta_line = _format_meta_line_telegram(shared)

    safe_title = escape_html(raw_title)
    safe_desc = escape_html(raw_desc)

    if raw_desc:
        full_header = f"<b>{safe_title}</b> — {safe_desc}\n{meta_line}"
    else:
        full_header = f"<b>{safe_title}</b>\n{meta_line}"

    if max_len is None or len(full_header) <= max_len:
        return full_header

    # Too long: shorten the description, keeping the full title.
    prefix = f"<b>{safe_title}</b>"
    if raw_desc:
        overhead = len(prefix) + len(" — \n") + len(meta_line)
        avail_desc = max_len - overhead
        if avail_desc >= 5:
            short_desc = _safe_truncate_html(raw_desc, avail_desc)
            if short_desc:
                candidate = f"{prefix} — {short_desc}\n{meta_line}"
                if len(candidate) <= max_len:
                    return candidate

    # Description does not fit: drop it, keep the (possibly shortened) title.
    overhead = len("<b></b>\n") + len(meta_line)
    avail_title = max_len - overhead
    if avail_title >= 1:
        short_title = _safe_truncate_html(raw_title, avail_title)
        candidate = f"<b>{short_title}</b>\n{meta_line}"
        if len(candidate) <= max_len:
            return candidate

    short_title = _safe_truncate_html(raw_title, max(1, avail_title))
    return f"<b>{short_title}</b>\n{meta_line}"


def _format_offer_item_telegram(item: dict) -> str:
    """Formats a single offer item (number + link) for Telegram."""
    offer_number = item.get("offer_number")
    offer_number_txt = escape_html(str(offer_number)) if offer_number else escape_html(tr("notify.value.none"))
    if item.get("reservation_link"):
        safe_link = escape_html_attr(item["reservation_link"])
        return "• " + tr("notify.telegram.item_link", offer_number=offer_number_txt, link=safe_link)
    else:
        return "• " + tr("notify.telegram.item_no_link", offer_number=offer_number_txt)


# The Telegram API limit is 4096 characters; we use a safety margin.
TELEGRAM_MESSAGE_CHAR_LIMIT = 4096
TELEGRAM_SAFE_LIMIT = 4000


def telegram_preview_image_url(shared: dict) -> "str | None":
    """Product image (hero_image) for the link preview, or None - then
    Telegram shows a preview of the first link in the text."""
    url = shared.get("hero_image")
    if isinstance(url, str) and url.startswith("https://"):
        return url
    return None


def split_telegram_messages(groups: list) -> list:
    """Only the message texts from split_telegram_messages_with_previews()."""
    return [text for text, _ in split_telegram_messages_with_previews(groups)]


def split_telegram_messages_with_previews(groups: list) -> list:
    """Splits offer groups into ready Telegram HTML messages and returns a list
    of (text, image URL of the first group in the message or None). Guarantees:
    - no message exceeds TELEGRAM_SAFE_LIMIT;
    - every offer (number + full link) is in exactly one message, and the
      split never cuts a tag, an entity or an offer line;
    - the full title has priority: a group that is too large is split into
      several messages with a repeated continuation header
      (notify.telegram.continued); the description is
      shortened first, the title only as a last resort, always before HTML
      escaping;
    - an offer line that does not fit even with the minimal header raises
      ValueError before anything is sent."""
    if not groups:
        return []

    banner = tr("notify.telegram.banner")
    continued_label = tr("notify.telegram.continued")
    separator = "\n\n"

    # Pre-validation: every offer must fit together with the minimal header.
    for group in groups:
        shared = group["shared"]
        min_hdr = _minimal_group_header_telegram(shared)
        min_overhead = len(banner) + len(separator) + len(min_hdr) + len("\n")
        if len(group["items"]) > 1:
            min_overhead += len(continued_label) + len("\n")

        for item in group["items"]:
            item_line = _format_offer_item_telegram(item)
            if len(item_line) + min_overhead > TELEGRAM_SAFE_LIMIT:
                offer_num = item.get("offer_number") or item.get("offer_uuid") or "none"
                raise ValueError(
                    f"Offer line {offer_num} is too long ({len(item_line)} chars) "
                    f"to fit in the Telegram message limit ({TELEGRAM_SAFE_LIMIT} chars) "
                    f"even with the minimal header."
                )

    messages = []
    current_parts = [banner]
    current_len = len(banner)
    # Message preview = image of the first group in this message.
    current_preview = None

    for group in groups:
        shared = group["shared"]
        items = group["items"]
        item_lines = [_format_offer_item_telegram(item) for item in items]
        group_preview = telegram_preview_image_url(shared)

        if len(items) == 1:
            items_overhead = len("\n") + len(item_lines[0])
            count_label = ""
        else:
            count_label = tr_n("notify.telegram.items_count", len(items))
            items_overhead = len("\n") + len(count_label) + sum(1 + len(l) for l in item_lines)

        full_hdr = _format_group_header_telegram(shared)
        full_hdr_len = len(full_hdr)

        # Attempt 1: whole group with full header appended to the current message.
        avail_space_in_current = TELEGRAM_SAFE_LIMIT - current_len - len(separator)
        if items_overhead + full_hdr_len <= avail_space_in_current:
            if len(items) == 1:
                full_group_block = f"{full_hdr}\n{item_lines[0]}"
            else:
                full_group_block = f"{full_hdr}\n{count_label}\n" + "\n".join(item_lines)

            if current_len + len(separator) + len(full_group_block) <= TELEGRAM_SAFE_LIMIT:
                if len(current_parts) == 1:
                    current_preview = group_preview
                current_parts.append(full_group_block)
                current_len += len(separator) + len(full_group_block)
                continue

        # Attempt 2: it does not fit - close the current message (if non-empty).
        if len(current_parts) > 1:
            messages.append(("\n\n".join(current_parts), current_preview))
            current_parts = [banner]
            current_len = len(banner)

        # Attempt 3: whole group with full header in a new message.
        avail_space_fresh = TELEGRAM_SAFE_LIMIT - len(banner) - len(separator)
        if items_overhead + full_hdr_len <= avail_space_fresh:
            if len(items) == 1:
                full_group_block = f"{full_hdr}\n{item_lines[0]}"
            else:
                full_group_block = f"{full_hdr}\n{count_label}\n" + "\n".join(item_lines)

            if len(banner) + len(separator) + len(full_group_block) <= TELEGRAM_SAFE_LIMIT:
                current_preview = group_preview
                current_parts.append(full_group_block)
                current_len = len(banner) + len(separator) + len(full_group_block)
                continue

        # Attempt 4: group too large for one message - split its offers.
        if len(current_parts) > 1:
            messages.append(("\n\n".join(current_parts), current_preview))
            current_parts = [banner]
            current_len = len(banner)

        continuation_idx = 0
        while continuation_idx < len(item_lines):
            first_item_line = item_lines[continuation_idx]
            if continuation_idx == 0:
                label = ("\n" + tr_n("notify.telegram.items_count", len(items))) if len(items) > 1 else ""
            else:
                label = "\n" + continued_label

            avail_for_hdr = (
                TELEGRAM_SAFE_LIMIT
                - len(banner)
                - len(separator)
                - len(label)
                - 1
                - len(first_item_line)
            )
            header = _format_group_header_telegram(shared, max_len=avail_for_hdr)
            msg_header = banner + separator + header + label

            msg_parts = [msg_header, first_item_line]
            msg_len = len(msg_header) + 1 + len(first_item_line)
            continuation_idx += 1

            while continuation_idx < len(item_lines):
                next_line = item_lines[continuation_idx]
                if msg_len + 1 + len(next_line) <= TELEGRAM_SAFE_LIMIT:
                    msg_parts.append(next_line)
                    msg_len += 1 + len(next_line)
                    continuation_idx += 1
                else:
                    break

            messages.append(("\n".join(msg_parts), group_preview))

        current_parts = [banner]
        current_len = len(banner)

    if len(current_parts) > 1:
        messages.append(("\n\n".join(current_parts), current_preview))

    # Length invariant - last line of defence before sending.
    for idx, (msg, _) in enumerate(messages, 1):
        if len(msg) > TELEGRAM_SAFE_LIMIT:
            raise ValueError(
                f"Message {idx}/{len(messages)} exceeds the safe limit of "
                f"{TELEGRAM_SAFE_LIMIT} characters (actual length: {len(msg)})."
            )

    return messages


# HTTP 429 from the Bot API: one retry after retry_after (missing -> 5 s). When
# retry_after exceeds 60 s - error without retry, so the cycle is not held
# up (the offers will go out in the next one).
TELEGRAM_RATE_LIMIT_DEFAULT_WAIT_SECONDS = 5
TELEGRAM_RATE_LIMIT_MAX_WAIT_SECONDS = 60
# Pause between messages of one series (Telegram limits to about 1
# message/s per chat).
TELEGRAM_SERIES_DELAY_SECONDS = 1.0


class TelegramApiError(RuntimeError):
    """Bot API error. The message never contains the URL or the bot token."""

    def __init__(self, message: str, status_code: "int | None" = None,
                 retry_after: "float | None" = None):
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after


def _hide_telegram_token(text) -> str:
    """Masks the bot token in case it comes back in an error message - also in
    repr() form (e.g. http.client.InvalidURL shows the URL via repr)."""
    text = str(text)
    if TELEGRAM_BOT_TOKEN:
        for form in (TELEGRAM_BOT_TOKEN, repr(TELEGRAM_BOT_TOKEN)[1:-1]):
            text = text.replace(form, "[hidden]")
    return text


def _telegram_error_details(body: bytes) -> tuple:
    """(description, retry_after) from a Bot API error JSON; missing or
    invalid fields -> None."""
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None, None
    if not isinstance(data, dict):
        return None, None
    description = data.get("description")
    if not isinstance(description, str) or not description.strip():
        description = None
    retry_after = None
    parameters = data.get("parameters")
    if isinstance(parameters, dict):
        value = parameters.get("retry_after")
        if (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
            and value > 0
        ):
            retry_after = float(value)
    return description, retry_after


def telegram_api_call(method: str, payload: dict, timeout: float):
    """POSTs JSON to a Bot API method, returns the 'result' field. Errors come
    as TelegramApiError with the HTTP code and Telegram's description. The URL
    contains the token, so str() and .url of urllib exceptions never reach
    the message."""
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/{method}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
    except urllib.error.HTTPError as exc:
        try:
            error_body = exc.read()
        except Exception:
            error_body = b""
        description, retry_after = _telegram_error_details(error_body)
        message = f"Telegram API ({method}) returned HTTP {exc.code}"
        if description:
            message += f": {_hide_telegram_token(description)}"
        raise TelegramApiError(message, exc.code, retry_after) from None
    except (urllib.error.URLError, OSError) as exc:
        reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
        reason_text = str(reason) or type(reason).__name__
        raise TelegramApiError(
            f"Telegram API ({method}) connection error: {_hide_telegram_token(reason_text)}"
        ) from None
    except Exception as exc:
        # E.g. http.client.InvalidURL - its message contains the URL path with the token.
        raise TelegramApiError(
            f"Telegram API ({method}) call error: "
            f"{_hide_telegram_token(exception_text(exc))}"
        ) from None

    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise TelegramApiError(
            f"Telegram API ({method}) returned a response that is not JSON."
        ) from None
    if not isinstance(data, dict) or data.get("ok") is not True:
        description = data.get("description") if isinstance(data, dict) else None
        raise TelegramApiError(
            f"Telegram API ({method}) returned an error: "
            f"{_hide_telegram_token(description or 'no description')}"
        )
    return data.get("result")


def telegram_send_message(text: str, chat_id=None, preview_url=None, disable_preview=False) -> None:
    """Sends an HTML message. preview_url - image in the link preview (without
    it Telegram takes the first link in the text), disable_preview - no
    preview. After HTTP 429 it waits retry_after and retries once; retry_after
    above TELEGRAM_RATE_LIMIT_MAX_WAIT_SECONDS or SIGTERM during the wait -
    error without retry."""
    payload = {
        "chat_id": chat_id or TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
    }
    # link_preview_options (Bot API 7.0) replaces disable_web_page_preview.
    if disable_preview:
        payload["link_preview_options"] = {"is_disabled": True}
    elif preview_url:
        payload["link_preview_options"] = {"url": preview_url, "prefer_large_media": True}
    try:
        telegram_api_call("sendMessage", payload, REQUEST_TIMEOUT)
        return
    except TelegramApiError as exc:
        if exc.status_code != 429:
            raise
        rate_limit_error = exc

    retry_after = rate_limit_error.retry_after
    if retry_after is not None and retry_after > TELEGRAM_RATE_LIMIT_MAX_WAIT_SECONDS:
        # A retry before retry_after elapses would fail anyway.
        raise TelegramApiError(
            f"{rate_limit_error} (Telegram asked to wait {retry_after:.0f}s - longer than "
            f"{TELEGRAM_RATE_LIMIT_MAX_WAIT_SECONDS}s, no retry)",
            429,
            retry_after,
        )
    delay = retry_after or TELEGRAM_RATE_LIMIT_DEFAULT_WAIT_SECONDS
    log(f"Telegram: send rate limit (HTTP 429) - retrying in {delay:.0f}s.", to_stderr=True)
    if SHUTDOWN_EVENT.wait(delay):
        raise TelegramApiError(
            f"{rate_limit_error} (process shutting down - no retry)", 429
        )
    telegram_api_call("sendMessage", payload, REQUEST_TIMEOUT)


def send_telegram(new_offers) -> None:
    """Sends offers via Telegram. The whole series is built and validated
    (split_telegram_messages_with_previews()) before the first message is
    sent; each message gets the image of its first group as the preview."""
    groups = group_offers_for_notification(new_offers)
    messages = split_telegram_messages_with_previews(groups)
    if not messages:
        return

    sent_count = 0
    for index, (msg, preview_url) in enumerate(messages):
        if index > 0:
            # Plain sleep, not SHUTDOWN_EVENT.wait(): after SIGTERM a series without
            # pauses would get 429 and be sent again in full after the restart.
            time.sleep(TELEGRAM_SERIES_DELAY_SECONDS)
        try:
            telegram_send_message(msg, preview_url=preview_url)
            sent_count += 1
        except Exception as exc:
            raise RuntimeError(
                f"Telegram: sent {sent_count}/{len(messages)} messages, "
                f"error on message #{sent_count + 1}: {exc}"
            )


# ---------------- ACCESS LOST/RESTORED NOTIFICATIONS (403/429) ----------------
# Alert about access to the API as a whole (not about offers). State in the
# 'ikea_access_notification' block, same channels as for offers.

# The texts are functions (not constants), so they are produced at send time
# in the configured UI_LANGUAGE.


def access_outage_email_subject() -> str:
    return tr("access.outage.email_subject")


def access_outage_message() -> str:
    return tr("access.outage.message")


def access_outage_telegram_message() -> str:
    return "⚠️ " + access_outage_message()


def access_recovery_email_subject() -> str:
    return tr("access.recovery.email_subject")


def access_recovery_message() -> str:
    return tr("access.recovery.message")


def access_recovery_telegram_message() -> str:
    return "✅ " + access_recovery_message()


def notify_status_message(email_subject: str, email_body: str, telegram_text: str) -> list:
    """Sends a monitor status message (API access, failure) over all
    enabled channels. telegram_text is sent with parse_mode=HTML. Returns
    a list of errors (one per channel), so the caller can detect a total
    delivery failure."""
    errors = []

    if EMAIL_ENABLED:
        try:
            deliver_email_message(email_subject, email_body)
        except Exception as exc:
            errors.append(f"e-mail: {exc}")

    if TELEGRAM_ENABLED:
        try:
            telegram_send_message(telegram_text, disable_preview=True)
        except Exception as exc:
            errors.append(f"telegram: {exc}")

    return errors


def handle_access_notification_state(all_stores_blocked: bool, blocked_status_code) -> None:
    """Updates the access alert state after a qualifying cycle: a full
    403/429 block of all stores or a full success. Partial cycles are
    handled by reset_pending_outage_after_partial_cycle().

    An access lost alert requires TWO consecutive fully blocked cycles
    (the first only sets pending_outage), so that a single transient
    block does not produce a pair of alerts. The gap between cycles comes
    from the existing schedule (backoff/Retry-After) - this function does
    not schedule anything. Full success: with pending_outage it clears the
    state silently, with outage_active it sends one access restored alert.
    When alert delivery fails on all channels, the state does not change
    and the next qualifying cycle tries again."""
    state = get_access_notification_state()
    active_channels = (1 if EMAIL_ENABLED else 0) + (1 if TELEGRAM_ENABLED else 0)

    if all_stores_blocked:
        if state.get("outage_active"):
            return  # alert already sent

        if not state.get("pending_outage"):
            # First such cycle: only mark it persistently, no alert.
            set_access_notification_state(False, blocked_status_code, pending_outage=True)
            log(
                "First fully blocked cycle (HTTP 403/429 on all configured "
                "stores) - marking as pending access loss, without sending "
                "an alert. The alert will be sent only if the NEXT "
                "qualifying cycle (per the existing schedule/backoff) is "
                "also fully blocked."
            )
            return

        # Second consecutive such cycle - confirmed, send the alert.
        errors = notify_status_message(
            access_outage_email_subject(), access_outage_message(), access_outage_telegram_message()
        )
        for err in errors:
            log(f"ERROR sending access lost alert ({err})", to_stderr=True)
        if errors and len(errors) == active_channels:
            # pending_outage stays - the next cycle retries sending.
            return

        set_access_notification_state(True, blocked_status_code, pending_outage=False)
        log(
            "Sent IKEA access lost alert (HTTP 403/429) - "
            "confirmed by two consecutive fully blocked cycles."
        )
    else:
        if state.get("pending_outage"):
            # Success before confirmation - no alert was sent, clear silently.
            set_access_notification_state(False, None, pending_outage=False)
            log(
                "Full success after a pending (unconfirmed) access "
                "loss - clearing the state without sending any "
                "notification."
            )
            return

        if not state.get("outage_active"):
            return  # there was no access loss

        errors = notify_status_message(
            access_recovery_email_subject(), access_recovery_message(), access_recovery_telegram_message()
        )
        for err in errors:
            log(f"ERROR sending access restored alert ({err})", to_stderr=True)
        if errors and len(errors) == active_channels:
            return

        set_access_notification_state(False, None, pending_outage=False)
        log("Sent IKEA access restored alert.")


def reset_pending_outage_after_partial_cycle() -> None:
    """A partial/mixed cycle (e.g. one store OK, another 403; or 403 and
    5xx) is neither a qualifying failure nor a full success.
    It only resets the unconfirmed sequence (pending_outage and its
    last_status_code) - the next full block starts confirmation from
    scratch. A sent alert (outage_active) stays until a full success; the
    'blocking_backoff' block is not touched here."""
    state = get_access_notification_state()
    if not state.get("pending_outage"):
        return
    set_access_notification_state(
        state.get("outage_active", False),
        None,
        pending_outage=False,
    )
    log(
        "Partial/mixed cycle (not a full 403/429 block, not a full "
        "success) - resetting the pending, unconfirmed access loss "
        "sequence. The next full 403/429 block will start a new, two-cycle "
        "confirmation from scratch."
    )


# ---------------- PROLONGED MONITOR FAILURE NOTIFICATIONS ----------------
# Alert when consecutive cycles end with an error other than a full 403/429
# block (that one has its own alert above). State in the 'health' block,
# same channels as for offers.

# Cycle outcome for the 'health' block (see run_ikea_check_cycle()).
CYCLE_SKIPPED = "skipped"
CYCLE_HEALTHY = "healthy"
CYCLE_UNHEALTHY = "unhealthy"

# Functions (not constants): texts are produced at send time in UI_LANGUAGE.


def health_alert_email_subject() -> str:
    return tr("health.alert.email_subject")


def health_recovery_email_subject() -> str:
    return tr("health.recovery.email_subject")


def health_recovery_message() -> str:
    return tr("health.recovery.message")


def format_local_timestamp(epoch) -> str:
    """Local time 'YYYY-MM-DD HH:MM:SS', 'never' (health.time.never) for None
    or 'unknown time' (health.time.unknown) for non-numbers and out-of-range
    values - it also receives values from state files, which may be
    corrupted."""
    if epoch is None:
        return tr("health.time.never")
    if isinstance(epoch, bool) or not isinstance(epoch, (int, float)):
        return tr("health.time.unknown")
    try:
        return datetime.fromtimestamp(epoch).strftime("%Y-%m-%d %H:%M:%S")
    except (OverflowError, ValueError, OSError):
        return tr("health.time.unknown")


def build_health_alert_message(state: dict) -> str:
    """Monitor failure alert text (plain; escaped by the caller for Telegram)."""
    return tr(
        "health.alert.message",
        failed_cycles=state["consecutive_failed_cycles"],
        last_success=format_local_timestamp(state["last_successful_check_at"]),
        last_error=state["last_error"] or tr("health.error.no_description"),
    )


def exception_text(exc: BaseException) -> str:
    """Exception message, or the type name when the message is empty (e.g. TimeoutError())."""
    return str(exc) or type(exc).__name__


def describe_store_errors(store_errors: dict) -> str:
    """Short description of store errors for the 'health' block."""
    return "; ".join(
        tr("health.error.store", store_id=store_id, error=exception_text(exc))
        for store_id, exc in store_errors.items()
    )


def sanitize_error_description(text: str) -> str:
    """The error description goes to the state file and the alert: no secrets
    or URLs, a single line, at most HEALTH_LAST_ERROR_MAX_CHARS characters."""
    text = str(text)
    for secret in (TELEGRAM_BOT_TOKEN, SMTP_PASS):
        if secret:
            text = text.replace(secret, "[hidden]")
    text = re.sub(r"https?://\S+", "[url]", text)
    text = " ".join(text.split())
    if len(text) > HEALTH_LAST_ERROR_MAX_CHARS:
        text = text[:HEALTH_LAST_ERROR_MAX_CHARS - 3] + "..."
    return text


def _all_channels_failed(errors: list) -> bool:
    """Message delivery failed on all enabled channels."""
    return bool(errors) and len(errors) == len(_enabled_channels())


def update_health_state(outcome: str, error_description=None) -> None:
    """Updates the 'health' block after a cycle with a single disk write and
    sends at most one message: an alert after HEALTH_ALERT_AFTER_CYCLES
    consecutive failed cycles (0 - no alert) or a notice that the monitor
    works again after an alert was sent. When delivery fails on all
    channels, alert_active does not change and the next such cycle retries.
    The alert is not sent while a 403/429 access alert is pending
    confirmation or active (the counter and last_error keep growing). A
    skipped cycle (CYCLE_SKIPPED) changes nothing."""
    if outcome == CYCLE_SKIPPED:
        return
    state = get_health_state()

    if outcome == CYCLE_HEALTHY:
        state["consecutive_failed_cycles"] = 0
        state["last_error"] = None
        state["last_successful_check_at"] = time.time()
        if state["alert_active"]:
            recovery_message = health_recovery_message()
            errors = notify_status_message(
                health_recovery_email_subject(),
                recovery_message,
                "✅ " + escape_html(recovery_message),
            )
            for err in errors:
                log(f"ERROR sending monitor recovery notification ({err})", to_stderr=True)
            if not _all_channels_failed(errors):
                state["alert_active"] = False
                log("Sent notification that the monitor is working correctly again.")
        set_health_state(state)
        return

    state["consecutive_failed_cycles"] += 1
    state["last_error"] = sanitize_error_description(error_description or tr("health.error.unknown"))
    failed_cycles = state["consecutive_failed_cycles"]
    log(
        f"Failed monitor cycle ({failed_cycles} in a row): {state['last_error']}",
        to_stderr=True,
    )
    threshold = HEALTH_ALERT_AFTER_CYCLES
    alert_due = threshold > 0 and failed_cycles >= threshold and not state["alert_active"]
    access = get_access_notification_state()
    if alert_due and (access.get("pending_outage") or access.get("outage_active")):
        # A 403/429 access loss with its own alert is ongoing - one incident
        # means one alert and one recovery, not two.
        log(
            "Monitor failure alert suppressed - an IKEA access loss "
            "(HTTP 403/429) is ongoing (or pending confirmation)."
        )
    elif alert_due:
        message = build_health_alert_message(state)
        errors = notify_status_message(
            health_alert_email_subject(), message, "⚠️ " + escape_html(message)
        )
        for err in errors:
            log(f"ERROR sending monitor failure alert ({err})", to_stderr=True)
        if not _all_channels_failed(errors):
            state["alert_active"] = True
            log(f"Sent monitor failure alert ({failed_cycles} failed cycles in a row).")
    set_health_state(state)


# ---------------- TELEGRAM COMMANDS ----------------

def load_telegram_offset() -> int:
    if not os.path.exists(TELEGRAM_OFFSET_FILE):
        return 0
    try:
        with open(TELEGRAM_OFFSET_FILE, "r", encoding="utf-8") as f:
            return json.load(f).get("offset", 0)
    except (OSError, json.JSONDecodeError):
        return 0


def save_telegram_offset(offset: int) -> None:
    atomic_write_json(TELEGRAM_OFFSET_FILE, {"offset": offset})


def telegram_get_updates(offset: int, timeout: int = 0) -> list:
    """getUpdates; timeout > 0 means long polling - Telegram holds the request
    for up to timeout seconds, so the HTTP limit is REQUEST_TIMEOUT longer."""
    try:
        result = telegram_api_call(
            "getUpdates", {"offset": offset, "timeout": timeout}, timeout + REQUEST_TIMEOUT
        )
    except TelegramApiError as exc:
        if exc.status_code == 409:
            # Telegram delivers updates to only one consumer.
            raise TelegramApiError(
                f"{exc}. Probably a second instance of the script is running with "
                "the same bot (cron, systemd or a manual run) or the bot has a "
                "webhook set - see README.",
                409,
            ) from None
        raise
    return result if isinstance(result, list) else []


def get_telegram_bot_username() -> str:
    """This bot's username from getMe, cached for the process lifetime. A failed
    request or a missing username -> TelegramApiError (nothing is cached)."""
    global TELEGRAM_BOT_USERNAME
    if TELEGRAM_BOT_USERNAME is None:
        result = telegram_api_call("getMe", {}, REQUEST_TIMEOUT)
        username = result.get("username") if isinstance(result, dict) else None
        if not isinstance(username, str) or not username:
            raise TelegramApiError("Telegram API (getMe) did not return the bot username.")
        TELEGRAM_BOT_USERNAME = username
    return TELEGRAM_BOT_USERNAME


def command_addressed_to_this_bot(suffix: str) -> bool:
    """A /cmd@name command is for us only if name is this bot (case
    insensitive). If getMe fails, the command is skipped - better to skip
    our own command than to run another bot's command in a group."""
    try:
        username = get_telegram_bot_username()
    except Exception as exc:
        log(
            "Telegram: could not determine the bot username (getMe) - skipping command "
            f"with @bot_name: {exception_text(exc)}",
            to_stderr=True,
        )
        return False
    return suffix.lower() == username.lower()


# /offers (/oferty): limits for a single group, so that each one fits in a message.
LAST_MATCHES_MAX_LINKS_PER_GROUP = 10
LAST_MATCHES_GROUP_HEADER_MAX_CHARS = 600


def _store_list_text(store_ids) -> str:
    """'Wroclaw (294), Store 999 (999)' - HTML-escaped."""
    return ", ".join(
        f"{escape_html(store_display_name(sid))} ({escape_html(str(sid))})" for sid in store_ids
    )


def _format_last_match_item(item: dict) -> str:
    """'Reserve' link, or the offer number if there is no link. Only https -
    the matches file may have been edited by hand."""
    link = item.get("reservation_link")
    if isinstance(link, str) and link.startswith("https://"):
        return f'<a href="{escape_html_attr(link)}">{tr("cmd.offers.reserve")}</a>'
    offer_number = item.get("offer_number")
    if offer_number:
        return tr("cmd.offers.item_number", number=escape_html(str(offer_number)))
    return tr("cmd.offers.item_no_number")


def _format_last_matches_group(group: dict) -> str:
    header = _format_group_header_telegram(
        group["shared"], max_len=LAST_MATCHES_GROUP_HEADER_MAX_CHARS
    )
    items = group["items"]
    shown = items[:LAST_MATCHES_MAX_LINKS_PER_GROUP]
    links = ", ".join(_format_last_match_item(i) for i in shown)
    if len(items) > len(shown):
        line = tr(
            "cmd.offers.group_items_more",
            count=len(items), links=links, more=len(items) - len(shown),
        )
    else:
        line = tr("cmd.offers.group_items", count=len(items), links=links)
    return f"{header}\n{line}"


def format_last_matches_message() -> str:
    """Reply to /offers (/oferty): matches from LAST_MATCHES_FILE, grouped as in
    notifications, in a single message (groups that do not fit are only
    counted)."""
    try:
        data = load_last_matches()
    except (OSError, ValueError) as exc:
        log(f"ERROR reading {LAST_MATCHES_FILE}: {exception_text(exc)}", to_stderr=True)
        return tr("cmd.offers.read_error")
    if data is None:
        return tr("cmd.offers.no_data")

    checked_at = data["checked_at"]
    checked_txt = (
        format_local_timestamp(checked_at) if checked_at is not None
        else tr("cmd.common.unknown_time")
    )
    offers = data["offers"]
    groups = group_offers_for_notification(offers)
    lines = [
        tr("cmd.offers.header", time=checked_txt),
        tr("cmd.offers.list_note"),
    ]
    if data["incomplete_store_ids"]:
        lines.append(
            tr(
                "cmd.offers.incomplete_stores",
                stores=_store_list_text(data["incomplete_store_ids"]),
            )
        )
    if not offers:
        lines.append("")
        lines.append(tr("cmd.offers.no_matches"))
        return "\n".join(lines)
    lines.append(tr("cmd.offers.summary", offers=len(offers), products=len(groups)))

    separator = "\n\n"
    # Room for the note about skipped groups, reserved before every
    # group except the last one. The plural form depends on the number,
    # so reserve for the longest possible note.
    tail_reserve = len(separator) + max(
        (len(tr_n("cmd.offers.more_products", count)) for count in range(1, len(groups) + 1)),
        default=0,
    )
    parts = ["\n".join(lines)]
    length = len(parts[0])
    for index, group in enumerate(groups):
        block = _format_last_matches_group(group)
        reserve = 0 if index == len(groups) - 1 else tail_reserve
        if length + len(separator) + len(block) + reserve > TELEGRAM_SAFE_LIMIT:
            break
        parts.append(block)
        length += len(separator) + len(block)
    hidden = len(groups) - (len(parts) - 1)
    if hidden:
        parts.append(tr_n("cmd.offers.more_products", hidden))
    return separator.join(parts)


def _format_status_check_lines() -> list:
    """/status lines about offer checks: last successful check, number of
    matches, backoff and monitor failure alert."""
    health = get_health_state()
    last_ok = health["last_successful_check_at"]
    if last_ok is not None:
        lines = [tr("cmd.status.last_success", time=format_local_timestamp(last_ok))]
    else:
        lines = [tr("cmd.status.last_success_never")]
    try:
        data = load_last_matches()
    except (OSError, ValueError):
        lines.append(tr("cmd.status.matches_unreadable"))
    else:
        if data is None:
            lines.append(tr("cmd.status.matches_no_data"))
        else:
            checked_at = data["checked_at"]
            checked_txt = (
                format_local_timestamp(checked_at) if checked_at is not None
                else tr("cmd.common.unknown_time")
            )
            lines.append(
                tr("cmd.status.matches", time=checked_txt, count=len(data["offers"]))
            )
    if blocking_backoff_active() is not None:
        backoff = get_blocking_backoff_state()
        code_txt = (
            f"HTTP {backoff.last_status_code}" if backoff.last_status_code is not None
            else "HTTP 403/429"
        )
        lines.append(
            tr(
                "cmd.status.backoff",
                code=code_txt,
                time=format_local_timestamp(backoff.next_allowed_check_at),
            )
        )
    if health["alert_active"]:
        lines.append(
            tr(
                "cmd.status.alert_active",
                error=escape_html(health["last_error"] or tr("cmd.status.no_error_description")),
            )
        )
    return lines


def format_status_message() -> str:
    lines = [tr("cmd.status.header"), "", tr("cmd.status.stores_header")]
    if STORE_IDS:
        for sid in STORE_IDS:
            lines.append(f"- {escape_html(store_display_name(sid))} ({escape_html(str(sid))})")
    else:
        lines.append(tr("cmd.stores.none_active"))
    lines.append("")
    lines.append(
        tr(
            "cmd.status.keywords",
            terms=escape_html(", ".join(SEARCH_TERMS)) or tr("cmd.common.none"),
        )
    )
    lines.append(
        tr(
            "cmd.status.match_mode",
            mode=(
                tr("cmd.status.match_mode_whole_words") if MATCH_WHOLE_WORDS
                else tr("cmd.status.match_mode_substring")
            ),
        )
    )
    lines.append(
        tr(
            "cmd.status.article_numbers",
            numbers=escape_html(", ".join(SEARCH_ARTICLE_NUMBERS)) or tr("cmd.common.none"),
        )
    )
    if KEYWORDS_EXCLUDE:
        lines.append(tr("cmd.status.exclude", terms=escape_html(", ".join(KEYWORDS_EXCLUDE))))
    if MIN_DISCOUNT_PERCENT is not None:
        lines.append(tr("cmd.status.min_discount", percent=MIN_DISCOUNT_PERCENT))
    lines.extend(_max_price_lines())
    if DYNAMIC_STATE.get("filter_overrides"):
        lines.append(tr("cmd.status.filter_overrides"))
    lines.append(tr("cmd.status.run_mode", mode=escape_html(RUN_MODE)))
    if CHECK_HOURS is None:
        lines.append(tr("cmd.status.check_hours_unlimited"))
    else:
        state_txt = (
            tr("cmd.status.check_hours_open") if within_check_hours()
            else tr("cmd.status.check_hours_closed", opening=check_hours_opening_text())
        )
        lines.append(
            tr("cmd.status.check_hours", hours=format_check_hours(), state=state_txt)
        )
    lines.append("")
    lines.extend(_format_status_check_lines())
    return "\n".join(lines)


def _max_price_lines() -> list:
    """Price limit lines for /status and /maxprice (empty without limits)."""
    lines = []
    if MAX_PRICE is not None:
        if MAX_PRICE_BY_CURRENCY:
            lines.append(tr("cmd.status.max_price_other_currencies", price=MAX_PRICE))
        else:
            lines.append(tr("cmd.status.max_price", price=MAX_PRICE))
    for currency, limit in sorted(MAX_PRICE_BY_CURRENCY.items()):
        lines.append(
            tr("cmd.status.max_price_currency", currency=escape_html(currency), limit=limit)
        )
    return lines


# Argument words of /maxprice and /mindiscount (compared after normalize_text()).
FILTER_OFF_WORDS = {"off", "wyl", "wylacz"}
FILTER_RESET_WORDS = {"reset", "default", "domyslne"}


def parse_command_number(text, allow_percent=False):
    """Non-negative number from a command argument ('299,99', '30%'), or None."""
    try:
        value = _parse_config_number(text, "-", allow_percent=allow_percent)
    except ConfigError:
        return None
    return value if value is not None and value >= 0 else None


def handle_max_price_command(arg: str) -> str:
    """/maxprice [CUR] <price|off|reset>; without an argument shows the limits."""
    tokens = arg.split()
    if not tokens:
        current = "\n".join(_max_price_lines()) or tr("cmd.max_price.none")
        return current + "\n\n" + tr("cmd.max_price.usage")
    currency = None
    if len(tokens) == 2:
        first_is_currency = (
            CURRENCY_CODE_PATTERN.fullmatch(tokens[0])
            and parse_command_number(tokens[0]) is None
            and normalize_text(tokens[0]) not in FILTER_OFF_WORDS | FILTER_RESET_WORDS
        )
        currency, value = (tokens[0], tokens[1]) if first_is_currency else (tokens[1], tokens[0])
        if not CURRENCY_CODE_PATTERN.fullmatch(currency):
            return tr("cmd.max_price.invalid", arg=escape_html(arg)) + "\n\n" + tr("cmd.max_price.usage")
        currency = currency.upper()
    elif len(tokens) == 1:
        value = tokens[0]
    else:
        return tr("cmd.max_price.invalid", arg=escape_html(arg)) + "\n\n" + tr("cmd.max_price.usage")
    word = normalize_text(value)
    if word in FILTER_RESET_WORDS:
        def change(overrides):
            if currency is None:
                overrides.pop("max_price", None)
                overrides.pop("max_price_by_currency", None)
            else:
                (overrides.get("max_price_by_currency") or {}).pop(currency, None)
        reply = (
            tr("cmd.max_price.reset") if currency is None
            else tr("cmd.max_price.reset_currency", currency=currency)
        )
    else:
        number = None if word in FILTER_OFF_WORDS else parse_command_number(value)
        if number is None and word not in FILTER_OFF_WORDS:
            return tr("cmd.max_price.invalid", arg=escape_html(arg)) + "\n\n" + tr("cmd.max_price.usage")

        def change(overrides):
            if currency is None:
                overrides["max_price"] = number
            else:
                overrides.setdefault("max_price_by_currency", {})[currency] = number
        if currency is None:
            reply = tr("cmd.max_price.off") if number is None else tr("cmd.max_price.set", price=number)
        else:
            reply = (
                tr("cmd.max_price.off_currency", currency=currency) if number is None
                else tr("cmd.max_price.set_currency", currency=currency, price=number)
            )
    update_filter_overrides(change)
    current = "\n".join(_max_price_lines()) or tr("cmd.max_price.none")
    return reply + "\n\n" + current


def handle_min_discount_command(arg: str) -> str:
    """/mindiscount <percent|off|reset>; without an argument shows the value."""
    value = arg.strip()
    if not value:
        current = (
            tr("cmd.status.min_discount", percent=MIN_DISCOUNT_PERCENT)
            if MIN_DISCOUNT_PERCENT is not None else tr("cmd.min_discount.none")
        )
        return current + "\n\n" + tr("cmd.min_discount.usage")
    word = normalize_text(value)
    if word in FILTER_RESET_WORDS:
        update_filter_overrides(lambda overrides: overrides.pop("min_discount_percent", None))
        current = (
            tr("cmd.status.min_discount", percent=MIN_DISCOUNT_PERCENT)
            if MIN_DISCOUNT_PERCENT is not None else tr("cmd.min_discount.none")
        )
        return tr("cmd.min_discount.reset") + "\n\n" + current
    if word in FILTER_OFF_WORDS:
        number = None
    else:
        number = parse_command_number(value, allow_percent=True)
        if number is None or number > 100:
            return tr("cmd.min_discount.invalid", arg=escape_html(value)) + "\n\n" + tr("cmd.min_discount.usage")
    update_filter_overrides(lambda overrides: overrides.__setitem__("min_discount_percent", number))
    if number is None:
        return tr("cmd.min_discount.off")
    return tr("cmd.min_discount.set", percent=number)


def _active_stores_lines() -> list:
    lines = [tr("cmd.stores.active_header")]
    if STORE_IDS:
        for sid in STORE_IDS:
            lines.append(f"- {escape_html(store_display_name(sid))} ({escape_html(str(sid))})")
    else:
        lines.append(tr("cmd.stores.none_active"))
    return lines


def _other_countries_hint() -> str:
    return tr("cmd.stores.other_countries_hint", countries=supported_countries_text())


def format_stores_message() -> str:
    """/stores (/sklepy) without an argument: active stores and stores of country COUNTRY."""
    lines = _active_stores_lines()
    lines.append("")
    builtin = BUILTIN_STORES.get(COUNTRY)
    if builtin:
        lines.append(tr("cmd.stores.all_header"))
        for sid in builtin:
            lines.append(f"- {escape_html(store_display_name(sid))} ({escape_html(sid)})")
        example_add = next(iter(builtin))
        lines.append(tr("cmd.stores.full_list", country=escape_html(COUNTRY)))
    else:
        lines.append(
            tr(
                "cmd.stores.country_list",
                country_code=escape_html(COUNTRY.upper()),
                country=escape_html(COUNTRY),
            )
        )
        example_add = "&lt;ID&gt;"
    lines.append("")
    lines.append(tr("cmd.stores.usage", example=example_add))
    lines.append(_other_countries_hint())
    return "\n".join(lines)


def format_country_stores_message(country: str, phrase: str = "") -> str:
    """/stores <country> [phrase]: stores of a country (built-in or from ikea.com),
    optionally only those whose name contains the phrase."""
    country = country.lower()
    safe_cc = escape_html(country.upper())
    builtin = BUILTIN_STORES.get(country) or {}
    note = None
    stores, error = get_store_catalog(country)
    if builtin:
        # The built-in list always works; ikea.com adds new stores.
        stores = {**{sid: info["name"] for sid, info in builtin.items()}, **(stores or {})}
    else:
        if stores is None:
            return tr(
                "cmd.country_stores.fetch_failed",
                country_code=safe_cc,
                error=escape_html(error or tr("cmd.common.unknown_error")),
                country=escape_html(country),
            )
        if error:
            note = tr("cmd.country_stores.stale")
    wanted = normalize_text(phrase)
    entries = sorted(
        (
            (_strip_ikea_prefix(name), sid) for sid, name in stores.items()
            if not wanted or wanted in normalize_text(name)
        ),
        key=lambda entry: normalize_text(entry[0]),
    )
    if phrase:
        title = tr("cmd.country_stores.title_phrase", country_code=safe_cc, phrase=escape_html(phrase))
    else:
        title = tr("cmd.country_stores.title", country_code=safe_cc)
    lines = [title]
    if note:
        lines.append(note)
    if not entries:
        lines.append(tr("cmd.country_stores.no_match"))
    example = (
        escape_html(store_key(country, entries[0][1])) if entries
        else tr("cmd.country_stores.example_placeholder", country=escape_html(country))
    )
    footer = tr("cmd.country_stores.footer", example=example)
    # Reserve for the "... and N more" line and the blank line before the footer.
    length = sum(len(line) + 1 for line in lines) + len(footer) + 100
    shown = 0
    for name, sid in entries:
        line = f"- {escape_html(name)} ({escape_html(store_key(country, sid))})"
        if length + len(line) + 1 > TELEGRAM_SAFE_LIMIT:
            break
        lines.append(line)
        length += len(line) + 1
        shown += 1
    if shown < len(entries):
        lines.append(
            tr(
                "cmd.country_stores.more",
                count=len(entries) - shown,
                country=escape_html(country),
            )
        )
    lines.append("")
    lines.append(footer)
    return "\n".join(lines)


def handle_stores_command(arg: str) -> str:
    """/stores [country] [phrase] or /stores <phrase> (stores of country COUNTRY)."""
    if not arg:
        return format_stores_message()
    first, _, rest = arg.partition(" ")
    if COUNTRY_CODE_PATTERN.fullmatch(first) and market_language(first.lower()):
        return format_country_stores_message(first.lower(), rest.strip())
    return format_country_stores_message(COUNTRY, arg)


def _catalog_number(stores, number: str) -> str:
    """The number as written in the store list ('66' -> '066'), if it is there."""
    for candidate in stores or {}:
        if same_store_number(candidate, number):
            return candidate
    return number


def handle_add_store_command(arg: str) -> str:
    """/addstore (/dodajsklep) <number> or <country>:<number>. A store from the
    built-in list (Poland) is validated without a request to IKEA; any other -
    against the store list from ikea.com. If the list cannot be fetched: in a
    country with a built-in list the store is rejected, elsewhere - added with
    a warning. A store from a country without online offers
    (circular_online_warning()) also gets a warning."""
    safe_arg = escape_html(arg)
    ref = parse_store_ref(arg)
    if ref is None:
        return tr("cmd.add_store.invalid_id", arg=safe_arg)
    country, number = ref
    if market_language(country) is None:
        return tr(
            "cmd.add_store.unknown_country",
            country=escape_html(country),
            countries=supported_countries_text(),
        )
    warning = None
    builtin = BUILTIN_STORES.get(country)
    if builtin is None or number not in builtin:
        # Not on the built-in list (another country or a new store, e.g. Bialystok) -
        # check against the list from ikea.com, using its number format ('66' -> '066').
        stores, error = get_store_catalog(country)
        number = _catalog_number(stores, number)
        if builtin is not None and number not in (stores or {}):
            # Country with a built-in list: do not add without confirmation.
            return tr("cmd.add_store.unknown_id", arg=safe_arg) + "\n\n" + format_stores_message()
        if stores is not None and number not in stores:
            return tr(
                "cmd.add_store.unknown_id_in_country",
                arg=safe_arg,
                country_code=escape_html(country.upper()),
                country=escape_html(country),
            )
        if stores is None:
            warning = tr(
                "cmd.add_store.unverified",
                error=escape_html(error or tr("cmd.common.unknown_error")),
                store=escape_html(store_key(country, number)),
            )
    key = store_key(country, number)
    safe_key = escape_html(key)
    if key in STORE_IDS:
        return tr(
            "cmd.add_store.already_active",
            name=escape_html(store_display_name(key)), store=safe_key,
        )
    STORE_IDS.append(key)
    DYNAMIC_STATE["store_ids"] = STORE_IDS
    save_dynamic_state(DYNAMIC_STATE)
    reply = tr("cmd.add_store.added", name=escape_html(store_display_name(key)), store=safe_key)
    for note in (warning, circular_online_warning(country)):
        if note:
            reply += "\n\n" + note
    return reply


def circular_online_warning(country) -> "str | None":
    """Warning for a country outside CIRCULAR_ONLINE_COUNTRIES (the store is
    added anyway - IKEA may start online sales at any time)."""
    if country in CIRCULAR_ONLINE_COUNTRIES:
        return None
    safe_country = escape_html(country.upper())
    if country in IKEA_MARKET_LANGUAGES:
        return tr(
            "cmd.add_store.circular_offline",
            checked_at=CIRCULAR_ONLINE_CHECKED_AT, country=safe_country,
        )
    return tr("cmd.add_store.circular_unknown_country", country=safe_country)


def format_help_message() -> str:
    return tr("cmd.help.text", minutes=MIN_CHECK_INTERVAL_SECONDS // 60)


def handle_command(cmd: str, arg: str) -> str:
    """Returns the reply text. Modifies the global SEARCH_TERMS/
    SEARCH_ARTICLE_NUMBERS/STORE_IDS and saves DYNAMIC_STATE when needed.
    Accepts both Polish and English command names."""
    global SEARCH_TERMS, SEARCH_ARTICLE_NUMBERS, STORE_IDS

    arg = arg.strip()

    if cmd in ("/dodaj", "/add"):
        if not arg:
            return tr("cmd.add.missing_arg")
        parsed = parse_search_term(arg)
        if parsed is None:
            return tr("cmd.add.invalid_limit", term=escape_html(arg))
        entry = format_search_term(*parsed)
        safe_entry = escape_html(entry)
        norm_text = normalize_text(parsed[0])
        existing = [
            i for i, t in enumerate(SEARCH_TERMS) if normalize_text(search_term_text(t)) == norm_text
        ]
        if existing:
            old_entry = SEARCH_TERMS[existing[0]]
            old_parsed = parse_search_term(old_entry) or (old_entry, None, None)
            if old_parsed[1:] == parsed[1:]:
                return tr("cmd.add.already_listed", term=safe_entry)
            # Same keyword with another (or no) price limit: replace the entry.
            SEARCH_TERMS[existing[0]] = entry
        else:
            SEARCH_TERMS.append(entry)
        refresh_normalized_terms()
        DYNAMIC_STATE["search_terms"] = SEARCH_TERMS
        save_dynamic_state(DYNAMIC_STATE)
        terms_text = escape_html(", ".join(SEARCH_TERMS))
        if existing:
            return tr("cmd.add.updated", term=safe_entry, terms=terms_text)
        return tr("cmd.add.added", term=safe_entry, terms=terms_text)

    if cmd in ("/usun", "/remove"):
        if not arg:
            return tr("cmd.remove.missing_arg")
        safe_arg = escape_html(arg)
        # The keyword itself decides; its price limit does not have to be given.
        norm_arg = normalize_text(search_term_text(arg))
        new_terms = [t for t in SEARCH_TERMS if normalize_text(search_term_text(t)) != norm_arg]
        if len(new_terms) == len(SEARCH_TERMS):
            return tr("cmd.remove.not_listed", term=safe_arg)
        SEARCH_TERMS = new_terms
        refresh_normalized_terms()
        DYNAMIC_STATE["search_terms"] = SEARCH_TERMS
        save_dynamic_state(DYNAMIC_STATE)
        return tr(
            "cmd.remove.removed",
            term=safe_arg,
            terms=escape_html(", ".join(SEARCH_TERMS)) or tr("cmd.common.none"),
        )

    if cmd in ("/numer", "/number"):
        if not arg:
            return tr("cmd.number.missing_arg")
        normalized_arg = normalize_article_number(arg)
        safe_arg = escape_html(arg)
        if not normalized_arg:
            return tr("cmd.number.no_digits", number=safe_arg)
        if normalized_arg in SEARCH_ARTICLE_NUMBERS:
            return tr("cmd.number.already_listed", number=safe_arg)
        SEARCH_ARTICLE_NUMBERS.append(normalized_arg)
        DYNAMIC_STATE["search_article_numbers"] = SEARCH_ARTICLE_NUMBERS
        save_dynamic_state(DYNAMIC_STATE)
        return tr(
            "cmd.number.added",
            number=safe_arg,
            numbers=escape_html(", ".join(SEARCH_ARTICLE_NUMBERS)),
        )

    if cmd in ("/usunnumer", "/removenumber"):
        if not arg:
            return tr("cmd.remove_number.missing_arg")
        normalized_arg = normalize_article_number(arg)
        safe_arg = escape_html(arg)
        if not normalized_arg or normalized_arg not in SEARCH_ARTICLE_NUMBERS:
            return tr("cmd.remove_number.not_listed", number=safe_arg)
        SEARCH_ARTICLE_NUMBERS = [n for n in SEARCH_ARTICLE_NUMBERS if n != normalized_arg]
        DYNAMIC_STATE["search_article_numbers"] = SEARCH_ARTICLE_NUMBERS
        save_dynamic_state(DYNAMIC_STATE)
        return tr(
            "cmd.remove_number.removed",
            number=safe_arg,
            numbers=escape_html(", ".join(SEARCH_ARTICLE_NUMBERS)) or tr("cmd.common.none"),
        )

    if cmd in ("/sklepy", "/stores"):
        return handle_stores_command(arg)

    if cmd in ("/dodajsklep", "/addstore"):
        if not arg:
            return tr("cmd.add_store.missing_arg") + "\n\n" + format_stores_message()
        return handle_add_store_command(arg)

    if cmd in ("/usunsklep", "/removestore"):
        if not arg:
            return tr("cmd.remove_store.missing_arg")
        ref = parse_store_ref(arg)
        store_id = store_key(*ref) if ref is not None and arg not in STORE_IDS else arg
        safe_store_id = escape_html(store_id)
        if store_id not in STORE_IDS:
            return tr("cmd.remove_store.not_active", store=safe_store_id)
        STORE_IDS = [s for s in STORE_IDS if s != store_id]
        DYNAMIC_STATE["store_ids"] = STORE_IDS
        save_dynamic_state(DYNAMIC_STATE)
        reply = tr(
            "cmd.remove_store.removed",
            name=escape_html(store_display_name(store_id)), store=safe_store_id,
        )
        if not STORE_IDS:
            reply += "\n\n" + tr("cmd.remove_store.none_left")
        return reply

    if cmd in ("/maxcena", "/maxprice"):
        return handle_max_price_command(arg)

    if cmd in ("/minrabat", "/mindiscount"):
        return handle_min_discount_command(arg)

    if cmd in ("/status", "/lista"):
        return format_status_message()

    if cmd in ("/oferty", "/offers"):
        return format_last_matches_message()

    if cmd in ("/sprawdz", "/check"):
        return request_forced_check()

    if cmd in ("/pomoc", "/help", "/start"):
        return format_help_message()

    return tr("cmd.unknown", command=escape_html(cmd)) + "\n\n" + format_help_message()


def handle_telegram_updates(long_poll_seconds: int = 0) -> None:
    """Checks for new messages since the last time and runs commands.
    Ignores messages from outside the TELEGRAM_CHAT_ID chat and commands
    with another bot's @name.
    long_poll_seconds > 0: waits for messages up to that many seconds (daemon)."""
    offset = load_telegram_offset()
    updates = telegram_get_updates(offset, timeout=long_poll_seconds)

    max_update_id = offset - 1
    for update in updates:
        max_update_id = max(max_update_id, update.get("update_id", max_update_id))
        # New messages only: editing an old command (edited_message) must
        # not run it a second time. The offset moves forward anyway.
        message = update.get("message")
        if not message:
            continue

        chat_id = message.get("chat", {}).get("id")
        if str(chat_id) != str(TELEGRAM_CHAT_ID):
            continue  # unauthorized sender - ignore

        text = (message.get("text") or "").strip()
        if not text.startswith("/"):
            continue

        parts = text.split(maxsplit=1)
        # In groups Telegram appends the bot name: /status@MojBot -> /status.
        # A command with another bot's name is not for us.
        cmd, _, suffix = parts[0].partition("@")
        if suffix and not command_addressed_to_this_bot(suffix):
            continue
        cmd = cmd.lower()
        arg = parts[1] if len(parts) > 1 else ""

        try:
            reply = handle_command(cmd, arg)
        except Exception as exc:
            # escape: the reply is HTML - '<' or '&' in the error would make
            # Telegram reject it (HTTP 400) and the user would get no reply.
            reply = tr("cmd.error", error=escape_html(exception_text(exc)))

        try:
            telegram_send_message(reply, chat_id=chat_id, disable_preview=True)
        except Exception as exc:
            log(f"Failed to reply on Telegram: {exc}", to_stderr=True)

    if updates:
        save_telegram_offset(max_update_id + 1)

# ---------------- JITTER AND EXPONENTIAL BACKOFF ----------------
# The backoff state is updated in every cycle. The daemon schedules the next
# cycles based on it; cron skips runs before the deadline (main()).


def apply_jitter_percent(value: float, percent: float) -> float:
    """Symmetric +/-percent% jitter, result never negative; percent <= 0
    disables it. Only for the normal interval - backoff uses
    apply_backoff_jitter(), which never shortens."""
    if percent <= 0:
        return value
    jitter_fraction = random.uniform(-percent, percent) / 100.0
    return max(0.0, value * (1 + jitter_fraction))


def compute_jittered_interval() -> float:
    """CHECK_INTERVAL_SECONDS with symmetric jitter (when there is no backoff)."""
    return apply_jitter_percent(CHECK_INTERVAL_SECONDS, CHECK_INTERVAL_JITTER_PERCENT)


def effective_backoff_base_seconds() -> float:
    """First backoff step, never shorter than CHECK_INTERVAL_SECONDS -
    otherwise 403/429 would increase the request frequency."""
    return max(CHECK_INTERVAL_SECONDS, BACKOFF_BASE_SECONDS)


def effective_backoff_cap_seconds() -> float:
    """Backoff cap, never lower than the first step (with a long interval)."""
    return max(effective_backoff_base_seconds(), BACKOFF_CAP_SECONDS)


def apply_backoff_jitter(value: float, percent: float = BACKOFF_JITTER_PERCENT) -> float:
    """Upward-only jitter: result in [value, value*(1+percent/100)], so it
    never shortens the computed minimum (backoff/Retry-After)."""
    if percent <= 0:
        return value
    extra_fraction = random.uniform(0, percent) / 100.0
    return value * (1 + extra_fraction)


def compute_local_backoff_delay(failure_count: int) -> float:
    """min(base * 2^(failure_count-1), cap), without Retry-After and jitter;
    failure_count <= 0 -> 0.0."""
    if failure_count <= 0:
        return 0.0
    base = effective_backoff_base_seconds()
    cap = effective_backoff_cap_seconds()
    # The cap is reached after a few steps; a bounded exponent protects against
    # OverflowError with a large failure_count (long block, corrupted file).
    delay = base * (2 ** min(failure_count - 1, 32))
    return min(delay, cap)


def compute_next_allowed_check_delay(failure_count: int, retry_after_seconds=None) -> float:
    """Delay after failure_count consecutive blocks: max(local backoff,
    Retry-After), then upward jitter - so never shorter than either
    of these values."""
    local_delay = compute_local_backoff_delay(failure_count)
    if retry_after_seconds is not None and retry_after_seconds > local_delay:
        base_delay = retry_after_seconds
    else:
        base_delay = local_delay
    if base_delay <= 0:
        return 0.0
    return apply_backoff_jitter(base_delay)


def all_stores_blocked_by_403_429(store_errors: dict) -> bool:
    """Access lost: STORE_IDS non-empty and every store failed only
    because of 403/429. Any other error (5xx, timeout, parsing) or even one
    success -> False."""
    if not STORE_IDS or not store_errors:
        return False
    if len(store_errors) < len(STORE_IDS):
        return False
    return all(isinstance(exc, BlockedByServerError) for exc in store_errors.values())


def full_cycle_fetched_successfully(store_errors: dict) -> bool:
    """Access restored requires full success: no store errors at all."""
    return not store_errors


def update_blocking_backoff_state(store_errors: dict) -> BackoffState:
    """Updates and saves the global backoff based on the cycle's errors.
    A 403/429 block increases failure_count; a cycle without a block (even with
    other errors) resets the state. Returns the saved BackoffState."""
    state = get_blocking_backoff_state()

    blocked_errors = [
        exc for exc in store_errors.values() if isinstance(exc, BlockedByServerError)
    ]

    if blocked_errors:
        blocked_codes = sorted({exc.status_code for exc in blocked_errors})
        # Longest Retry-After in the cycle (stores may get different ones).
        retry_after_candidates = [
            exc.retry_after_seconds for exc in blocked_errors
            if exc.retry_after_seconds is not None
        ]
        retry_after_seconds = max(retry_after_candidates) if retry_after_candidates else None

        failure_count = state.failure_count + 1
        local_delay = compute_local_backoff_delay(failure_count)
        final_delay = compute_next_allowed_check_delay(failure_count, retry_after_seconds)

        state = BackoffState(
            failure_count=failure_count,
            last_status_code=blocked_codes[-1],
            next_allowed_check_at=time.time() + final_delay,
            retry_after_seconds=retry_after_seconds,
        )

        retry_after_txt = (
            f"{retry_after_seconds:.0f}s" if retry_after_seconds is not None else "none"
        )
        log(
            f"Block/rate limit HTTP {', '.join(str(c) for c in blocked_codes)}: "
            f"failure #{failure_count}. Local backoff: {local_delay:.0f}s; "
            f"Retry-After: {retry_after_txt}; next attempt no sooner than "
            f"in {final_delay:.0f}s.",
            to_stderr=True,
        )
    elif state.failure_count:
        log(
            "Fetch without block/rate limit - resetting the global backoff state "
            f"(was at failure #{state.failure_count})."
        )
        state = BackoffState()

    set_blocking_backoff_state(state)
    return state


def _enabled_channels() -> list:
    """Enabled channels ('email', 'telegram') in a fixed order."""
    channels = []
    if EMAIL_ENABLED:
        channels.append("email")
    if TELEGRAM_ENABLED:
        channels.append("telegram")
    return channels


def new_cycle_summary() -> dict:
    """Empty cycle summary. matches/new_offers stay None until the
    cycle counts the matches."""
    return {
        "exit_code": None,
        "outcome": None,
        "error": None,
        "skip_reason": None,
        "blocked_status_code": None,
        "failed_store_ids": [],
        "matches": None,
        "new_offers": None,
        "first_run": False,
    }


# Summary of the last cycle (run_ikea_check_cycle()) for the message after /sprawdz.
LAST_CYCLE_SUMMARY: dict = new_cycle_summary()


def run_ikea_check_cycle() -> int:
    """One cycle: fetching offers, backoff and access alert, delivery per
    channel, and finally a single update of the 'health' block (monitor
    failure alert). An unexpected exception is logged and counted as a
    failed cycle, so it does not break the daemon loop.

    Exit code: 0 - success/no new offers; 1 - no store fetched,
    state read error or unexpected error; 2 - some channel failed
    (progress saved); 3 - state file write error. The cycle summary
    (for /sprawdz) is kept in LAST_CYCLE_SUMMARY."""
    global LAST_CYCLE_SUMMARY
    LAST_CYCLE_SUMMARY = new_cycle_summary()
    try:
        exit_code, outcome, error_description = _run_check_cycle()
    except Exception as exc:
        log(
            f"Unexpected error in the offer check cycle: {exception_text(exc)}\n"
            f"{traceback.format_exc()}",
            to_stderr=True,
        )
        exit_code, outcome = 1, CYCLE_UNHEALTHY
        error_description = tr(
            "check.cycle.error.unexpected", error_type=type(exc).__name__, error=exc
        )
    LAST_CYCLE_SUMMARY.update(exit_code=exit_code, outcome=outcome, error=error_description)

    try:
        update_health_state(outcome, error_description)
    except Exception as exc:
        log(f"Error updating the monitor state ('health' block): {exception_text(exc)}", to_stderr=True)
    return exit_code


def _outcome_with_state_error(fetch_outcome: str, fetch_error, state_error: str) -> tuple:
    """(outcome, description) after a state file error: the cycle failed, unless
    it was skipped anyway (no stores)."""
    if fetch_outcome == CYCLE_SKIPPED:
        return CYCLE_SKIPPED, None
    return CYCLE_UNHEALTHY, "; ".join(part for part in (fetch_error, state_error) if part)


def _run_check_cycle() -> tuple:
    """The actual cycle of run_ikea_check_cycle(). Returns (exit code, outcome for
    the 'health' block, error description or None). 'pending' in STATE_FILE remembers
    which channels have already delivered an offer, so a retry goes only to the
    missing ones; an offer moves to 'seen' after delivery through all
    active channels. Channel errors (code 2) do not spoil the outcome - the alert
    would have no way to get through anyway."""
    summary = LAST_CYCLE_SUMMARY
    if not SEARCH_TERMS and not SEARCH_ARTICLE_NUMBERS:
        log(
            "No active keywords or article numbers - "
            "offer monitoring is paused."
        )
        summary["skip_reason"] = tr("check.skip_reason.no_search_terms")
        return 0, CYCLE_SKIPPED, None

    if STORE_IDS:
        record_check_started()
    else:
        summary["skip_reason"] = tr("check.skip_reason.no_stores")

    try:
        content, store_errors = fetch_all_offers()
    except Exception as exc:
        log(f"API request error: {exc}", to_stderr=True)
        return 1, CYCLE_UNHEALTHY, tr("check.cycle.error.api_request", error=exception_text(exc))

    update_blocking_backoff_state(store_errors)
    summary["failed_store_ids"] = [str(store_id) for store_id in store_errors]

    # The access alert works in cron and daemon (the state is persistent).
    if not STORE_IDS:
        # Nothing was checked - such a run can neither confirm nor
        # clear the alert state (nor the 'health' state).
        fetch_outcome, fetch_error = CYCLE_SKIPPED, None
    elif all_stores_blocked_by_403_429(store_errors):
        blocked_status_code = sorted({
            exc.status_code for exc in store_errors.values()
            if isinstance(exc, BlockedByServerError)
        })[-1]
        summary["blocked_status_code"] = blocked_status_code
        handle_access_notification_state(True, blocked_status_code)
        # A full block has its own access alert - no double alert.
        fetch_outcome, fetch_error = CYCLE_SKIPPED, None
    elif full_cycle_fetched_successfully(store_errors):
        handle_access_notification_state(False, None)
        fetch_outcome, fetch_error = CYCLE_HEALTHY, None
    else:
        reset_pending_outage_after_partial_cycle()
        fetch_outcome, fetch_error = CYCLE_UNHEALTHY, describe_store_errors(store_errors)

    if store_errors and len(store_errors) >= len(STORE_IDS):
        log(
            "Failed to fetch offers from any store "
            f"({len(store_errors)}/{len(STORE_IDS)}). Aborting the cycle.",
            to_stderr=True,
        )
        return 1, fetch_outcome, fetch_error

    if store_errors:
        log(
            f"Failed to fetch {len(store_errors)}/{len(STORE_IDS)} stores "
            f"({', '.join(str(sid) for sid in store_errors)}) - continuing with the rest.",
            to_stderr=True,
        )

    matching_offers = flatten_matching_offers(content)
    if STORE_IDS:
        # Here at least one store has been fetched - there is something to show in /oferty.
        record_last_matches(matching_offers, list(store_errors))
        summary["matches"] = len(matching_offers)
    current_uuids = {o["offer_uuid"] for o in matching_offers if o.get("offer_uuid")}

    try:
        state = load_seen_state()
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        # ValueError covers JSONDecodeError; TypeError/AttributeError -
        # valid JSON with a wrong structure (e.g. a list instead of an object).
        log(f"State file read error: {exc}", to_stderr=True)
        return (1, *_outcome_with_state_error(
            fetch_outcome, fetch_error, tr("check.cycle.error.state_read", error=exception_text(exc))
        ))

    seen_uuids = state["seen"]
    pending = state["pending"]   # {uuid: [channels_delivered]}

    first_run = not os.path.exists(STATE_FILE)
    if first_run and not ALERT_EXISTING_ON_FIRST_RUN:
        try:
            save_seen_state(current_uuids, {})
        except OSError as exc:
            log(f"State file write error: {exc}", to_stderr=True)
            return (3, *_outcome_with_state_error(
                fetch_outcome, fetch_error, tr("check.cycle.error.state_write", error=exception_text(exc))
            ))
        log(
            "First run: state saved without sending an alert. "
            f"Matches found: {len(matching_offers)}."
        )
        summary.update(new_offers=0, first_run=True)
        return 0, fetch_outcome, fetch_error

    # Offers that disappeared from the API drop out of pending - only with complete
    # data from all stores; in a partial cycle an offer from an
    # unavailable store may still exist.
    if not store_errors:
        pending = {uuid: ch for uuid, ch in pending.items() if uuid in current_uuids}

    # Only currently enabled channels count, so disabling a channel does not
    # leave offers in pending forever.
    active_channels = _enabled_channels()
    active_channels_set = set(active_channels)

    # Offers that at least one active channel has not delivered yet.
    new_offers = []
    for o in matching_offers:
        uuid = o.get("offer_uuid")
        if not uuid:
            continue
        if uuid in seen_uuids:
            continue
        delivered_so_far = set(pending.get(uuid, []))
        remaining = active_channels_set - delivered_so_far
        if remaining:
            new_offers.append(o)
    summary["new_offers"] = len(new_offers)

    any_channel_failed = False
    if new_offers:
        # Each channel gets only the offers it has not delivered yet.
        for channel in active_channels:
            channel_offers = [
                o for o in new_offers
                if channel not in set(pending.get(o["offer_uuid"], []))
            ]
            if not channel_offers:
                continue

            channel_error = None
            try:
                if channel == "email":
                    send_email(channel_offers)
                elif channel == "telegram":
                    send_telegram(channel_offers)
            except Exception as exc:
                channel_error = str(exc)
                log(f"Error sending notification ({channel}: {channel_error})", to_stderr=True)
                any_channel_failed = True

            if channel_error is None:
                for o in channel_offers:
                    uuid = o["offer_uuid"]
                    already = pending.get(uuid, [])
                    if channel not in already:
                        pending[uuid] = sorted(set(already) | {channel})

    # Promotion to seen once all active channels have delivered - also without
    # new offers (e.g. after disabling a channel that kept failing).
    if active_channels_set:
        newly_seen = set()
        for uuid, delivered_channels in list(pending.items()):
            # In a partial cycle we do not promote offers not visible in this
            # cycle - their store may simply have failed to respond.
            if store_errors and uuid not in current_uuids:
                continue

            if active_channels_set <= set(delivered_channels):
                newly_seen.add(uuid)
                del pending[uuid]

        seen_uuids |= newly_seen

    try:
        save_seen_state(seen_uuids, pending)
    except OSError as exc:
        log(f"State file write error: {exc}", to_stderr=True)
        return (3, *_outcome_with_state_error(
            fetch_outcome, fetch_error, tr("check.cycle.error.state_write", error=exception_text(exc))
        ))

    if any_channel_failed:
        # The progress of working channels is already saved.
        return 2, fetch_outcome, fetch_error

    if new_offers:
        log(f"Notification sent: {len(new_offers)} new offer(s).")
    else:
        log(f"No new offers (currently visible matches: {len(matching_offers)}).")

    return 0, fetch_outcome, fetch_error


def request_shutdown(signum=None, frame=None) -> None:
    """SIGTERM/SIGINT handler: sets SHUTDOWN_EVENT, the daemon loop ends
    after the current pass."""
    SHUTDOWN_EVENT.set()


def install_shutdown_signal_handlers() -> None:
    """Installs SIGTERM/SIGINT handlers - only from run_daemon(), never on import."""
    signal.signal(signal.SIGTERM, request_shutdown)
    signal.signal(signal.SIGINT, request_shutdown)


def seconds_until_next_allowed_check(state: BackoffState, now_wall_clock=None) -> "float | None":
    """Seconds from now to the saved next_allowed_check_at (wall clock time).
    None - no active backoff; 0.0 - the deadline has already passed (e.g. a long
    service downtime), we check right away. The only place computing the
    time.time() difference; the daemon loop keeps counting with a monotonic clock."""
    if state.next_allowed_check_at is None:
        return None
    now_wall_clock = time.time() if now_wall_clock is None else now_wall_clock
    remaining = state.next_allowed_check_at - now_wall_clock
    return max(0.0, remaining)


def blocking_backoff_active(now_wall_clock=None) -> "float | None":
    """Seconds until the end of the persistent backoff after 403/429, or None when
    a request to IKEA is already allowed (no backoff or the deadline has passed)."""
    remaining = seconds_until_next_allowed_check(get_blocking_backoff_state(), now_wall_clock)
    if remaining is None or remaining <= 0:
        return None
    return remaining


def log_cron_backoff_skip(remaining_seconds: float) -> None:
    """Message about skipping a check in cron mode because of backoff."""
    state = get_blocking_backoff_state()
    until_txt = format_local_timestamp(state.next_allowed_check_at)
    log(
        f"Backoff active after block/rate limit (failure #{state.failure_count} "
        f"in a row, last HTTP {state.last_status_code}) - skipping the offer "
        f"check until {until_txt} ({remaining_seconds:.0f}s left), no request to IKEA."
    )


# ---------------- CHECK HOURS WINDOW (CHECK_HOURS) ----------------
# Server local time. now (datetime) can be injected in tests.

def format_check_hours() -> str:
    """'8:00-22:00' or tr('check.hours.unrestricted') ('no restrictions')."""
    if CHECK_HOURS is None:
        return tr("check.hours.unrestricted")
    start, end = CHECK_HOURS
    return f"{start}:00-{end}:00"


def within_check_hours(now=None) -> bool:
    """Whether offers may be checked now (always, when CHECK_HOURS is empty)."""
    if CHECK_HOURS is None:
        return True
    hour = (datetime.now() if now is None else now).hour
    start, end = CHECK_HOURS
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end


def seconds_until_check_hours_open(now=None) -> float:
    """Seconds until the CHECK_HOURS window opens (0 when open). A difference of
    timestamps rather than dates, so a daylight saving time change does not break it."""
    now = datetime.now() if now is None else now
    if within_check_hours(now):
        return 0.0
    opening = now.replace(hour=CHECK_HOURS[0] % 24, minute=0, second=0, microsecond=0)
    if opening <= now:
        opening += timedelta(days=1)
    return max(0.0, opening.timestamp() - now.timestamp())


def check_hours_opening_text() -> str:
    """Time of the next window opening, for logs and replies."""
    return format_local_timestamp(time.time() + seconds_until_check_hours_open())


# ---------------- /sprawdz - ON-DEMAND CHECK ----------------

def seconds_until_forced_check_allowed(now_wall_clock=None) -> float:
    """Seconds until MIN_CHECK_INTERVAL_SECONDS since the start of the last
    check has elapsed (0 - allowed). A start "in the future" (clock set back) blocks
    for at most the full interval, not for hours."""
    last_started = get_last_check_started_at()
    if last_started is None:
        return 0.0
    now_wall_clock = time.time() if now_wall_clock is None else now_wall_clock
    remaining = MIN_CHECK_INTERVAL_SECONDS - (now_wall_clock - last_started)
    return min(float(MIN_CHECK_INTERVAL_SECONDS), max(0.0, remaining))


def request_forced_check(now_wall_clock=None) -> str:
    """Handles /sprawdz: sets FORCE_CHECK_REQUESTED, unless a backoff after
    403/429 is in progress, less than MIN_CHECK_INTERVAL_SECONDS has passed since
    the start of the last check, or a request is already waiting. Returns the reply."""
    if FORCE_CHECK_REQUESTED.is_set():
        return tr("check.request.already_scheduled")
    now_wall_clock = time.time() if now_wall_clock is None else now_wall_clock
    if blocking_backoff_active(now_wall_clock) is not None:
        backoff = get_blocking_backoff_state()
        code_txt = (
            f"HTTP {backoff.last_status_code}" if backoff.last_status_code is not None
            else "HTTP 403/429"
        )
        return tr(
            "check.request.backoff_active",
            code=code_txt,
            until=format_local_timestamp(backoff.next_allowed_check_at),
        )
    wait_seconds = seconds_until_forced_check_allowed(now_wall_clock)
    if wait_seconds > 0:
        return tr(
            "check.request.too_soon",
            minutes=MIN_CHECK_INTERVAL_SECONDS // 60,
            until=format_local_timestamp(now_wall_clock + wait_seconds),
        )
    FORCE_CHECK_REQUESTED.set()
    log("Telegram: request to check offers right away (/sprawdz).")
    return tr("check.request.started")


def _escaped_error_text(error) -> str:
    """Error description for a Telegram message: no secrets or URLs, escaped."""
    return escape_html(sanitize_error_description(error or tr("check.summary.unknown_error")))


def format_forced_check_summary(summary: dict) -> str:
    """Short summary of an on-demand cycle (LAST_CYCLE_SUMMARY)."""
    if summary.get("skip_reason"):
        return tr("check.summary.skipped", reason=escape_html(summary["skip_reason"]))
    if summary.get("blocked_status_code") is not None:
        return tr("check.summary.blocked", status_code=summary["blocked_status_code"])
    if summary.get("matches") is None:
        return tr("check.summary.failed", error=_escaped_error_text(summary.get("error")))

    new_offers = summary.get("new_offers")
    new_txt = "?" if new_offers is None else str(new_offers)
    lines = [
        tr_n("check.summary.checked", summary["matches"], new_offers=new_txt)
    ]
    if summary.get("first_run"):
        lines.append(tr("check.summary.first_run"))
    if summary.get("failed_store_ids"):
        lines.append(tr(
            "check.summary.failed_stores",
            stores=_store_list_text(summary["failed_store_ids"]),
        ))
    exit_code = summary.get("exit_code")
    if exit_code == 2:
        lines.append(tr("check.summary.partial_delivery"))
    elif exit_code not in (0, None):
        lines.append(tr("check.summary.error", error=_escaped_error_text(summary.get("error"))))
    return "\n".join(lines)


def send_forced_check_summary() -> None:
    """Sends the cycle summary to TELEGRAM_CHAT_ID; an error goes only to the log."""
    if not TELEGRAM_ENABLED:
        return
    try:
        telegram_send_message(
            format_forced_check_summary(LAST_CYCLE_SUMMARY), disable_preview=True
        )
    except Exception as exc:
        log(f"Failed to send the /sprawdz result: {exception_text(exc)}", to_stderr=True)


def run_check_cycle_now(forced: bool) -> int:
    """IKEA cycle; an on-demand cycle (/sprawdz) is followed by its summary."""
    if forced:
        log("On-demand offer check (/sprawdz).")
    exit_code = run_ikea_check_cycle()
    if forced:
        send_forced_check_summary()
    return exit_code


def telegram_long_poll_timeout(seconds_until_check: float) -> int:
    """Long polling timeout: TELEGRAM_LONG_POLL_SECONDS, but no longer than
    until the next IKEA check (rounded up to a full second), so that the
    offer schedule does not shift by more than about 1 s."""
    return min(TELEGRAM_LONG_POLL_SECONDS, max(0, math.ceil(seconds_until_check)))


def run_daemon() -> int:
    """Daemon mode loop: Telegram often, IKEA offers less often. Intervals
    are counted with time.monotonic(), so clock jumps (NTP) do not
    change them; the persistent backoff deadline (wall clock time) is converted to
    seconds at startup and after every cycle. With long polling it waits for
    commands in getUpdates itself instead of in SHUTDOWN_EVENT.wait(). A deadline
    falling outside CHECK_HOURS waits for the window to open; /sprawdz
    starts a cycle right away. After SIGTERM/SIGINT it ends without a new cycle
    (after the current long polling request or the ongoing IKEA cycle) and
    returns 0."""
    install_shutdown_signal_handlers()
    long_polling = TELEGRAM_ENABLED and TELEGRAM_LONG_POLL_SECONDS > 0
    if not TELEGRAM_ENABLED:
        telegram_txt = "Telegram disabled"
    elif long_polling:
        telegram_txt = f"Telegram: long polling up to {TELEGRAM_LONG_POLL_SECONDS}s"
    else:
        telegram_txt = f"Telegram every {TELEGRAM_POLL_INTERVAL_SECONDS}s"
    log(
        f"Starting in daemon mode (IKEA every ~{CHECK_INTERVAL_SECONDS}s "
        f"+/-{CHECK_INTERVAL_JITTER_PERCENT}% jitter, CHECK_HOURS window: "
        f"{format_check_hours() if CHECK_HOURS else 'no restrictions'}, {telegram_txt})."
    )

    # A restart does not reset an active backoff - we respect the saved deadline.
    persisted_state = get_blocking_backoff_state()
    persisted_delay = seconds_until_next_allowed_check(persisted_state)
    if persisted_delay is not None:
        next_check_interval = persisted_delay
        log(
            f"Resuming after restart with an active backoff (failure "
            f"#{persisted_state.failure_count} in a row, HTTP "
            f"{persisted_state.last_status_code}) - next attempt in "
            f"{next_check_interval:.0f}s."
        )
    else:
        next_check_interval = compute_jittered_interval()

    # The first offer check only after next_check_interval, not right away.
    last_ikea_check_monotonic = time.monotonic()
    # Log about the closed CHECK_HOURS window once per closing.
    closed_window_logged = False

    while not SHUTDOWN_EVENT.is_set():
        # Without long polling and after a Telegram error (backoff) we wait the full
        # TELEGRAM_POLL_INTERVAL_SECONDS.
        long_poll_succeeded = False
        if TELEGRAM_ENABLED:
            long_poll_seconds = 0
            if long_polling:
                # With the CHECK_HOURS window closed, the time until it opens
                # counts - not a past deadline, otherwise we would poll every ~1 s.
                long_poll_seconds = telegram_long_poll_timeout(max(
                    next_check_interval - (time.monotonic() - last_ikea_check_monotonic),
                    seconds_until_check_hours_open(),
                ))
            poll_started_monotonic = time.monotonic()
            try:
                handle_telegram_updates(long_poll_seconds=long_poll_seconds)
                long_poll_succeeded = long_polling
            except Exception as exc:
                log(f"Error handling Telegram commands: {exc}", to_stderr=True)

        if SHUTDOWN_EVENT.is_set():
            break

        # /sprawdz starts a cycle right away (also outside CHECK_HOURS);
        # the schedule is then counted anew.
        forced = FORCE_CHECK_REQUESTED.is_set()
        check_due = time.monotonic() - last_ikea_check_monotonic >= next_check_interval
        if check_due and not forced and not within_check_hours():
            # The deadline has passed, but the window is closed: the cycle starts after it opens.
            if not closed_window_logged:
                log(
                    f"Outside the CHECK_HOURS window ({format_check_hours()}) - "
                    "offer checks paused until the window opens "
                    f"({check_hours_opening_text()})."
                )
                closed_window_logged = True
            check_due = False
        if forced or check_due:
            FORCE_CHECK_REQUESTED.clear()
            closed_window_logged = False
            run_check_cycle_now(forced)
            # Timestamp after the cycle, so the fetch time does not shorten the interval.
            last_ikea_check_monotonic = time.monotonic()

            backoff_state = get_blocking_backoff_state()
            if backoff_state.failure_count > 0:
                # The cycle has already saved the deadline; we convert it to this loop's clock.
                next_check_interval = seconds_until_next_allowed_check(backoff_state) or 0.0
                log(
                    f"Backoff active (failure #{backoff_state.failure_count} in a row, "
                    f"HTTP {backoff_state.last_status_code}) - next attempt in "
                    f"{next_check_interval:.0f}s."
                )
            else:
                next_check_interval = compute_jittered_interval()
                log(f"Next offer check in {next_check_interval:.0f}s.")

        if long_poll_succeeded:
            # The long poll has already waited; we only top up to the minimum interval.
            wait_seconds = max(
                0.0,
                TELEGRAM_LONG_POLL_MIN_INTERVAL_SECONDS
                - (time.monotonic() - poll_started_monotonic),
            )
        else:
            wait_seconds = TELEGRAM_POLL_INTERVAL_SECONDS
        # wait() wakes up right after SHUTDOWN_EVENT is set (sleep() does not).
        SHUTDOWN_EVENT.wait(wait_seconds)

    log("Stopping (SIGTERM/SIGINT) - ending the daemon loop without starting a new cycle.")
    return 0


def warn_if_systemd_without_daemon_mode() -> None:
    """Warns when the process runs under systemd (INVOCATION_ID) but RUN_MODE
    is not 'daemon': a single pass and exit 0 may cause systemd
    not to restart the service."""
    if os.environ.get("INVOCATION_ID") and RUN_MODE != "daemon":
        log(
            "WARNING: the process was started by systemd, but RUN_MODE in "
            f"{CONFIG_FILE} is not set to 'daemon' (currently: "
            f"'{RUN_MODE}'). The script will do a single 'cron' pass and "
            "exit with status 0 - systemd (Type=simple) may treat "
            "this as a normal exit and will NOT restart the service. Set "
            f"RUN_MODE=daemon in {CONFIG_FILE} if you want to use this "
            "script as a systemd service.",
            to_stderr=True,
        )


def make_console_output_safe() -> None:
    """A log must not crash the script with a character outside the console encoding.
    On Windows, stdout redirected to a file (Task Scheduler) has an
    ANSI encoding (e.g. cp1250) that lacks e.g. emoji from a product
    name or a Telegram command; instead of UnicodeEncodeError such a character
    goes to the log as \\uXXXX. With UTF-8 (Linux, WSL) nothing changes."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(errors="backslashreplace")
        except (OSError, ValueError):
            pass


def main() -> int:
    make_console_output_safe()
    try:
        initialize_runtime()
    except ConfigError as exc:
        # ConfigError messages contain no passwords or token.
        log(f"Configuration error: {exc}", to_stderr=True)
        log(
            f"Fix the configuration ({CONFIG_FILE}) and run the script again. "
            f"Exit code {EXIT_CONFIG_ERROR} - systemd does not restart the service in that case.",
            to_stderr=True,
        )
        return EXIT_CONFIG_ERROR

    warn_if_systemd_without_daemon_mode()

    if TELEGRAM_ENABLED and RUN_MODE != "daemon":
        # In cron we check commands once, before the offers (in daemon - the loop).
        try:
            handle_telegram_updates()
        except Exception as exc:
            log(f"Error handling Telegram commands: {exc}", to_stderr=True)

    if RUN_MODE == "daemon":
        return run_daemon()

    # Cron fires according to the crontab, so the backoff deadline has to be checked
    # here - otherwise every run during a block would query IKEA.
    remaining = blocking_backoff_active()
    if remaining is not None:
        log_cron_backoff_skip(remaining)
        return 0

    # /sprawdz from the commands above: the same cycle (also outside CHECK_HOURS), plus
    # a summary on Telegram.
    forced = FORCE_CHECK_REQUESTED.is_set()
    FORCE_CHECK_REQUESTED.clear()
    if not forced and not within_check_hours():
        log(
            f"Outside the CHECK_HOURS window ({format_check_hours()}) - skipping "
            "the offer check, no request to IKEA. The window opens "
            f"{check_hours_opening_text()}."
        )
        return 0
    return run_check_cycle_now(forced)


# ---------------- UI TEXTS (see tr() and tr_n()) ----------------
# One dict per language, same keys. Templates use str.format() named fields
# (literal braces doubled); values are HTML-escaped by the caller where needed.
# Plural keys end with the category from PLURAL_RULES (en: .one/.other,
# pl: .one/.few/.many). English command names in "en", Polish in "pl";
# handle_command() accepts both. tests check that the languages match.
MESSAGES = {
    "en": {
        "access.outage.email_subject": "IKEA Okazje: no access (HTTP 403/429)",
        "access.outage.message": (
            "IKEA is rejecting the monitor's requests (HTTP 403/429).\n"
            "The monitor is still running, but it currently cannot fetch offers.\n"
            "Further identical errors will not send more notifications."
        ),
        "access.recovery.email_subject": "IKEA Okazje: access restored",
        "access.recovery.message": (
            "The IKEA monitor can fetch offers again.\n"
            "Access to the data has been restored."
        ),
        "catalog.backoff_active": "IKEA limited requests (backoff after HTTP 403/429)",
        "check.cycle.error.api_request": "API request error: {error}",
        "check.cycle.error.state_read": "state file (read): {error}",
        "check.cycle.error.state_write": "state file (write): {error}",
        "check.cycle.error.unexpected": "unexpected error: {error_type}: {error}",
        "check.hours.unrestricted": "no restrictions",
        "check.request.already_scheduled": (
            "An offer check is already scheduled - the result will come in a separate message."
        ),
        "check.request.backoff_active": (
            "IKEA has limited requests ({code}) - backoff in progress, a check will be possible "
            "after {until}."
        ),
        "check.request.started": "Checking offers now, the result will come in a separate message.",
        "check.request.too_soon": (
            "The last offer check started less than {minutes} min ago - /check will be possible "
            "after {until}."
        ),
        "check.skip_reason.no_search_terms": "no keywords or article numbers",
        "check.skip_reason.no_stores": "no active stores",
        "check.summary.blocked": (
            "Check failed: IKEA rejected the requests (HTTP {status_code}). Next attempt after "
            "the backoff - details in /status."
        ),
        "check.summary.checked.one": (
            "Checked: {n} match, {new_offers} new (notifications about new offers are sent "
            "separately). List: /offers"
        ),
        "check.summary.checked.other": (
            "Checked: {n} matches, {new_offers} new (notifications about new offers are sent "
            "separately). List: /offers"
        ),
        "check.summary.error": "Error: {error}",
        "check.summary.failed": "Check failed: {error}",
        "check.summary.failed_stores": "Warning: failed to fetch stores: {stores}.",
        "check.summary.first_run": "First check: current offers saved as known, no notifications.",
        "check.summary.partial_delivery": "Some notifications were not sent - details in the logs.",
        "check.summary.skipped": "Check skipped: {reason}.",
        "check.summary.unknown_error": "unknown error",
        "cmd.add.added": "Added '{term}'. Current list: {terms}",
        "cmd.add.already_listed": "'{term}' is already on the list.",
        "cmd.add.invalid_limit": (
            "'{term}' has an invalid price limit. Example: /add sofa&lt;=1500 or /add "
            "sofa&lt;=80 EUR"
        ),
        "cmd.add.missing_arg": "Enter a keyword to add, e.g. /add stall",
        "cmd.add.updated": "Updated '{term}'. Current list: {terms}",
        "cmd.add_store.added": "Added store {name} ({store}) to monitoring.",
        "cmd.add_store.already_active": "{name} ({store}) is already active.",
        "cmd.add_store.circular_offline": (
            "Warning: at the check on {checked_at} IKEA had no \"Circular hub\" offers online in "
            "{country}, so the monitor may find nothing."
        ),
        "cmd.add_store.circular_unknown_country": (
            "Warning: country {country} is not on the built-in list - it is unknown whether IKEA "
            "sells \"Circular hub\" items online there."
        ),
        "cmd.add_store.invalid_id": (
            "Invalid store ID '{arg}' - enter a number, e.g. /addstore 1224, or a country and a "
            "number, e.g. /addstore de:324."
        ),
        "cmd.add_store.missing_arg": "Enter a store ID, e.g. /addstore 1224",
        "cmd.add_store.unknown_country": "Unknown country '{country}'. Countries: {countries}.",
        "cmd.add_store.unknown_id": "Unknown store ID '{arg}'.",
        "cmd.add_store.unknown_id_in_country": (
            "Unknown store ID '{arg}' in country {country_code}. List: /stores {country} [city]"
        ),
        "cmd.add_store.unverified": (
            "Warning: could not check the number against the IKEA store list ({error}). If the "
            "number is wrong, the next check will report an error for this store - remove it "
            "with /removestore {store}."
        ),
        "cmd.common.none": "(none)",
        "cmd.common.unknown_error": "unknown error",
        "cmd.common.unknown_time": "unknown time",
        "cmd.country_stores.example_placeholder": "{country}:&lt;number&gt;",
        "cmd.country_stores.fetch_failed": (
            "Could not fetch the IKEA store list ({country_code}): {error}. Try again later or "
            "add the store by number: /addstore {country}:&lt;number&gt;."
        ),
        "cmd.country_stores.footer": "Add: /addstore {example}",
        "cmd.country_stores.more": (
            "... and {count} more - narrow the list, e.g. /stores {country} &lt;city&gt;"
        ),
        "cmd.country_stores.no_match": "(no matching stores)",
        "cmd.country_stores.stale": "Note: the list may be outdated (it could not be refreshed).",
        "cmd.country_stores.title": "<b>IKEA stores ({country_code}):</b>",
        "cmd.country_stores.title_phrase": "<b>IKEA stores ({country_code}), phrase '{phrase}':</b>",
        "cmd.error": "Error while handling the command: {error}",
        "cmd.help.text": (
            "<b>Commands:</b>\n"
            "/add &lt;word&gt; - add a keyword; with its own price limit: /add sofa&lt;=1500\n"
            "/remove &lt;word&gt; - remove a keyword\n"
            "/number &lt;no&gt; - add an article number\n"
            "/removenumber &lt;no&gt; - remove an article number\n"
            "/stores [country] [city] - show active and available stores, e.g. /stores de\n"
            "/addstore &lt;ID&gt; - add a store to monitoring (from another country: de:324)\n"
            "/removestore &lt;ID&gt; - remove a store from monitoring\n"
            "/maxprice [currency] &lt;price&gt; - price limit, e.g. /maxprice 300, /maxprice EUR "
            "80 (off - disable, reset - as in the settings file)\n"
            "/mindiscount &lt;percent&gt; - minimum discount (off, reset)\n"
            "/status - show current monitoring and check status\n"
            "/offers - matches from the last check\n"
            "/check - check offers now (at most once every {minutes} min)\n"
            "/help - this list\n"
            "Polish command names (/dodaj, /sklepy, ...) work too."
        ),
        "cmd.max_price.invalid": "'{arg}' is not a valid price limit.",
        "cmd.max_price.none": "Max. price: no limit",
        "cmd.max_price.off": "Max. price disabled.",
        "cmd.max_price.off_currency": (
            "Separate {currency} limit removed - {currency} offers use the general max. price."
        ),
        "cmd.max_price.reset": "Price limits restored from the settings file.",
        "cmd.max_price.reset_currency": "{currency} limit restored from the settings file.",
        "cmd.max_price.set": "Max. price set to {price}.",
        "cmd.max_price.set_currency": "Max. price {currency} set to {price}.",
        "cmd.max_price.usage": (
            "Usage: /maxprice 300, /maxprice EUR 80, /maxprice off, /maxprice EUR off, /maxprice "
            "reset"
        ),
        "cmd.min_discount.invalid": "'{arg}' is not a valid discount (0-100).",
        "cmd.min_discount.none": "Min. discount: none",
        "cmd.min_discount.off": "Min. discount disabled.",
        "cmd.min_discount.reset": "Min. discount restored from the settings file.",
        "cmd.min_discount.set": "Min. discount set to {percent}%.",
        "cmd.min_discount.usage": "Usage: /mindiscount 30, /mindiscount off, /mindiscount reset",
        "cmd.number.added": "Added number '{number}'. Current list: {numbers}",
        "cmd.number.already_listed": "Number '{number}' is already on the list.",
        "cmd.number.missing_arg": "Enter an article number, e.g. /number 90557419",
        "cmd.number.no_digits": "'{number}' contains no digits - enter a valid article number.",
        "cmd.offers.group_items": "Items: {count} - {links}",
        "cmd.offers.group_items_more": "Items: {count} - {links} and {more} more",
        "cmd.offers.header": "<b>Matches from the last check</b> ({time})",
        "cmd.offers.incomplete_stores": (
            "Note: no data from stores: {stores} - their offers may be missing here."
        ),
        "cmd.offers.item_no_number": "offer without a number",
        "cmd.offers.item_number": "offer {number}",
        "cmd.offers.list_note": "Based on the keywords and numbers at the time of that check.",
        "cmd.offers.more_products.one": "... and {n} more product",
        "cmd.offers.more_products.other": "... and {n} more products",
        "cmd.offers.no_data": "No data - offers have not been checked yet.",
        "cmd.offers.no_matches": "No matches in this check.",
        "cmd.offers.read_error": (
            "Could not read the saved matches - the file will be overwritten at the next offer "
            "check."
        ),
        "cmd.offers.reserve": "Reserve",
        "cmd.offers.summary": "Offers: {offers}, products: {products}.",
        "cmd.remove.missing_arg": "Enter a keyword to remove, e.g. /remove stall",
        "cmd.remove.not_listed": "'{term}' was not on the list.",
        "cmd.remove.removed": "Removed '{term}'. Current list: {terms}",
        "cmd.remove_number.missing_arg": (
            "Enter an article number to remove, e.g. /removenumber 90557419"
        ),
        "cmd.remove_number.not_listed": "Number '{number}' was not on the list.",
        "cmd.remove_number.removed": "Removed number '{number}'. Current list: {numbers}",
        "cmd.remove_store.missing_arg": "Enter a store ID to remove, e.g. /removestore 294",
        "cmd.remove_store.none_left": (
            "Warning: you have no active stores left - monitoring will not fetch any offers "
            "until you add at least one (/addstore &lt;ID&gt;)."
        ),
        "cmd.remove_store.not_active": "Store '{store}' is not active.",
        "cmd.remove_store.removed": "Removed store {name} ({store}) from monitoring.",
        "cmd.status.alert_active": "Monitor failure alert active. Last error: {error}",
        "cmd.status.article_numbers": "Article numbers: {numbers}",
        "cmd.status.backoff": "Backoff after an IKEA block ({code}): checks paused until {time}",
        "cmd.status.check_hours": "Check window (CHECK_HOURS): {hours} - {state}",
        "cmd.status.check_hours_closed": "closed now, opens {opening}",
        "cmd.status.check_hours_open": "open now",
        "cmd.status.check_hours_unlimited": "Check window (CHECK_HOURS): no restrictions",
        "cmd.status.exclude": "Blacklist: {terms}",
        "cmd.status.filter_overrides": (
            "Price/discount filters changed from Telegram (/maxprice reset and /mindiscount "
            "reset restore the settings file)."
        ),
        "cmd.status.header": "<b>Current monitoring:</b>",
        "cmd.status.keywords": "Keywords: {terms}",
        "cmd.status.last_success": "Last successful check: {time}",
        "cmd.status.last_success_never": "Last successful check: none yet",
        "cmd.status.match_mode": "Keyword matching: {mode}",
        "cmd.status.match_mode_substring": "part of text",
        "cmd.status.match_mode_whole_words": "whole words (MATCH_WHOLE_WORDS)",
        "cmd.status.matches": "Matches in the last check ({time}): {count} - list: /offers",
        "cmd.status.matches_no_data": "Matches in the last check: no data",
        "cmd.status.matches_unreadable": "Matches in the last check: no data (file unreadable)",
        "cmd.status.max_price": "Max. price: {price}",
        "cmd.status.max_price_currency": "Max. price {currency}: {limit}",
        "cmd.status.max_price_other_currencies": "Max. price (other currencies): {price}",
        "cmd.status.min_discount": "Min. discount: {percent}%",
        "cmd.status.no_error_description": "no description",
        "cmd.status.run_mode": "Run mode: {mode}",
        "cmd.status.stores_header": "Active stores:",
        "cmd.stores.active_header": "<b>Active stores:</b>",
        "cmd.stores.all_header": "<b>All available stores:</b>",
        "cmd.stores.country_list": (
            "<b>Stores ({country_code}):</b> list from ikea.com - /stores {country}"
        ),
        "cmd.stores.full_list": "Full list from ikea.com (including new stores): /stores {country}",
        "cmd.stores.none_active": "(none - monitoring will not fetch any offers)",
        "cmd.stores.other_countries_hint": (
            "Stores in another country: /stores &lt;country&gt; [city], e.g. /stores de or "
            "/stores de berlin. Countries: {countries}."
        ),
        "cmd.stores.usage": (
            "Use /addstore &lt;ID&gt;, e.g. /addstore {example}, to add a store, or /removestore "
            "&lt;ID&gt; to remove it. Store from another country: /addstore de:324."
        ),
        "cmd.unknown": "Unknown command: {command}",
        "config.check_hours_invalid": (
            "Invalid CHECK_HOURS in {path}: '{value}' - expected the format H-H with whole hours "
            "from 0 to 24 and a different start and end, e.g. 8-22 or 22-6."
        ),
        "config.country_invalid": (
            "Invalid COUNTRY in {path}: '{value}'. Expected a two-letter IKEA country code: "
            "{countries} (add another country with COUNTRY_LANGUAGES, e.g. "
            "COUNTRY_LANGUAGES=xx:en)."
        ),
        "config.country_languages_invalid": (
            "Invalid COUNTRY_LANGUAGES in {path}: '{value}'. Expected comma-separated "
            "country:language entries, e.g. ch:fr,be:fr."
        ),
        "config.env_permissions_too_broad": (
            "Permissions of {path} are too broad: {permissions}. Set chmod 600."
        ),
        "config.env_unclosed_quote": "Unclosed quote in {path}, line {line} (key {setting}).",
        "config.env_unexpected_after_quote": (
            "Unexpected characters after the closing quote in {path}, line {line} (key "
            "{setting}). Only a comment starting with '#' is allowed."
        ),
        "config.int_invalid": "Invalid {setting} in {path}: '{value}' - expected an integer >= 0.",
        "config.int_out_of_range": (
            "Invalid {setting} in {path}: '{value}' - expected an integer from 0 to {max_value}."
        ),
        "config.no_notification_channel": (
            "No notification channel configured: SMTP_MODE='disabled' turns off e-mail, and "
            "Telegram is not configured (TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID). Configure either "
            "e-mail (set SMTP_MODE to 'gmail', 'local587' or 'exim' and fill in the required "
            "SMTP fields) or a complete Telegram setup - see README."
        ),
        "config.number_invalid": "Invalid {setting} in {path}: '{value}' is not a number.",
        "config.number_negative": (
            "Invalid {setting} in {path}: '{value}' - the value must not be negative."
        ),
        "config.number_not_positive": (
            "Invalid {setting} in {path}: '{value}' - the value must be greater than zero."
        ),
        "config.run_mode_invalid": (
            "Invalid RUN_MODE in {path}: '{value}'. Allowed values: cron, daemon."
        ),
        "config.search_term_invalid": (
            "Invalid SEARCH_TERMS in {path}: '{value}' - expected a keyword, optionally with a "
            "price limit, e.g. sofa<=1500 or sofa<=80 EUR (in .env use a dot for decimals)."
        ),
        "config.smtp_fields_missing": (
            "SMTP_MODE='{mode}' requires the following fields in {path}: {fields}. If you do not "
            "want to use e-mail, set SMTP_MODE=disabled and configure a complete Telegram setup "
            "(TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID) - see README."
        ),
        "config.smtp_mode_invalid": (
            "Invalid SMTP_MODE: '{value}'. Allowed values: gmail, local587, exim, disabled."
        ),
        "config.store_ids_unknown_country": (
            "Invalid STORE_IDS in {path}: '{value}' - unknown country '{country}'. Known "
            "countries: {countries}."
        ),
        "config.telegram_incomplete": (
            "Incomplete Telegram configuration: you need both TELEGRAM_BOT_TOKEN and "
            "TELEGRAM_CHAT_ID (either both or neither). Currently only {setting} is set."
        ),
        "config.telegram_token_invalid": (
            "Invalid TELEGRAM_BOT_TOKEN format (in {path} or in the environment variable): "
            "expected <number>:<letters, digits, _ and ->, e.g. 123456789:AAH-abc_def. Check "
            "spaces, quotes and comments on that line."
        ),
        "config.ui_language_invalid": (
            "Invalid UI_LANGUAGE in {path}: '{value}'. Allowed values: {allowed}."
        ),
        "health.alert.email_subject": "IKEA Okazje: monitor is not working correctly",
        "health.alert.message": (
            "The IKEA monitor cannot check offers correctly.\n"
            "Consecutive failed cycles: {failed_cycles}\n"
            "Last successful check: {last_success}\n"
            "Last error: {last_error}\n"
            "Details in the logs: journalctl -u ikea-okazje (systemd) or the cron log file.\n"
            "Further failed cycles will not send more notifications."
        ),
        "health.error.no_description": "no description",
        "health.error.store": "store {store_id}: {error}",
        "health.error.unknown": "unknown error",
        "health.recovery.email_subject": "IKEA Okazje: monitor is working again",
        "health.recovery.message": (
            "The IKEA monitor is checking offers correctly again.\n"
            "The last cycle finished without errors."
        ),
        "health.time.never": "never",
        "health.time.unknown": "unknown time",
        "notify.email.additional_info": "Info: {info}",
        "notify.email.article_numbers": "Article number: {article_numbers}",
        "notify.email.check_page": "Check the page:",
        "notify.email.condition": "Condition: {condition} ({condition_desc})",
        "notify.email.image": "Image: {image}",
        "notify.email.intro": "New offers found for: {search_terms}",
        "notify.email.item_link": "offer {offer_number} - {link}",
        "notify.email.item_no_link": "offer {offer_number} - link not available",
        "notify.email.items_count.one": "{n} item:",
        "notify.email.items_count.other": "{n} items:",
        "notify.email.offer_number": "Offer number: {offer_number}",
        "notify.email.price": (
            "Price: {price} {currency} (original price: {original_price} {currency}, discount: "
            "{discount})"
        ),
        "notify.email.product": "Product: {title} - {description}",
        "notify.email.reason_discount": "Reason for discount: {reason}",
        "notify.email.reservation_hint": (
            "Reservation: open the \"Circular hub online\" page, choose the right store and find "
            "the offer by its offer number."
        ),
        "notify.email.reservation_link": "Reservation link: {link}",
        "notify.email.store": "Store (storeId): {store_id} - {store_name}",
        "notify.email.subject": "IKEA Okazje: new offer - {titles}",
        "notify.telegram.banner": "<b>IKEA Okazje - new offer</b>",
        "notify.telegram.continued": "(cont.)",
        "notify.telegram.item_link": "offer {offer_number} - <a href=\"{link}\">Reserve</a>",
        "notify.telegram.item_no_link": "offer {offer_number} - link not available",
        "notify.telegram.items_count.one": "{n} new item:",
        "notify.telegram.items_count.other": "{n} new items:",
        "notify.telegram.meta_line": (
            "{store_name} | {price} {currency} (was {original_price}, discount {discount}) | "
            "condition: {condition}"
        ),
        "notify.value.na": "n/a",
        "notify.value.none": "none",
        "store.fallback_name": "Store {number}",
    },
    "pl": {
        "access.outage.email_subject": "IKEA Okazje: brak dostępu (HTTP 403/429)",
        "access.outage.message": (
            "IKEA odrzuca zapytania monitora (HTTP 403/429).\n"
            "Monitor nadal działa, ale aktualnie nie może pobrać ofert.\n"
            "Kolejne identyczne błędy nie będą wysyłały następnych powiadomień."
        ),
        "access.recovery.email_subject": "IKEA Okazje: dostęp odzyskany",
        "access.recovery.message": (
            "Monitor IKEA ponownie może pobierać oferty.\n"
            "Dostęp do danych został odzyskany."
        ),
        "catalog.backoff_active": "IKEA ograniczyła zapytania (backoff po HTTP 403/429)",
        "check.cycle.error.api_request": "błąd zapytania do API: {error}",
        "check.cycle.error.state_read": "plik stanu (odczyt): {error}",
        "check.cycle.error.state_write": "plik stanu (zapis): {error}",
        "check.cycle.error.unexpected": "nieoczekiwany błąd: {error_type}: {error}",
        "check.hours.unrestricted": "bez ograniczeń",
        "check.request.already_scheduled": (
            "Sprawdzenie ofert jest już zaplanowane - wynik przyjdzie w osobnej wiadomości."
        ),
        "check.request.backoff_active": (
            "IKEA ograniczyła zapytania ({code}) - trwa backoff, sprawdzenie będzie możliwe po "
            "{until}."
        ),
        "check.request.started": "Sprawdzam oferty teraz, wynik przyjdzie w osobnej wiadomości.",
        "check.request.too_soon": (
            "Ostatnie sprawdzenie ofert zaczęło się mniej niż {minutes} min temu - /sprawdz "
            "będzie możliwe po {until}."
        ),
        "check.skip_reason.no_search_terms": "brak słów kluczowych i numerów artykułów",
        "check.skip_reason.no_stores": "brak aktywnych sklepów",
        "check.summary.blocked": (
            "Sprawdzenie nieudane: IKEA odrzuciła zapytania (HTTP {status_code}). Kolejna próba "
            "po backoffie - szczegóły w /status."
        ),
        "check.summary.checked.few": (
            "Sprawdzono: {n} dopasowania, nowych: {new_offers} (powiadomienia o nowych ofertach "
            "idą osobno). Lista: /oferty"
        ),
        "check.summary.checked.many": (
            "Sprawdzono: {n} dopasowań, nowych: {new_offers} (powiadomienia o nowych ofertach "
            "idą osobno). Lista: /oferty"
        ),
        "check.summary.checked.one": (
            "Sprawdzono: {n} dopasowanie, nowych: {new_offers} (powiadomienia o nowych ofertach "
            "idą osobno). Lista: /oferty"
        ),
        "check.summary.error": "Błąd: {error}",
        "check.summary.failed": "Sprawdzenie nieudane: {error}",
        "check.summary.failed_stores": "Uwaga: nie udało się pobrać sklepów: {stores}.",
        "check.summary.first_run": (
            "Pierwsze sprawdzenie: obecne oferty zapisano jako znane, bez powiadomień."
        ),
        "check.summary.partial_delivery": (
            "Część powiadomień nie została wysłana - szczegóły w logach."
        ),
        "check.summary.skipped": "Sprawdzenie pominięte: {reason}.",
        "check.summary.unknown_error": "nieznany błąd",
        "cmd.add.added": "Dodano '{term}'. Aktualna lista: {terms}",
        "cmd.add.already_listed": "'{term}' już jest na liście.",
        "cmd.add.invalid_limit": (
            "'{term}' ma nieprawidłowy limit ceny. Przykład: /dodaj sofa&lt;=1500 albo /dodaj "
            "sofa&lt;=80 EUR"
        ),
        "cmd.add.missing_arg": "Podaj słowo do dodania, np. /dodaj stall",
        "cmd.add.updated": "Zmieniono '{term}'. Aktualna lista: {terms}",
        "cmd.add_store.added": "Dodano sklep {name} ({store}) do monitoringu.",
        "cmd.add_store.already_active": "{name} ({store}) już jest aktywny.",
        "cmd.add_store.circular_offline": (
            "Uwaga: przy sprawdzeniu {checked_at} IKEA nie miała w kraju {country} ofert \"Okazji "
            "na okrągło\" online, więc monitor może nic nie znajdować."
        ),
        "cmd.add_store.circular_unknown_country": (
            "Uwaga: kraj {country} jest spoza wbudowanej listy - nie wiadomo, czy IKEA sprzedaje "
            "tam \"Okazje na okrągło\" online."
        ),
        "cmd.add_store.invalid_id": (
            "Nieprawidłowy ID sklepu '{arg}' - podaj numer, np. /dodajsklep 1224, albo kraj i "
            "numer, np. /dodajsklep de:324."
        ),
        "cmd.add_store.missing_arg": "Podaj ID sklepu, np. /dodajsklep 1224",
        "cmd.add_store.unknown_country": "Nieznany kraj '{country}'. Kraje: {countries}.",
        "cmd.add_store.unknown_id": "Nieznany ID sklepu '{arg}'.",
        "cmd.add_store.unknown_id_in_country": (
            "Nieznany ID sklepu '{arg}' w kraju {country_code}. Lista: /sklepy {country} [miasto]"
        ),
        "cmd.add_store.unverified": (
            "Uwaga: nie udało się sprawdzić numeru na liście sklepów IKEA ({error}). Jeśli numer "
            "jest błędny, następne sprawdzenie zgłosi błąd tego sklepu - usuniesz go przez "
            "/usunsklep {store}."
        ),
        "cmd.common.none": "(brak)",
        "cmd.common.unknown_error": "nieznany błąd",
        "cmd.common.unknown_time": "nieznany czas",
        "cmd.country_stores.example_placeholder": "{country}:&lt;numer&gt;",
        "cmd.country_stores.fetch_failed": (
            "Nie udało się pobrać listy sklepów IKEA ({country_code}): {error}. Spróbuj później "
            "albo dodaj sklep po numerze: /dodajsklep {country}:&lt;numer&gt;."
        ),
        "cmd.country_stores.footer": "Dodaj: /dodajsklep {example}",
        "cmd.country_stores.more": (
            "... i jeszcze {count} - zawęź listę, np. /sklepy {country} &lt;miasto&gt;"
        ),
        "cmd.country_stores.no_match": "(brak pasujących sklepów)",
        "cmd.country_stores.stale": (
            "Uwaga: lista może być nieaktualna (nie udało się jej odświeżyć)."
        ),
        "cmd.country_stores.title": "<b>Sklepy IKEA ({country_code}):</b>",
        "cmd.country_stores.title_phrase": "<b>Sklepy IKEA ({country_code}), fraza '{phrase}':</b>",
        "cmd.error": "Błąd przy obsłudze komendy: {error}",
        "cmd.help.text": (
            "<b>Komendy:</b>\n"
            "/dodaj &lt;słowo&gt; - dodaj słowo kluczowe; z własnym limitem ceny: /dodaj "
            "sofa&lt;=1500\n"
            "/usun &lt;słowo&gt; - usuń słowo kluczowe\n"
            "/numer &lt;nr&gt; - dodaj numer artykułu\n"
            "/usunnumer &lt;nr&gt; - usuń numer artykułu\n"
            "/sklepy [kraj] [miasto] - pokaż aktywne i dostępne sklepy, np. /sklepy de\n"
            "/dodajsklep &lt;ID&gt; - dodaj sklep do monitoringu (z innego kraju: de:324)\n"
            "/usunsklep &lt;ID&gt; - usuń sklep z monitoringu\n"
            "/maxcena [waluta] &lt;cena&gt; - limit ceny, np. /maxcena 300, /maxcena EUR 80 "
            "(wyłącz - bez limitu, reset - jak w pliku ustawień)\n"
            "/minrabat &lt;procent&gt; - minimalny rabat (wyłącz, reset)\n"
            "/status - pokaż aktualny monitoring i stan sprawdzania\n"
            "/oferty - dopasowania z ostatniego sprawdzenia\n"
            "/sprawdz - sprawdź oferty teraz (najczęściej co {minutes} min)\n"
            "/pomoc - ta lista\n"
            "Działają też angielskie nazwy komend (/add, /stores, ...)."
        ),
        "cmd.max_price.invalid": "'{arg}' to nieprawidłowy limit ceny.",
        "cmd.max_price.none": "Maks. cena: bez limitu",
        "cmd.max_price.off": "Limit ceny wyłączony.",
        "cmd.max_price.off_currency": (
            "Usunięto osobny limit {currency} - oferty w {currency} mają ogólny limit ceny."
        ),
        "cmd.max_price.reset": "Limity ceny przywrócone z pliku ustawień.",
        "cmd.max_price.reset_currency": "Limit {currency} przywrócony z pliku ustawień.",
        "cmd.max_price.set": "Maks. cena ustawiona na {price}.",
        "cmd.max_price.set_currency": "Maks. cena {currency} ustawiona na {price}.",
        "cmd.max_price.usage": (
            "Użycie: /maxcena 300, /maxcena EUR 80, /maxcena wyłącz, /maxcena EUR wyłącz, "
            "/maxcena reset"
        ),
        "cmd.min_discount.invalid": "'{arg}' to nieprawidłowy rabat (0-100).",
        "cmd.min_discount.none": "Min. rabat: brak",
        "cmd.min_discount.off": "Minimalny rabat wyłączony.",
        "cmd.min_discount.reset": "Minimalny rabat przywrócony z pliku ustawień.",
        "cmd.min_discount.set": "Min. rabat ustawiony na {percent}%.",
        "cmd.min_discount.usage": "Użycie: /minrabat 30, /minrabat wyłącz, /minrabat reset",
        "cmd.number.added": "Dodano numer '{number}'. Aktualna lista: {numbers}",
        "cmd.number.already_listed": "Numer '{number}' już jest na liście.",
        "cmd.number.missing_arg": "Podaj numer artykułu, np. /numer 90557419",
        "cmd.number.no_digits": (
            "'{number}' nie zawiera żadnej cyfry - podaj poprawny numer artykułu."
        ),
        "cmd.offers.group_items": "Sztuk: {count} - {links}",
        "cmd.offers.group_items_more": "Sztuk: {count} - {links} i jeszcze {more}",
        "cmd.offers.header": "<b>Dopasowania z ostatniego sprawdzenia</b> ({time})",
        "cmd.offers.incomplete_stores": (
            "Uwaga: brak danych ze sklepów: {stores} - ich ofert może tu brakować."
        ),
        "cmd.offers.item_no_number": "oferta bez numeru",
        "cmd.offers.item_number": "oferta {number}",
        "cmd.offers.list_note": "Lista wg słów kluczowych i numerów z chwili tego sprawdzenia.",
        "cmd.offers.more_products.few": "... i jeszcze {n} produkty",
        "cmd.offers.more_products.many": "... i jeszcze {n} produktów",
        "cmd.offers.more_products.one": "... i jeszcze {n} produkt",
        "cmd.offers.no_data": "Brak danych - jeszcze nie było sprawdzenia ofert.",
        "cmd.offers.no_matches": "Brak dopasowań w tym sprawdzeniu.",
        "cmd.offers.read_error": (
            "Nie udało się odczytać zapisanych dopasowań - plik zostanie nadpisany przy "
            "następnym sprawdzeniu ofert."
        ),
        "cmd.offers.reserve": "Rezerwuj",
        "cmd.offers.summary": "Ofert: {offers}, produktów: {products}.",
        "cmd.remove.missing_arg": "Podaj słowo do usunięcia, np. /usun stall",
        "cmd.remove.not_listed": "'{term}' nie było na liście.",
        "cmd.remove.removed": "Usunięto '{term}'. Aktualna lista: {terms}",
        "cmd.remove_number.missing_arg": (
            "Podaj numer artykułu do usunięcia, np. /usunnumer 90557419"
        ),
        "cmd.remove_number.not_listed": "Numeru '{number}' nie było na liście.",
        "cmd.remove_number.removed": "Usunięto numer '{number}'. Aktualna lista: {numbers}",
        "cmd.remove_store.missing_arg": "Podaj ID sklepu do usunięcia, np. /usunsklep 294",
        "cmd.remove_store.none_left": (
            "Uwaga: nie masz już żadnych aktywnych sklepów - monitoring nie pobierze żadnych "
            "ofert, dopóki nie dodasz przynajmniej jednego (/dodajsklep &lt;ID&gt;)."
        ),
        "cmd.remove_store.not_active": "Sklep '{store}' nie jest aktywny.",
        "cmd.remove_store.removed": "Usunięto sklep {name} ({store}) z monitoringu.",
        "cmd.status.alert_active": "Alert o awarii monitora aktywny. Ostatni błąd: {error}",
        "cmd.status.article_numbers": "Numery artykułu: {numbers}",
        "cmd.status.backoff": "Backoff po blokadzie IKEA ({code}): sprawdzanie wstrzymane do {time}",
        "cmd.status.check_hours": "Okno sprawdzania (CHECK_HOURS): {hours} - {state}",
        "cmd.status.check_hours_closed": "teraz zamknięte, otwarcie {opening}",
        "cmd.status.check_hours_open": "teraz otwarte",
        "cmd.status.check_hours_unlimited": "Okno sprawdzania (CHECK_HOURS): bez ograniczeń",
        "cmd.status.exclude": "Czarna lista: {terms}",
        "cmd.status.filter_overrides": (
            "Filtry ceny/rabatu zmienione z Telegrama (/maxcena reset i /minrabat reset "
            "przywracają plik ustawień)."
        ),
        "cmd.status.header": "<b>Aktualny monitoring:</b>",
        "cmd.status.keywords": "Słowa kluczowe: {terms}",
        "cmd.status.last_success": "Ostatnie udane sprawdzenie: {time}",
        "cmd.status.last_success_never": "Ostatnie udane sprawdzenie: jeszcze nie było",
        "cmd.status.match_mode": "Dopasowanie słów: {mode}",
        "cmd.status.match_mode_substring": "fragment tekstu",
        "cmd.status.match_mode_whole_words": "całe słowa (MATCH_WHOLE_WORDS)",
        "cmd.status.matches": (
            "Dopasowania w ostatnim sprawdzeniu ({time}): {count} - lista: /oferty"
        ),
        "cmd.status.matches_no_data": "Dopasowania w ostatnim sprawdzeniu: brak danych",
        "cmd.status.matches_unreadable": (
            "Dopasowania w ostatnim sprawdzeniu: brak danych (plik nieczytelny)"
        ),
        "cmd.status.max_price": "Maks. cena: {price}",
        "cmd.status.max_price_currency": "Maks. cena {currency}: {limit}",
        "cmd.status.max_price_other_currencies": "Maks. cena (pozostałe waluty): {price}",
        "cmd.status.min_discount": "Min. rabat: {percent}%",
        "cmd.status.no_error_description": "brak opisu",
        "cmd.status.run_mode": "Tryb pracy: {mode}",
        "cmd.status.stores_header": "Aktywne sklepy:",
        "cmd.stores.active_header": "<b>Aktywne sklepy:</b>",
        "cmd.stores.all_header": "<b>Wszystkie dostępne sklepy:</b>",
        "cmd.stores.country_list": (
            "<b>Sklepy ({country_code}):</b> lista z ikea.com - /sklepy {country}"
        ),
        "cmd.stores.full_list": "Pełna lista z ikea.com (także nowe sklepy): /sklepy {country}",
        "cmd.stores.none_active": "(brak - monitoring nie pobierze żadnych ofert)",
        "cmd.stores.other_countries_hint": (
            "Sklepy w innym kraju: /sklepy &lt;kraj&gt; [miasto], np. /sklepy de albo /sklepy de "
            "berlin. Kraje: {countries}."
        ),
        "cmd.stores.usage": (
            "Użyj /dodajsklep &lt;ID&gt;, np. /dodajsklep {example}, żeby dodać sklep, albo "
            "/usunsklep &lt;ID&gt;, żeby go usunąć. Sklep z innego kraju: /dodajsklep de:324."
        ),
        "cmd.unknown": "Nieznana komenda: {command}",
        "config.check_hours_invalid": (
            "Nieprawidłowe CHECK_HOURS w {path}: '{value}' - oczekiwany format H-H z pełnymi "
            "godzinami od 0 do 24 i różnym początkiem i końcem, np. 8-22 albo 22-6."
        ),
        "config.country_invalid": (
            "Nieprawidłowe COUNTRY w {path}: '{value}'. Oczekiwany dwuliterowy kod kraju IKEA: "
            "{countries} (inny kraj dodasz przez COUNTRY_LANGUAGES, np. COUNTRY_LANGUAGES=xx:en)."
        ),
        "config.country_languages_invalid": (
            "Nieprawidłowe COUNTRY_LANGUAGES w {path}: '{value}'. Oczekiwany format kraj:język "
            "po przecinku, np. ch:fr,be:fr."
        ),
        "config.env_permissions_too_broad": (
            "Zbyt szerokie uprawnienia pliku {path}: {permissions}. Ustaw chmod 600."
        ),
        "config.env_unclosed_quote": (
            "Niezamknięty cudzysłów w {path}, linia {line} (klucz {setting})."
        ),
        "config.env_unexpected_after_quote": (
            "Nieoczekiwane znaki po cudzysłowie zamykającym w {path}, linia {line} (klucz "
            "{setting}). Dozwolony jest tylko komentarz zaczynający się od '#'."
        ),
        "config.int_invalid": (
            "Nieprawidłowe {setting} w {path}: '{value}' - oczekiwana liczba całkowita >= 0."
        ),
        "config.int_out_of_range": (
            "Nieprawidłowe {setting} w {path}: '{value}' - oczekiwana liczba całkowita od 0 do "
            "{max_value}."
        ),
        "config.no_notification_channel": (
            "Brak skonfigurowanego kanału powiadomień: SMTP_MODE='disabled' wyłącza wysyłkę "
            "e-mail, a Telegram nie jest skonfigurowany (TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID). "
            "Skonfiguruj albo e-mail (ustaw SMTP_MODE na 'gmail', 'local587' albo 'exim' i "
            "wypełnij wymagane pola SMTP), albo kompletny Telegram - patrz README."
        ),
        "config.number_invalid": "Nieprawidłowe {setting} w {path}: '{value}' nie jest liczbą.",
        "config.number_negative": (
            "Nieprawidłowe {setting} w {path}: '{value}' - wartość nie może być ujemna."
        ),
        "config.number_not_positive": (
            "Nieprawidłowe {setting} w {path}: '{value}' - wartość musi być większa od zera."
        ),
        "config.run_mode_invalid": (
            "Nieprawidłowe RUN_MODE w {path}: '{value}'. Dozwolone wartości: cron, daemon."
        ),
        "config.search_term_invalid": (
            "Nieprawidłowe SEARCH_TERMS w {path}: '{value}' - oczekiwane słowo, opcjonalnie z "
            "limitem ceny, np. sofa<=1500 albo sofa<=80 EUR (w .env część dziesiętna po kropce)."
        ),
        "config.smtp_fields_missing": (
            "SMTP_MODE='{mode}' wymaga uzupełnienia w {path} następujących pól: {fields}. Jeśli "
            "nie chcesz używać e-maila, ustaw SMTP_MODE=disabled i skonfiguruj kompletny "
            "Telegram (TELEGRAM_BOT_TOKEN i TELEGRAM_CHAT_ID) - patrz README."
        ),
        "config.smtp_mode_invalid": (
            "Nieprawidłowe SMTP_MODE: '{value}'. Dozwolone wartości: gmail, local587, exim, "
            "disabled."
        ),
        "config.store_ids_unknown_country": (
            "Nieprawidłowe STORE_IDS w {path}: '{value}' - nieznany kraj '{country}'. Znane "
            "kraje: {countries}."
        ),
        "config.telegram_incomplete": (
            "Niepełna konfiguracja Telegrama: potrzebujesz jednocześnie TELEGRAM_BOT_TOKEN i "
            "TELEGRAM_CHAT_ID (albo obu, albo żadnego z nich). Aktualnie ustawiony jest tylko "
            "{setting}."
        ),
        "config.telegram_token_invalid": (
            "Nieprawidłowy format TELEGRAM_BOT_TOKEN (w {path} albo w zmiennej środowiskowej): "
            "oczekiwany <liczba>:<litery, cyfry, _ i ->, np. 123456789:AAH-abc_def. Sprawdź "
            "spacje, cudzysłowy i komentarz w tej linii."
        ),
        "config.ui_language_invalid": (
            "Nieprawidłowe UI_LANGUAGE w {path}: '{value}'. Dozwolone wartości: {allowed}."
        ),
        "health.alert.email_subject": "IKEA Okazje: monitor nie działa poprawnie",
        "health.alert.message": (
            "Monitor IKEA nie może poprawnie sprawdzić ofert.\n"
            "Kolejne nieudane cykle: {failed_cycles}\n"
            "Ostatnie udane sprawdzenie: {last_success}\n"
            "Ostatni błąd: {last_error}\n"
            "Szczegóły w logach: journalctl -u ikea-okazje (systemd) albo plik logu z crona.\n"
            "Kolejne nieudane cykle nie będą wysyłały następnych powiadomień."
        ),
        "health.error.no_description": "brak opisu",
        "health.error.store": "sklep {store_id}: {error}",
        "health.error.unknown": "nieznany błąd",
        "health.recovery.email_subject": "IKEA Okazje: monitor znów działa",
        "health.recovery.message": (
            "Monitor IKEA znów poprawnie sprawdza oferty.\n"
            "Ostatni cykl zakończył się bez błędów."
        ),
        "health.time.never": "nigdy",
        "health.time.unknown": "nieznany czas",
        "notify.email.additional_info": "Info: {info}",
        "notify.email.article_numbers": "Numer artykułu: {article_numbers}",
        "notify.email.check_page": "Sprawdź stronę:",
        "notify.email.condition": "Stan: {condition} ({condition_desc})",
        "notify.email.image": "Zdjęcie: {image}",
        "notify.email.intro": "Znaleziono nowe oferty dla: {search_terms}",
        "notify.email.item_link": "oferta {offer_number} — {link}",
        "notify.email.item_no_link": "oferta {offer_number} — link niedostępny",
        "notify.email.items_count.few": "{n} sztuki:",
        "notify.email.items_count.many": "{n} sztuk:",
        "notify.email.items_count.one": "{n} sztuka:",
        "notify.email.offer_number": "Numer oferty: {offer_number}",
        "notify.email.price": (
            "Cena: {price} {currency} (cena wyjściowa: {original_price} {currency}, rabat: "
            "{discount})"
        ),
        "notify.email.product": "Produkt: {title} - {description}",
        "notify.email.reason_discount": "Powód przeceny: {reason}",
        "notify.email.reservation_hint": (
            "Rezerwacja: otwórz stronę \"Okazje na Okrągło online\", wybierz właściwy sklep i "
            "znajdź ofertę po numerze oferty."
        ),
        "notify.email.reservation_link": "Link do rezerwacji: {link}",
        "notify.email.store": "Sklep (storeId): {store_id} - {store_name}",
        "notify.email.subject": "IKEA Okazje: nowa oferta - {titles}",
        "notify.telegram.banner": "<b>IKEA Okazje - nowa oferta</b>",
        "notify.telegram.continued": "(cd.)",
        "notify.telegram.item_link": "oferta {offer_number} — <a href=\"{link}\">Rezerwuj</a>",
        "notify.telegram.item_no_link": "oferta {offer_number} — link niedostępny",
        "notify.telegram.items_count.few": "{n} nowe sztuki:",
        "notify.telegram.items_count.many": "{n} nowych sztuk:",
        "notify.telegram.items_count.one": "{n} nowa sztuka:",
        "notify.telegram.meta_line": (
            "{store_name} | {price} {currency} (z {original_price}, rabat {discount}) | stan: "
            "{condition}"
        ),
        "notify.value.na": "n/d",
        "notify.value.none": "brak",
        "store.fallback_name": "Sklep {number}",
    },
}


if __name__ == "__main__":
    sys.exit(main())
