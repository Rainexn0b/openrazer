# Naga Handover API Candidate v1 (Frozen Contract Proposal)

Status: documentation-only frozen candidate API contract proposal.
Date: 2026-10-28.

This document freezes the v1 wire and lifecycle contract for two
forthcoming disjoint implementation workers: an OpenRazer producer
and a Naga consumer. There is no producer or consumer implementation
yet. Nothing here authorizes implementation beyond the contract,
and nothing here is physical readiness.

Scope for this phase:

- User-approved model is opt-in cleanup-confirmed handover only.
- Default installed dual-attachment behavior is unchanged: dual
  attachment remains a conflict with no grabs and no hardware
  mutations.
- Candidate ownership evidence reviewed: 53 handover tests pass
  with zero loop handler records; 80-test fix3 gate passes; full
  suite is 150 tests with exactly one pre-existing `effect_sync`
  error. Those receipts are ownership evidence only, not product
  acceptance.
- Source baseline is the installed OpenRazer fix3 commit
  `571c9ae3`. The handover prototype is untracked local work, not
  pushed and not installed. Unfinished dock work is excluded.
- No future hardware approval is implied by this candidate.

Related records (same directory unless noted):

- `naga-transport-handover-candidate.md`
- `naga-serial-collision-fix-2026-10-26.md`
- `naga-v3-pro-dock-8k-implementation-plan.md`

## 1. Bus Names And Construction Boundary

Experimental and separate bus identity only. No change to stable APIs.

- Server well-known name:
  `org.razer.NagaTransportHandoverCandidate1`
- Server object path:
  `/org/razer/NagaTransportHandoverCandidate1`
- Server interface (same string as the server name):
  `org.razer.NagaTransportHandoverCandidate1`
- Authorized consumer well-known name:
  `org.nagacontrol.TransportHandoverCandidate1`
- Public stable names are unchanged:
  `org.razer` and `org.nagacontrol.Service1`.

Construction and activation limits for this phase:

- No `.service` activation.
- No CLI.
- No default factory.
- No new hardware or dock support.
- No root execution.
- No native legacy owner and no real hardware adapters.
- Server explicit construction is allowed only within a private
  bus with a fake provider for this phase.
- Consumer factory requires an explicit bus address, pins the
  server unique bus owner, and owns the consumer name with
  `DO_NOT_QUEUE`. The consumer never replaces an incumbent.
- Supported devices are only `1532:00E7` (wired) and
  `1532:00E8` (HyperSpeed) in v0.1 scope. No other VID/PID is
  eligible.

## 2. Peer Authorization And Failure Fencing

Every RPC sender native bus unique identity must currently own
the authorized consumer name. Capabilities are bound to the exact
sender plus name lease plus server incarnation.

- `NameOwnerChanged` for the authorized consumer name aborts or
  fences any pending transfer.
- Sender disconnect aborts or fences any pending transfer.
- If the outcome is uncertain after peer loss, the server enters
  sticky quarantine.
- There is no publication after the peer is lost.
- No serial, device path, token, or raw cause appears in public
  errors or logs. All public failures use fixed sanitized text.

## 3. Wire Encoding And Primitive Domains

Wire payloads are JSON strings using strict closed key sets and
native Python `json` types:

- No coercion.
- No booleans accepted as integers.
- Unknown keys are rejected.
- Missing keys are rejected.
- Duplicate JSON keys are rejected.
- NaN and Infinity are rejected.
- Unknown field sets are rejected.
- Each request and reply payload is at most 64 KiB UTF-8.
- Malformed raw values fail closed with redaction.

Primitive domains:

- `schema_version` is exact native `int` `1`.
- Topology `revision` and per-route `generation` are native
  `int` in `1..2^64-1`.
- `route_id`, `lease_id`, and `ticket` are 32 lowercase hex
  characters. IDs are random opaque values minted by lookup and
  are not serial-derived.
- `incarnation` is 32 lowercase hex characters. It binds the
  server underlying provider incarnation and is not persisted.
  The native peer also binds the unique D-Bus owner.
