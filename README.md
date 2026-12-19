# Bolivares Dolares Bot

## Telegram Bot for Bolivar to Dollar Conversion

A Telegram bot (`@BolivarDolarBot`) that converts between USD and Venezuelan Bolívares (Bs.) using the official exchange rate from the Central Bank of Venezuela (`https://www.bcv.org.ve`) or a user-provided manual rate. Deployed as a Vercel Python Serverless Function.

**Bot URL: https://t.me/BolivarDolarBot**

### Features
- **Live BCV rates with caching**: Fetches the official USD/Bs rate from `https://www.bcv.org.ve` over verified TLS (using `certifi` + bundled Sectigo OV R36 intermediate certificate in `scrapper/certs/sectigo-ov-r36.pem`) with a 5-minute in-memory TTL cache.
- **Commands**: `/start`, `/help`, `/bcv`, `/bs`, `/manual`, plus inline mode (`@BolivarDolarBot`) for live conversions in any chat.
- **Serverless on Vercel**: Single Python HTTP handler at `api/webhook.py` with webhook secret verification (`X-Telegram-Bot-Api-Secret-Token`).

### Environment Variables

Copy `.env.example` for local reference and configure these variables in your Vercel project (never commit secrets):

- `TELEGRAM_TOKEN`: Telegram bot token from `@BotFather`.
- `TELEGRAM_WEBHOOK_SECRET`: Strong random secret token (e.g. `openssl rand -hex 32`) used to verify incoming Telegram webhook requests via the `X-Telegram-Bot-Api-Secret-Token` header.

### Local Setup & Tests

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Run the unit test suite:

```bash
python3 -m unittest discover -s tests -v
```

*(If using the repo-local `env/` virtualenv without activating it: `PYTHONPATH=.:env/lib/python3.11/site-packages python3 -m unittest discover -s tests -v`.)*

### Deploying to Vercel

1. Install the Vercel CLI (`npm i -g vercel`) or connect the Git repository in the Vercel dashboard.
2. Set `TELEGRAM_TOKEN` and `TELEGRAM_WEBHOOK_SECRET` in Vercel Project Settings → Environment Variables.
3. Deploy:
   ```bash
   vercel --prod
   ```
4. Register the Telegram webhook **with `secret_token`**:
   ```bash
   curl -X POST "https://api.telegram.org/bot<TELEGRAM_TOKEN>/setWebhook" \
     -H "Content-Type: application/json" \
     -d '{
       "url": "https://<your-vercel-domain>/api/webhook",
       "secret_token": "<TELEGRAM_WEBHOOK_SECRET>"
     }'
   ```
5. Verify health check:
   ```bash
   curl https://<your-vercel-domain>/health-check
   # {"status": "ok"}
   ```

### Contributing
Contributions are welcome! Please open an issue to discuss new features or improvements.

### License
This project is licensed under the MIT License.
