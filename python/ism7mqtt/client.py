"""Eine Verbindung zum ISM7 und die Überwachung mit Reconnect."""
import asyncio
import logging
import struct
import xml.etree.ElementTree as ET

from . import protocol, tls
from .protocol import PayloadType

log = logging.getLogger(__name__)


class LoginError(Exception):
    def __init__(self, state):
        super().__init__(f"invalid login state '{state}'")
        self.transient = state in ("busy", "pending")


class Client:
    def __init__(self, config, host, on_data, *, on_initialized=None, interval=60,
                 startup_timeout=90, serialize_push=False, legacy_tls=False,
                 keepalive_interval=60, connector=tls.connect):
        self.config, self.host = config, host
        self.on_data, self.on_initialized = on_data, on_initialized
        self.interval, self.startup_timeout = interval, startup_timeout
        self.serialize_push, self.legacy_tls = serialize_push, legacy_tls
        self.keepalive_interval, self.connector = keepalive_interval, connector
        self.connected = False
        self._conn = None
        self._bundle_id, self._sequence = 0, 1
        self._waiting = {}          # Bundle-ID -> Future (pull, write, serielles push)
        self._push_ids = set()
        self._login = None
        self._last_keepalive = 0

    def _next_bundle_id(self):
        self._bundle_id += 1
        return str(self._bundle_id)

    async def _send(self, payload_type, data):
        if payload_type != PayloadType.DIRECT_LOGON_REQ:    # Passwort nie loggen
            log.debug("> %s", data)
        await self._conn.write(protocol.frame(payload_type, data))

    async def run(self, password):
        # XML vor dem Verbinden laden: dauert auf dem Raspberry mehrere Sekunden
        self._addresses = self.config.add_all_devices()
        self._conn = await self.connector(self.host, self.config.tcp_port,
                                          self.startup_timeout, self.legacy_tls)
        self._login = asyncio.get_running_loop().create_future()
        tasks = [asyncio.create_task(self._read_loop()),
                 asyncio.create_task(self._session(password))]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            self.connected = False
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self._conn.close()

    async def _read_loop(self):
        decoder = protocol.FrameDecoder()
        while data := await self._conn.read():
            for payload_type, body in decoder.feed(data):
                await self._dispatch(payload_type, body)
        raise ConnectionError("ism7 connection closed")

    async def _dispatch(self, payload_type, body):
        if not body:
            log.warning("Received empty payload of type %s", payload_type)
            return
        log.debug("< %s", body)
        if payload_type == PayloadType.KEEP_ALIVE:
            self._last_keepalive = struct.unpack(">h", body[:2])[0]
            return
        if payload_type not in (PayloadType.DIRECT_LOGON_RESP, PayloadType.TGR_BUNDLE_RESP):
            log.warning("unsupported payload type %s", payload_type)
            return
        root = ET.fromstring(body)
        if payload_type == PayloadType.DIRECT_LOGON_RESP:
            if not self._login.done():
                self._login.set_result(root.get("state", "ok"))
            return
        bundle_id = root.get("bn")
        future = self._waiting.pop(bundle_id, None)
        if bundle_id in self._push_ids:
            if root.get("emsg"):
                raise RuntimeError(root.get("emsg"))
            if root.get("st", "OK") != "OK":
                log.error("unexpected state '%s'", root.get("st"))
            else:
                await self._process(root.findall("irs"))
        if future and not future.done():
            future.set_result(root)

    async def _process(self, telegrams, write=False):
        self.config.process([t for t in telegrams if t.get("st", "OK") == "OK"], write)
        await self.on_data(self.config)

    async def _session(self, password):
        await self._send(PayloadType.DIRECT_LOGON_REQ, protocol.login_request(password))
        state = await asyncio.wait_for(self._login, self.startup_timeout)
        if state != "ok":
            raise LoginError(state)
        self.connected = True
        async with asyncio.TaskGroup() as group:
            group.create_task(self._keepalive())
            group.create_task(self._initialize())

    async def _keepalive(self):
        sequence = 0
        while True:
            await asyncio.sleep(self.keepalive_interval)
            if sequence != self._last_keepalive:
                raise TimeoutError("No keepalive response")
            sequence = sequence % 0x7FFF + 1
            await self._send(PayloadType.KEEP_ALIVE, struct.pack(">h", sequence))

    async def _request(self, bundle_id, kind, address, reads):
        telegrams = []
        for read in reads:
            self._sequence += 1
            telegram = {**read, "se": f"A;{self._sequence}", "ba": address}
            if kind == "push":
                telegram["is"] = self.interval
            telegrams.append(telegram)
        await self._send(PayloadType.TGR_BUNDLE_REQ,
                         protocol.bundle_request(bundle_id, kind, telegrams, "ird"))

    async def _initialize(self):
        loop = asyncio.get_running_loop()
        subscriptions = []
        # 1. alles einmal abholen, streng nacheinander (FW 5.1+)
        for address in self._addresses:
            for reads in self.config.bundles(address):
                bundle_id = self._next_bundle_id()
                future = self._waiting[bundle_id] = loop.create_future()
                await self._request(bundle_id, "pull", address, reads)
                response = await asyncio.wait_for(future, self.startup_timeout)
                if response.get("emsg"):
                    raise RuntimeError(response.get("emsg"))
                if response.get("st", "OK") != "OK":
                    raise RuntimeError(f"unexpected state '{response.get('st')}'")
                if telegrams := response.findall("irs"):
                    await self._process(telegrams)
                    subscriptions.append((address, reads))
        # 2. Push-Abos
        log.info("Subscribing to %s datapoints", sum(len(r) for _, r in subscriptions))
        for address, reads in subscriptions:
            bundle_id = self._next_bundle_id()
            self._push_ids.add(bundle_id)
            future = None
            if self.serialize_push:
                future = self._waiting[bundle_id] = loop.create_future()
            await self._request(bundle_id, "push", address, reads)
            if future:
                await asyncio.wait_for(future, self.startup_timeout)
        if self.on_initialized:
            await self.on_initialized(self.config)

    async def command(self, topic, parts=None, value=None, data=None):
        try:
            writes = self.config.write_requests(topic, parts, value, data)
            if not writes:
                log.warning("nothing to send for topic '%s'", topic)
                return
            bundle_id = self._next_bundle_id()
            future = self._waiting[bundle_id] = asyncio.get_running_loop().create_future()
            await self._send(PayloadType.TGR_BUNDLE_REQ, protocol.bundle_request(
                bundle_id, "write", writes, "iwr", abort_on_error=True))
            response = await asyncio.wait_for(future, self.startup_timeout)
            if response.get("emsg") or response.get("st", "OK") != "OK":
                raise RuntimeError(response.get("emsg") or response.get("st"))
            await self._process(response.findall("iac"), write=True)
        except Exception as e:
            log.error("error for topic '%s': %s", topic, e)