- `serial` is trustworthy ASCII `A-Z0-9`, length `1..22`.
- `usb_ancestor` is a canonical absolute path under `/sys`
  in the same shape accepted by the prototype ancestor check,
  but lexical shape alone is not provenance. A future verified
  adapter is required to mint records from live USB ancestors
  and to revalidate around actual I/O.
- Dock transport `mouse_dock_pro` is reserved by constant only
  and is never eligible. No dock child is inspected, created,
  or grabbed.
- Priority order is fixed:
  `wired > mouse_dock_pro (reserved) > hyperspeed`.
  The coordinator selects the highest eligible verified route
  irrespective of arrival order or current owner.

## 4. Protocol v1 Types

### 4.1 Route

A Route has EXACT keys:

- `route_id`
- `transport`
- `vendor_id`
- `product_id`
- `serial`
- `generation`
- `usb_ancestor`

Rules:

- `transport` is `wired` or `hyperspeed` only.
- Wired is vendor `0x1532` product `0x00E7` only.
- HyperSpeed is vendor `0x1532` product `0x00E8` only.
- Route IDs are server-minted by lookup. The server never
  accepts a caller-supplied path, serial, or new route as a
  mutation argument.

### 4.2 Published

A Published lease has EXACT keys:

- `lease_id`
- `route_id`

A Published value is nullable. A non-null Published lease is
exactly the current owner. `None` means no owner.

### 4.3 Snapshot

A Snapshot has EXACT keys:

- `schema_version`
- `incarnation`
- `revision`
- `routes`
- `removed_routes`
- `published`
- `claim_serial`
- `quarantined`

Rules:

- `routes` and `removed_routes` are lists of `0..2` strict
  Routes.
- Route IDs are unique.
- At most one Route per transport.
- Each Route has a present USB ancestor.
- All entries are native matching-mouse entries or the whole
  Snapshot is blocked.
- `claim_serial` is nullable and holds the retained serial
  claim.
- `quarantined` is a native `bool`.
- `published` is the exact current lease object or `None`.
- The exact same Route cannot be both present and removed.
- Different registrations may reuse a USB ancestor with a
  different generation.
- `incarnation` binds the server underlying provider
  incarnation, not persisted state. The native peer also binds
  the unique D-Bus owner.

`GetSnapshot` readiness reports provider snapshot readiness. It
is not `remapping_ready`.

## 5. RPC Surface

Method signatures on
`org.razer.NagaTransportHandoverCandidate1` at
`/org/razer/NagaTransportHandoverCandidate1`:

- `GetSnapshot() -> s`
- `Begin(s request_json) -> s`
- `Complete(s request_json) -> s`
- `GetOutcome(s request_json) -> s`
- `Abort(s request_json) -> s`

Behavior:

- All methods use asynchronous callbacks with one owned
  serialized worker.
- No blocking hardware work and no worker join run on the
  GUI or D-Bus event loop.
- `Complete`, `GetOutcome`, and `Abort` each reply with an
  Outcome object.
- Exactly 16 completed outcomes are cached at most.
- Exactly 16 pending RPC replies at most.
- Exactly 1 pending transition at a time.
- No task per input event.
- The token registry is bounded to active and latest records plus
  the pending transition plus the 16-outcome cache. Retired IDs
  grant no hardware admission.
- An unknown, evicted, or stale token is an error and never a
  new mutation.

New candidate errors use the prefix:

- `org.razer.NagaTransportHandoverCandidate1.Error`

with suffixes:

- `Unauthorized`
- `InvalidRequest`
- `Busy`
- `Stale`
- `Quarantined`
- `Unavailable`

All error text is fixed sanitized text only.

## 6. Begin

### 6.1 Begin Request

A Begin request has EXACT keys:

- `schema_version`
- `incarnation`
- `revision`
- `target_route_id`

Rules:

- `target_route_id` must be the highest eligible verified
  route from the current Snapshot.
- Strict current-lease, revision, and epoch match is required.
- The source claim is retained.
- One pending transition is allowed. A second request while a
  transition is pending is rejected busy.
