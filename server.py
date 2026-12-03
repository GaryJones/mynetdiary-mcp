#!/usr/bin/env python3
"""Unofficial MyNetDiary MCP server (stdio).

Downloads the Excel reports that the MyNetDiary website offers under
Analysis > Multi-Day Reports, so they no longer have to be exported by hand.

No third-party packages: Python 3.9+ standard library only.

Configuration (environment variables):
  MYNETDIARY_EMAIL         Required. The email address you sign in with.
  MYNETDIARY_DOWNLOAD_DIR  Optional. Where files are saved. Default ~/Downloads.
  MYNETDIARY_USER_AGENT    Optional. Overrides the User-Agent header.

The password is never read from the environment or a file. It comes from the
macOS Keychain, service "mynetdiary-mcp", account = MYNETDIARY_EMAIL:

  security add-generic-password -U -s mynetdiary-mcp -a you@example.com -w
"""

import datetime
import http.cookiejar
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

SERVER_NAME = "mynetdiary"
SERVER_VERSION = "0.1.0"
KEYCHAIN_SERVICE = "mynetdiary-mcp"
DEFAULT_BASE_URL = "https://www.mynetdiary.com"
DEFAULT_USER_AGENT = "mynetdiary-mcp/%s (personal data export)" % SERVER_VERSION
PROTOCOL_VERSIONS = ["2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"]

# The site refuses periods longer than a year.
MAX_PERIOD_DAYS = 366
# Stop after this many rejected sign-ins: the site locks the account for about
# 30 minutes after too many failures, so never retry in a loop.
MAX_FAILED_SIGN_INS = 2

REPORTS = {
    "food": "allFoods",
    "daily_summary": "dailySummary",
    "exercise": "activities",
    "measurements": "measurements",
    "notes": "notesSummary",
}
NUTRIENTS = {"tracked": "trackedNutrients", "all": "allNutrients"}

OLE_MAGIC = bytes.fromhex("d0cf11e0a1b11ae1")  # legacy .xls
ZIP_MAGIC = b"PK\x03\x04"  # .xlsx


class MndError(Exception):
    """An error that is safe to show to the user."""


def log(message):
    sys.stderr.write("[mynetdiary-mcp] %s\n" % message)
    sys.stderr.flush()


def base_url():
    """The site URL. An override is honoured only for a local test server."""
    override = os.environ.get("MYNETDIARY_BASE_URL")
    if override:
        host = urllib.parse.urlparse(override).hostname
        if host in ("127.0.0.1", "localhost", "::1"):
            return override.rstrip("/")
        log("Ignoring MYNETDIARY_BASE_URL: only a local test host is allowed.")
    return DEFAULT_BASE_URL


def get_email():
    email = os.environ.get("MYNETDIARY_EMAIL", "").strip()
    if not email:
        raise MndError(
            "MYNETDIARY_EMAIL is not set. Add it to this server's env block "
            "in the Claude desktop config."
        )
    return email


def get_password(email):
    """Read the password from the macOS Keychain. Never log or return it elsewhere."""
    try:
        result = subprocess.run(
            ["/usr/bin/security", "find-generic-password",
             "-s", KEYCHAIN_SERVICE, "-a", email, "-w"],
            capture_output=True, text=True, timeout=30,
        )
    except FileNotFoundError:
        raise MndError("The macOS 'security' tool was not found; this server needs macOS.")
    except subprocess.TimeoutExpired:
        raise MndError("Timed out waiting for the Keychain. Check for a Keychain prompt.")
    if result.returncode != 0:
        raise MndError(
            "No Keychain entry found for service '%s' and account '%s'. Create it with: "
            "security add-generic-password -U -s %s -a %s -w"
            % (KEYCHAIN_SERVICE, email, KEYCHAIN_SERVICE, email)
        )
    password = result.stdout.rstrip("\n")
    if not password:
        raise MndError("The Keychain entry for '%s' is empty." % email)
    return password


def download_dir():
    path = os.environ.get("MYNETDIARY_DOWNLOAD_DIR") or "~/Downloads"
    return os.path.abspath(os.path.expanduser(path))


def parse_date(value, name):
    try:
        return datetime.date.fromisoformat(str(value))
    except ValueError:
        raise MndError("%s must be a date in YYYY-MM-DD format, got %r." % (name, value))


