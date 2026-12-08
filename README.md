# Multi-Account Browser Automation & Monitoring Framework

Modular Python automation framework built on Camoufox (Playwright), POSIX file locking, and LLM-assisted relevance filtering.

## Architecture

- rules.py: Shared configuration, atomic JSON writes (os.replace), exclusive POSIX locks (fcntl.flock), proxy parsing, and Telegram alerting.
- scout.py: Headless browser collector that monitors configured search queries, filters candidates via OpenRouter LLM calls, and populates per-account task queues.
- actor.py: Multi-process worker manager scheduling isolated browser sessions with proxy routing, bandwidth blocking, and health checks.
- add_account.py / open_browser.py: Account onboarding and persistent profile login helpers.
- tests/test_core.py: Unit tests covering proxy parsing, skip-directive matching, atomic file writes, and queue deduplication.

## Setup

1. Create and activate a virtual environment:

    python3 -m venv venv
    source venv/bin/activate
    pip install -r requirements.txt

2. Create config.json and accounts.json locally (both are excluded by .gitignore).

3. Run the unit tests:

    pytest -v