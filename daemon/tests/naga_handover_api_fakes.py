# SPDX-License-Identifier: GPL-2.0-or-later
import json
from daemon.tests.naga_handover_fakes import FakeProviderOwner
from daemon.tests.naga_handover_fakes import make_lease
from daemon.tests.naga_handover_fakes import wired_pair
from openrazer_daemon.misc.naga_handover_api import dumps_strict
from openrazer_daemon.misc.naga_handover_broker import HandoverBroker
PEER = ":1.100"
OTHER = ":1.101"


def allow_all(sender):
    return True


def allow_peer(sender):
    return sender == PEER


def deny_all(sender):
    return False


def api_world(*, serial="SN100001", gen=7, rev=2, routes=("hyperspeed", "wired"), removals=(), published="hyperspeed", held=("LEFTALT",), auth=None):
    ledger = []
    receiver, wired, incarnation = wired_pair(serial, gen)
    kinds = {"hyperspeed": receiver, "wired": wired}
    lease = None if published is None else make_lease(kinds[published])
    provider = FakeProviderOwner(ledger, incarnation=incarnation, revision=rev, routes=tuple(kinds[k] for k in routes), removals=tuple(kinds[k] for k in removals), published=lease, claim=serial)
    broker = HandoverBroker(provider=provider, auth_fn=auth or allow_peer)
    return ledger, provider, broker, kinds, incarnation


def begin_payload(incarnation_hex, revision, target_id):
    return dumps_strict({"schema_version": 1, "incarnation": incarnation_hex, "revision": revision, "target_route_id": target_id})


def outcome_payload(ticket_hex):
    return dumps_strict({"schema_version": 1, "ticket": ticket_hex})


def complete_payload(ticket_hex, source_id):
    return dumps_strict({"schema_version": 1, "ticket": ticket_hex, "source_lease_id": source_id, "cleanup_complete": True})


def parse_reply(text):
    return json.loads(text)
