# AGENTS.md

Guidance for AI coding agents working in `bolivares-dolares-bot-serverless`.

## Project Overview

Serverless Telegram bot (`@BolivarDolarBot`) deployed on **Vercel Python Functions**. It converts between USD and Venezuelan Bolívares (Bs.) using live exchange rates scraped from the Central Bank of Venezuela (`https://www.bcv.org.ve`) or a user-provided manual rate.

## Tech Stack

- **Runtime**: Python 3.12 (pinned in `.python-version`, Vercel Python Serverless Functions via `http.server.BaseHTTPRequestHandler`)
- **Python dependencies** (`pyproject.toml` & `requirements.txt`, keep in sync & pinned): `python-telegram-bot==21.4`, `beautifulsoup4==4.12.3`, `requests==2.32.3`, `certifi==2024.8.30`, `httpcore[asyncio]==1.0.5`
- **Infrastructure**: Vercel Functions (`pyproject.toml` `[tool.vercel] entrypoint = "api.webhook:handler"`, `vercel.json`, `.vercelignore`, `.python-version`)

## Repository Structure

```text
.
├── api/
│   └── webhook.py              # Vercel Python HTTP handler (handler(BaseHTTPRequestHandler) + handle_webhook_request)
├── bot/
│   ├── __init__.py             # TelegramBot: command parsing, inline_query handling, safe error handling & log scrubbing
│   ├── commands.py             # Command pattern (AbstractCommand, CommandResponse, inline keyboards & command_list)
│   └── constants.py            # Reads TELEGRAM_TOKEN & TELEGRAM_WEBHOOK_SECRET from os.environ
├── scrapper/                   # Note intentional double-"p" spelling across module and classes
│   ├── __init__.py             # Scrapper (verified TLS session + BeautifulSoup) and lazy/cached BCVScrapper
│   ├── certs/
│   │   └── sectigo-ov-r36.pem  # Sectigo OV R36 intermediate CA cert for BCV TLS chain verification
│   ├── constants.py            # BCV_URL ("https://www.bcv.org.ve")
│   ├── exceptions.py           # CurrencyNotFoundException, NotValidAmount
│   └── models.py               # PriceCalculator: strict numeric validation, summing, USD<->Bs Decimal conversions
├── tests/
│   ├── test_bot.py             # Stdlib unittest suite for commands, inline queries, PriceCalculator & BCVScrapper
│   └── test_webhook.py         # Stdlib unittest suite for Vercel webhook auth, validation, size limits & error safety
├── vercel.json                 # Vercel rewrites (/, /health_check, /health-check -> /api/webhook) & function config
├── .vercelignore               # Excludes tests, local envs, secrets, docs from Vercel deployment bundles
├── requirements.txt            # Pinned Python dependencies for Vercel
├── .env.example                # Environment variable template (TELEGRAM_TOKEN, TELEGRAM_WEBHOOK_SECRET)
└── README.md                   # Setup, deployment & webhook registration notes
```

## Architecture & Request Flow

1. Telegram sends `POST /api/webhook` (or `POST /`, rewritten via `vercel.json`) with header `X-Telegram-Bot-Api-Secret-Token`.
2. `api/webhook.py` (`handler.do_POST` → `handle_webhook_request`):
   - `GET` on `/api/webhook`, `/`, `/health_check`, or `/health-check` returns `200 {"status": "ok"}` with `Cache-Control: no-store`.
   - `POST` validates `Content-Length` (rejects missing/invalid with `400`, `> 1 MiB` with `413`).
   - Verifies `TELEGRAM_WEBHOOK_SECRET` fail-closed (`500` if unset) and compares `X-Telegram-Bot-Api-Secret-Token` case-insensitively with `hmac.compare_digest` (`401` on mismatch/missing) **before** JSON parsing or calling Telegram.
   - Parses UTF-8 JSON object strictly (`400` on invalid UTF-8, invalid JSON, or non-`dict`).
   - Runs `asyncio.run(tg_bot.get_response(payload))` (without `debug=True`) and returns `200 {"ok": True}`.
   - Module logging sets `httpx` and `httpcore` loggers to `WARNING` so `TELEGRAM_TOKEN` in Telegram API URLs is never logged.
3. `TelegramBot.get_response` deserializes the update via `telegram.Update.de_json`:
   - If `update.inline_query` is present, `handle_inline_query` answers with live conversion `InlineQueryResultArticle`s (requires `/setinline` enabled in `@BotFather`). Error inline results use plain text (`parse_mode=None`) with `cache_time=0, is_personal=True`.
   - Messages with `update.message.via_bot` or without `text` are ignored.
   - Otherwise `parse_command` strips any leading `@BotName` mention and `@BotName` command suffix, enforces argument count/length caps (`MAX_ARGS = 20`, `MAX_ARG_LENGTH = 32`), resolves non-slash replies to bot-authored `ForceReply` prompts (`resolve_reply_command` + `parse_reply_arguments`), dispatches against `command_list` (falling back to `DefaultCommand`), and sends the `CommandResponse` with `ParseMode.MARKDOWN` and optional `InlineKeyboardMarkup` or `ForceReply` (using `ReplyParameters(..., allow_sending_without_reply=True)`).
