# Initial Pairing Native API (Source-Only Candidate)

2026-11-02. Software/fake acceptance only. Do not activate this candidate against
hardware without separately approved attended validation. This is not an installed
daemon default, generic pairing interface, package, release or Naga GUI feature.

## Composition And Ownership

`misc.local_pairing_process.LocalPairingProcess` accepts explicit
`LocalPairingOptions(address, config_path, access_group, candidate=True,
pairing=True)`. Allocation performs no discovery or bus I/O. The existing owned
process primitive preflights an unprivileged/non-setid user, matching explicit Unix
session-bus address, explicit configuration path and existing primary device-access
group, then acquires `org.razer` without replacement or queueing **before** device
initialization. Configuration uses the existing private/owned regular-file reader
and must disable legacy startup policy. There is no requested-settings file.

The embedding never constructs the ordinary settings/legacy daemon. Its monitor
queues USB/HID changes before initial inventory. Exactly one physical Dock Pro
`1532:00a4` must have initialized, driver-bound control and notification HID nodes
under the same USB ancestor. Control is interface zero, protocol mouse; notification
is interface one, one interrupt-IN `82` endpoint. Direct Naga `00e7`/`00e8` USB
presence, multiple docks, unknown inventory or sibling/path ambiguity blocks work.
The USB/control/notification directory identities are pinned and rechecked around
explicit operations. Any physical USB/HID change retires the entire cohort. There
is no automatic reconnect, rescan, pair, child publication, settings restore, mode
policy, effect worker, input reader or remapper.
Before serial queries or publication, all four fixed pairing sysfs primitives must
exist as regular nonsymlink nodes on the pinned control interface. Missing kernel
API is not advertised as a pairing capability. This check reads metadata only.

The source process owner must retain the process on all failures, request stop,
and join query-free cleanup before releasing publication. This embedding has no
installed launcher or auto-activation file. The existing settings-only launcher
and accepted side-by-side cohort are not changed.

### Foreground Source Runner

`openrazer_daemon.local_pairing_runner` is a separate module entry point, not an
ordinary daemon option. It requires `--candidate`, `--pairing`, `--address`,
`--config` and `--access-group`; there is no requested-intent argument, session-bus
fallback or abbreviated flag. The supplied address must be one Unix endpoint and
match `DBUS_SESSION_BUS_ADDRESS`. Use only a separately approved same-user,
activation-free private broker. The runner does not create that broker, prove
exclusive physical access across buses, stop other daemons, or load a driver.

The foreground runner claims SIGINT/SIGTERM/SIGHUP and pumps GLib from the main
thread. Signal handlers latch stop intent; the GLib pulse delivers it outside the
signal handler. On readiness the runner prints the unique owner and dock serial
from the current registration to the operator's terminal only; redirected output
is rejected before startup. Do not record that terminal output in shared logs.
There is no additional device query for the handoff. Producer initialization
itself can read the physical dock serial and requires separate approval. Naga's
source-only frontend connects to the supplied owner/serial and never stops it.

The runner does not call `join()` on a still-running worker. After a successful
join it restores the signal leases and stops its loop; startup failure with
clean teardown is nonzero. Pending teardown keeps GLib and the leases active.
Failed or ambiguous teardown retains ownership in quarantine and does not
report clean exit. Repeated signals do not retry cleanup or abort firmware.
No live activation is authorized by the source runner or its fake-bus results.

## Exported Methods

Root `/org/razer` exports asynchronous `razer.devices.getDevices() -> as`, containing
only the physical dock serial. It does not publish a paired mouse child.

The physical `/org/razer/device/<dock-serial>` object exports passive metadata
`razer.device.misc.getSerial() -> s` and `getVidPid() -> ai`. It deliberately does
not inherit lighting, mode, legacy mouse or settings APIs.

Interface `razer.device.dock.pairing`:

```text
getPairingCapabilities()                               -> a{sv}
getPairingState()                                      -> a{sv}
refreshPairing(t generation, t operation)               -> a{sv}
scanNearby(t generation, t operation, b interruption)   -> a{sv}
pairNearby(t generation, t operation, q pid, b isolated)-> a{sv}
reconcilePairing(t generation, t operation)             -> a{sv}
cancelPairing(t generation, t operation)                -> a{sv}
```

