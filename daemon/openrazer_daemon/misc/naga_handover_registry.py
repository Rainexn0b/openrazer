# SPDX-License-Identifier: GPL-2.0-or-later
import collections
import threading
from openrazer_daemon.misc.naga_handover_api import MAX_OUTCOMES, SCHEMA_VERSION, error_code_for, mint_hex32


class TokenRegistry:
    def __init__(self):
        self._lock = threading.Lock()
        self._route_to_id = {}
        self._id_to_route = {}
        self._lease_to_id = {}
        self._id_to_lease = {}
        self._outcomes = collections.OrderedDict()
        self._ticket_meta = {}
        self._incarnation_obj = None
        self._incarnation_hex = mint_hex32()
        self._consumer_owner = None
        self._consumer_generation = 0
        self._peer_valid = False
        self._quarantined = False
        self._active_peer = None
        self._active_generation = None
        self._active_ticket = None
        self._active_incarnation = None
        self._active_target = None
        self._active_source = None
        self._active_target_obj = None
        self._active_old_lease = None
        self._active_incarnation_obj = None

    def set_incarnation_obj(self, obj):
        with self._lock:
            self._incarnation_obj = obj

    def get_incarnation_obj(self):
        with self._lock:
            return self._incarnation_obj

    def get_incarnation_hex(self):
        with self._lock:
            return self._incarnation_hex

    def set_owner(self, owner):
        with self._lock:
            self._consumer_owner = owner

    def get_owner(self):
        with self._lock:
            return self._consumer_owner

    def get_generation(self):
        with self._lock:
            return self._consumer_generation

    def set_peer(self, sender, valid):
        with self._lock:
            self._peer_valid = bool(valid)

    def is_peer_valid(self):
        with self._lock:
            return bool(self._peer_valid)

    def set_quarantined(self):
        with self._lock:
            self._quarantined = True

    def is_quarantined(self):
        with self._lock:
            return bool(self._quarantined)

    def set_active_cap(self, *, peer, generation, ticket, incarnation_hex, incarnation_obj, target_id, source_id, target_obj=None, old_lease=None):
        with self._lock:
            self._active_peer = peer
            self._active_generation = generation
            self._active_ticket = ticket
            self._active_incarnation = incarnation_hex
            self._active_target = target_id
            self._active_source = source_id
            self._active_target_obj = target_obj
            self._active_old_lease = old_lease
            self._active_incarnation_obj = incarnation_obj
            self._peer_valid = True

    def clear_active_cap(self):
        with self._lock:
            self._active_peer = None
            self._active_generation = None
            self._active_ticket = None
            self._active_incarnation = None
            self._active_target = None
            self._active_source = None
            self._active_target_obj = None
            self._active_old_lease = None
            self._active_incarnation_obj = None
            self._peer_valid = False

    def get_active_cap(self):
        with self._lock:
            if self._active_ticket is None:
                return None
            return {"peer": self._active_peer, "generation": self._active_generation, "ticket": self._active_ticket, "incarnation": self._active_incarnation, "target_id": self._active_target, "source_id": self._active_source, "owner": self._consumer_owner, "gen": self._consumer_generation, "obj": self._incarnation_obj, "hex": self._incarnation_hex, "quarantined": self._quarantined, "target_obj": self._active_target_obj, "old_lease": self._active_old_lease, "inc_obj": self._active_incarnation_obj}

    def route_id(self, route):
        key = (route.transport, route.serial, route.generation, route.usb_ancestor)
        found = self._route_to_id.get(key)
        if found is not None:
            return found
        fresh = mint_hex32()
        while fresh in self._id_to_route:
            fresh = mint_hex32()
        self._route_to_id[key] = fresh
        self._id_to_route[fresh] = route
        return fresh

    def lease_id(self, lease):
        if lease is None:
            return None
        ident = id(lease)
        found = self._lease_to_id.get(ident)
        if found is not None:
            return found
        fresh = mint_hex32()
        while fresh in self._id_to_lease:
            fresh = mint_hex32()
        self._lease_to_id[ident] = fresh
        self._id_to_lease[fresh] = lease
        return fresh

    def store_meta(self, ticket_hex, meta):
        self._ticket_meta[ticket_hex] = meta

    def fetch_meta(self, ticket_hex):
        return self._ticket_meta.get(ticket_hex)

    def drop_meta(self, ticket_hex):
        self._ticket_meta.pop(ticket_hex, None)

    def cache_outcome(self, ticket_hex, outcome, meta):
        self._outcomes[ticket_hex] = (outcome, dict(meta))
        self._ticket_meta[ticket_hex] = dict(meta)
        while len(self._outcomes) > MAX_OUTCOMES:
            old, _ = self._outcomes.popitem(last=False)
            self._ticket_meta.pop(old, None)

    def fetch_outcome(self, ticket_hex):
        entry = self._outcomes.get(ticket_hex)
        if entry is None:
            return None, None
        return entry[0], entry[1]

    def outcome_count(self):
        return len(self._outcomes)

    def prune_unified(self, active_route_hexes, active_lease_hexes):
        keep_routes = set(active_route_hexes)
        for ticket, (outcome, meta) in list(self._outcomes.items()):
            if meta.get("target_id"):
                keep_routes.add(meta["target_id"])
        for hex_id in list(self._id_to_route.keys()):
            if hex_id not in keep_routes:
                route = self._id_to_route.pop(hex_id, None)
                if route is not None:
                    key = (route.transport, route.serial, route.generation, route.usb_ancestor)
                    if self._route_to_id.get(key) == hex_id:
                        self._route_to_id.pop(key, None)
        keep_leases = set(active_lease_hexes)
        for ticket, (outcome, meta) in list(self._outcomes.items()):
            if meta.get("source_id"):
                keep_leases.add(meta["source_id"])
            if meta.get("lease_id"):
                keep_leases.add(meta["lease_id"])
        for hex_id in list(self._id_to_lease.keys()):
            if hex_id not in keep_leases:
                lease = self._id_to_lease.pop(hex_id, None)
                if lease is not None:
                    for k, v in list(self._lease_to_id.items()):
                        if v == hex_id:
                            self._lease_to_id.pop(k, None)
                            break

    def make_outcome(self, *, ticket, status, incarnation_hex, revision, source_id, target_id, lease_id):
        return {"schema_version": SCHEMA_VERSION, "ticket": ticket, "status": status, "incarnation": incarnation_hex, "revision": revision, "source_lease_id": source_id, "target_route_id": target_id, "lease_id": lease_id, "remapping_ready": False, "error_code": error_code_for(status)}

    def snapshot_wire(self, guarded, candidate, remote):
        from openrazer_daemon.misc.naga_handover_ports import HandoverQuarantined
        snap = guarded.verified_snapshot()
        with self._lock:
            if snap.incarnation is not self._incarnation_obj:
                self._incarnation_obj = snap.incarnation
                from openrazer_daemon.misc.naga_handover_api import mint_hex32 as _mint
                self._incarnation_hex = _mint()
                changed = True
            else:
                changed = False
            cur_hex = self._incarnation_hex
        if changed:
            cap = self.get_active_cap()
            if cap is not None:
                try:
                    candidate.invalidate()
                except Exception:
                    pass
                try:
                    remote.fail_gate(HandoverQuarantined("handover quarantined"))
                except Exception:
                    pass
                self.set_quarantined()
        routes = [{"route_id": self.route_id(r), "transport": r.transport, "vendor_id": r.vid, "product_id": r.pid, "serial": r.serial, "generation": r.generation, "usb_ancestor": r.usb_ancestor} for r in snap.routes]
        removed = [{"route_id": self.route_id(r), "transport": r.transport, "vendor_id": r.vid, "product_id": r.pid, "serial": r.serial, "generation": r.generation, "usb_ancestor": r.usb_ancestor} for r in snap.removals]
        published = None
        pub_route_hex = None
        pub_lease_hex = None
        if snap.published is not None:
            pub_lease_hex = self.lease_id(snap.published)
            pub_route_hex = self.route_id(snap.published.route)
            published = {"lease_id": pub_lease_hex, "route_id": pub_route_hex}
        quarantined = bool(snap.quarantined or candidate.quarantined or self.is_quarantined())
        wire = {"schema_version": SCHEMA_VERSION, "incarnation": cur_hex, "revision": snap.revision, "routes": routes, "removed_routes": removed, "published": published, "claim_serial": snap.claim, "quarantined": quarantined}
        active_routes = [r["route_id"] for r in routes + removed]
        if pub_route_hex:
            active_routes.append(pub_route_hex)
        active_leases = []
        if pub_lease_hex:
            active_leases.append(pub_lease_hex)
        cap2 = self.get_active_cap()
        if cap2 is not None:
            if cap2.get("target_id"):
                active_routes.append(cap2["target_id"])
            if cap2.get("source_id"):
                active_leases.append(cap2["source_id"])
        self.prune_unified(active_routes, active_leases)
        return wire, snap

    def validate_complete(self, sender, ticket_hex, source_id):
        from openrazer_daemon.misc.naga_handover_api import ApiError
        meta = self._ticket_meta.get(ticket_hex)
        entry = self._outcomes.get(ticket_hex)
        if meta is None or entry is None:
            raise ApiError("Stale")
        if sender != meta.get("peer"):
            raise ApiError("Stale")
        with self._lock:
            current_gen = self._consumer_generation
            current_hex = self._incarnation_hex
        if meta.get("generation") != current_gen:
            raise ApiError("Stale")
        if meta.get("incarnation") != current_hex:
            raise ApiError("Stale")
        if source_id != meta.get("source_id"):
            raise ApiError("Stale")
        return entry[0]

    def validate_query(self, sender, ticket_hex):
        from openrazer_daemon.misc.naga_handover_api import ApiError
        meta = self._ticket_meta.get(ticket_hex)
        entry = self._outcomes.get(ticket_hex)
        if meta is None or entry is None:
            raise ApiError("Stale")
        if sender != meta.get("peer"):
            raise ApiError("Stale")
        with self._lock:
            current_gen = self._consumer_generation
            current_hex = self._incarnation_hex
        if meta.get("generation") != current_gen:
            raise ApiError("Stale")
        if meta.get("incarnation") != current_hex:
            raise ApiError("Stale")
        return entry[0]