4. Exceptions inside `get_response` are logged safely (token URLs scrubbed, no raw traceback URL leaks), mapped via `_format_user_error` to fixed Spanish user-facing messages (never echoing raw user input or internal exception details), and sent with `parse_mode=None` inside a guarded `try/except` so blocked chats never crash the handler.

### Bot Commands (`bot/commands.py`)

| Command | Class | Usage | Behavior |
| --- | --- | --- | --- |
| `/start` | `StartCommand` | `/start` | Spanish welcome message + inline keyboard (`switch_inline_query_current_chat`) for `/bcv `, `/bs `, `/manual `. |
| `/help` | `HelpCommand` | `/help` | Prints help for `/bcv`, `/bs`, `/manual`, `/start` + inline prefill keyboard. |
| `/bcv` | `BCVCommand` | `/bcv <usd1> [usd2 ...]` | Uses BCV USD rate (cached in-memory for 5 min), validates inputs before scraping, sums USD inputs, converts USD → Bs. Without args, prompts with stateless `ForceReply` (`selective=True`) without scraping. |
| `/bs` | `BSCommand` | `/bs <bs1> [bs2 ...]` | Uses BCV USD rate (cached in-memory for 5 min), validates inputs before scraping, sums Bs inputs, converts Bs → USD (rounded to 3 decimals, `ROUND_HALF_EVEN`). Without args, prompts with stateless `ForceReply` (`selective=True`) without scraping. |
| `/manual` | `ManualCommand` | `/manual <rate> <usd1> [usd2 ...]` | Converts USD → Bs using the user-supplied rate (`> 0`). With `< 2` args, prompts with stateless `ForceReply` (`selective=True`) instead of failing. |
| *(fallback)* | `DefaultCommand` | any other text | Replies `"Command not found"`. |

## Setup, Development & Deployment

- **Python virtualenv**:
  ```bash
  python3 -m venv .venv
  source .venv/bin/activate
  pip install -r requirements.txt
  ```
  *(Note: a local `env/` directory may also exist; `.env*` except `.env.example` is gitignored.)*
- **Environment variables**: See `.env.example` (`TELEGRAM_TOKEN`, `TELEGRAM_WEBHOOK_SECRET`). Never commit or expose local `.env*` files.
- **Deployment**:
  ```bash
  vercel --prod
  ```
  Register the Telegram webhook with `secret_token` matching `TELEGRAM_WEBHOOK_SECRET`.
- **Tests**: Run the stdlib `unittest` suite:
  ```bash
  PYTHONPATH=.:env/lib/python3.11/site-packages python3 -m unittest discover -s tests -v
  ```
- **Linting / CI**: No linter, formatter, type-checker config, or CI workflows are configured yet.

## Conventions & Important Gotchas

- **Preserve `scrapper/` spelling**: The package and classes (`Scrapper`, `BCVScrapper`) intentionally use double `p`. Keep imports consistent unless performing a deliberate rename across the entire repo.
- **Do not create `api/__init__.py`**: Vercel treats Python files under `api/` as serverless routes; PEP 420 namespace imports allow `from api.webhook import ...` without `api/__init__.py`.
- **Adding commands requires two edits**: Register every new `AbstractCommand` subclass in `command_list` in `bot/commands.py`, **and** add it to the hardcoded list inside `HelpCommand.execute()` if it should appear in `/help`.
- **Language conventions**: User-facing bot messages are written in **Spanish** (except `DefaultCommand`'s `"Command not found"`); code symbols and identifiers are in **English**.
- **Decimal precision & validation**: Use `decimal.Decimal` (via `PriceCalculator`) for all currency arithmetic; amounts accept `,` or `.` decimal separators, are validated with `^\d+(\.\d+)?\Z`, capped in length (`MAX_AMOUNT_LENGTH = 20`) and count (`MAX_AMOUNTS = 20`), and exchange rates must be strictly `> 0`.
- **Verified TLS scraping with in-memory TTL cache**: `BCVScrapper` lazily scrapes `https://www.bcv.org.ve` using an in-memory `ssl.SSLContext` combining `certifi.where()` and `scrapper/certs/sectigo-ov-r36.pem` (`verify=True`, `check_hostname=True`, `CERT_REQUIRED`, `allow_redirects=False`, `timeout=5`, `stream=True` with `2 MiB` body cap), caching the USD rate in module memory for 5 minutes (`CACHE_TTL_SECONDS = 300`).
- **Inline mode requirement**: `switch_inline_query_current_chat` buttons and live inline conversions require enabling inline mode in `@BotFather` (`/setinline`). Always ignore `update.message.via_bot` in `TelegramBot.get_response` so inline results tapped in private chat do not trigger `DefaultCommand`.
