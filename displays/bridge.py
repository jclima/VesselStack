#!/usr/bin/env python3
"""VesselStack displays bridge: SignalK (vessels.self) -> Mosquitto, v1 topic schema.

Runtime adapter only. All decisions (conversion, rounding, freshness,
heartbeat, rate limiting) live in topics.Engine; this module wires an Engine to
a SignalK websocket and an MQTT client.

Threading: the Engine is only ever touched by the main thread (one loop that
alternates a bounded websocket read with Engine.tick). paho's network thread
only sends packets and runs on_connect, which publishes the status messages
and never touches the Engine, so no lock is needed.

Third-party imports (paho-mqtt, websockets) are deferred to the real adapters
so the loop is importable and unit-testable with the standard library alone.
"""
from __future__ import annotations

import json
import logging
import os
import queue
import random
import secrets
import signal
import sys
import tempfile
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ha_client  # noqa: E402
import schema  # noqa: E402
import topics  # noqa: E402

LOG = logging.getLogger("vesselstack.displays.bridge")

CLIENT_ID = "vesselstack-displays-bridge"   # prefix; a random suffix is added per process start (see MqttPublisher)
EXIT_OK = 0
EXIT_CONFIG = 2
EXIT_DEPENDENCY = 3
TICK_INTERVAL_S = 1.0
# Connected but no SignalK delta for this long: log one warning (often a missing read token).
NO_DELTA_WARN_S = 120
BACKOFF_START_S = 1.0
BACKOFF_MAX_S = 30.0
STABLE_CONNECTION_S = 10.0
MESSAGE_ERROR_LOG_INTERVAL_S = 60.0
MQTT_MAX_QUEUED_MESSAGES = 1000
STATUS_ONLINE = "online"
STATUS_OFFLINE = "offline"
SIGNALK_CONNECTED = "connected"
SIGNALK_DISCONNECTED = "disconnected"
HA_CONNECTED = "connected"
HA_DISCONNECTED = "disconnected"
HA_DISABLED = "disabled"
DEFAULT_HA_URL = "http://127.0.0.1:8123"
HA_TICK_INTERVAL_S = 0.25       # with Home Assistant items the loop looks at the queue four times a second
HA_DRAIN_LIMIT = 1000
HA_MAX_MESSAGE_BYTES = 2 * 1024 * 1024     # one websocket message from Home Assistant; subscribe_entities only
                                           # sends the configured entities, so this is ample (a get_states
                                           # fallback on a very large installation can exceed it: see the README)


STATE_DIR_ENV = "VESSELSTACK_DISPLAYS_STATE_DIR"
STATE_FILE = "state.json"
STATE_FORMAT = 1
STATE_MIN_WRITE_INTERVAL_S = 5.0    # a change that only removes alarm ids waits this long since the last write


class SettingsError(Exception):
    pass


