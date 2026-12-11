"""LocalSend v2 client: route cards, maps, recipes and lists to a phone on the LAN.

Target: `localsend.target_ip`, or `localsend.target_alias` (the name shown in
the phone's LocalSend app) found by multicast discovery and cached. LocalSend
speaks HTTPS with a self-signed certificate by default; plain HTTP is tried
when HTTPS fails (encryption turned off in the app). The iOS app only
receives while it's open, so a voice reply checks the phone answers first
(`reachable()`) and hands the transfer to a background thread (`deliver()`):
without Quick Save, prepare-upload waits for someone to tap Accept.
"""

import hashlib
import json
import logging
import socket
import struct
import threading
import time
import uuid
from dataclasses import dataclass

import requests
import urllib3

from . import settings

log = logging.getLogger("antigua_core")

LOCALSEND_PORT = 53317
PROTOCOL_VERSION = "2.0"
MULTICAST_GROUP = "224.0.0.167"
_FINGERPRINT = uuid.uuid4().hex   # per process; we never receive, so it only has to be unique

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


@dataclass
class LocalSendFile:
    file_id: str
    filename: str
    content: bytes
    file_type: str = "application/octet-stream"

    @property
    def size(self) -> int:
        return len(self.content)

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.content).hexdigest()


def _info(alias: str) -> dict:
    return {"alias": alias, "version": PROTOCOL_VERSION, "deviceModel": "Antigua",
            "deviceType": "headless", "fingerprint": _FINGERPRINT,
            "port": LOCALSEND_PORT, "protocol": "https", "download": False}


