import os
import sys
from camoufox.sync_api import Camoufox
from rules import BASE_DIR, load_accounts, load_config, parse_proxy


def main() -> None:
    """Open an interactive Camoufox window using the account's persistent profile and proxy."""
    config = load_config()
    accounts = load_accounts()
    acc_id = sys.argv[1] if len(sys.argv) > 1 else "x1"

    if acc_id == "scraper":
        proxy_str = config.get("scraper_proxy", "")
    else:
        acc = next((a for a in accounts if a["id"] == acc_id), None)
        if not acc:
            print(f"Account '{acc_id}' not found in accounts.json.")
            sys.exit(1)
        proxy_str = acc.get("proxy", "")

    profile_dir = os.path.join(BASE_DIR, "profiles", acc_id)
    os.makedirs(profile_dir, exist_ok=True)

    kwargs = {
        "persistent_context": True,
        "user_data_dir": profile_dir,
        "headless": False,
        "humanize": True,
        "os": "macos" if sys.platform == "darwin" else "linux",
        "firefox_user_prefs": {
            "network.auth.subresource-http-auth-allow": 2,
            "network.http.http3.enable": False,
        },
    }
    proxy_cfg = parse_proxy(proxy_str)
    if proxy_cfg:
        kwargs["proxy"] = proxy_cfg
        kwargs["geoip"] = True

    print(f"Opening Camoufox for [{acc_id}]...")
    with Camoufox(**kwargs) as context:
        page = context.pages[0] if context.pages else context.new_page()
        try:
            page.goto("https://x.com/home", timeout=60000, wait_until="domcontentloaded")
        except Exception as exc:
            print("Slow proxy note (browser stays open):", exc)
        print(f"\nLog in for [{acc_id}] in the browser, then press ENTER here to save and close.\n")
        input()
    print(f"[{acc_id}] Profile saved.")


if __name__ == "__main__":
    main()
