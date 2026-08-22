#!/usr/bin/env python3
"""Auto-mint Telegram Mini App initData via MTProto -- no DevTools, no copy/paste.

Telegram's own client gets `initData` by calling `messages.requestWebView`; the
returned URL carries `tgWebAppData` in its fragment. That is exactly the string a
TMA bot needs, so we can mint a fresh one on demand for any bot, forever.

One-time per account:
    python get_initdata.py --login --session Nflzxxx --phone +62xxxxxxxxxx

Then, any time (no expiry -- the Telethon session persists):
    python get_initdata.py --session Nflzxxx --bot MiningBuddiesBot --start ref_6512727025
    python get_initdata.py --session Nflzxxx --bot MiningBuddiesBot --app app \
        --out accounts/Nflzxxx/initdata.txt

Link a bot account to this mint session so the main bot can auto-refresh auth
whenever the initData expires (401/403):

    python get_initdata.py --link --session Nflzxxx --account utama \
        --bot MiningBuddiesBot --app app --start ref_6512727025

Sessions live in `sessions/<name>.session` beside this script.

Why not read Telegram Desktop's tdata directly? opentele 1.15.1 (latest) cannot
parse tdata written by Telegram Desktop 7.x -- `key_data` decrypts and reports
`accountsCount: 3`, but every per-account map read fails and the process
segfaults (exit 139). See the SEGFAULT note at the bottom of this file.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from urllib.parse import urlparse, parse_qs

SCRIPT_DIR = Path(__file__).resolve().parent
SESSION_DIR = SCRIPT_DIR / "sessions"
DATA_DIR = SCRIPT_DIR / "data"

# Official Telegram Desktop credentials (same pair the desktop client ships with,
# so requestWebView is accepted for mini apps).
API_ID = 2040
API_HASH = "b18441a1ff607e10a989891a5462e627"


def extract_init_data(url: str) -> str | None:
    """Pull tgWebAppData out of a webview URL (it lives in the # fragment).

    The fragment is percent-encoded once on top of initData's own encoding, and
    parse_qs already undoes that layer -- so its output IS the raw initData
    string (`user=%7B%22id%22...`). Do NOT unquote again: the server validates
    `hash` over the encoded field values, and a second decode yields
    `user={"id"...}`, which fails auth with 401 Not authorized.
    """
    frag = urlparse(url).fragment
    if not frag:
        return None
    return (parse_qs(frag).get("tgWebAppData") or [None])[0]


async def get_client(name: str):
    from telethon import TelegramClient
    SESSION_DIR.mkdir(parents=True, exist_ok=True)
    client = TelegramClient(str(SESSION_DIR / name), API_ID, API_HASH,
                            device_model="Desktop", system_version="Windows 10",
                            app_version="5.7.1")
    await client.connect()
    return client


async def do_login(args) -> int:
    client = await get_client(args.session)
    if await client.is_user_authorized():
        me = await client.get_me()
        print(f"[=] session '{args.session}' already authorized as @{me.username}")
        await client.disconnect()
        return 0

    if not args.phone:
        sys.exit("--login needs --phone +62...")

    # Step 1: request the code, persist phone_code_hash so a second invocation
    # can complete the login without re-requesting (which invalidates the code).
    hash_file = SESSION_DIR / f"{args.session}.codehash"
    if not args.code:
        sent = await client.send_code_request(args.phone)
        hash_file.write_text(sent.phone_code_hash, encoding="utf-8")
        print(f"[*] code sent to {args.phone} (via {type(sent).__name__})")
        print(f"[*] now run again with --code <digits> to finish")
        await client.disconnect()
        return 0

    # Step 2: sign in with the code from the CLI (never interactive -- a blocking
    # input() prompt cannot be driven reliably from a background process).
    if not hash_file.exists():
        sys.exit("no pending code request -- run once without --code first")
    phone_code_hash = hash_file.read_text(encoding="utf-8").strip()
    try:
        await client.sign_in(args.phone, args.code, phone_code_hash=phone_code_hash)
    except Exception as e:  # SessionPasswordNeededError
        name = type(e).__name__.lower()
        needs_pw = "password" in name
        # A code that was already consumed by a prior 2FA-blocked attempt comes
        # back as expired/invalid; with a password in hand we can still finish
        # via the SRP step alone.
        stale = "expired" in name or "invalid" in name
        if not (needs_pw or (stale and args.password)):
            raise
        if not args.password:
            sys.exit("account has 2FA -- pass --password <pw>")
        await client.sign_in(password=args.password)

    me = await client.get_me()
    print(f"[+] authorized as @{me.username} (id={me.id})")
    print(f"[+] session saved: {SESSION_DIR / (args.session + '.session')}")
    hash_file.unlink(missing_ok=True)
    await client.disconnect()
    return 0


async def mint_init_data(
    session: str,
    bot: str,
    app: str | None = None,
    start: str | None = None,
    platform: str = "android",
    verbose: bool = False,
) -> str:
    """Mint a fresh raw `tgWebAppData` for `bot` using a logged-in MTProto session.

    Returns the raw initData string (the `tgWebAppData` value). Raises
    ValueError if the session is not authorized, or RuntimeError if no webview
    could be opened / no initData was present.
    """
    from telethon import utils
    from telethon.tl.functions.users import GetFullUserRequest
    from telethon.tl.functions.messages import RequestWebViewRequest, RequestAppWebViewRequest
    from telethon.tl.types import InputBotAppShortName

    client = await get_client(session)
    if not await client.is_user_authorized():
        await client.disconnect()
        raise ValueError(f"session '{session}' belum login; jalankan --login lebih dulu")

    entity = await client.get_entity(bot)
    # RequestWebView/RequestAppWebView need a real InputUser; get_input_entity can
    # hand back an InputPeerUser, which the server rejects with BOT_INVALID.
    bot_input = utils.get_input_user(entity)

    # The bot's menu button tells us the mini app URL without any guessing.
    menu_url = None
    try:
        full = await client(GetFullUserRequest(bot_input))
        bi = getattr(full.full_user, "bot_info", None)
        mb = getattr(bi, "menu_button", None) if bi else None
        menu_url = getattr(mb, "url", None)
    except Exception as e:  # noqa: BLE001
        if verbose:
            print(f"[!] GetFullUser: {type(e).__name__}: {e}")

    url = None
    # 1) named mini app -- try the given short name, else common ones
    shortnames = [app] if app else ["app", "play", "game", "start", "join"]
    for short in shortnames:
        if not short:
            continue
        try:
            r = await client(RequestAppWebViewRequest(
                peer=bot_input, app=InputBotAppShortName(bot_id=bot_input, short_name=short),
                platform=platform, write_allowed=True,
                start_param=start or None))
            url = r.url
            break
        except Exception as e:  # noqa: BLE001
            if verbose:
                print(f"[-] app {short!r}: {type(e).__name__}: {str(e)[:90]}")

    # 2) menu-button / attachment webview
    if not url:
        for kwargs in ({}, {"from_bot_menu": True}, {"url": menu_url}):
            try:
                r = await client(RequestWebViewRequest(
                    peer=bot_input, bot=bot_input, platform=platform,
                    start_param=start or None, **kwargs))
                url = r.url
                break
            except Exception as e:  # noqa: BLE001
                if verbose:
                    print(f"[-] webview {kwargs}: {type(e).__name__}: {str(e)[:90]}")

    if not url:
        await client.disconnect()
        raise RuntimeError("tidak bisa membuka webview untuk bot ini; coba --app <shortname>")

    init = extract_init_data(url)
    await client.disconnect()
    if not init:
        raise RuntimeError("tgWebAppData tidak ditemukan di URL webview")
    return init


async def do_mint(args) -> int:
    init = await mint_init_data(
        session=args.session,
        bot=args.bot,
        app=args.app,
        start=args.start,
        platform=args.platform,
        verbose=args.verbose,
    )
    print("\n=== initData ===")
    print(init)
    if args.out:
        p = Path(args.out)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(init + "\n", encoding="utf-8")
        print(f"\n[+] written to {p}")
    return 0


def do_link(args) -> int:
    """Persist the account -> mint-session mapping the main bot reads on 401/403."""
    from urko_farm import save_mint_config, safe_account
    account = safe_account(args.account)
    save_mint_config(account, {
        "session": args.session,
        "bot": args.bot,
        "app": args.app,
        "start": args.start,
    })
    print(f"[+] auto-refresh aktif untuk akun '{account}'")
    print(f"    session = {args.session}")
    print(f"    bot     = {args.bot}")
    if args.app:
        print(f"    app     = {args.app}")
    if args.start:
        print(f"    start   = {args.start}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", required=True, help="session name, e.g. the TG username")
    ap.add_argument("--login", action="store_true", help="one-time phone login")
    ap.add_argument("--phone", default=None)
    ap.add_argument("--code", default=None, help="login code (else prompt)")
    ap.add_argument("--password", default=None, help="2FA password (else prompt)")
    ap.add_argument("--bot", default=None, help="bot username, e.g. MiningBuddiesBot")
    ap.add_argument("--app", default=None, help="mini app short name (t.me/<bot>/<app>)")
    ap.add_argument("--start", default=None, help="start_param / referral code")
    ap.add_argument("--platform", default="android", help="tgWebAppPlatform value")
    ap.add_argument("--out", default=None, help="write initData to this file")
    ap.add_argument("--link", action="store_true", help="save auto-refresh config for an urko account")
    ap.add_argument("--account", default=None, help="urko account name (with --link)")
    ap.add_argument("-v", "--verbose", action="store_true", help="show probe failures")
    args = ap.parse_args()

    if args.login:
        return asyncio.run(do_login(args))
    if args.link:
        if not args.account or not args.bot:
            sys.exit("--link needs --account and --bot")
        return do_link(args)
    if not args.bot:
        sys.exit("need --bot (or --login / --link)")
    return asyncio.run(do_mint(args))


if __name__ == "__main__":
    sys.exit(main())

# SEGFAULT note (tdata path, abandoned):
#   opentele 1.15.1 + Telegram Desktop 7.0.6 tdata:
#     ReadFile('key_data') OK            -> AppVersion 7000006
#     DecryptLocal(localKey) OK          -> accountsCount: 3, indexes [0, 2, 1]
#     Account(index=i).prepareToStart()  -> returns, but isLoaded() == False
#     forcing MapData.read()             -> hard crash, exit code 139
#   The per-account `map` blob layout changed after opentele's last release
#   (Mar 2023, supports up to TDesktop 4.x). MTProto login is the stable path.