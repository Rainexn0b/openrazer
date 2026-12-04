# SPDX-License-Identifier: GPL-2.0-or-later
"""Strict wire codec for the frozen handover API candidate.

Fake-provider only. No hardware, no filesystem, no D-Bus here.
All payloads are JSON strings with closed key sets and native types.
"""
import json
import re
import secrets

SERVER_NAME = "org.razer.NagaTransportHandoverCandidate1"
OBJECT_PATH = "/org/razer/NagaTransportHandoverCandidate1"
INTERFACE = "org.razer.NagaTransportHandoverCandidate1"
CONSUMER_NAME = "org.nagacontrol.TransportHandoverCandidate1"
ERROR_PREFIX = "org.razer.NagaTransportHandoverCandidate1.Error"
MAX_PAYLOAD = 64 * 1024
SCHEMA_VERSION = 1
MAX_ROUTES = 2
MAX_PENDING = 16
MAX_OUTCOMES = 16

_HEX32 = re.compile(r"[0-9a-f]{32}")

FIXED_TEXT = {
    "Unauthorized": "Unauthorized.",
    "InvalidRequest": "Invalid request.",
    "Busy": "Handover busy.",
    "Stale": "Stale handover.",
    "Quarantined": "Handover quarantined.",
    "Unavailable": "Service unavailable.",
}
NOOP_TEXT = "No handover required."

ROUTE_KEYS = frozenset(("route_id", "transport", "vendor_id",
                        "product_id", "serial", "generation", "usb_ancestor"))
PUBLISHED_KEYS = frozenset(("lease_id", "route_id"))
SNAPSHOT_KEYS = frozenset(("schema_version", "incarnation", "revision",
                           "routes", "removed_routes", "published",
                           "claim_serial", "quarantined"))
BEGIN_REQ_KEYS = frozenset(("schema_version", "incarnation",
                            "revision", "target_route_id"))
BEGIN_REPLY_KEYS = frozenset(("schema_version", "ticket", "incarnation",
                              "revision", "source_lease_id",
                              "target_route_id", "phase"))
COMPLETE_REQ_KEYS = frozenset(("schema_version", "ticket",
                               "source_lease_id", "cleanup_complete"))
OUTCOME_REQ_KEYS = frozenset(("schema_version", "ticket"))
OUTCOME_REPLY_KEYS = frozenset(("schema_version", "ticket", "status",
                                "incarnation", "revision", "source_lease_id",
                                "target_route_id", "lease_id",
                                "remapping_ready", "error_code"))
STATUSES = frozenset(("awaiting_cleanup", "in_progress", "owned",
                      "quarantined", "stale", "aborted"))
ERROR_CODE_MAP = {"awaiting_cleanup": None, "in_progress": None,
                  "owned": None, "quarantined": "quarantined",
                  "stale": "stale", "aborted": "aborted"}


class ApiError(Exception):
    """Fixed sanitized failure; never carries serials or tokens."""

    def __init__(self, suffix, text=None):
        if suffix not in FIXED_TEXT and suffix != "InvalidRequestNoop":
            raise ValueError("bad suffix")
        self.suffix = suffix
        if text is None:
            text = NOOP_TEXT if suffix == "InvalidRequestNoop" else FIXED_TEXT[suffix]
        super().__init__(text)
        self.text = text

    @property
    def dbus_name(self):
        """Return the fully qualified D-Bus error name."""
        base = "InvalidRequest" if self.suffix == "InvalidRequestNoop" else self.suffix
        return ERROR_PREFIX + "." + base


def mint_hex32():
    """Return a fresh opaque 32 lowercase hex token."""
    return secrets.token_hex(16)


def is_hex32(value):
    """Return True for exact 32 lowercase hex."""
    return type(value) is str and _HEX32.fullmatch(value) is not None


def _is_native_int(value):
    return type(value) is int


def _valid_revision(value):
    return _is_native_int(value) and 1 <= value < (1 << 64)


def _valid_serial(value):
    if type(value) is not str or not 1 <= len(value) <= 22:
        return False
    try:
        from openrazer_daemon.misc.serial_identity import is_trustworthy_naga_serial
        return bool(is_trustworthy_naga_serial(value))
    except Exception:
        return False


