"""CLI entry point for ``t3tui`` (and ``acptui t3``)."""

import argparse
import asyncio
import os
import sys
from typing import TYPE_CHECKING


if TYPE_CHECKING:
    from collections.abc import Sequence


def _parser(prog: str = "t3tui") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description="Telegram-like Textual TUI for T3 Code environments.",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="run against a built-in scripted demo workspace (no server needed)",
    )
    parser.add_argument(
        "--env",
        default=os.environ.get("PYT3_ENV"),
        metavar="ALIAS",
        help="saved native environment alias (from `t3tui login` or `pyt3 login-native`)",
    )
    parser.add_argument("--url", metavar="URL", help="T3 Code environment URL")
    parser.add_argument("--token", metavar="TOKEN", help="native bearer token")
    sub = parser.add_subparsers(dest="subcommand", metavar="COMMAND")

    login = sub.add_parser("login", help="sign in with a one-time pairing token")
    login.add_argument("url", help="T3 Code environment URL, e.g. http://127.0.0.1:3773")
    login.add_argument("pairing_token", help="one-time pairing token from `t3 auth pairing create`")
    login.add_argument("--name", metavar="ALIAS", help="alias to save the environment under")
    login.add_argument("--label", default="t3tui", help="client label shown in T3 Code settings")
    return parser


def _require_pyt3() -> None:
    try:
        import pyt3client.native  # noqa: F401
    except ImportError as exc:
        msg = (
            "pyt3client[native] is required for T3 Code support: "
            "install with `pip install 'acptui[t3]'`"
        )
        raise SystemExit(msg) from exc


async def _run_login(url: str, pairing_token: str, *, name: str | None, label: str) -> int:
    from pyt3client.credentials import default_alias, load_native, save_native
    from pyt3client.native import sign_in_native

    creds = await sign_in_native(url, pairing_token, label=label)
    saved = load_native()
    alias = name or default_alias(label, creds.base_url)
    saved[alias] = creds
    path = save_native(saved)
    print(f"Saved native sign-in '{alias}' for {creds.base_url} -> {path}")
    return 0


async def _run_live(base_url: str, token: str, *, label: str) -> None:
    from pyt3client.native import T3NativeClient

    from acptui.t3.app import T3Tui
    from acptui.t3.state import LiveT3Backend

    async with T3NativeClient(base_url, token) as client:
        app = T3Tui(LiveT3Backend(client), env_label=label)
        await app.run_async()


def _resolve_credentials(
    env: str | None, url: str | None, token: str | None
) -> tuple[str, str, str]:
    if bool(url) != bool(token):
        raise SystemExit("--url and --token must be passed together.")
    if url and token:
        return url, token, url

    from pyt3client.credentials import StoreError, load_native

    try:
        saved = load_native()
    except StoreError as exc:
        raise SystemExit(f"error: {exc}") from exc

    if not saved:
        msg = (
            "No saved native T3 sign-in found.\n"
            "Run `t3tui login <url> <pairing-token>` (or try `t3tui --demo`)."
        )
        raise SystemExit(msg)

    if env is not None:
        creds = saved.get(env)
        if creds is None:
            known = ", ".join(sorted(saved))
            raise SystemExit(f"Unknown environment {env!r}. Saved: {known}")
        return creds.base_url, creds.access_token.get_secret_value(), env

    if len(saved) == 1:
        alias, creds = next(iter(saved.items()))
        return creds.base_url, creds.access_token.get_secret_value(), alias

    known = ", ".join(sorted(saved))
    raise SystemExit(f"Multiple environments saved ({known}); pick one with --env <alias>.")


def main(argv: Sequence[str] | None = None, *, prog: str = "t3tui") -> None:
    """Run the T3 Code TUI CLI."""
    options = _parser(prog=prog).parse_args(argv)
    _require_pyt3()

    if options.subcommand == "login":
        code = asyncio.run(
            _run_login(
                options.url,
                options.pairing_token,
                name=options.name,
                label=options.label,
            )
        )
        raise SystemExit(code)

    if options.demo:
        from acptui.t3.app import T3Tui
        from acptui.t3.demo import DemoT3Backend

        T3Tui(DemoT3Backend(), env_label="demo").run()
        return

    base_url, token, label = _resolve_credentials(options.env, options.url, options.token)
    try:
        asyncio.run(_run_live(base_url, token, label=label))
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()
