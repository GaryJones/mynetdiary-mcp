"""Tests for server.py against a local mock of the MyNetDiary endpoints.

Run:  python3 -m unittest -v test_server
No network access and no Keychain are needed.
"""

import datetime
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse
from unittest import mock

import server

GOOD_EMAIL = "test@example.test"
GOOD_PASSWORD = "mock-password"
XLS = server.OLE_MAGIC + b"mock workbook "


class MockSite(http.server.BaseHTTPRequestHandler):
    sessions = set()
    selected = {}
    sign_in_attempts = 0
    lock_out = False
    counter = 0

    def log_message(self, *args):
        pass

    def _session(self):
        cookie = self.headers.get("Cookie") or ""
        for part in cookie.split(";"):
            name, _, value = part.strip().partition("=")
            if name == "JSESSIONID" and value in MockSite.sessions:
                return value
        return None

    def _send(self, status, body, content_type="text/html", extra=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _to_login(self):
        self._send(302, b"", extra={"Location": "/logonPage.do"})

    def do_GET(self):
        path = urllib.parse.urlparse(self.path)
        if path.path == "/logonPage.do":
            return self._send(200, b"<html><script src='app.js'></script></html>")
        if not self._session():
            return self._to_login()
        if path.path == "/MyNetDiaryReport.xls":
            body = XLS + json.dumps(MockSite.selected, sort_keys=True).encode()
            return self._send(200, body, "application/vnd.ms-excel",
                              {"Content-Disposition": 'attachment; filename="MyNetDiaryReport.xls"'})
        if path.path == "/exportData.do":
            year = urllib.parse.parse_qs(path.query)["year"][0]
            return self._send(200, XLS + year.encode(), "application/vnd.ms-excel",
                              {"Content-Disposition": "attachment; filename=MyNetDiary_Year_%s.xls" % year})
        self._send(404, b"not found")

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path == "/muiSignIn.do":
            MockSite.sign_in_attempts += 1
            data = json.loads(body)
            if MockSite.lock_out:
                return self._send(200, json.dumps({"loggedIn": False, "lockedOut": True}).encode(),
                                  "application/json")
            if data.get("login") == GOOD_EMAIL and data.get("password") == GOOD_PASSWORD:
                MockSite.counter += 1
                session = "s%d" % MockSite.counter
                MockSite.sessions.add(session)
                return self._send(200, json.dumps({"loggedIn": True}).encode(), "application/json",
                                  {"Set-Cookie": "JSESSIONID=%s; Path=/" % session})
            return self._send(200, json.dumps({"loggedIn": False}).encode(), "application/json")
        if self.path == "/reportRefresh.do":
            if not self._session():
                return self._to_login()
            MockSite.selected = dict(urllib.parse.parse_qsl(body.decode(), keep_blank_values=True))
            has_data = MockSite.selected.get("startDate", "") >= "2026-11-23"
            text = "OK `+`dom divReportContainer <div>report</div> `+`idtext hasData %s" % (
                "true" if has_data else "false")
            return self._send(200, text.encode())
        self._send(404, b"not found")


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), MockSite)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.url = "http://127.0.0.1:%d" % cls.httpd.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def setUp(self):
        MockSite.sessions = set()
        MockSite.selected = {}
        MockSite.sign_in_attempts = 0
        MockSite.lock_out = False
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = mock.patch.dict(os.environ, {
            "MYNETDIARY_BASE_URL": self.url,
            "MYNETDIARY_EMAIL": GOOD_EMAIL,
            "MYNETDIARY_DOWNLOAD_DIR": self.tmp.name,
        })
        env.start()
        self.addCleanup(env.stop)
        self.password = mock.patch.object(server, "get_password", return_value=GOOD_PASSWORD)
        self.password.start()
        self.addCleanup(self.password.stop)
        self.client = server.Client()

    def call(self, name, arguments=None):
        response = server.handle(self.client, {
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        })
        result = response["result"]
        text = result["content"][0]["text"]
        return result["isError"], (text if result["isError"] else json.loads(text))

    def test_download_report_sends_site_parameters_and_saves_file(self):
        error, out = self.call("download_report", {
            "start_date": "2026-11-27", "end_date": "2026-12-03", "nutrients": "all"})
        self.assertFalse(error, out)
        self.assertEqual(MockSite.selected, {
            "personUserId": "", "period": "periodCustom", "details": "allFoods",
            "nutrients": "allNutrients", "navigation": "blah",
            "startDate": "2026-11-27", "endDate": "2026-12-03"})
        self.assertEqual(out["path"], os.path.join(self.tmp.name, "MyNetDiaryReport.xls"))
        self.assertEqual(out["days"], 7)
        self.assertIs(out["has_data"], True)
        with open(out["path"], "rb") as saved:
            self.assertTrue(saved.read().startswith(server.OLE_MAGIC))
        self.assertEqual(os.listdir(self.tmp.name), ["MyNetDiaryReport.xls"])  # no temp file left
        self.assertEqual(MockSite.sign_in_attempts, 1)

    def test_default_period_is_last_seven_days_including_today(self):
        error, out = self.call("download_report")
        self.assertFalse(error, out)
        today = datetime.date.today()
        self.assertEqual(out["end_date"], today.isoformat())
        self.assertEqual(out["start_date"], (today - datetime.timedelta(days=6)).isoformat())

    def test_reports_no_data(self):
        error, out = self.call("download_report", {
            "start_date": "2026-11-20", "end_date": "2026-11-22"})
        self.assertFalse(error, out)
        self.assertIs(out["has_data"], False)

    def test_session_is_reused_then_renewed_after_expiry(self):
        self.call("download_report")
        self.call("download_report", {"report": "daily_summary"})
        self.assertEqual(MockSite.sign_in_attempts, 1)
        self.assertEqual(MockSite.selected["details"], "dailySummary")
        MockSite.sessions.clear()  # the site forgets us
        error, out = self.call("download_report")
        self.assertFalse(error, out)
        self.assertEqual(MockSite.sign_in_attempts, 2)

    def test_wrong_password_stops_after_two_attempts(self):
        self.password.stop()
        wrong = mock.patch.object(server, "get_password", return_value="wrong")
        wrong.start()
        self.addCleanup(wrong.stop)
        self.addCleanup(self.password.start)
        for _ in range(5):
            error, out = self.call("download_report")
            self.assertTrue(error)
            self.assertNotIn("wrong", out)
        self.assertEqual(MockSite.sign_in_attempts, server.MAX_FAILED_SIGN_INS)
        self.assertEqual(os.listdir(self.tmp.name), [])

    def test_lockout_is_reported_and_not_retried(self):
        MockSite.lock_out = True
        for _ in range(3):
            error, out = self.call("check_connection")
            self.assertTrue(error)
            self.assertIn("locked", out)
        self.assertEqual(MockSite.sign_in_attempts, 1)

    def test_validation_happens_before_any_network_call(self):
        tomorrow = (datetime.date.today() + datetime.timedelta(days=1)).isoformat()
        bad = [
            {"start_date": "03/12/2026"},
            {"start_date": "2026-12-03", "end_date": "2026-11-27"},
            {"end_date": tomorrow},
            {"start_date": "2024-01-01", "end_date": "2026-01-01"},
            {"report": "weekly"},
            {"nutrients": "some"},
            {"filename": ".hidden"},
        ]
        for arguments in bad:
            error, out = self.call("download_report", arguments)
            self.assertTrue(error, arguments)
        self.assertEqual(MockSite.sign_in_attempts, 0)

    def test_filename_cannot_escape_download_folder(self):
        error, out = self.call("download_report", {"filename": "../../outside/evil.xls"})
        self.assertFalse(error, out)
        self.assertEqual(out["path"], os.path.join(self.tmp.name, "evil.xls"))

    def test_overwrite_false_keeps_existing_file(self):
        self.call("download_report")
        error, out = self.call("download_report", {"overwrite": False})
        self.assertTrue(error)
        self.assertIn("already exists", out)

    def test_year_export(self):
        error, out = self.call("download_year_export", {"year": 2026})
        self.assertFalse(error, out)
        self.assertEqual(os.path.basename(out["path"]), "MyNetDiary_Year_2026.xls")
        error, _ = self.call("download_year_export", {"year": 1999})
        self.assertTrue(error)

    def test_base_url_override_is_ignored_for_non_local_hosts(self):
        with mock.patch.dict(os.environ, {"MYNETDIARY_BASE_URL": "https://example.com"}):
            self.assertEqual(server.base_url(), server.DEFAULT_BASE_URL)

    def test_missing_email_is_a_clear_error(self):
        with mock.patch.dict(os.environ, {"MYNETDIARY_EMAIL": ""}):
            error, out = self.call("check_connection")
        self.assertTrue(error)
        self.assertIn("MYNETDIARY_EMAIL", out)


