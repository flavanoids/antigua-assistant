#!/usr/bin/env python3
"""Antigua's server: one entry point for both hosts.

    antigua.py                  the primary (the house's assistant)
    antigua.py --role backup    the backup: speaks while the primary is up,
                                takes over the whole assistant when it isn't

Each role's server is its own module, imported only when it runs; a module
builds its services when imported, so only the chosen one starts anything.
"""

import argparse
import importlib

SERVERS = {"main": "antigua_server", "backup": "antigua_fallback_server"}


def main() -> None:
    """Start the server for the role given on the command line."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument(
        "--role", choices=sorted(SERVERS), default="main", help="this host's role (default: main)"
    )
    args = parser.parse_args()
    importlib.import_module(SERVERS[args.role]).main()


if __name__ == "__main__":
    main()