- The server never appends a caller-requested route into
  provider inventory.

### 6.2 Begin Reply

A Begin reply has EXACT keys:

- `schema_version`
- `ticket`
- `incarnation`
- `revision`
- `source_lease_id`
- `target_route_id`
- `phase`

Rules:

- `phase` is EXACT `awaiting_cleanup`.
- `source_lease_id` is null when there is no owner.
- The reply is sent only after the producer has fenced and
  the remote cleanup gate is awaiting ACK.
- No provider retire or activate happens before ACK.
- The client fences its own hardware and remapping admission
  BEFORE `Begin` and owns one cached cleanup stop task that
  releases outputs and grabs and waits for all old operations.
- The ACK is not a user assertion or arbitrary data. The
  trusted consumer obtains it only from the injected cleanup
  owner for the exact ticket and source lease.

### 6.3 No-Op Target

- If the consumer sees a non-quarantined Snapshot whose
  Published `route_id` equals the highest ready target with a
  resolved Route, the consumer takes a local read-only no-op:
  no `Begin`, no admission fence, and no cleanup.
- A server `Begin` for an already-current highest target is
  rejected with `InvalidRequest` and fixed text
  `No handover required.`.
- The server must not start the core fast path and then wait
  forever for a remote ACK on a no-op target.

### 6.4 Unresolved Published Route

- A Published `route_id` may be unresolved in the ready and
  removed lists during unknown physical state.
- Do NOT manufacture Route evidence to fill an unresolved
  Published `route_id`.
- The consumer and `Begin` must BLOCK handover when the
  published ID cannot resolve to a verified present record or
  a confirmed removed record.
- The Snapshot may still report the opaque old published ID as
  bookkeeping. Absence from the eligible list is not fallback.
- An unknown higher route is blocked.
- If a schema encoder prefers `Unavailable` for this state,
  both consumer and producer accept only a fail-closed result
  with no invented Route.

## 7. Complete

A Complete request has EXACT keys:

- `schema_version`
- `ticket`
- `source_lease_id`
- `cleanup_complete`

Rules:

- `cleanup_complete` is EXACT `bool` `True`.
- The source lease must exactly match the `Begin` source.
- The token must exactly match the native peer and name lease.
- A valid Complete sets the producer remote cleanup ACK for
  the internal model and waits for the owned operation result.
- Duplicate Complete with the same peer, token, and ACK joins
  or replays the cached outcome with no repeated hardware work.
- A different or mismatched ACK is rejected with fixed
  `Stale` or `InvalidRequest` text.
- The consumer NEVER blindly retries Complete after a timeout.
  It queries read-only state with `GetOutcome` instead.

## 8. Outcome And Abort

An Outcome request has EXACT keys:

- `schema_version`
- `ticket`

An Abort request has the SAME keys.

An Outcome reply has EXACT keys:

- `schema_version`
- `ticket`
- `status`
- `incarnation`
- `revision`
- `source_lease_id`
- `target_route_id`
- `lease_id`
- `remapping_ready`
- `error_code`

Rules:

- `status` is one of:
  `awaiting_cleanup`, `in_progress`, `owned`, `quarantined`,
  `stale`, `aborted`.
- `lease_id` is non-null if and only if `status` is `owned`.
  It is required then and null otherwise.
- ID fields are non-nullable except the explicit nullable set:
  Begin reply, Complete request, and Outcome `source_lease_id`,
  and Outcome `lease_id`. Snapshot `published` and `claim_serial`
  are also nullable; the fields of a non-null Published are not.
- `remapping_ready` is EXACT `False`. Ownership-ready is not
  remapping-ready.
- `error_code` has an EXACT mapping:
  `awaiting_cleanup` maps to null, `in_progress` maps to null,
  `owned` maps to null, `quarantined` maps to
  `quarantined`, `stale` maps to `stale`, and `aborted`
  maps to `aborted`. All JSON error response codes use this
  fixed mapping with no raw message.
- `Complete`, `GetOutcome`, and `Abort` reply with Outcome.
- `Complete` waits for completion unless the outer call timed
  out.
