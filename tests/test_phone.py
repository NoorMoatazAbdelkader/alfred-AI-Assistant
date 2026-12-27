import json
import ssl
import time
import urllib.error
import urllib.request

import pytest

from jarvis import settings as store
from jarvis.brain import Assistant
from jarvis.phone import COOKIE, Phone, clean_name


@pytest.fixture
def phone(home, tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA", tmp_path / "data")
    monkeypatch.setattr(store, "FILE", tmp_path / "data" / "settings.json")
    settings = store.load() | {"phones": []}
    phone = Phone(settings, "127.0.0.1", 18765)
    phone.assistant = Assistant(settings, phone, prepare=lambda: None, model=lambda *_: iter([{"content": "Hello."}]))
    phone.start()
    yield phone
    phone.stop()


def call(phone, path, data=None, cookie="", **headers):
    if data is not None and not isinstance(data, bytes):
        data = json.dumps(data).encode()
    headers = {"X-Jarvis": "1", "Content-Type": "application/json", "Cookie": cookie} | {
        k.replace("_", "-"): v for k, v in headers.items()}
    request = urllib.request.Request(f"https://127.0.0.1:{phone.port}{path}", data, headers)
    trust = ssl.create_default_context(cafile=store.DATA / "phone.crt")  # also proves the certificate fits
    try:
        with urllib.request.urlopen(request, context=trust, timeout=30) as r:
            return r.status, r.read(), r.headers
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers


def pair(phone):
    status, _, headers = call(phone, "/api/pair", {"code": phone.new_code()["code"]})
    assert status == 200
    set_cookie = headers["Set-Cookie"]
    assert "HttpOnly" in set_cookie and "Secure" in set_cookie and "SameSite=Strict" in set_cookie
    return set_cookie.split(";")[0]


def test_nothing_works_without_pairing(phone):
    assert call(phone, "/")[0] == 200
    assert call(phone, "/api/events")[0] == 401
    for path in ("/api/command", "/api/answer", "/api/stop", "/api/upload"):
        assert call(phone, path, {"text": "hi"})[0] == 401
        assert call(phone, path, {"text": "hi"}, f"{COOKIE}=made-up")[0] == 401
    assert call(phone, "/api/pair", {"code": ""})[0] == 403


def test_a_code_works_once_and_guessing_locks_it(phone):
    code = phone.new_code()["code"]
    assert call(phone, "/api/pair", {"code": code})[0] == 200
    assert call(phone, "/api/pair", {"code": code})[0] == 403
    code = phone.new_code()["code"]
    for _ in range(5):
        assert call(phone, "/api/pair", {"code": "WRONG"})[0] == 403
    assert call(phone, "/api/pair", {"code": code})[0] == 403


def test_requests_from_other_sites_are_refused(phone):
    cookie = pair(phone)
    assert call(phone, "/api/stop", {}, cookie, X_Jarvis="")[0] == 403
    assert call(phone, "/api/events", None, cookie, Host="evil.example:18765")[0] == 403


def test_command_reply_and_forgetting_a_phone(phone):
    cookie = pair(phone)
    assert call(phone, "/api/command", {"text": "hello"}, cookie)[0] == 200
    for _ in range(50):
        events = json.loads(call(phone, "/api/events?after=0", None, cookie)[1])["events"]
        if any(e["kind"] == "reply" for e in events):
            break
        time.sleep(0.05)
    assert [e["text"] for e in events if e["kind"] in ("user", "reply")] == ["hello", "Hello."]
    phone.settings["phones"].clear()
    assert call(phone, "/api/events", None, cookie)[0] == 401


def test_files_both_ways(phone, home):
    cookie = pair(phone)
    data = bytes(range(256)) * 4000
    body = (b'--x\r\nContent-Disposition: form-data; name="file"; filename="..\\\\..\\\\photo.jpg"\r\n\r\n'
            + data + b"\r\n--x--\r\n")
    for expected in ("photo.jpg", "photo (2).jpg"):
        status, reply, _ = call(phone, "/api/upload", body, cookie, Content_Type="multipart/form-data; boundary=x")
        assert status == 200 and json.loads(reply)["name"] == expected
        assert (home / "Downloads" / "From phone" / expected).read_bytes() == data

    file = home / "Documents" / "تقرير.txt"
    file.write_text("report")
    phone.offer(file)
    number = [e for e in phone.assistant.events if e["kind"] == "file"][0]["id"]
    assert call(phone, f"/api/file/{number}")[0] == 401
    status, got, headers = call(phone, f"/api/file/{number}", None, cookie)
    assert status == 200 and got == b"report" and headers["Content-Disposition"].startswith("attachment")
    assert call(phone, "/api/file/other", None, cookie)[0] == 404


@pytest.mark.parametrize("given,expected", [
    ("a.txt", "a.txt"), ("../../x.bat", "x.bat"), ("C:\\Windows\\y.dll", "y.dll"), ("CON", "file from phone"),
    ("...", "file from phone"), ("", "file from phone"), ("a:b?.txt", "ab.txt"), (".env", "env")])
def test_clean_name(given, expected):
    assert clean_name(given) == expected