def _valid_ancestor(value):
    if type(value) is not str:
        return False
    if len(value) < 13 or len(value) > 256:
        return False
    if "\x00" in value or "\n" in value or " " in value or "\t" in value:
        return False
    if "//" in value or value.endswith("/"):
        return False
    if "/./" in value or "/../" in value:
        return False
    if not value.startswith("/sys/devices/"):
        return False
    lowered = value.lower()
    if "virtual" in lowered or "/input" in lowered or "event" in lowered:
        return False
    if "by-id" in lowered or "by-path" in lowered:
        return False
    final = lowered.rsplit("/", 1)[-1]
    if "virtual" in final or "input" in final or "event" in final:
        return False
    if "-" not in final:
        return False
    if not any(p.startswith("usb") for p in lowered.split("/")):
        return False
    return True


def _no_dupes(pairs):
    out = {}
    for key, val in pairs:
        if key in out:
            raise ApiError("InvalidRequest")
        out[key] = val
    return out


def _reject_constant(token):
    raise ApiError("InvalidRequest")


def loads_strict(payload):
    """Parse a JSON string with strict duplicate and NaN guards."""
    if type(payload) is not str:
        raise ApiError("InvalidRequest")
    if len(payload.encode("utf-8")) > MAX_PAYLOAD:
        raise ApiError("InvalidRequest")
    try:
        return json.loads(payload, object_pairs_hook=_no_dupes,
                          parse_constant=_reject_constant)
    except ApiError:
        raise
    except Exception:
        raise ApiError("InvalidRequest") from None


def dumps_strict(obj):
    """Dump canonical JSON and enforce the 64 KiB cap."""
    text = json.dumps(obj, separators=(",", ":"), sort_keys=True)
    if len(text.encode("utf-8")) > MAX_PAYLOAD:
        raise ApiError("InvalidRequest")
    return text


def _need_keys(obj, keys):
    if type(obj) is not dict or set(obj.keys()) != set(keys):
        raise ApiError("InvalidRequest")


def _need_schema(obj):
    if not _is_native_int(obj.get("schema_version")) or obj["schema_version"] != 1:
        raise ApiError("InvalidRequest")


def check_route(obj):
    """Validate a strict wire Route."""
    _need_keys(obj, ROUTE_KEYS)
    if obj["transport"] not in ("wired", "hyperspeed"):
        raise ApiError("InvalidRequest")
    if not is_hex32(obj["route_id"]):
        raise ApiError("InvalidRequest")
    if not _is_native_int(obj["vendor_id"]) or obj["vendor_id"] != 0x1532:
        raise ApiError("InvalidRequest")
    want = 0x00E7 if obj["transport"] == "wired" else 0x00E8
    if not _is_native_int(obj["product_id"]) or obj["product_id"] != want:
        raise ApiError("InvalidRequest")
    if not _valid_serial(obj["serial"]):
        raise ApiError("InvalidRequest")
    if not _valid_revision(obj["generation"]):
        raise ApiError("InvalidRequest")
    if not _valid_ancestor(obj["usb_ancestor"]):
        raise ApiError("InvalidRequest")


def check_published(obj):
    """Validate a nullable Published lease."""
    if obj is None:
        return
    _need_keys(obj, PUBLISHED_KEYS)
    if not is_hex32(obj["lease_id"]) or not is_hex32(obj["route_id"]):
        raise ApiError("InvalidRequest")