class StdioProtocolTests(unittest.TestCase):
    def test_initialize_list_and_call_over_stdio(self):
        messages = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                        "clientInfo": {"name": "test", "version": "0"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "download_report", "arguments": {"start_date": "nope"}}},
            {"jsonrpc": "2.0", "id": 4, "method": "resources/list"},
            {"jsonrpc": "2.0", "id": 5, "method": "ping"},
        ]
        here = os.path.dirname(os.path.abspath(__file__))
        result = subprocess.run(
            [sys.executable, os.path.join(here, "server.py")],
            input="".join(json.dumps(m) + "\n" for m in messages) + "not json\n",
            capture_output=True, text=True, timeout=30,
        )
        replies = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual([r["id"] for r in replies], [1, 2, 3, 4, 5, None])
        self.assertEqual(replies[0]["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(replies[0]["result"]["serverInfo"]["name"], "mynetdiary")
        self.assertEqual(sorted(t["name"] for t in replies[1]["result"]["tools"]),
                         ["check_connection", "download_report", "download_year_export"])
        self.assertTrue(replies[2]["result"]["isError"])
        self.assertEqual(replies[3]["error"]["code"], -32601)
        self.assertEqual(replies[4]["result"], {})
        self.assertEqual(replies[5]["error"]["code"], -32700)


if __name__ == "__main__":
    unittest.main()
