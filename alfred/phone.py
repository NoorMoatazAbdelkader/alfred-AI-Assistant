"""The phone link: an HTTPS page for paired phones only, on the home network and the user's own Tailscale network."""
import asyncio
import hashlib
import hmac
import ipaddress
import logging
import os
import secrets
import shutil
import socket
import ssl
import subprocess
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

import segno
from aiohttp import web
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from . import actions, settings as store

PORT = 8765
PAIR_SECONDS = 180
PAIR_TRIES = 5
MAX_UPLOAD = 4 * 1024**3
PAGE = Path(__file__).with_name("phone.html")
COOKIE = "__Host-alfred"
TAILSCALE = Path(os.path.expandvars(r"%ProgramFiles%\Tailscale\tailscale.exe"))
TAILNET = ipaddress.ip_network("100.64.0.0/10")
TAILNET_CHECK_SECONDS = 60


def lan_address():
    """This PC's address on the home network."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("192.0.2.1", 9))  # sends nothing; only asks Windows which adapter it would use
        address = s.getsockname()[0]
    if not ipaddress.ip_address(address).is_private:
        raise OSError("This PC is not on a home network right now.")
    return address


def tailnet_address():
    """This PC's address on the user's Tailscale network, or None. Only Tailscale itself is asked:
    some internet providers hand out addresses from the same range."""
    if not TAILSCALE.exists():
        return None
    try:
        done = subprocess.run([TAILSCALE, "ip", "-4"], capture_output=True, text=True, timeout=10,
                              creationflags=subprocess.CREATE_NO_WINDOW)
        address = done.stdout.strip()
        return address if done.returncode == 0 and ipaddress.ip_address(address) in TAILNET else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def certificate(address, name="phone"):
    """A self-signed certificate for this address, kept for about a year."""
    cert_file, key_file = store.DATA / f"{name}.crt", store.DATA / f"{name}.key"
    now = datetime.now(UTC)
    if cert_file.exists() and key_file.exists():
        cert = x509.load_pem_x509_certificate(cert_file.read_bytes())
        names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        if ipaddress.ip_address(address) in names.get_values_for_type(x509.IPAddress) \
                and cert.not_valid_after_utc > now + timedelta(days=7):
            return cert_file, key_file
    key = ec.generate_private_key(ec.SECP256R1())
    owner = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Alfred on this PC")])
    cert = (x509.CertificateBuilder().subject_name(owner).issuer_name(owner).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=390))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(address))]), False)
            .sign(key, hashes.SHA256()))
    store.DATA.mkdir(exist_ok=True)
    key_file.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return cert_file, key_file


def _hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def clean_name(name):
    """A safe file name made from whatever the phone sent."""
    name = "".join(c for c in name.replace("\\", "/").split("/")[-1] if c.isprintable() and c not in '<>:"|?*')
    name = name.strip(" .")[-150:]
    return name if name and not os.path.isreserved(name) else "file from phone"


class Phone:
    def __init__(self, settings, address=None, port=PORT):
        self.settings = settings
        self.assistant = None  # set by the app
        self._fixed_address, self.port = address, port
        self.address = self.tailnet = None
        self._loop = self._tailnet_site = None
        self._code, self._code_ends, self._tries = None, 0, 0
        self._files = {}

    # --- used by the app ---

    def start(self):
        if self._loop:
            return
        self.address = self._fixed_address or lan_address()
        app = web.Application(middlewares=[self._guard])
        app.add_routes([web.get("/", self._page), web.post("/api/pair", self._pair),
                        web.get("/api/events", self._events), web.post("/api/command", self._command),
                        web.post("/api/answer", self._answer), web.post("/api/stop", self._stop),
                        web.post("/api/upload", self._upload), web.get("/api/file/{id}", self._file)])
        loop = asyncio.new_event_loop()
        runner = web.AppRunner(app, access_log=None)
        loop.run_until_complete(runner.setup())
        try:
            loop.run_until_complete(self._site(runner, self.address).start())
        except OSError:
            loop.run_until_complete(runner.cleanup())
            loop.close()
            raise
        self._loop, self._runner, self._joining = loop, runner, asyncio.Lock()
        self._watch = loop.create_task(self._watch_tailnet())
        threading.Thread(target=loop.run_forever, daemon=True).start()

    def stop(self):
        if self._loop:
            loop, self._loop = self._loop, None
            loop.call_soon_threadsafe(self._watch.cancel)
            asyncio.run_coroutine_threadsafe(self._runner.cleanup(), loop).result(70)
            self.tailnet = self._tailnet_site = None
            loop.call_soon_threadsafe(loop.stop)

    def _site(self, runner, address, name="phone"):
        tls = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        tls.load_cert_chain(*certificate(address, name))
        return web.TCPSite(runner, address, self.port, ssl_context=tls)

    async def _watch_tailnet(self):
        """Tailscale can start after Alfred, stop, or be installed later."""
        while True:
            await self._join_tailnet()
            await asyncio.sleep(TAILNET_CHECK_SECONDS)

    async def _join_tailnet(self):
        async with self._joining:
            address = await asyncio.to_thread(tailnet_address)
            if address == self.tailnet:
                return
            if self._tailnet_site:
                await self._tailnet_site.stop()
            self.tailnet = self._tailnet_site = None
            if address:
                try:
                    site = self._site(self._runner, address, "tailscale")
                    await site.start()
                    self.tailnet, self._tailnet_site = address, site
                except OSError:
                    logging.exception("The phone page could not start on Tailscale")

    def new_code(self, away=False):
        """Allow one phone to pair in the next minutes. Returns the address, code and a QR picture."""
        was_on = bool(self._loop)
        self.start()
        if away:
            asyncio.run_coroutine_threadsafe(self._join_tailnet(), self._loop).result(20)
            if not self.tailnet:
                if not was_on:
                    self.stop()
                raise OSError("Tailscale is not connected. Sign in to it with its icon next to the clock, then try again.")
        self._code = "".join(secrets.choice("23456789ABCDEFGHJKLMNPQRSTUVWXYZ") for _ in range(8))
        self._code_ends, self._tries = time.monotonic() + PAIR_SECONDS, 0
        url = f"https://{self.tailnet if away else self.address}:{self.port}/"
        return {"url": url, "code": self._code, "qr": segno.make(f"{url}#{self._code}").svg_data_uri(scale=5, border=3)}

    def check(self):
        if not self._loop or not self.settings["phones"]:
            raise actions.Refused("No phone is connected. Pair one with the phone button first.")

    def offer(self, path):
        self.check()
        number = secrets.token_urlsafe(16)
        self._files[number] = path
        self.assistant.emit("file", path.name, id=number)

    # --- web side ---

    def _paired(self, request):
        token = _hash(request.cookies.get(COOKIE, ""))
        return any(hmac.compare_digest(token, phone["token_hash"]) for phone in self.settings["phones"])

    @web.middleware
    async def _guard(self, request, handler):
        here = request.transport.get_extra_info("sockname")[0]  # the address this phone came in on
        remote = ipaddress.ip_address(request.remote)
        if not (remote in TAILNET if here == self.tailnet else remote.is_private):
            raise web.HTTPForbidden(text="Home network or Tailscale only")
        if request.host != f"{here}:{self.port}":  # stops other sites pointing a name at this address
            raise web.HTTPForbidden(text="Wrong address")
        if request.method == "POST" and request.headers.get("X-Alfred") != "1":  # other sites cannot set this
            raise web.HTTPForbidden(text="Not from the Alfred page")
        if request.path not in ("/", "/api/pair") and not self._paired(request):
            raise web.HTTPUnauthorized(text="This phone is not paired")
        response = await handler(request)
        if not response.prepared:
            response.headers.update({"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                                     "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer"})
        return response

    async def _page(self, request):
        return web.Response(text=PAGE.read_text("utf-8"), content_type="text/html", headers={
            "Content-Security-Policy": "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                                       "connect-src 'self'; base-uri 'none'; form-action 'none'"})

    async def _pair(self, request):
        given = str((await request.json()).get("code", "")).strip().upper()
        if not self._code or time.monotonic() > self._code_ends or self._tries >= PAIR_TRIES:
            raise web.HTTPForbidden(text="Press the phone button on the PC to get a new code")
        self._tries += 1
        if not hmac.compare_digest(given.encode(), self._code.encode()):
            raise web.HTTPForbidden(text="That code is not right")
        self._code = None
        token = secrets.token_urlsafe(32)
        agent = request.headers.get("User-Agent", "")
        name = next((n for n in ("iPhone", "iPad", "Android") if n in agent), "Phone")
        self.settings["phones"].append({"name": f"{name}, paired {datetime.now():%d %b %H:%M}",
                                        "token_hash": _hash(token)})
        store.save(self.settings)
        self.assistant.emit("paired", f"{name} is connected")
        response = web.json_response({})
        response.set_cookie(COOKIE, token, max_age=390 * 86400, httponly=True, secure=True, samesite="Strict")
        return response

    async def _events(self, request):
        after = int(request.query.get("after", 0))
        ends = time.monotonic() + 20
        while True:
            new = [e for e in list(self.assistant.events) if e["n"] > after]
            if new or time.monotonic() > ends:
                return web.json_response({"events": new, "state": self.assistant.state, "run": self.assistant.run_id})
            await asyncio.sleep(0.15)

    async def _command(self, request):
        self.assistant.submit(str((await request.json())["text"]), "Phone")
        return web.json_response({})

    async def _answer(self, request):
        data = await request.json()
        self.assistant.answer(str(data["id"]), data["allowed"])
        return web.json_response({})

    async def _stop(self, request):
        self.assistant.stop()
        return web.json_response({})

    async def _file(self, request):
        path = self._files.get(request.match_info["id"])
        if not path or not path.is_file():
            raise web.HTTPNotFound(text="That file is no longer available")
        response = web.FileResponse(path, headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
        response.content_type = "application/octet-stream"
        response.headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(path.name, safe='')}"
        return response

    async def _upload(self, request):
        part = await (await request.multipart()).next()
        if part is None or not part.filename:
            raise web.HTTPBadRequest(text="No file")
        folder = actions.HOME / "Downloads" / "From phone"
        folder.mkdir(parents=True, exist_ok=True)
        limit = min(MAX_UPLOAD, shutil.disk_usage(folder).free - 1024**3)
        temp = folder / f"{secrets.token_hex(8)}.part"
        size = 0
        try:
            with open(temp, "xb") as f:
                while chunk := await part.read_chunk(256 * 1024):
                    size += len(chunk)
                    if size > limit:
                        raise web.HTTPRequestEntityTooLarge(limit, size)
                    f.write(chunk)
            target = actions._unique(folder / clean_name(part.filename))
            os.rename(temp, target)
        finally:
            temp.unlink(missing_ok=True)
        self.assistant.emit("done", f"Received {target.name} from your phone, in Downloads\\From phone")
        return web.json_response({"name": target.name})