def check_snapshot(obj):
    """Validate a strict Snapshot."""
    _need_keys(obj, SNAPSHOT_KEYS)
    _need_schema(obj)
    if not is_hex32(obj["incarnation"]):
        raise ApiError("InvalidRequest")
    if not _valid_revision(obj["revision"]):
        raise ApiError("InvalidRequest")
    if type(obj["routes"]) is not list or type(obj["removed_routes"]) is not list:
        raise ApiError("InvalidRequest")
    if len(obj["routes"]) > 2 or len(obj["removed_routes"]) > 2:
        raise ApiError("InvalidRequest")
    for item in obj["routes"] + obj["removed_routes"]:
        check_route(item)
    ids = [r["route_id"] for r in obj["routes"] + obj["removed_routes"]]
    if len(set(ids)) != len(ids):
        raise ApiError("InvalidRequest")
    for lst in (obj["routes"], obj["removed_routes"]):
        if len({r["transport"] for r in lst}) != len(lst):
            raise ApiError("InvalidRequest")
    if set(ids) and len({r["serial"] for r in obj["routes"] + obj["removed_routes"]}) != 1:
        raise ApiError("InvalidRequest")
    present = {r["route_id"] for r in obj["routes"]}
    removed = {r["route_id"] for r in obj["removed_routes"]}
    if present & removed:
        raise ApiError("InvalidRequest")
    check_published(obj["published"])
    if obj["claim_serial"] is not None and not _valid_serial(obj["claim_serial"]):
        raise ApiError("InvalidRequest")
    if type(obj["quarantined"]) is not bool:
        raise ApiError("InvalidRequest")


def decode_begin_request(payload):
    """Validate a Begin request."""
    obj = loads_strict(payload)
    _need_keys(obj, BEGIN_REQ_KEYS)
    _need_schema(obj)
    if not is_hex32(obj["incarnation"]) or not is_hex32(obj["target_route_id"]):
        raise ApiError("InvalidRequest")
    if not _valid_revision(obj["revision"]):
        raise ApiError("InvalidRequest")
    return obj


def decode_complete_request(payload):
    """Validate a Complete request."""
    obj = loads_strict(payload)
    _need_keys(obj, COMPLETE_REQ_KEYS)
    _need_schema(obj)
    if not is_hex32(obj["ticket"]):
        raise ApiError("InvalidRequest")
    if obj["source_lease_id"] is not None and not is_hex32(obj["source_lease_id"]):
        raise ApiError("InvalidRequest")
    if type(obj["cleanup_complete"]) is not bool or obj["cleanup_complete"] is not True:
        raise ApiError("InvalidRequest")
    return obj


def decode_outcome_request(payload):
    """Validate an Outcome or Abort request."""
    obj = loads_strict(payload)
    _need_keys(obj, OUTCOME_REQ_KEYS)
    _need_schema(obj)
    if not is_hex32(obj["ticket"]):
        raise ApiError("InvalidRequest")
    return obj


def check_begin_reply(obj):
    """Validate a Begin reply."""
    _need_keys(obj, BEGIN_REPLY_KEYS)
    _need_schema(obj)
    if not is_hex32(obj["ticket"]) or not is_hex32(obj["incarnation"]):
        raise ApiError("InvalidRequest")
    if not is_hex32(obj["target_route_id"]):
        raise ApiError("InvalidRequest")
    if not _valid_revision(obj["revision"]):
        raise ApiError("InvalidRequest")
    if obj["source_lease_id"] is not None and not is_hex32(obj["source_lease_id"]):
        raise ApiError("InvalidRequest")
    if obj["phase"] != "awaiting_cleanup":
        raise ApiError("InvalidRequest")


def check_outcome_reply(obj):
    """Validate an Outcome reply."""
    _need_keys(obj, OUTCOME_REPLY_KEYS)
    _need_schema(obj)
    if not is_hex32(obj["ticket"]) or not is_hex32(obj["incarnation"]):
        raise ApiError("InvalidRequest")
    if not _valid_revision(obj["revision"]):
        raise ApiError("InvalidRequest")
    if obj["status"] not in STATUSES:
        raise ApiError("InvalidRequest")
    if obj["source_lease_id"] is not None and not is_hex32(obj["source_lease_id"]):
        raise ApiError("InvalidRequest")
    if not is_hex32(obj["target_route_id"]):
        raise ApiError("InvalidRequest")
    if obj["status"] == "owned":
        if not is_hex32(obj["lease_id"]):
            raise ApiError("InvalidRequest")
    elif obj["lease_id"] is not None:
        raise ApiError("InvalidRequest")
    if type(obj["remapping_ready"]) is not bool or obj["remapping_ready"] is not False:
        raise ApiError("InvalidRequest")
    if obj["error_code"] != ERROR_CODE_MAP[obj["status"]]:
        raise ApiError("InvalidRequest")


def error_code_for(status):
    """Return the fixed error_code for a status."""
    return ERROR_CODE_MAP[status]