class Supervisor:
    def __init__(self, factory, reconnect_timeout=300, min_backoff=10, max_backoff=60,
                 stable_time=300):
        self.factory = factory
        self.reconnect_timeout = reconnect_timeout
        self.min_backoff, self.max_backoff = min_backoff, max_backoff
        self.stable_time = stable_time
        self.current = None

    async def run(self, password):
        loop = asyncio.get_running_loop()
        backoff, outage_start, attempts = self.min_backoff, None, 0
        while True:
            client = self.current = self.factory()
            initialized = []
            original = client.on_initialized

            async def mark(config, original=original, initialized=initialized):
                initialized.append(loop.time())
                if original:
                    await original(config)

            client.on_initialized = mark
            try:
                await client.run(password)
                reason = "ism7 connection closed"
            except LoginError as e:
                if not e.transient or self.reconnect_timeout <= 0:
                    raise
                reason = str(e)
            except Exception as e:
                if self.reconnect_timeout <= 0:
                    raise
                while isinstance(e, ExceptionGroup):
                    e = e.exceptions[0]
                reason = f"ism7 connection failed: {type(e).__name__}: {e}"
            finally:
                self.current = None
            if self.reconnect_timeout <= 0:
                return
            now = loop.time()
            if initialized and now - initialized[0] >= self.stable_time:
                backoff, outage_start, attempts = self.min_backoff, None, 0
            outage_start = now if outage_start is None else outage_start
            remaining = self.reconnect_timeout - (now - outage_start)
            if remaining <= 0:
                raise TimeoutError(f"no connection to the ism7 within {self.reconnect_timeout}s "
                                   f"({attempts} attempts). Last problem: {reason}")
            wait = min(backoff, remaining)
            attempts += 1
            log.warning("%s - reconnecting in %.0fs (attempt %d)", reason, wait, attempts)
            await asyncio.sleep(wait)
            backoff = min(backoff * 2, self.max_backoff)