def _lan_ip() -> str:
    """The address the default route leaves from (no packet is sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))
        return s.getsockname()[0]
    except OSError:
        return "0.0.0.0"
    finally:
        s.close()


def discover(alias: str = "", timeout: float = 2.0) -> dict[str, dict]:
    """{ip: announcement} for LocalSend devices answering a multicast announce;
    stops early once `alias` (case-insensitive) answers."""
    found: dict[str, dict] = {}
    iface = getattr(settings, "LOCALSEND_INTERFACE", "") or _lan_ip()
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        s.bind(("", LOCALSEND_PORT))
        s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                     struct.pack("4s4s", socket.inet_aton(MULTICAST_GROUP), socket.inet_aton(iface)))
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(iface))
        s.sendto(json.dumps({**_info(settings.LOCALSEND_ALIAS), "announce": True}).encode(),
                 (MULTICAST_GROUP, LOCALSEND_PORT))
        s.settimeout(0.25)
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                data, (ip, _) = s.recvfrom(65535)
                msg = json.loads(data)
            except socket.timeout:
                continue
            except ValueError:
                continue
            if not isinstance(msg, dict) or msg.get("fingerprint") == _FINGERPRINT:
                continue
            found[ip] = msg
            if alias and str(msg.get("alias", "")).casefold() == alias.casefold():
                break
    except OSError as e:
        log.warning("LocalSend: discovery failed (%s)", e)
    finally:
        s.close()
    return found


_alias_ip: dict[str, tuple[float, str]] = {}
_ALIAS_TTL = 600


def configured() -> bool:
    return bool(settings.LOCALSEND_ENABLED and (settings.LOCALSEND_TARGET_IP or settings.LOCALSEND_TARGET_ALIAS))


class LocalSendClient:
    def __init__(self, target_ip: str | None = None, port: int | None = None,
                 alias: str | None = None, timeout: float | None = None, session=None):
        self.target_ip = target_ip or settings.LOCALSEND_TARGET_IP
        self.port = port or settings.LOCALSEND_PORT
        self.alias = alias or settings.LOCALSEND_ALIAS
        self.timeout = timeout or settings.LOCALSEND_TIMEOUT
        self._session = session or requests.Session()
        self._session.verify = False   # LocalSend certificates are self-signed
        self._scheme: dict[str, str] = {}

    def _get(self, host: str, path: str, timeout: float):
        for scheme in ([self._scheme[host]] if host in self._scheme else ["https", "http"]):
            try:
                r = self._session.get(f"{scheme}://{host}:{self.port}{path}", timeout=timeout)
            except requests.exceptions.SSLError:
                continue        # the port answered but not with TLS: encryption is off, try http
            except Exception as e:
                log.debug("LocalSend: %s %s failed (%s)", scheme, host, type(e).__name__)
                break           # nothing listening; http won't do better

            self._scheme[host] = scheme
            return r
        return None

    def get_device_info(self, ip: str | None = None, timeout: float | None = None) -> dict | None:
        host = ip or self.target_ip
        if not host:
            return None
        r = self._get(host, "/api/localsend/v2/info", timeout or self.timeout)
        if r is not None and r.status_code == 200:
            try:
                return r.json()
            except ValueError:
                return None
        return None

    def resolve(self, timeout: float = 1.5) -> str:
        """The phone's IP when it answers right now, else ""."""
        alias = settings.LOCALSEND_TARGET_ALIAS
        if self.target_ip:
            return self.target_ip if self.get_device_info(timeout=timeout) else ""
        if not alias:
            return ""
        hit = _alias_ip.get(alias.casefold())
        if hit and time.time() - hit[0] < _ALIAS_TTL:
            info = self.get_device_info(hit[1], timeout=timeout)
            if info and str(info.get("alias", "")).casefold() == alias.casefold():
                return hit[1]
        for ip, msg in discover(alias, timeout=timeout + 0.5).items():
            if str(msg.get("alias", "")).casefold() == alias.casefold():
                _alias_ip[alias.casefold()] = (time.time(), ip)
                if msg.get("protocol") in ("http", "https"):
                    self._scheme[ip] = msg["protocol"]
                return ip
        return ""

    def send_files(self, files: list[LocalSendFile], target_ip: str | None = None,
                   accept_timeout: float | None = None) -> bool:
        """Send files; True once every file is uploaded. `accept_timeout`: how long
        prepare-upload may wait for someone to tap Accept on the phone."""
        host = target_ip or self.target_ip
        if not host or not files:
            return False
        if host not in self._scheme:
            self.get_device_info(host)
        scheme = self._scheme.get(host, "https")
        base = f"{scheme}://{host}:{self.port}/api/localsend/v2"
        body = {"info": _info(self.alias),
                "files": {f.file_id: {"id": f.file_id, "fileName": f.filename, "size": f.size,
                                      "fileType": f.file_type, "sha256": f.sha256} for f in files}}
        try:
            r = self._session.post(f"{base}/prepare-upload", json=body,
                                   timeout=accept_timeout or self.timeout)
        except Exception as e:
            log.warning("LocalSend: prepare-upload failed (%s)", type(e).__name__)
            return False
        if r.status_code == 204:
            return True        # the phone already has them
        if r.status_code != 200:
            log.warning("LocalSend: prepare-upload rejected with status %d", r.status_code)
            return False
        try:
            resp = r.json()
        except ValueError:
            resp = {}
        session_id, tokens = resp.get("sessionId"), resp.get("files") or {}
        if not session_id:
            log.warning("LocalSend: no sessionId returned from receiver")
            return False
        for f in files:
            token = tokens.get(f.file_id)
            if not token:
                continue   # the receiver chose not to take this one
            try:
                up = self._session.post(f"{base}/upload?sessionId={session_id}&fileId={f.file_id}&token={token}",
                                        data=f.content, headers={"Content-Type": "application/octet-stream"},
                                        timeout=max(self.timeout, 30))
            except Exception as e:
                log.warning("LocalSend: upload %s failed (%s)", f.filename, type(e).__name__)
                return False
            if up.status_code != 200:
                log.warning("LocalSend: upload file %s failed with status %d", f.filename, up.status_code)
                return False
        log.info("LocalSend: sent %d file(s)", len(files))
        return True

    def send_text(self, text: str, filename: str = "message.txt", target_ip: str | None = None) -> bool:
        return self.send_files([LocalSendFile("msg_1", filename, text.encode("utf-8"), "text/plain")],
                               target_ip=target_ip)


def deliver(build, what: str, client: LocalSendClient | None = None) -> bool:
    """Check the phone answers, then send `build()`'s files in the background.
    False = phone not reachable (nothing sent). `build` runs in the thread too,
    so slow work (a map render) never delays the reply."""
    client = client or LocalSendClient()
    ip = client.resolve()
    if not ip:
        log.info("LocalSend: phone not reachable for %s", what)
        return False

    def run():
        try:
            files = build()
            ok = client.send_files(files, target_ip=ip, accept_timeout=settings.LOCALSEND_ACCEPT_TIMEOUT)
            log.info("LocalSend: %s %s", what, "delivered" if ok else "not delivered")
        except Exception:
            log.exception("LocalSend: %s failed", what)

    threading.Thread(target=run, name="localsend", daemon=True).start()
    return True


UNREACHABLE = "I can't reach your phone. Open LocalSend on it and ask me again."
NOT_SET_UP = "Sending to your phone isn't set up yet."
