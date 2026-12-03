#!/usr/bin/env python3
"""Add the MyNetDiary MCP server to the Claude desktop app's config.

Usage:
    /usr/bin/python3 configure.py you@example.com [--download-dir DIR] [--skip-sign-in]

What it does, in order:
  1. Checks this is macOS with Python 3.9 or later.
  2. Checks the Keychain holds a password for that email (without reading it).
  3. Signs in to MyNetDiary once to prove the email and password work.
  4. Adds a "mynetdiary" entry to claude_desktop_config.json, after saving a
     backup. Other entries are left untouched and never printed.

It stops at the first step that fails and changes nothing after that point.
Running it again is safe.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER_PATH = os.path.join(HERE, "server.py")
CONFIG_PATH = os.path.expanduser(
    "~/Library/Application Support/Claude/claude_desktop_config.json"
)
ENTRY_NAME = "mynetdiary"
KEYCHAIN_SERVICE = "mynetdiary-mcp"


class SetupError(Exception):
    pass


def keychain_command(email):
    return "security add-generic-password -U -s %s -a %s -w" % (KEYCHAIN_SERVICE, email)


def check_platform():
    if sys.platform != "darwin":
        raise SetupError("This server needs macOS: it reads the password from the Keychain.")
    if sys.version_info < (3, 9):
        raise SetupError("Python 3.9 or later is needed; this is %s." % sys.version.split()[0])
    if not os.path.isfile(SERVER_PATH):
        raise SetupError("server.py is missing from %s." % HERE)


def check_keychain(email):
    """True if an entry exists. Does not ask for or print the password."""
    result = subprocess.run(
        ["/usr/bin/security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", email],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30,
    )
    if result.returncode != 0:
        raise SetupError(
            "No Keychain entry for %s yet. Run this in Terminal yourself and type your "
            "MyNetDiary password when asked (nothing shows as you type):\n\n    %s\n\n"
            "Then run configure.py again." % (email, keychain_command(email))
        )


def check_sign_in(email):
    os.environ["MYNETDIARY_EMAIL"] = email
    sys.path.insert(0, HERE)
    import server  # noqa: E402  (imported late so the checks above run first)
    try:
        server.Client().check()
    except server.MndError as error:
        raise SetupError("Sign-in check failed: %s" % error)


def python_command():
    """The interpreter the Claude app should launch."""
    system_python = "/usr/bin/python3"
    try:
        has_tools = subprocess.run(
            ["/usr/bin/xcode-select", "-p"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15,
        ).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        has_tools = False
    if has_tools and os.path.exists(system_python):
        return system_python
    return os.path.realpath(sys.executable)


def build_entry(email, download_dir, command):
    return {
        "command": command,
        "args": [SERVER_PATH],
        "env": {
            "MYNETDIARY_EMAIL": email,
            "MYNETDIARY_DOWNLOAD_DIR": download_dir,
        },
    }


def merge_config(config_path, entry, name=ENTRY_NAME):
    """Add or update one mcpServers entry. Returns 'created', 'added', 'updated' or 'unchanged'."""
    directory = os.path.dirname(config_path)
    if not os.path.isdir(directory):
        raise SetupError(
            "The Claude desktop app's settings folder was not found. Install the app "
            "from https://claude.ai/download, open it once, then run this again."
        )
    existed = os.path.exists(config_path)
    if existed:
        with open(config_path, encoding="utf-8") as handle:
            raw = handle.read()
        try:
            config = json.loads(raw) if raw.strip() else {}
        except ValueError:
            raise SetupError(
                "%s is not valid JSON, so it was left alone. Fix or remove it first."
                % config_path
            )
        if not isinstance(config, dict):
            raise SetupError("%s has an unexpected shape, so it was left alone." % config_path)
    else:
        raw, config = "", {}

    servers = config.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        raise SetupError("mcpServers in %s is not an object, so it was left alone." % config_path)
    if servers.get(name) == entry:
        return "unchanged"
    outcome = "updated" if name in servers else ("added" if existed else "created")
    servers[name] = entry

    if existed:
        shutil.copy2(config_path, config_path + ".bak-" + time.strftime("%Y%m%d-%H%M%S"))
    indent = "\t" if '\n\t"' in raw else 2
    handle, temp_path = tempfile.mkstemp(dir=directory, prefix=".mynetdiary-", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as temp_file:
            json.dump(config, temp_file, indent=indent, ensure_ascii=False)
            temp_file.write("\n")
        if existed:
            shutil.copymode(config_path, temp_path)
        os.replace(temp_path, config_path)
    except BaseException:
        if os.path.exists(temp_path):
            os.unlink(temp_path)
        raise
    return outcome


def main(argv=None):
    parser = argparse.ArgumentParser(description="Set up the MyNetDiary MCP server for Claude.")
    parser.add_argument("email", help="the email address you sign in to MyNetDiary with")
    parser.add_argument("--download-dir", default="~/Downloads",
                        help="where reports are saved (default: ~/Downloads)")
    parser.add_argument("--skip-sign-in", action="store_true",
                        help="do not test the sign-in before writing the config")
    args = parser.parse_args(argv)

    email = args.email.strip()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        parser.error("that does not look like an email address")
    download_dir = os.path.abspath(os.path.expanduser(args.download_dir))

    try:
        check_platform()
        print("1/4 macOS and Python %s: OK" % sys.version.split()[0])
        if not os.path.isdir(download_dir):
            raise SetupError("Download folder does not exist: %s" % download_dir)
        check_keychain(email)
        print("2/4 Keychain entry for %s: found" % email)
        if args.skip_sign_in:
            print("3/4 Sign-in check: skipped")
        else:
            check_sign_in(email)
            print("3/4 Sign-in to MyNetDiary: OK")
        outcome = merge_config(CONFIG_PATH, build_entry(email, download_dir, python_command()))
        print("4/4 Claude config: %s" % outcome)
    except SetupError as error:
        print("\nStopped: %s" % error, file=sys.stderr)
        return 1

    print(
        "\nDone. Quit the Claude desktop app completely (Cmd+Q) and open it again.\n"
        "Then ask Claude: \"Check my MyNetDiary connection.\"\n"
        "Reports will be saved to %s" % download_dir
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