class StateStore:
    """The latch and the alarm counter across restarts: ``<dir>/state.json``, written atomically.

    ``{"format":1,"seq":<uint32>,"latched":{"instruments":[ids],"notifications":[ids],"ha":[ids]},
    "live":{"instruments":[ids],"notifications":[ids],"ha":[ids]}}``. ``live`` (alarms that were live at the
    last evaluation) is optional: a file without it loads as before, and an older bridge ignores it. After a
    crash the live ids are restored as lost, so a restart is neither a hidden alarm nor a new one.
    Without a usable directory the bridge runs as it always did (one warning, nothing written). A
    missing, corrupt or unknown-format file reads as "nothing persisted" and is overwritten by the
    next change. Nothing here ever raises into the bridge.
    """

    KINDS = ("instruments", "notifications", "ha")

    def __init__(self, directory):
        self.path = None
        self._written = None            # the content last known to be in the file; None: unknown/different
        self._written_at = None         # clock time of the last write attempt by this process
        self._warned = False
        text = (directory or "").strip() if isinstance(directory, str) else ""
        if not (text and os.path.isdir(text) and os.access(text, os.W_OK | os.X_OK)):
            LOG.warning("%s is unset or not a writable directory; the lost-alarm latch and alarm counter are "
                        "not kept across restarts", STATE_DIR_ENV)
            return
        self.path = os.path.join(text, STATE_FILE)

    def load(self):
        """``(seq, {kind: [ids]})`` from the file (latched and live ids merged), or None when nothing is usable."""
        if self.path is None:
            return None
        try:
            with open(self.path, "rb") as handle:
                data = json.loads(handle.read(1024 * 1024 + 1).decode("utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            LOG.warning("ignoring unreadable %s (%s); starting without a persisted latch", STATE_FILE,
                        type(exc).__name__)
            return None
        seq, latched, live = self._parse(data)
        if seq is None:
            LOG.warning("ignoring %s with an unknown format or invalid content; starting without a persisted "
                        "latch", STATE_FILE)
            return None
        self._written = (seq, latched, live)
        lost_ids, live_ids = dict(latched), dict(live)
        return seq, {kind: list(dict.fromkeys(lost_ids.get(kind, ()) + live_ids.get(kind, ())))
                     for kind in self.KINDS}

    def _parse(self, data):
        latched = data.get("latched") if isinstance(data, dict) else None
        live = data.get("live", {}) if isinstance(data, dict) else None
        if not (isinstance(data, dict) and type(data.get("format")) is int and data["format"] == STATE_FORMAT
                and type(data.get("seq")) is int and 0 <= data["seq"] < 2 ** 32 and isinstance(latched, dict)
                and isinstance(live, dict)):
            return None, None, None
        parsed = []
        for source in (latched, live):
            out = []
            for kind in self.KINDS:
                ids = source.get(kind, [])
                if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
                    return None, None, None
                out.append((kind, tuple(ids)))
            parsed.append(tuple(out))
        return data["seq"], parsed[0], parsed[1]

    def save(self, seq, latched, live=None, now=None, force=False):
        """Write when the content differs from the file's; a failure warns once and is not retried until it changes.

        A change that only removes alarm ids (same ``seq``, no id added to lost + live) is held back until
        STATE_MIN_WRITE_INTERVAL_S after the last write, or until ``force``: it is written by a later call
        with the then-current content. Any other change is written at once.
        """
        if self.path is None:
            return
        live = live or {}
        content = (seq, tuple((kind, tuple(latched.get(kind, ()))) for kind in self.KINDS),
                   tuple((kind, tuple(live.get(kind, ()))) for kind in self.KINDS))
        if content == self._written:
            return
        if (not force and now is not None and self._written_at is not None
                and now - self._written_at < STATE_MIN_WRITE_INTERVAL_S and self._only_removes(content)):
            return
        self._written_at = now
        self._written = content
        body = json.dumps({"format": STATE_FORMAT, "seq": seq, "latched": {k: list(v) for k, v in content[1]},
                           "live": {k: list(v) for k, v in content[2]}}, separators=(",", ":"))
        try:
            self._write(body)
        except OSError as exc:
            if not self._warned:
                self._warned = True
                LOG.warning("cannot write %s: %s", STATE_FILE, type(exc).__name__)

    def _only_removes(self, content):
        """True when ``content`` has the file's ``seq`` and no id in lost + live that the file lacks."""
        if self._written is None or content[0] != self._written[0]:
            return False
        for kind_index in range(len(self.KINDS)):
            old = set(self._written[1][kind_index][1]) | set(self._written[2][kind_index][1])
            if not (set(content[1][kind_index][1]) | set(content[2][kind_index][1])) <= old:
                return False
        return True

    def _write(self, body):
        directory = os.path.dirname(self.path)
        fd, tmp = tempfile.mkstemp(prefix=".state-", suffix=".tmp", dir=directory)    # mode 0600
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(body + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        dir_fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)


class SourceClosed(Exception):
    """The SignalK connection ended (cleanly or not). The text never carries the peer's close reason."""


@dataclass(frozen=True)
class Settings:
    config_path: str
    signalk_url: str
    signalk_token: str
    mqtt_host: str
    mqtt_port: int
    mqtt_username: str
    mqtt_password: str
    timezone: str = ""
    ha_url: str = ""
    ha_token: str = ""

    def secrets(self) -> list:
        return [value for value in (self.signalk_token, self.mqtt_password, self.ha_token) if value]


def load_settings(env) -> Settings:
    def required(key):
        value = (env.get(key) or "").strip()
        if not value:
            raise SettingsError(f"{key} is required")
        return value

    signalk_url = required("SIGNALK_URL")
    try:
        topics.signalk_stream_url(signalk_url)
    except ValueError as exc:
        raise SettingsError(f"SIGNALK_URL is invalid: {exc}") from None
    if "@" in urlsplit(signalk_url).netloc:
        raise SettingsError("SIGNALK_URL must not embed credentials; use DISPLAYS_SIGNALK_TOKEN")
    port_text = (env.get("MQTT_PORT") or "1883").strip()
    if not port_text.isdigit() or not 1 <= int(port_text) <= 65535:
        raise SettingsError("MQTT_PORT must be a TCP port number")
    return Settings(
        config_path=required("DISPLAYS_CONFIG"),
        signalk_url=signalk_url,
        signalk_token=(env.get("DISPLAYS_SIGNALK_TOKEN") or "").strip(),
        mqtt_host=(env.get("MQTT_HOST") or "127.0.0.1").strip(),
        mqtt_port=int(port_text),
        mqtt_username=required("DISPLAYS_BRIDGE_MQTT_USERNAME"),
        mqtt_password=required("DISPLAYS_BRIDGE_MQTT_PASSWORD"),
        timezone=(env.get("BOAT_TIMEZONE") or "").strip(),
        ha_url=(env.get("HOME_ASSISTANT_URL") or "").strip(),
        ha_token=(env.get("DISPLAYS_HA_TOKEN") or "").strip(),
    )


def load_config(path) -> dict:
    """Load and validate displays.json; raises ValueError listing every problem."""
    try:
        registry = schema.load_registry()
        problems = schema.validate_registry(registry)
        if problems:
            raise ValueError("board registry invalid: " + "; ".join(problems))
        config = schema.load_json(path)
    except (OSError, ValueError) as exc:
        raise ValueError(f"cannot read {path}: {exc}") from None
    errors = schema.validate_config(config, registry)
    if errors:
        raise ValueError(f"{path} is invalid: " + "; ".join(errors))
    if not config["instruments"] and not config.get("notifications") and not config.get("ha"):
        raise ValueError(f"{path} defines no instruments; add instruments to publish")
    return config


def local_time_source(timezone_name: str = ""):
    """() -> aware local datetime: BOAT_TIMEZONE (IANA) when set and known, else the system zone.

    The system zone comes from the C library (TZ, then /etc/localtime), so it is whatever the
    Pi is set to; the bridge never sets or guesses a zone itself.
    """
    zone = None
    if timezone_name:
        try:
            from zoneinfo import ZoneInfo
            zone = ZoneInfo(timezone_name)
        except Exception as exc:  # unknown zone, missing tzdata
            LOG.warning("BOAT_TIMEZONE %r is unusable (%s: %s); using the system time zone",
                        timezone_name, type(exc).__name__, exc)
    if zone is not None:
        return lambda: datetime.now(zone)
    return lambda: datetime.now().astimezone()


def signalk_headers(token: str) -> dict:
    """Extra websocket headers: a bearer token only when one is configured."""
    return {"Authorization": f"Bearer {token}"} if token else {}


class RedactingFilter(logging.Filter):
    """Defence in depth: never let a configured secret reach a log line."""

    def __init__(self, secrets):
        super().__init__()
        self._secrets = [s for s in secrets if s]

    def filter(self, record):
        message = record.getMessage()
        for secret in self._secrets:
            message = message.replace(secret, "***")
        record.msg, record.args = message, None
        return True


class Bridge:
    """Drives an Engine from a message source and publishes through a publisher.

    publisher: start(on_connect), publish(topic, payload, retain, qos=0), stop()
    connect:   () -> source with send(text), recv(timeout) -> str|bytes|None, close();
               recv raises SourceClosed when the connection ends
    clock:     monotonic seconds, also drives the Engine
    wait:      (seconds, stop) -> True when stop was requested (real: Event.wait)
    """

    def __init__(self, config, publisher, connect, clock=time.monotonic,
                 wait=None, rng=random.random, wall=None, local=None, ha=None, state_dir=None):
        self.engine = topics.Engine(config)
        self.events = topics.EventEngine(config)
        self.has = topics.HaEngine(config)
        self._ha = ha                       # None: no Home Assistant client (no token or URL): items stay "--"
        self._ha_wanted = bool(config.get("ha"))
        self.ha_state = HA_DISCONNECTED if ha is not None else HA_DISABLED
        self.frame = json.dumps(topics.subscribe_frame(config), separators=(",", ":"))
        self.publisher = publisher
        self._connect = connect
        self.clock = clock
        self._wait = wait or (lambda seconds, stop: stop.wait(seconds))
        self._rng = rng
        self._wall = wall or (lambda: datetime.now(timezone.utc))
        self._local = local or local_time_source()
        self._night_schedule = config.get("night_schedule")
        self._clock_wanted = topics.clock_wanted(config)
        self._clock_sent = None     # (state, clock time) of the last bridge clock published
        self._alive_sent = None     # clock time of the last bridge liveness (status + service) published
        self._summary_sent = None   # (content, clock time) of the last summary published
        self._alarm_seq = random.getrandbits(31)   # new-alarm counter (uint32, wraps); in memory only
        self._alarm_prev = frozenset()             # ids in alarm (live or lost) at the previous evaluation
        self._emergency_prev = frozenset()         # ids that were Signal K emergencies at the previous evaluation
        self._alarm_onset = {}                     # id -> time it entered alarm (live or lost); orders the summary ids
        self._store = StateStore(state_dir)
        self._restore()
        self.self_urn = None
        self.signalk_state = SIGNALK_DISCONNECTED
        self._next_tick = 0.0
        self._error_logged_at = None
        self._errors_suppressed = 0

    # -- persistence of the latch and the alarm counter --------------------------
    def _restore(self):
        """Before the first summary: continue the counter and keep persisted lost alarms lost."""
        loaded = self._store.load()
        if loaded is None:
            return
        self._alarm_seq, ids = loaded
        now = self.clock()
        restored = (self.engine.restore_latched(ids["instruments"], now)
                    + self.events.restore_latched(ids["notifications"], now)
                    + self.has.restore_latched(ids["ha"], now))
        self._alarm_prev = frozenset(restored)     # restored lost items are known: a restart is not a new alarm
        if restored:
            LOG.info("restored %d lost alarm(s) from %s", len(restored), STATE_FILE)

    def _persist(self, now, force=False):
        """Write the lost and the live alarm ids and the counter; the store only writes when they changed.

        Removals alone are coalesced (at most one write per STATE_MIN_WRITE_INTERVAL_S, flushed by a later
        call or by ``force``); a new id or a new ``seq`` is written at once.

        The live ids come from the engines (not from a summary that shutdown rewrites as lost), so a
        crash while an alarm is live restarts with that alarm as lost instead of forgetting it.
        """
        def live(items):
            return [iid for iid, sev in items if sev == "alarm"]

        self._store.save(self._alarm_seq,
                         {"instruments": self.engine.latched_ids(), "notifications": self.events.latched_ids(),
                          "ha": self.has.latched_ids()},
                         {"instruments": live(self.engine.summary_items()),
                          "notifications": live(self.events.summary_items(now)),
                          "ha": live(self.has.summary_items())}, now=now, force=force)

    # -- publishing -------------------------------------------------------
    def _send(self, messages):
        for topic, payload, retain in messages:
            self.publisher.publish(topic, payload, retain)

    def on_mqtt_connected(self):
        """Called on every (re)connection to the broker, possibly from its thread."""
        # Liveness is never stored by the broker: a retained "online" outlives a power cut (the broker
        # dies with the bridge, so the will never fires) and old values would look live after a restart.
        # An older bridge left one behind, so every connect first deletes it (an empty retained payload),
        # in the publisher's ordered queue and before the first "online".
        self.publisher.publish(topics.BRIDGE_STATUS_TOPIC, "", True, qos=1)
        self._publish_alive(self.clock())
        self.publisher.publish(topics.BRIDGE_SIGNALK_TOPIC, self.signalk_state, True, qos=1)
        if self._ha_wanted:
            self.publisher.publish(topics.BRIDGE_HA_TOPIC, self.ha_state, True, qos=1)
        if self._clock_wanted:
            self.publisher.publish(topics.BRIDGE_CLOCK_TOPIC, topics.clock_payload(
                topics.clock_state(self._local(), self._night_schedule), self._summary_ts()), True, qos=1)

    def _publish_alive(self, now):
        """Non-retained, QoS 0 "online" for the displays, and the retained "last known" record for tools."""
        self._alive_sent = now
        self.publisher.publish(topics.BRIDGE_STATUS_TOPIC, STATUS_ONLINE, False, qos=0)
        self.publisher.publish(topics.BRIDGE_SERVICE_TOPIC,
                               topics.service_payload(STATUS_ONLINE, self._summary_ts()), True, qos=1)

    def _publish_alive_heartbeat(self, now):
        """Repeat the liveness every heartbeat while MQTT is connected (a reconnect publishes it at once)."""
        sent = self._alive_sent
        if sent is None or now - sent < self.engine.heartbeat_s:
            return
        if not getattr(self.publisher, "connected", True):
            return
        self._publish_alive(now)

    def _set_signalk(self, state):
        if state != self.signalk_state:
            self.signalk_state = state
            LOG.info("SignalK %s", state)
            self._send(self.engine.source_state(state == SIGNALK_CONNECTED, self.clock()))
            self._send(self.events.source_state("signalk", state == SIGNALK_CONNECTED, self.clock()))
            self._publish_summary(self.clock())
        self.publisher.publish(topics.BRIDGE_SIGNALK_TOPIC, state, True, qos=1)

    def _set_ha(self, state):
        if state != self.ha_state:
            self.ha_state = state
            LOG.info("Home Assistant %s", state)
            self._send(self.has.source_state(state == HA_CONNECTED, self.clock()))
            self._publish_summary(self.clock())
            self.publisher.publish(topics.BRIDGE_HA_TOPIC, state, True, qos=1)

    def _drain_ha(self):
        """Apply what the Home Assistant thread queued; the main thread is the only one touching engines.

        States are coalesced per drain (the latest one per entity between two connection events wins)
        and the alarm summary is evaluated once per drain, so a flapping sensor or a flood costs one
        engine update per entity per pass. The item topic and the summary always reflect the latest
        state; a state that came and went within one pass (at most HA_TICK_INTERVAL_S, and only after
        the client thread has already collapsed it) is not published separately.
        """
        if self._ha is None:
            return
        pending: dict = {}
        touched = False

        def flush():
            nonlocal touched
            for entity_id, state in pending.items():
                try:
                    self._send(self.has.set_state(entity_id, state, self._summary_ts(), self.clock()))
                    touched = True
                except Exception as exc:  # one bad queue item must not cost the SignalK stream
                    LOG.warning("dropped an unprocessable Home Assistant update: %s", type(exc).__name__)
            pending.clear()

        for _ in range(HA_DRAIN_LIMIT):
            try:
                item = self._ha.queue.get_nowait()
            except queue.Empty:
                break
            try:
                if item[0] == "update":
                    if not isinstance(item[1], str) or len(item) != 3:
                        raise ValueError("malformed update")
                    pending[item[1]] = item[2]
                elif item[0] in (HA_CONNECTED, HA_DISCONNECTED, HA_DISABLED):
                    flush()
                    self._set_ha(item[0])
            except Exception as exc:
                LOG.warning("dropped an unprocessable Home Assistant update: %s", type(exc).__name__)
        flush()
        if touched:
            self._publish_summary(self.clock())

    def _summary_ts(self):
        return self._wall().strftime("%Y-%m-%dT%H:%M:%SZ")

    def _publish_summary(self, now, items=None, force=False):
        """Publish the retained alarm summary on change and every heartbeat; none when nothing counts."""
        if items is None:
            items = self.engine.summary_items() + self.events.summary_items(now) + self.has.summary_items()
        # seq counts alarms that are new since the previous evaluation (evaluated before the retained
        # message is coalesced, so "A clears, B raises" still moves it); alarm <-> lost does not.
        live = {iid for iid, sev in items if sev == "alarm"}
        emergency = frozenset(self.events.emergency_ids()) & (live | {iid for iid, sev in items if sev == "lost"})
        # an alarm that escalates to emergency re-arms a dismissed banner like a new alarm does
        escalated = (emergency - self._emergency_prev) & self._alarm_prev
        self._alarm_seq = (self._alarm_seq + len(live - self._alarm_prev) + len(escalated)) % 2 ** 32
        self._alarm_prev = frozenset(live | {iid for iid, sev in items if sev == "lost"})
        self._emergency_prev = emergency
        self._alarm_onset = {iid: self._alarm_onset.get(iid, now) for iid in self._alarm_prev}
        self._persist(now)
        payload = topics.alarm_summary(items, self._summary_ts(), self._alarm_seq, emergency, self._alarm_onset)
        if payload is None:
            return
        content = json.loads(payload)
        content.pop("ts")
        sent = self._summary_sent
        if force or sent is None or sent[0] != content or now - sent[1] >= self.engine.heartbeat_s:
            self._summary_sent = (content, now)
            self.publisher.publish(topics.ALARM_SUMMARY_TOPIC, payload, True, qos=1)

    def _publish_clock(self, now):
        """Retained local wall clock and night flag: on a minute (or flag) change and every heartbeat."""
        if not self._clock_wanted:
            return
        state = topics.clock_state(self._local(), self._night_schedule)
        sent = self._clock_sent
        if sent is None or sent[0] != state or now - sent[1] >= self.engine.heartbeat_s:
            self._clock_sent = (state, now)
            self.publisher.publish(topics.BRIDGE_CLOCK_TOPIC, topics.clock_payload(state, self._summary_ts()),
                                   True, qos=1)

    def _tick(self):
        now = self.clock()
        if now >= self._next_tick:
            self._next_tick = now + TICK_INTERVAL_S
            self._publish_alive_heartbeat(now)
            self._publish_clock(now)
            self._send(self.engine.tick(now))
            self._send(self.events.tick(now))
            self._send(self.has.tick(now))
            self._publish_summary(now)

    # -- loop -------------------------------------------------------------
    _last_delta_at = None   # clock() of the last SignalK delta on this connection
    _quiet_warned = False   # the no-delta warning was logged for this connection

    def run(self, stop) -> None:
        self.publisher.start(self.on_mqtt_connected)
        if self._ha is not None:
            self._ha.start()
        try:
            self._set_signalk(SIGNALK_DISCONNECTED)
            self._loop(stop)
        finally:
            self.shutdown()

    def _loop(self, stop):
        delay = BACKOFF_START_S
        while not stop.is_set():
            source = None
            try:
                source = self._connect()
                source.send(self.frame)
            except Exception as exc:  # any connect failure is retried
                if getattr(getattr(exc, "response", None), "status_code", None) == 401:
                    LOG.warning("SignalK refused the stream (HTTP 401): check SIGNALK_READ_TOKEN "
                                "(sudo vesselstackctl signalk-token status) or DISPLAYS_SIGNALK_TOKEN")
                else:
                    LOG.warning("SignalK connection failed: %s: %s", type(exc).__name__, exc)
                if source is not None:
                    self._close(source)
                if self._idle(self._jittered(delay), stop):
                    return
                delay = min(delay * 2, BACKOFF_MAX_S)
                continue
            self._set_signalk(SIGNALK_CONNECTED)
            started = self.clock()
            self._last_delta_at, self._quiet_warned = started, False
            try:
                self._pump(source, stop)
            except SourceClosed as exc:
                LOG.warning("SignalK connection closed: %s", exc)
            except Exception as exc:
                LOG.warning("SignalK stream error: %s: %s", type(exc).__name__, exc)
            finally:
                self._close(source)
                self._set_signalk(SIGNALK_DISCONNECTED)
            if stop.is_set():
                return
            delay = BACKOFF_START_S if self.clock() - started >= STABLE_CONNECTION_S \
                else min(delay * 2, BACKOFF_MAX_S)
            if self._idle(self._jittered(delay), stop):
                return

    @staticmethod
    def _close(source):
        try:
            source.close()
        except Exception:  # closing a dead socket is best effort
            pass

    def _jittered(self, delay):
        return min(BACKOFF_MAX_S, delay * (0.8 + 0.4 * self._rng()))

    def _idle(self, seconds, stop) -> bool:
        """Wait while still ticking the Engine; True if stop was requested."""
        deadline = self.clock() + seconds
        while True:
            self._drain_ha()
            self._tick()
            remaining = deadline - self.clock()
            if remaining <= 0:
                return stop.is_set()
            if self._wait(min(self._tick_interval(), remaining), stop):
                return True

    def _tick_interval(self):
        return HA_TICK_INTERVAL_S if self._ha is not None else TICK_INTERVAL_S

    def _pump(self, source, stop):
        while not stop.is_set():
            self._drain_ha()
            self._tick()
            timeout = max(0.05, min(self._tick_interval(), self._next_tick - self.clock()))
            message = source.recv(timeout)
            if message is not None:
                self._handle_safely(message)
            self._warn_if_quiet()

    def _warn_if_quiet(self):
        if self._quiet_warned or self._last_delta_at is None:
            return
        if self.clock() - self._last_delta_at >= NO_DELTA_WARN_S:
            self._quiet_warned = True
            LOG.warning("SignalK is connected but sent no data for %d s; if Signal K security is on, check "
                        "SIGNALK_READ_TOKEN (sudo vesselstackctl signalk-token status) or DISPLAYS_SIGNALK_TOKEN",
                        NO_DELTA_WARN_S)

    def _handle_safely(self, message):
        """One bad message must not cost the SignalK connection: log it, drop it.

        Logging is rate limited (once per MESSAGE_ERROR_LOG_INTERVAL_S, with the
        number of errors suppressed in between) so a stream of bad messages
        cannot flood the journal.
        """
        try:
            self.handle_message(message)
        except Exception as exc:
            now = self.clock()
            if self._error_logged_at is None or now - self._error_logged_at >= MESSAGE_ERROR_LOG_INTERVAL_S:
                suppressed, self._errors_suppressed = self._errors_suppressed, 0
                self._error_logged_at = now
                LOG.warning("dropped an unprocessable SignalK message: %s: %s%s",
                            type(exc).__name__, exc,
                            f" ({suppressed} similar error(s) suppressed)" if suppressed else "")
            else:
                self._errors_suppressed += 1

    def handle_message(self, message):
        try:
            data = json.loads(message)
        except ValueError:
            return
        if not isinstance(data, dict):
            return
        if "updates" in data:
            self._last_delta_at = self.clock()
        if "updates" not in data and isinstance(data.get("self"), str):  # hello
            self.self_urn = data["self"]
            return
        for path, value, ts in topics.parse_delta(data, self.self_urn):
            now = self.clock()
            self._send(self.engine.update(path, value, ts, now))
            self._send(self.events.update(path, value, ts, now))
        self._publish_summary(self.clock())

    def shutdown(self):
        if self._ha is not None:
            try:
                self._ha.stop()
            except Exception as exc:  # stopping must always get as far as the offline message
                LOG.warning("stopping the Home Assistant client failed: %s", type(exc).__name__)
        if self.ha_state == HA_CONNECTED:
            self._set_ha(HA_DISCONNECTED)
        if self.signalk_state != SIGNALK_DISCONNECTED:
            self._set_signalk(SIGNALK_DISCONNECTED)
        # A clean stop must not leave a retained "ok" (or a stale "alarm"): publish the summary as if
        # every counted item had just gone stale. An item in alarm stays an alarm (lost), the rest is
        # unknown. A crash cannot do this; displays then rely on the summary going stale.
        now = self.clock()
        self._publish_summary(now, [(i, "lost" if sev in ("alarm", "lost") else "unknown") for i, sev in
                                    self.engine.summary_items() + self.events.summary_items(now)
                                    + self.has.summary_items()], force=True)
        self._persist(now, force=True)      # flush a pending removal
        self.publisher.publish(topics.BRIDGE_SERVICE_TOPIC,
                               topics.service_payload(STATUS_OFFLINE, self._summary_ts()), True, qos=1)
        self.publisher.publish(topics.BRIDGE_STATUS_TOPIC, STATUS_OFFLINE, False, qos=0)
        self.publisher.stop()


# -- real adapters ----------------------------------------------------------
def closed_text(exc) -> str:
    """"connection closed (code N)": the close code only, never the peer-controlled reason text."""
    received = getattr(exc, "rcvd", None)
    code = getattr(received, "code", None)
    return f"connection closed (code {code})" if isinstance(code, int) else "connection closed"


def open_without_redirects(connect, url, **options):
    """websockets' sync connect() that refuses HTTP redirects during the upgrade.

    websockets 17 follows up to 10 redirects, cross-origin ones included (it only forbids a TLS
    downgrade and strips Authorization/Cookie headers). Home Assistant's token travels in a message
    after the upgrade, so a redirect to another host would receive it: any 3xx is an error instead.
    """
    connecter = connect(url, legacy=False, **options)
    if not callable(getattr(connecter, "process_redirect", None)):
        raise RuntimeError("unsupported websockets version: cannot disable redirects")
    connecter.process_redirect = lambda exc: exc      # "not a redirect": the InvalidStatus is raised as is
    connection = connecter.connect()
    connection.pending_legacy_warning = False
    return connection


class WebsocketSource:
    def __init__(self, connection, closed_exc):
        self._ws = connection
        self._closed_exc = closed_exc

    def send(self, text):
        try:
            self._ws.send(text)
        except self._closed_exc as exc:
            raise SourceClosed(closed_text(exc)) from None

    def recv(self, timeout):
        try:
            return self._ws.recv(timeout=timeout)
        except TimeoutError:
            return None
        except self._closed_exc as exc:
            raise SourceClosed(closed_text(exc)) from None

    def close(self):
        self._ws.close()


def websocket_connector(base_url, token):
    from websockets.exceptions import ConnectionClosed
    from websockets.sync.client import connect

    url = topics.signalk_stream_url(base_url)
    headers = signalk_headers(token)

    def open_connection():
        connection = open_without_redirects(connect, url, additional_headers=headers or None, proxy=None,
                                            compression=None, open_timeout=10, close_timeout=3,
                                            ping_interval=20, ping_timeout=20)
        return WebsocketSource(connection, ConnectionClosed)

    return open_connection


def ha_connector(base_url):
    """() -> a websocket source for Home Assistant's /api/websocket (the token is sent as a message, not here)."""
    from websockets.exceptions import ConnectionClosed
    from websockets.sync.client import connect

    url = topics.ha_websocket_url(base_url)

    def open_connection():
        connection = open_without_redirects(connect, url, proxy=None, compression=None, open_timeout=10,
                                            close_timeout=3, ping_interval=20, ping_timeout=20,
                                            max_size=HA_MAX_MESSAGE_BYTES)
        return WebsocketSource(connection, ConnectionClosed)

    return open_connection


def make_ha_client(settings: Settings, config: dict):
    """The Home Assistant thread, or None (with one warning) when it cannot run.

    Home Assistant is an extra: whatever is wrong here, the SignalK side keeps working and the
    Home Assistant items just show "--".
    """
    if not config.get("ha"):
        return None
    if not settings.ha_token:
        LOG.warning("Home Assistant items are configured but DISPLAYS_HA_TOKEN is empty: they are disabled and "
                    "show --; create a long-lived access token (see the README) and set DISPLAYS_HA_TOKEN")
        return None
    try:
        connect = ha_connector(settings.ha_url or DEFAULT_HA_URL)
    except ValueError as exc:
        LOG.warning("Home Assistant is disabled: HOME_ASSISTANT_URL is invalid: %s", exc)
        return None
    except ImportError as exc:
        LOG.warning("Home Assistant is disabled: missing Python dependency (%s)", exc)
        return None
    runner = ha_client.HaRunner(settings.ha_token, topics.HaEngine(config).entity_ids(), ha_client.make_queue(), connect)
    return ha_client.HaThread(runner)


class MqttPublisher:
    def __init__(self, settings: Settings):
        self._settings = settings
        # Unique per start: a fixed ID would let any other authenticated client evict the bridge by reusing it.
        self.client_id = f"{CLIENT_ID}-{secrets.token_hex(4)}"
        self._client = None
        self._condition = threading.Condition()
        self._commands = deque()
        self._retained_mailbox = {}
        self._waiting = deque()
        self._retained = {}
        self._sent_retained = {}
        self._retained_generation = {}
        self._sent_generation = {}
        self._outstanding = {}
        self._mid_topics = {}
        self._connected = False
        self._stopping = False
        self._stop_deadline = None
        self._worker = None

    def start(self, on_connect):
        import paho.mqtt.client as mqtt

        s = self._settings
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=self.client_id, clean_session=True)
        client.username_pw_set(s.mqtt_username, s.mqtt_password)
        # One will per connection: the displays' non-retained, unqueued "offline". bridge/service cannot have
        # one, so after a crash it keeps "online" with an old ts (see docs/MQTT.md).
        client.will_set(topics.BRIDGE_STATUS_TOPIC, STATUS_OFFLINE, qos=0, retain=False)
        client.reconnect_delay_set(min_delay=1, max_delay=30)
        # Bound memory while the broker is down (paho's default queue is unbounded).
        client.max_queued_messages_set(MQTT_MAX_QUEUED_MESSAGES)

        def connected(_client, _userdata, _flags, reason, _properties):
            if reason.is_failure:
                LOG.error("MQTT connection refused: %s", reason)
                return
            LOG.info("MQTT connected to %s:%s", s.mqtt_host, s.mqtt_port)
            self._event("connect", on_connect)

        def disconnected(_client, _userdata, _flags, reason, _properties):
            LOG.warning("MQTT disconnected: %s", reason)
            self._event("disconnect", None)

        def published(_client, _userdata, mid, _reason, _properties):
            self._event("ack", mid)

        client.on_connect = connected
        client.on_disconnect = disconnected
        client.on_publish = published
        # The worker must see the client before loop_start can deliver a callback.
        self._client = client
        self._worker = threading.Thread(target=self._run, name="mqtt-publisher", daemon=True)
        self._worker.start()
        client.connect_async(s.mqtt_host, s.mqtt_port, keepalive=30)
        client.loop_start()

    @property
    def connected(self):
        return self._connected

    def publish(self, topic, payload, retain, qos=0):
        if retain and payload in ("", b""):
            # An empty retained payload deletes a retained message at the broker: there is no state to
            # cache or replay, and it must stay in order with the (non-retained) publishes behind it.
            with self._condition:
                if not self._stopping:
                    self._commands.append(("publish", topic, payload, True, qos))
                    self._condition.notify()
            return
        if retain and threading.current_thread() is self._worker:
            # Re-entrant publishes from on_connect already run on the owner
            # worker.  Apply them inline so a producer-thread update queued
            # earlier cannot be overtaken by this callback's stale snapshot.
            self._retained[topic] = (payload, qos)
            self._retained_generation[topic] = self._retained_generation.get(topic, 0) + 1
            self._drain_topic(topic)
            return
        with self._condition:
            if self._stopping:
                return
            if retain:
                # Cache before CONNACK; only the worker submits to Paho.  This
                # makes rapid updates coalesce without allowing an old retained
                # packet to overtake the latest value.
                first = topic not in self._retained_mailbox
                self._retained_mailbox[topic] = (payload, qos)
                if first:
                    self._commands.append(("retained", topic))
            else:
                if len(self._commands) < MQTT_MAX_QUEUED_MESSAGES:
                    self._commands.append(("publish", topic, payload, retain, qos))
            self._condition.notify()

    def _event(self, kind, value):
        with self._condition:
            self._commands.append((kind, value))
            self._condition.notify()

    def _run(self):
        while True:
            stop_drain = False
            with self._condition:
                if self._stopping and self._stop_deadline is not None and time.monotonic() >= self._stop_deadline:
                    return
                while not self._commands and not self._stopping:
                    self._condition.wait(0.25)
                if self._commands:
                    command = self._commands.popleft()
                elif self._stopping:
                    # Bridge.shutdown queues its final retained offline state
                    # immediately before stop().  Give the live MQTT loop a
                    # bounded chance to submit it and receive QoS1 acks.
                    if self._stop_deadline is None:
                        self._stop_deadline = time.monotonic() + 3
                        stop_drain = True
                    if stop_drain:
                        pass
                    elif not self._outstanding or not self._connected or time.monotonic() >= self._stop_deadline:
                        return
                    if not stop_drain:
                        self._condition.wait(min(0.1, self._stop_deadline - time.monotonic()))
                        continue
                else:
                    continue
            if stop_drain:
                # Never call into Paho while holding the ingress condition;
                # its callback can synchronously enqueue an acknowledgement.
                self._drain_retained()
                continue
            kind, *args = command
            if kind == "connect":
                self._connected = True
                for topic in tuple(self._retained):
                    if topic not in self._outstanding:
                        self._sent_retained.pop(topic, None)
                    self._sent_generation.pop(topic, None)
                if not self._stopping:
                    args[0]()
                while self._waiting:
                    self._send(*self._waiting.popleft())
                self._drain_retained()
            elif kind == "disconnect":
                self._connected = False
            elif kind == "ack":
                topic = self._mid_topics.pop(args[0], None)
                if topic is not None:
                    self._outstanding.pop(topic, None)
                    self._drain_retained()
            elif kind == "retained":
                with self._condition:
                    item = self._retained_mailbox.pop(args[0], None)
                if item is not None:
                    self._retained[args[0]] = item
                    self._retained_generation[args[0]] = self._retained_generation.get(args[0], 0) + 1
                    self._drain_topic(args[0])
            elif kind == "publish":
                if self._connected:
                    self._send(args[0], args[1], args[2], args[3])
                elif args[0] == topics.BRIDGE_STATUS_TOPIC and not args[2]:
                    pass            # liveness is never queued for later: a late "online" would be a lie
                elif len(self._waiting) < MQTT_MAX_QUEUED_MESSAGES:
                    self._waiting.append(tuple(args))

    def _drain_retained(self):
        for topic in tuple(self._retained):
            self._drain_topic(topic)

    def _drain_topic(self, topic):
        if not self._connected or topic in self._outstanding:
            return
        item = self._retained.get(topic)
        if item is not None and self._sent_generation.get(topic) != self._retained_generation.get(topic):
            self._send(topic, item[0], True, item[1])

    def _send(self, topic, payload, retain, qos):
        if not self._connected or self._client is None:
            return
        info = self._client.publish(topic, payload, qos=qos, retain=retain)
        # Paho returns an MQTTMessageInfo even when it rejected the packet.
        # QUEUE_SIZE (15) has no future acknowledgement; leave the retained
        # value dirty so a later connection/update can retry it.
        rc = getattr(info, "rc", 0)
        if rc != 0 and not (qos > 0 and rc == 4):  # SUCCESS; NO_CONN queues QoS1 only
            return
        if qos > 0:
            self._outstanding[topic] = info
            self._mid_topics[info.mid] = topic
        if retain:
            self._sent_retained[topic] = (payload, qos)
            self._sent_generation[topic] = self._retained_generation.get(topic, 0)

    def stop(self):
        client = self._client
        if client is None:
            return
        with self._condition:
            self._stopping = True
            self._stop_deadline = time.monotonic() + 3
            self._condition.notify_all()
        if self._worker is not None:
            self._worker.join(timeout=3)
        client.disconnect()
        client.loop_stop()