def safe_filename(name):
    """Reduce a requested or server-supplied name to a plain file name."""
    name = os.path.basename(str(name).replace("\\", "/")).strip()
    name = re.sub(r"[^A-Za-z0-9._ ()-]", "_", name)
    if not name or name.startswith("."):
        raise MndError("Invalid file name.")
    return name


def strip_tags(text, limit=200):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text)).strip()[:limit]


class Client:
    def __init__(self):
        self.base = base_url()
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar)
        )
        self.signed_in = False
        self.failed_sign_ins = 0
        self.locked_reason = None

    # -- HTTP ---------------------------------------------------------------

    def _request(self, method, path, body=None, headers=None, timeout=90):
        all_headers = {
            "User-Agent": os.environ.get("MYNETDIARY_USER_AGENT") or DEFAULT_USER_AGENT,
            "Accept": "application/json, text/plain, */*",
        }
        for cookie in self.jar:
            if cookie.name == "XSRF-TOKEN" and cookie.value:
                all_headers["X-XSRF-TOKEN"] = urllib.parse.unquote(cookie.value)
        all_headers.update(headers or {})
        request = urllib.request.Request(
            self.base + path, data=body, headers=all_headers, method=method
        )
        try:
            with self.opener.open(request, timeout=timeout) as response:
                return response.status, response.headers, response.read(), response.geturl()
        except urllib.error.HTTPError as error:
            return error.code, error.headers, error.read(), error.geturl()
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            reason = getattr(error, "reason", error)
            raise MndError("Could not reach MyNetDiary: %s" % reason)

    @staticmethod
    def _looks_signed_out(status, final_url, body):
        if status in (401, 403):
            return True
        if "logonPage" in urllib.parse.urlparse(final_url).path:
            return True
        head = body[:4000]
        return b"logonPage" in head or b"muiSignIn" in head

    # -- Sign-in ------------------------------------------------------------

    def sign_in(self):
        if self.locked_reason:
            raise MndError(self.locked_reason)
        email = get_email()
        password = get_password(email)

        self.jar.clear()
        self.signed_in = False
        # Pick up the session cookie the sign-in page would set.
        self._request("GET", "/logonPage.do")
        payload = json.dumps(
            {"login": email, "password": password, "rememberMe": False}
        ).encode("utf-8")
        del password
        status, _headers, body, _url = self._request(
            "POST", "/muiSignIn.do", body=payload,
            headers={"Content-Type": "application/json"},
        )
        try:
            data = json.loads(body.decode("utf-8", "replace"))
        except ValueError:
            raise MndError(
                "Unexpected sign-in response (HTTP %s). The site may have changed." % status
            )
        if isinstance(data, dict) and data.get("loggedIn"):
            self.signed_in = True
            self.failed_sign_ins = 0
            log("Signed in.")
            return

        self.failed_sign_ins += 1
        data = data if isinstance(data, dict) else {}
        if data.get("lockedOut"):
            self.locked_reason = (
                "MyNetDiary has temporarily locked this account after too many failed "
                "sign-ins. Wait about 30 minutes, then restart this server."
            )
            raise MndError(self.locked_reason)
        if data.get("tryGoogle"):
            self.locked_reason = (
                "This account signs in with Google, which this server cannot do."
            )
            raise MndError(self.locked_reason)
        if self.failed_sign_ins >= MAX_FAILED_SIGN_INS:
            self.locked_reason = (
                "Sign-in was rejected %d times, so this server has stopped trying to "
                "avoid an account lockout. Fix the Keychain entry, then restart the "
                "server." % self.failed_sign_ins
            )
        raise MndError(
            "MyNetDiary rejected the email or password. Check MYNETDIARY_EMAIL and the "
            "Keychain entry for service '%s'." % KEYCHAIN_SERVICE
        )

    def _with_session(self, action):
        """Run action(); if the session turns out to be missing, sign in and retry once."""
        if not self.signed_in:
            self.sign_in()
            return action(final=True)
        result = action(final=False)
        if result is None:
            log("Session expired; signing in again.")
            self.sign_in()
            return action(final=True)
        return result

    # -- Reports ------------------------------------------------------------

    def _download_workbook(self, path, final):
        status, headers, body, url = self._request("GET", path, timeout=180)
        if body.startswith(OLE_MAGIC) or body.startswith(ZIP_MAGIC):
            match = re.search(
                r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?',
                headers.get("Content-Disposition") or "",
            )
            return body, (urllib.parse.unquote(match.group(1)) if match else None)
        if self._looks_signed_out(status, url, body) and not final:
            return None
        raise MndError(
            "Expected an Excel file but got something else (HTTP %s): %s"
            % (status, strip_tags(body.decode("utf-8", "replace")) or "empty response")
        )

    def fetch_report(self, start, end, details, nutrients):
        """Returns (workbook_bytes, server_filename, has_data)."""
        form = urllib.parse.urlencode({
            "personUserId": "",
            "period": "periodCustom",
            "details": details,
            "nutrients": nutrients,
            "navigation": "blah",
            "startDate": start.isoformat(),
            "endDate": end.isoformat(),
        }).encode("ascii")

        def action(final):
            # Step 1: select the report. The site keeps this in the server session.
            status, _headers, body, url = self._request(
                "POST", "/reportRefresh.do", body=form,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            text = body.decode("utf-8", "replace")
            if not text.lstrip().startswith("OK"):
                if self._looks_signed_out(status, url, body):
                    if final:
                        raise MndError("Signed in, but MyNetDiary still asked for sign-in.")
                    return None
                if status >= 400:
                    raise MndError(
                        "Selecting the report failed (HTTP %s): %s"
                        % (status, strip_tags(text))
                    )
            match = re.search(r"hasData\W+(true|false)", text)
            has_data = (match.group(1) == "true") if match else None
            # Step 2: download whatever step 1 selected.
            workbook = self._download_workbook("/MyNetDiaryReport.xls", final)
            if workbook is None:
                return None
            return workbook[0], workbook[1], has_data

        return self._with_session(action)

    def fetch_year_export(self, year):
        """Returns (workbook_bytes, server_filename)."""
        path = "/exportData.do?" + urllib.parse.urlencode({"year": year})
        return self._with_session(lambda final: self._download_workbook(path, final))

    def check(self):
        self.sign_in()
        return {"signed_in": True, "email": get_email(), "download_dir": download_dir()}


def save_file(data, filename, overwrite):
    directory = download_dir()
    if not os.path.isdir(directory):
        raise MndError("Download folder does not exist: %s" % directory)
    target = os.path.join(directory, safe_filename(filename))
    if os.path.exists(target) and not overwrite:
        raise MndError("%s already exists and overwrite is false." % target)
    handle, temp_path = tempfile.mkstemp(dir=directory, prefix=".mynetdiary-", suffix=".part")
    try:
        with os.fdopen(handle, "wb") as temp_file:
            temp_file.write(data)
        os.replace(temp_path, target)
    except BaseException:
        if os.path.exists(temp_path):
            os.unlink(temp_path)
        raise
    return target


# -- Tools ------------------------------------------------------------------

TOOLS = [
    {
        "name": "download_report",
        "description": (
            "Download a MyNetDiary multi-day report as an Excel (.xls) file, the same "
            "file as 'Export to Excel spreadsheet' on the website's Analysis page. "
            "Saves it to the configured download folder and returns the path. "
            "Defaults to the food report for the last 7 days including today."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "start_date": {
                    "type": "string",
                    "description": "First day, YYYY-MM-DD. Default: 6 days before end_date.",
                },
                "end_date": {
                    "type": "string",
                    "description": "Last day, YYYY-MM-DD. Default: today.",
                },
                "report": {
                    "type": "string",
                    "enum": sorted(REPORTS),
                    "description": "Which report. Default: food (every food entry).",
                },
                "nutrients": {
                    "type": "string",
                    "enum": sorted(NUTRIENTS),
                    "description": "Tracked nutrients only, or all. Default: tracked.",
                },
                "filename": {
                    "type": "string",
                    "description": "File name to save as. Default: the site's own name.",
                },
                "overwrite": {
                    "type": "boolean",
                    "description": "Replace an existing file of that name. Default: true.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "download_year_export",
        "description": (
            "Download MyNetDiary's whole-year data export (Analysis > Data Export) as "
            "an Excel file. Saves it to the configured download folder."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "year": {"type": "integer", "description": "Four-digit year. Default: this year."},
                "filename": {"type": "string", "description": "File name to save as."},
                "overwrite": {"type": "boolean", "description": "Default: true."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "check_connection",
        "description": (
            "Sign in to MyNetDiary with the Keychain password and report whether it "
            "worked. Use once after setup. Downloads nothing."
        ),
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
]


def tool_download_report(client, args):
    today = datetime.date.today()
    end = parse_date(args["end_date"], "end_date") if args.get("end_date") else today
    if args.get("start_date"):
        start = parse_date(args["start_date"], "start_date")
    else:
        start = end - datetime.timedelta(days=6)
    if start > end:
        raise MndError("start_date must not be after end_date.")
    if end > today:
        raise MndError("end_date must not be in the future.")
    days = (end - start).days + 1
    if days > MAX_PERIOD_DAYS:
        raise MndError("The period is %d days; MyNetDiary allows at most one year." % days)

    report = args.get("report") or "food"
    nutrients = args.get("nutrients") or "tracked"
    if report not in REPORTS:
        raise MndError("report must be one of: %s." % ", ".join(sorted(REPORTS)))
    if nutrients not in NUTRIENTS:
        raise MndError("nutrients must be one of: %s." % ", ".join(sorted(NUTRIENTS)))
    if args.get("filename"):
        safe_filename(args["filename"])  # fail before any network call

    data, server_name, has_data = client.fetch_report(
        start, end, REPORTS[report], NUTRIENTS[nutrients]
    )
    filename = args.get("filename") or server_name or "MyNetDiaryReport.xls"
    path = save_file(data, filename, args.get("overwrite", True))
    return {
        "path": path,
        "bytes": len(data),
        "report": report,
        "nutrients": nutrients,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "days": days,
        "has_data": has_data,
    }


def tool_download_year_export(client, args):
    this_year = datetime.date.today().year
    year = args.get("year", this_year)
    if isinstance(year, bool) or not isinstance(year, int) or not 2005 <= year <= this_year:
        raise MndError("year must be a whole number between 2005 and %d." % this_year)
    if args.get("filename"):
        safe_filename(args["filename"])
    data, server_name = client.fetch_year_export(year)
    extension = ".xlsx" if data.startswith(ZIP_MAGIC) else ".xls"
    filename = args.get("filename") or server_name or ("MyNetDiary_%d%s" % (year, extension))
    path = save_file(data, filename, args.get("overwrite", True))
    return {"path": path, "bytes": len(data), "year": year}


def tool_check_connection(client, _args):
    return client.check()


HANDLERS = {
    "download_report": tool_download_report,
    "download_year_export": tool_download_year_export,
    "check_connection": tool_check_connection,
}


# -- MCP stdio transport (newline-delimited JSON-RPC 2.0) -----------------------

def handle(client, message):
    method = message.get("method")
    request_id = message.get("id")
    is_request = "id" in message

    def reply(result):
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    def fail(code, text):
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": text}}

    if method == "initialize":
        requested = (message.get("params") or {}).get("protocolVersion")
        version = requested if requested in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[-1]
        return reply({
            "protocolVersion": version,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
        })
    if not is_request:
        return None  # a notification, e.g. notifications/initialized
    if method == "ping":
        return reply({})
    if method == "tools/list":
        return reply({"tools": TOOLS})
    if method == "tools/call":
        params = message.get("params") or {}
        handler = HANDLERS.get(params.get("name"))
        if handler is None:
            return fail(-32602, "Unknown tool: %s" % params.get("name"))
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            return fail(-32602, "Tool arguments must be an object.")
        try:
            result = handler(client, arguments)
            return reply({
                "content": [{"type": "text", "text": json.dumps(result, indent=2)}],
                "isError": False,
            })
        except MndError as error:
            return reply({"content": [{"type": "text", "text": str(error)}], "isError": True})
        except Exception as error:  # keep the server alive; never leak a traceback
            log("Unexpected error: %s: %s" % (type(error).__name__, error))
            return reply({
                "content": [{"type": "text",
                             "text": "Unexpected error: %s" % type(error).__name__}],
                "isError": True,
            })
    return fail(-32601, "Method not found: %s" % method)


def main():
    client = Client()
    log("Started. Download folder: %s" % download_dir())
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            response = {"jsonrpc": "2.0", "id": None,
                        "error": {"code": -32700, "message": "Parse error"}}
        else:
            if not isinstance(message, dict):
                response = {"jsonrpc": "2.0", "id": None,
                            "error": {"code": -32600, "message": "Invalid request"}}
            else:
                response = handle(client, message)
        if response is not None:
            sys.stdout.write(json.dumps(response) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
