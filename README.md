# Multi-Account Browser Automation & Monitoring Framework

Modular Python automation framework built on Camoufox (Playwright), POSIX file locking, and configurable LLM-assisted filtering.

## Architecture

- rules.py: Shared configuration, atomic JSON writes (os.replace), exclusive POSIX locks (fcntl.flock), proxy parsing, and Telegram alerting.
- scout.py: Headless browser collector that monitors configured search queries, filters candidates via any OpenAI-compatible LLM endpoint, and populates per-account task queues.
- actor.py: Multi-process worker manager scheduling isolated browser sessions with proxy routing, bandwidth blocking, and health checks.
- add_account.py / open_browser.py: Account onboarding and persistent profile login helpers.
- test_core.py: Unit tests covering proxy parsing, skip-directive matching, atomic file writes, and queue deduplication.

## Setup

1. Create and activate a virtual environment:

    python3 -m venv venv
    source venv/bin/activate
    pip install -r requirements.txt

2. Create config.json and accounts.json locally (both are excluded by .gitignore).

Example config.json (works with OpenAI, Groq, OpenRouter, or any OpenAI-compatible API):

    {
      "scraper_proxy": "http://user:pass@proxy-host:port",
      "llm_api_url": "https://api.openai.com/v1/chat/completions",
      "llm_api_key": "YOUR_LLM_API_KEY",
      "llm_model": "gpt-4o-mini",
      "dashboard_telegram_token": "YOUR_TELEGRAM_BOT_TOKEN",
      "leads_telegram_token": "YOUR_LEADS_BOT_TOKEN",
      "telegram_chat_id": "YOUR_CHAT_ID"
    }

Example accounts.json:

    [
      {
        "id": "acc1",
        "handle": "example_handle",
        "enabled": true,
        "day": 1,
        "proxy": "http://user:pass@proxy-host:port",
        "persona": "UK sports fan, casual lowercase English"
      }
    ]

3. Run the unit tests:

    pytest -v