All exported methods use native asynchronous callbacks. Cached metadata/state does
no filesystem/RF work on GLib. Refresh reads only cached kernel status on the owned
worker; it never scans or verifies a mouse. Scan and pair each dispatch once and
require literal acknowledgements; only one `00e8` candidate is selectable. Model
PIDs do not identify unique physical mice. Isolation acknowledgement is an operator
condition, not proof that only one nearby mouse exists.

Capabilities have exactly these fields: `schema_version=u:1`, `initial_only=b:true`,
`candidate_pid=q:00e8`, `requires_isolation=b:true`, `scan_interruption_ack=b:true`,
`cancel_is_local=b:true`. Version strings alone never enable pairing.

## State, Tokens And Uncertainty

Each state has exactly:

| Field | Signature | Authority |
| --- | --- | --- |
| `schema_version` | `u` | Exactly 1 |
| `parent_serial` | `s` | Exact physical dock registration |
| `generation` | `t` | Positive daemon registration, bound to its unique bus owner |
| `operation` | `t` | Monotonic admitted operation counter, initially zero |
| `phase` | `s` | See below |
| `busy` | `b` | Retained backend admission including Future callbacks |
| `candidates` | `aq` | Bounded model PIDs, only in `results`; duplicates retained |
| `identity_generation` | `t` | Positive verified kernel identity generation, else zero |
| `serial` | `s` | Verified Naga serial, else empty; never the dock serial |

Phases are `uninitialized`, `refreshing`, `idle`, `scanning`, `results`, `pairing`,
`verifying`, `reconciling`, `verified`, `uncertain`, `unavailable`. No action may
infer success from BUSY, an ACK, requested PID or elapsed time. Verified identity
comes only from the guarded kernel slot/serial verification, not PID discovery.

Every admitted refresh/scan/pair/reconcile advances the expected operation once.
Cancel uses the currently expected operation without advancing it. Busy, stale or
invalid requests do not admit work. Daemon and kernel generations do not wrap into
authority for old work. A passive state may expose the current operation while an
earlier RPC is still pending, so a separately requested cancel can fence it.

Cancellation is local: it cannot recall USB already in flight or promise firmware
abort/rollback. The worker/pins remain owned until it finishes. Completion commits
before native delivery; if completion won that race, cancel returns the committed
observation, not a false abort claim. Committed Future observations can still have
`busy=true`; cached snapshots clear it after backend callback drain. Native replies
have a separate bounded lifetime. Admitted Futures cannot be abandoned via
`Future.cancel()`; use explicit owner cancellation.

Failure or accepted cancellation suppresses late identities and makes uncertainty
sticky. Passive state/refresh cannot clear it. Only a separately requested
reconciliation may recover the current kernel token and perform fresh read-only
inventory/identity checks. There is no automatic follow-up query, mutation retry,
unpair, replacement, handover, settings restore or claim of receiver recovery.

Fixed errors are `org.razer.Error.InvalidArgument`, `Busy`, `StaleRegistration`,
`NotReady`, `NotSupported`, `Unavailable`, `Uncertain`, `Conflict`; messages contain
only the fixed category, never raw paths, serials or exception text. A timed-out or
lost RPC reply is an unknown outcome, not authorization to repeat a mutation.

## Native Client And Shutdown

`openrazer.client.dock_pairing.DockPairingClient` is standalone and blocking; use it
off GUI/input threads. Its proxy must have been requested by explicit unique bus
name, without eager introspection, and must identify the exact dock object path.
Explicit `negotiate()` checks the complete method signatures, safety capabilities
and strict initial state before any operation. It never follows replacement owners
or registrations, coerces Boolean/numeric fields, retries, or queries after a failed
mutation. RPC timeouts are bounded and do not cancel already-dispatched backend work.

Reply admission is bounded, including queued passive replies. On retirement queued
native callback references are released and their tickets become inert; they do
not call a closed connection. Entered native delivery must drain before export or
parent-pin release. Cleanup retires admission, joins entered/queued workers, drains
native delivery and unpublishes before closing parent pins and releasing exact
claims. Scheduling, delivery, native-start or cleanup uncertainty leaves a sticky
quarantine. It never retries cleanup to manufacture a clean result.

Fake/private-bus tests are not physical compatibility evidence. Naga V3 discovery,
actual pairing/cancellation, input interruption and original-receiver recovery
remain deferred attended tests. Nothing here authorizes live activation.