- `GetOutcome` is cached bookkeeping only. It performs no
  client or hardware probing.
- `Abort` is query-free. It fences and retires the ticket and
  unblocks the remote-cleanup wait as failure, not success.
  It performs no activation and retains the claim and
  quarantine as needed.
- `Abort` and peer loss only prevent FUTURE publication. A
  transfer that already linearized to completed `owned` before
  the abort or peer event cannot be undone.
- `Abort` on a completed cached Outcome returns the cached
  Outcome idempotently, with no physical rollback and no new
  writes.
- Owned Outcomes are historical results for the bound ticket
  and revision, NOT current readiness. A fresh Snapshot with
  the exact published lease and identity plus the future
  mode, proxy, held-key, and grab gates is required before
  resuming input.
- In-progress work that was already dispatched may complete
  its I/O while its ticket is retired, but it must not publish
  after the peer lease check is invalid or stale. There is no
  automatic fallback and no retry.

## 9. Control Order

The frozen order is:

```text
local Naga admission fence
-> Begin validates native peer and Snapshot and producer fences
-> Begin awaiting_cleanup reply
-> owned local cleanup releases held outputs, stops grabs,
   and drains old work
-> exact ACK Complete
-> provider drain and query-free retire/unpublish (retain claim)
-> target reverify
-> single provisional activate
-> final peer, epoch, and topology check
-> publish
-> cached ownership-only Outcome
```

Additional lifecycle rules:

- Mode, proxy, held-key, and grab verification are not covered
  here. They must happen LATER before any new input session.
- Never use normal legacy `RazerDevice.close` or destructors
  on handover.
- Cancellation, timeout, or disconnect never abandons local
  cleanup. The server aborts the ticket with no publication.
- Native I/O already in flight cannot be recalled. The server
  quarantines and fences the held state. There is no activation
  retry and no automatic fallback.
- Client ports and adapters stay isolated. No real cleanup
  owner is wired in this phase.

## 10. Tests And Gates Planned

Planned fake-only gates before any activation:

- Strict schema and native-parser fakes.
- Peer-unauthorized calls produce no production effects.
- Wrong-owner, stale, and capability-replay tokens are rejected.
- Complete idempotence with no repeated hardware work.
- Bounded busy and bounded cache behavior.
- Cleanup barrier before any provider activation.
- Disconnect before ACK and during provisional handling.
- Malformed raw-value redaction.
- Native clients on a private bus talk to the actual producer
  exporter with FAKES only.
- `GetSnapshot` readiness is provider readiness, not
  remapping readiness.
- Stable APIs unchanged.
- Only `00E7` and `00E8` identifiers.
- Naga Qt, domain, and ports constraints hold.
- Every Python file stays at or below 400 physical lines.

## 11. What This Contract Does Not Prove

This candidate contract proposal is accepted for implementation
planning. It is not physical readiness.

- It proves no hardware atomicity.
- It authorizes no evdev grabs, uinput work, filesystem
  inspection, D-Bus publication outside the private-bus fake
  scope, or mode writes.
- Later gates must still verify driver mode, fresh physical
  identity, proxy readiness, no held keys, grab races, daemon
  lifecycle integration, and an attended
  one-transport-at-a-time hardware gate.
- No future hardware approval is implied.

## 12. Planned Ownership Map

Broad file families only, not permissions and not paths on any
particular machine:

- OpenRazer producer side, planned new files:
  `naga_handover_api_producer*`, `naga_handover_api_server*`,
  and supporting `transport_handover_*` provider modules under
  the existing daemon misc and hardware owners.
- Naga consumer side, planned new files:
  `naga_handover_api_consumer*`, `naga_handover_api_client*`,
  and supporting `transport_handover_*` port and adapter
  modules under the existing service, ports, and adapter
  owners. Qt stays outside domain, service, and hardware
  adapter modules.
- Existing stable contracts
  (`org.razer`, `org.nagacontrol.Service1`) keep their current
  owners and behavior.
- This candidate document lives alongside
  `naga-transport-handover-candidate.md` in the OpenRazer docs
  owner and changes no product file.
