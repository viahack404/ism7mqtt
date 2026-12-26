import argparse
import asyncio
import json
import logging
import os
import signal
import sys
import time

import paho.mqtt.client as mqtt

from .client import Client, Supervisor
from .config import Config
from .hadiscovery import discovery_messages
from .templates import Localizer

log = logging.getLogger("ism7mqtt")


def parse_args(argv=None):
    env = os.environ.get
    flag = lambda name: env(name, "").lower() == "true"
    p = argparse.ArgumentParser(prog="ism7mqtt")
    p.add_argument("-m", "--mqttServer", default=env("ISM7_MQTTHOST"))
    p.add_argument("-i", "--ipAddress", default=env("ISM7_IP"))
    p.add_argument("-p", "--password", default=env("ISM7_PASSWORD"))
    p.add_argument("--mqttport", type=int, default=env("ISM7_MQTTPORT", "1883"))
    p.add_argument("--mqttuser", default=env("ISM7_MQTTUSERNAME"))
    p.add_argument("--mqttpass", default=env("ISM7_MQTTPASSWORD"))
    p.add_argument("--mqttqos", type=int, choices=(0, 1, 2), default=int(env("ISM7_MQTTQOS", "0")))
    p.add_argument("-s", "--separate", action="store_true", default=flag("ISM7_SEPARATE"))
    p.add_argument("--retain", action="store_true", default=flag("ISM7_RETAIN"))
    p.add_argument("--interval", type=int, default=env("ISM7_INTERVAL", "60"))
    p.add_argument("-l", "--lang", default=env("ISM7_LANGUAGE", "DEU"))
    p.add_argument("-d", "--debug", action="store_true", default=flag("ISM7_DEBUG"))
    p.add_argument("--hass-id", default=env("ISM7_HOMEASSISTANT_ID"))
    p.add_argument("--mqtt-health-file", default=env("ISM7_MQTT_HEALTH_FILE"))
    p.add_argument("-t", "--parameter", default="parameter.json")
    p.add_argument("--startup-timeout", type=int, default=env("ISM7_STARTUP_TIMEOUT", "90"))
    p.add_argument("--ism7-reconnect-timeout", type=int,
                   default=env("ISM7_RECONNECT_TIMEOUT", "300"))
    p.add_argument("--serialize-push-subscribes", action="store_true",
                   default=flag("ISM7_SERIALIZE_PUSH_SUBSCRIBES"))
    p.add_argument("--parameter-xml-override", default=env("ISM7_PARAMETER_XML_OVERRIDE"))
    p.add_argument("--legacy-tls", action="store_true", default=flag("ISM7_LEGACY_TLS"),
                   help="SSLv3/RC4 für alte Firmware (braucht tlslite-ng)")
    args = p.parse_args(argv)
    missing = [n for n in ("ipAddress", "mqttServer", "password") if not getattr(args, n)]
    if missing:
        p.error("missing " + ", ".join(missing))
    if args.hass_id:
        args.retain = args.separate = True
    return args


async def run(args):
    loop = asyncio.get_running_loop()
    localizer = Localizer(args.lang)
    supervisor = discovery_config = None
    tasks = set()

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                         client_id=f"Wolf_{args.ipAddress.replace('.', '')}")
    if args.mqttuser or args.mqttpass:
        client.username_pw_set(args.mqttuser, args.mqttpass)

    def publish(topic, payload, retain):
        if client.is_connected():
            log.debug("publishing '%s' '%s'", topic, payload)
            client.publish(topic, payload, args.mqttqos, retain)

    def publish_discovery():
        if discovery_config:
            for topic, payload in discovery_messages(discovery_config, args.hass_id):
                publish(topic, payload, False)

    async def on_data(config):
        # ohne MQTT-Verbindung werden die Werte verworfen (wie im Original)
        for topic, payload in config.messages(args.separate):
            publish(topic, payload, args.retain)

    async def on_initialized(config):
        nonlocal discovery_config
        if args.hass_id:
            discovery_config = config
            publish_discovery()

    def handle(topic, payload):
        if topic == "homeassistant/status":
            publish_discovery()
            return
        ism7 = supervisor and supervisor.current
        if not ism7 or not ism7.connected:
            log.error("ism7 not connected - dropping message '%s'", topic)
            return
        try:
            if topic.endswith("/set"):
                data = json.loads(payload)
                if not isinstance(data, dict):
                    raise ValueError("JSON-Objekt erwartet")
                coroutine = ism7.command(topic[:-4], data=data)
            else:
                base, sep, prop = topic.rpartition("/set/")
                if not sep:
                    return
                coroutine = ism7.command(base, parts=prop.split("/"), value=payload)
        except ValueError as e:
            log.error("failed to process '%s': %s", topic, e)
            return
        task = loop.create_task(coroutine)
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    def on_connect(c, userdata, flags, reason, properties):
        if reason.is_failure:
            log.error("mqtt connect failed: %s", reason)
            return
        log.info("mqtt connected")
        c.subscribe(f"Wolf/{args.ipAddress}/+/set")
        c.subscribe(f"Wolf/{args.ipAddress}/+/set/#")
        if args.hass_id:
            c.subscribe("homeassistant/status")
            loop.call_soon_threadsafe(publish_discovery)

    # paho läuft in eigenem Thread -> Nachrichten an die Event-Loop übergeben
    client.on_connect = on_connect
    client.on_message = lambda c, u, m: loop.call_soon_threadsafe(
        handle, m.topic, m.payload.decode("utf-8", "replace"))
    client.reconnect_delay_set(1, 5)
    client.connect(args.mqttServer, args.mqttport)
    client.loop_start()

    async def health():
        while True:
            if client.is_connected():
                try:
                    with open(args.mqtt_health_file, "w") as f:
                        f.write(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
                except OSError as e:
                    log.error("health file: %s", e)
            await asyncio.sleep(30)

    if args.mqtt_health_file:
        tasks.add(loop.create_task(health()))

    supervisor = Supervisor(
        lambda: Client(Config(args.parameter, args.ipAddress, localizer,
                              args.parameter_xml_override),
                       args.ipAddress, on_data, on_initialized=on_initialized,
                       interval=args.interval, startup_timeout=args.startup_timeout,
                       serialize_push=args.serialize_push_subscribes,
                       legacy_tls=args.legacy_tls),
        args.ism7_reconnect_timeout)

    main_task = asyncio.current_task()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, main_task.cancel)
        except NotImplementedError:      # Windows
            pass
    try:
        await supervisor.run(args.password)
    except asyncio.CancelledError:
        pass
    finally:
        client.disconnect()
        client.loop_stop()


def main():
    args = parse_args()
    logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    if not os.path.exists(args.parameter):
        sys.exit(f"'{args.parameter}' does not exist")
    try:
        asyncio.run(run(args))
    except Exception as e:
        log.error("%s", e, exc_info=args.debug)
        sys.exit(1)


main()
