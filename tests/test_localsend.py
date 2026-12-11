#!/usr/bin/env python3
"""LocalSend client tests: discovery, prepare-upload, binary file upload,
and error handling. No network: requests.Session is faked.

Run: python3 tests/test_localsend.py
"""

import sys
from pathlib import Path

import _isolated  # noqa: F401
_ = _isolated
sys.path.insert(0, str(Path(__file__).parent.parent / "server"))

from antigua_core.localsend import LocalSendClient, LocalSendFile

FAILS = []


def check(name, got, want):
    if got != want:
        FAILS.append(f"{name}: got {got!r}, want {want!r}")


# ── File metadata & hashing ──────────────────────────────────────────────────
content = b"Directions to Lowe's\n1. Turn right on 12th\n2. Turn left on Elm"
f = LocalSendFile("f1", "directions.txt", content, "text/plain")
check("file size", f.size, len(content))
check("file sha256 length", len(f.sha256), 64)


# ── Mock HTTP Session ────────────────────────────────────────────────────────
class MockResponse:
    def __init__(self, status_code, json_data=None, text=""):
        self.status_code = status_code
        self._json_data = json_data or {}
        self.text = text

    def json(self):
        return self._json_data


class FakeSession:
    def __init__(self):
        self.history = []
        self.prepare_status = 200
        self.upload_status = 200
        self.info_status = 200
        self.uploaded_data = {}

    def get(self, url, timeout=None):
        self.history.append(("GET", url))
        if "/api/localsend/v2/info" in url:
            if self.info_status == 200:
                return MockResponse(200, {
                    "alias": "Pixel 8",
                    "version": "2.0",
                    "deviceModel": "Pixel",
                    "deviceType": "mobile"
                })
            return MockResponse(self.info_status)
        return MockResponse(404)

    def post(self, url, json=None, data=None, headers=None, timeout=None):
        self.history.append(("POST", url, json, data))
        if "/api/localsend/v2/prepare-upload" in url:
            if self.prepare_status == 200:
                files_resp = {fid: f"token_{fid}" for fid in (json.get("files", {}).keys())}
                return MockResponse(200, {"sessionId": "sess_123", "files": files_resp})
            return MockResponse(self.prepare_status)
        if "/api/localsend/v2/upload" in url:
            if self.upload_status == 200:
                self.uploaded_data[url] = data
                return MockResponse(200, text="OK")
            return MockResponse(self.upload_status)
        return MockResponse(404)


# ── Test info probe ──────────────────────────────────────────────────────────
sess = FakeSession()
client = LocalSendClient(target_ip="192.168.1.100", session=sess)
info = client.get_device_info()
check("info alias", info.get("alias"), "Pixel 8")
check("info deviceModel", info.get("deviceModel"), "Pixel")

# Probe fail
sess.info_status = 500
check("info fail", client.get_device_info(), None)


# ── Test send_files ──────────────────────────────────────────────────────────
sess = FakeSession()
client = LocalSendClient(target_ip="192.168.1.100", session=sess)
ok = client.send_files([f])
check("send_files success", ok, True)
check("uploaded count", len(sess.uploaded_data), 1)
upload_url = next(iter(sess.uploaded_data.keys()))
check("upload url params", "sessionId=sess_123" in upload_url and "fileId=f1" in upload_url, True)
check("uploaded content", sess.uploaded_data[upload_url], content)


# ── Test send_text ───────────────────────────────────────────────────────────
sess = FakeSession()
client = LocalSendClient(target_ip="192.168.1.100", session=sess)
ok = client.send_text("Hello from Antigua!", filename="quick_note.txt")
check("send_text success", ok, True)
upload_url = next(iter(sess.uploaded_data.keys()))
check("send_text content", sess.uploaded_data[upload_url], b"Hello from Antigua!")


# ── Test rejection / errors ──────────────────────────────────────────────────
sess = FakeSession()
sess.prepare_status = 403  # user tapped "Decline" or Quick Save off
client = LocalSendClient(target_ip="192.168.1.100", session=sess)
check("send_files rejected", client.send_files([f]), False)

sess = FakeSession()
sess.upload_status = 500  # connection dropped during binary stream
client = LocalSendClient(target_ip="192.168.1.100", session=sess)
check("upload error", client.send_files([f]), False)

# Empty target
client_no_target = LocalSendClient(target_ip="", session=sess)
check("no target ip", client_no_target.send_files([f]), False)


# ── Scheme: https first, http when TLS fails; nothing listening = no retry ───
import time
import requests
from antigua_core import localsend as LS, settings


class SchemeSession(FakeSession):
    def __init__(self, https_error):
        super().__init__()
        self.https_error = https_error

    def get(self, url, timeout=None):
        if url.startswith("https://") and self.https_error:
            self.history.append(("GET", url))
            raise self.https_error
        return super().get(url, timeout)


sess = SchemeSession(requests.exceptions.SSLError("wrong version number"))
client = LocalSendClient(target_ip="192.168.1.100", session=sess)
check("http fallback info", (client.get_device_info() or {}).get("alias"), "Pixel 8")
check("http fallback tried both", [u for _, u in sess.history][:2],
      ["https://192.168.1.100:53317/api/localsend/v2/info", "http://192.168.1.100:53317/api/localsend/v2/info"])