def main(env=None) -> int:
    env = os.environ if env is None else env
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger("websockets").setLevel(logging.WARNING)
    try:
        settings = load_settings(env)
    except SettingsError as exc:
        LOG.error("invalid bridge settings: %s", exc)
        return EXIT_CONFIG
    for handler in logging.getLogger().handlers:
        handler.addFilter(RedactingFilter(settings.secrets()))
    try:
        config = load_config(settings.config_path)
    except ValueError as exc:
        LOG.error("invalid displays configuration: %s", exc)
        return EXIT_CONFIG
    try:
        connect = websocket_connector(settings.signalk_url, settings.signalk_token)
        publisher = MqttPublisher(settings)
        import paho.mqtt.client  # noqa: F401  (fail early if missing)
    except ImportError as exc:
        LOG.error("missing Python dependency (%s); reinstall with displays/.venv/bin/pip "
                  "install -r displays/requirements.txt", exc)
        return EXIT_DEPENDENCY
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda _signum, _frame: stop.set())
    LOG.info("starting: %d instrument(s), %d notification(s), SignalK %s, MQTT %s:%s as %s",
             len(config["instruments"]), len(config.get("notifications", {})), settings.signalk_url, settings.mqtt_host,
             settings.mqtt_port, settings.mqtt_username)
    if config.get("ha"):
        LOG.info("%d Home Assistant item(s)", len(config["ha"]))
    ha = make_ha_client(settings, config)
    Bridge(config, publisher, connect, local=local_time_source(settings.timezone), ha=ha,
           state_dir=env.get(STATE_DIR_ENV)).run(stop)
    LOG.info("stopped")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
