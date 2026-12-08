import os
import subprocess
import sys
from rules import BASE_DIR, load_accounts, save_accounts


def main() -> None:
    """Interactively register a new account into accounts.json under file lock."""
    accounts = load_accounts()

    print("\n=== ADD NEW ACCOUNT ===")
    aid = input("1. Account id (e.g. x2, x3): ").strip()
    if not aid or any(a["id"] == aid for a in accounts):
        print(f"Error: '{aid}' is invalid or already exists in accounts.json.")
        sys.exit(1)

    handle = input("2. Username without @: ").strip().lstrip("@")
    proxy = input("3. Proxy URL (or press Enter for none): ").strip()
    persona = input("4. Persona description: ").strip()

    if not persona:
        persona = "UK football supporter, casual lowercase English, relaxed tone."

    accounts.append({
        "id": aid,
        "handle": handle,
        "enabled": True,
        "day": 1,
        "proxy": proxy,
        "persona": persona,
    })

    save_accounts(accounts)
    print(f"\nSaved [{aid}] to accounts.json. Opening browser to authenticate...")
    subprocess.run([sys.executable, os.path.join(BASE_DIR, "open_browser.py"), aid], check=False)


if __name__ == "__main__":
    main()