check("http fallback upload", client.send_files([f]), True)
check("http fallback upload scheme", next(iter(sess.uploaded_data)).startswith("http://"), True)
check("session verify off", sess.verify, False)

sess = SchemeSession(requests.exceptions.ConnectTimeout("no route"))
client = LocalSendClient(target_ip="192.168.1.100", session=sess)
check("unreachable info", client.get_device_info(), None)
check("unreachable one try", len(sess.history), 1)
check("unreachable resolve", client.resolve(), "")

sess = FakeSession()
client = LocalSendClient(target_ip="192.168.1.100", session=sess)
check("https default", client.send_files([f]) and next(iter(sess.uploaded_data)).startswith("https://"), True)
check("prepare carries info", sess.history[-2][2]["info"]["deviceType"], "headless")

sess = FakeSession()
sess.prepare_status = 204
check("prepare 204 is done", LocalSendClient(target_ip="192.168.1.100", session=sess).send_files([f]), True)

# ── Target by alias (multicast discovery, cached) ───────────────────────────
settings.LOCALSEND_TARGET_IP, settings.LOCALSEND_TARGET_ALIAS = "", "Pixel 8"
calls = []
orig_discover = LS.discover
LS.discover = lambda alias="", timeout=2.0: (calls.append(alias),
                                             {"192.168.1.77": {"alias": "pixel 8", "protocol": "http"},
                                              "192.168.1.78": {"alias": "Laptop"}})[1]
try:
    sess = FakeSession()
    client = LocalSendClient(session=sess)
    check("alias resolve", client.resolve(), "192.168.1.77")
    check("alias scheme from announce", client._scheme.get("192.168.1.77"), "http")
    check("alias resolve cached", LocalSendClient(session=FakeSession()).resolve(), "192.168.1.77")
    check("alias discovered once", calls, ["Pixel 8"])
    check("configured by alias", LS.configured(), True)
    settings.LOCALSEND_TARGET_ALIAS = "Tablet"
    check("alias missing", LocalSendClient(session=FakeSession()).resolve(), "")
finally:
    LS.discover = orig_discover
    settings.LOCALSEND_TARGET_ALIAS = ""
check("not configured", LS.configured(), False)

# ── deliver(): probe first, build + send in the background ──────────────────
sess = FakeSession()
client = LocalSendClient(target_ip="192.168.1.100", session=sess)
built = []
check("deliver reachable", LS.deliver(lambda: built.append(1) or [f], "test", client), True)
for _ in range(50):
    if sess.uploaded_data:
        break
    time.sleep(0.02)
check("deliver built + sent", (built, len(sess.uploaded_data)), ([1], 1))
sess = FakeSession()
sess.info_status = 500
client = LocalSendClient(target_ip="192.168.1.100", session=sess)
check("deliver unreachable", LS.deliver(lambda: built.append(2) or [f], "test", client), False)
time.sleep(0.05)
check("deliver unreachable builds nothing", built, [1])

# ── Phone cards and the send-to-phone parsers ───────────────────────────────
from antigua_core import phone_cards
from antigua_core.intents.lists import parse_list_send_request
from antigua_core.intents.recipe import parse_recipe_send_request

card = phone_cards.recipe_card("Mac & Cheese", ["2 cups <elbow> macaroni", "1 cup milk"], ["Boil.", "Stir."],
                               "serves 4", "Example Kitchen", "https://example.com/mac", [["Sauce", 1, 1]])
check("recipe card escapes", "Mac &amp; Cheese" in card and "&lt;elbow&gt;" in card, True)
check("recipe card checklist", card.count('type="checkbox"'), 2)
check("recipe card steps", "<li>Stir.</li>" in card, True)
check("recipe card group", '<li class="group">Sauce</li>' in card, True)
check("recipe card source link", 'href="https://example.com/mac"' in card, True)
ing = phone_cards.recipe_card("Mac", ["1 cup milk"], None, url="javascript:alert(1)", source="x")
check("ingredients only", "<h3>Steps</h3>" not in ing and "javascript:" not in ing, True)
lst = phone_cards.list_card("shopping list", ["milk", "eggs"])
check("list card", "Shopping list" in lst and "2 items" in lst and lst.count("checkbox") == 2, True)
check("card filename", phone_cards.filename("Nana's Mac & Cheese"), "nana_s_mac_cheese.html")

for text, want in {
    "send this recipe to my phone": "recipe",
    "can you send the recipe to localsend": "recipe",
    "send the ingredients list to my phone": "ingredients",
    "send me the ingredients to my phone": "ingredients",
    "send the recipe for lasagna": None,
    "send this to my phone": None,
}.items():
    check(f"recipe send {text!r}", parse_recipe_send_request(text), want)
for text, want in {
    "send my grocery list to my phone": "shopping",
    "send the shopping list to my phone": "shopping",
    "send the list to my phone": "shopping",
    "beam my to-do list to localsend": "todo",
    "send milk to my list": None,
    "what's on my list": None,
}.items():
    check(f"list send {text!r}", parse_list_send_request(text), want)


if FAILS:
    print(f"FAIL ({len(FAILS)}):")
    for f in FAILS:
        print("  " + f)
    sys.exit(1)
print("ok: localsend")
