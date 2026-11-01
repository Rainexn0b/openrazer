# Local Dock Integration Contracts

Status: local design selected for implementation on 2026-10-20; not a published
API or a claim that dock hardware/remapping is supported. Changes to this design
must be reflected in the tracker and contract tests before callers are added.

## Supported Combinations

| Route | Physical USB PID | Logical mouse PID | Plate scope |
| --- | --- | --- | --- |
| Wired | `00E7` | `00E7` | Preserve existing 12-button support; do not enable uncaptured wired 6/2-button mappings |
| Original receiver | `00E8` | `00E8` | Preserve existing 12/6/2-button support |
| Mouse Dock Pro | `00A4` | Paired slot-1 `00E8` | Target 12/6/2 buttons; each remains disabled until captured and accepted |

Vendor is `1532`. A dock's stored PID alone does not establish a live identity.
Validate availability and serial, then confirm that the slot did not change.
Other mice, unknown identities, other relay slots, and ambiguous routes are not
supported by this project. An unavailable route is not permission to choose a
different physical mouse or reuse an old operation.

## Additive D-Bus And Client Contract

Keep existing endpoint names/signatures and physical `getVidPid` results.
Do not report the child as USB `00E8` when its actual USB parent is `00A4`.

The candidate logical-child service defines an introspectable `razer.device.misc.getTransportInfo`
method returning `a{sv}`. Version 1 fields are:

| Key | D-Bus value | Meaning |
| --- | --- | --- |
| `schema_version` | `u` | `1`; reject unsupported versions |
| `transport` | `s` | Naga route: `wired`, `hyperspeed`, or `mouse_dock_pro` |
| `physical_vid`, `physical_pid` | `q` | Actual USB ancestor identifiers |
| `device_vid`, `device_pid` | `q` | Validated logical mouse model identifiers |
| `serial` | `s` | Real mouse serial, also used by its D-Bus object |
| `parent_serial` | `s` | Dock serial for a dock child; empty for direct Naga routes |
| `slot` | `y` | `1` for the characterized dock relay, `0` for direct routes |
| `generation` | `t` | Daemon-lifetime route/identity generation, not a persistent identifier |
| `device_mode_control` | `b` | Whether mouse firmware/driver mode control is meaningful for this route |
| `remapping_supported` | `b` | Declared support for this input route; initially false for dock |

Client parsing must produce native Python types and reject missing, mistyped,
inconsistent, or unknown-version data. A daemon restart invalidates generations
and all old clients. Never use a generation as authorization across bus owners.
Expose metadata via a client property/capability rather than display-name tests.

The candidate client now supplies `transport_info` and `has('transport_info')`,
enabled only by explicit introspection of `getTransportInfo`. Construction does
not call that method; property reads are uncached and validate the object serial
and existing physical `getVidPid` values. Version 1 has exactly the fields above.
Missing/extra keys, wrong variant widths (including signed integers), coerced
strings/booleans, zero/out-of-range generations, inconsistent route tuples, and
unknown schemas fail closed. Results contain native Python values. Old proxies
stay bound to their unique bus owner; a replacement owner with identical metadata
still requires a fresh client, as exercised on an activation-free private bus.

The selected encoder/client parser and logical services are
implemented, **not automatically activated**. No physical device profile exports
`getTransportInfo`; all existing production clients still see the additive
capability as false and the property raises `NotImplementedError`. Only explicit
coordinator registration publishes the logical service; current activation is
limited to fake tests. The separate settings subclass requires the additional
explicit opt-in/file policy below. Mode/remapping flags describe the selected
policy, not permission to bypass future route/capture acceptance gates.

Use existing `getSupportedPollRates`/`supported_poll_rates` for supported choices.
The baseline direct Naga profiles validate their fixed rate set but do not yet
export that optional endpoint: client access currently raises
`NotImplementedError`. Phase 2 preserves this API absence. Adding its
advertisement later is an explicit additive capability change, not a refactor.
Direct Naga routes retain `[125, 500, 1000]`; only the explicitly opted-in candidate
settings child advertises `[125, 500, 1000, 2000, 4000, 8000]`. The metadata-only
child and physical profiles do not gain that endpoint. Default activation and
hardware acceptance remain gated. Choices do not establish effective input frequency.

An older daemon without transport metadata remains usable for existing direct
Naga routes through the established VID/PID/capability checks. It cannot enable
dock discovery/remapping through guessed model names. Unknown routes fail closed.

## Ownership And Mode Semantics

- The physical dock owns its HID interfaces, link notifications, pairing state,
  and accessory controls. Its logical mouse child owns only the validated relay route.
- The daemon lifecycle owns registration, cancellation, child removal, and
  serial handover. New async work carries parent/slot/serial/generation tokens.
- Start with settings-only dock operation. Metadata/capabilities do not authorize
  evdev grabs, replace capture-backed signatures, or weaken proxy-before-grab checks.
- The dock child must not inherit the original receiver's driver-mode monitor.
  Its existing mode endpoints must report unsupported rather than silently
  succeeding or returning the physical dock's mode as the mouse's mode.
- Naga Control keeps its direct-route mode verification. Dock readiness will be
  an explicit transport policy tied to verified input signatures/ownership,
  not a fabricated `3:0` result or a global bypass of the mode safety gate.
- Treat transient link/serial I/O failures as unknown. An explicit, stable link
  down or replacement retires the child and fences old work. Cancellation and
  teardown must complete without querying a known-disconnected mouse.
- Cache/persist observed state only after successful writes/validation. Preserve
  pending application intent separately; an unsolicited DPI report must not
  silently override a pending profile request.

## Passive Kernel Observations

Local source checkpoint `9d251dd7` attaches shared state to the existing Dock Pro
control interface and the narrowly matched notification interface 1 (one
interrupt-IN endpoint `0x82`). Unexpected siblings and keyboard passthrough
interface 2 remain unclaimed by the accessory driver. Notification input is
forwarded through normal HID handling; this does not accept any plate mapping.

Two new control-interface sysfs files are read-only (`0440`) and perform **no USB
or RF commands**:

- `mouse_connected`: `1\n`/`0\n` for an observed up/down link; `EAGAIN` while
  inactive/unknown. Link-up alone establishes neither slot-1 identity nor a
  supported Naga route.
- `mouse_reported_dpi`: `x:y\n` only for a confirmed identity's valid cached DPI;
  otherwise `ENODATA`. The current probe does not query/confirm identity, so
  ordinary bring-up leaves this unavailable until an explicit verified identity
  query as described below.

Notifications run in work context. Source loss, resume/reset-resume, and control
detach invalidate observations without querying a disconnected mouse. An
unbound notification source cannot revive the cache through a retiring raw
callback. These files do not create D-Bus methods, advertise supported polling
rates, authorize remapping/settings, or replace live serial/generation checks.
The generated fake files use empty unknown placeholders; ordinary files cannot
model the kernel's `EAGAIN`/`ENODATA` read errors and must not be mistaken for a
confirmed disconnection.

## Identity-Bound Passive DPI Announcements

The candidate adds read-only `mouse_dpi_observation` (`0440`), independently of
the legacy `mouse_reported_dpi` format. One atomic cached snapshot returns:

```text
1:instance:generation:1:00e8:SERIAL:sequence:x:y\n
```

Identity is the same kernel instance/generation/slot/PID/serial tuple used by
verified sessions, **not** the daemon's registration generation. Both coordinates
must be `100..50000`; inactive, unconfirmed, down or absent/unusable samples return
`ENODATA`. Reading or acknowledging this file performs **no USB/RF command**.
It neither establishes an identity nor authorizes a child/settings operation.
The unversioned file is never a fallback for the daemon.

`sequence` is nonzero unsigned 64-bit, scoped to that kernel identity generation.
Every valid announcement increments it, including equal values: an equal value
after an explicit host DPI change is still a new report. Invalid/stale-source
reports cannot advance it. Identity retirement clears the sample and resets the
sequence; exhaustion never wraps into old authority and disables further samples
until identity retirement. Setters/getters never manufacture an announcement.
Legacy changed-value return conventions and the unversioned file format remain
unchanged; equal reports now also notify passive readers. Kernel work coalesces
notifications and retains existing source/control lifetime guards.

Only the separately opted-in settings manager enables daemon consumption.
A second owned passive watcher acknowledges this file, not a live DPI getter or
`mouse_identity`. DPI notifications admit bounded cached-only jobs; they never
request discovery, RF verification, pairing, handover, restore or persistence.
At most 16 passive admissions exist, one per exact parent plus a dirty bit,
retaining admission through Future callbacks. Workers share the lifecycle's
slot gate with explicit settings/replacement and recheck exact parent/child
ownership/readiness and the returned kernel target around I/O.

Publication/handover and successful link verification can also request a cached
sample, without an additional RF query. An unknown child is not made ready by
a DPI event. Missing versioned attributes on older candidates disable this
watcher without falling back or reopening automatically; settings remain usable.
Bad/absent/mismatched samples clear only an announcement-derived DPI observation,
not unrelated observations, confirmed writes, requested intent or readiness.
Watcher construction/thread failures unwind both descriptors and registration;
retirement and shutdown stop/drain it without cleanup-time queries or self-join.

### Ordering Against Explicit Settings

An accepted newer sequence updates memory-only observed DPI using the existing
snapshot status `observed`. It never replaces the requested values/revision,
marks a pending intent applied, changes persistence, or schedules a physical
write. An equal report is not an apply ACK. Existing confirmation is retained
when a report merely agrees with an already confirmed current request; a new
different report leaves that request visibly pending, without automatic restore.

After successful explicit DPI or DPI-stage read/write operations, a cached-only
sample under the same route gate establishes a sequence floor. Queued/duplicate/
reordered reports at or below that floor cannot overwrite newer explicit
observations. The floor never decreases. If that sample is unavailable, or a
DPI-related physical operation fails, the next valid passive sample only rebases
the floor and is not published; a subsequent greater sequence is required.
Revalidation remains explicit or link-event-driven, never DPI-event-driven.

This conservative fence can discard a real report concurrent with a host
operation. Host receive ordering is not a firmware timestamp, RF lease or proof
that a delayed announcement describes current hardware state. Consumers needing
a verified current value must explicitly read `mouse_dpi`. Snapshots remain
query-free and expose the last accepted reported observation, not a fabricated
RF getter result. No sequence/source marker is persisted or added to the settings
wire schema; kernel and daemon lifetimes remain independently guarded.

## On-Demand Kernel Identity And Polling Sessions

The candidate adds two control-interface files. These are local kernel contracts,
not new D-Bus capabilities or physical acceptance evidence:

| File | Mode | Version 1 text |
| --- | --- | --- |
| `mouse_identity` | `0440` | `1:instance:generation:1:00e8:SERIAL\n` |
| `mouse_poll_rate` | `0660` | `1:instance:generation:1:00e8:SERIAL:RATE\n` for both read and write |

The fourth field is slot `1`, not a second schema version. PID `00e8` is logical;
the physical USB ancestor remains `1532:00a4`. Serial is nonempty, at most 22
uppercase alphanumeric bytes. Instance/generation are nonzero canonical decimal
kernel **module-lifetime** cache guards, not persistent identifiers or the future
daemon's public generation. Consumers must discard them on device/module/bus-owner
lifetime changes and retain their independent parent/serial/daemon route fencing.

Reads perform explicit serialized verification:
`slots → serial → slots → serial → slots`. Every slot observation must recognize
available slot-1 `00e8`; the two serial reads must agree. Unknown/offline/other
models stop before further relay traffic. An explicit cached link-down or absent
notification source prevents queries. No probe, notification, resume or cleanup
path starts a query, scan or pairing operation.

Polling reads verify identity before and after reading the observed rate and
return the identity with that rate. Callers must match this tuple to their
existing child; they cannot silently adopt a different serial. Supported writes
are exactly `125, 500, 1000, 2000, 4000, 8000`. A write must supply the previously
verified tuple plus the requested rate; a bare number, wrong slot/PID, noncanonical
number, stale token or mismatched serial fails closed. A single terminal LF is
optional for writes. Parsing failures do no I/O and cannot select a default rate.

The physical command mutex covers the whole session. The route is checked before
and after every exchange, including plain fallback and readback; it is not
re-captured after waiting on that mutex. A write requires matching live identity
before the command, exact same-family poll readback, and matching live identity
afterward. Plain fallback requires a validated device-unsupported reply, never a
USB errno, malformed response, busy result or retired route.

Failed verification makes the current observation unknown while preserving an
explicit newer link-down/replacement. Invalid requested targets do not clear a
valid unrelated cached identity. A failure after a write may mean the physical
write took effect: it is **unconfirmed**, not persistable success, and triggers no
automatic rewrite, retry or rollback. Finite USB queries are not firmware-atomic
serial addressing; an unreported same-model swap between messages cannot be
eliminated by these host checks. Hardware acceptance remains mandatory.

These operations use several 31 ms RF waits plus bounded USB timeouts. Future
daemon callers must run them outside collection locks/the D-Bus dispatch thread,
not as automatic activity polling. Fake files are empty placeholders and do not
implement the kernel's validation, errors, session timing or write semantics.

## Naga Settings Vectors

The same versioned serial/instance/generation header also protects these
candidate control-interface attributes. Each read returns that header plus its
colon-separated values; each write must provide the whole header and value vector.
Values use canonical unsigned decimal, including a single `0` where allowed.
No old binary DPI payload or unguarded scalar write is accepted on these files.

| File | Mode | Values after the serial |
| --- | --- | --- |
| `mouse_dpi` | `0660` | `x:y`, each `100..50000` |
| `mouse_dpi_stages` | `0660` | `active:count:x0:y0:...`, count `1..5`, active `1..count`, exactly count pairs, each `100..50000` |
| `mouse_scroll_mode` | `0660` | `0`, `1` or `2` (protocol v2 only) |
| `mouse_scroll_acceleration` | `0660` | `0` or `1` |
| `mouse_scroll_smart_reel` | `0660` | `0` or `1`; setter uses the Naga V3's 80-byte argument block |
| `mouse_matrix_brightness` | `0660` | Thumb-grid brightness `0..255` |
| `mouse_scroll_led_brightness` | `0660` | Wheel brightness `0..255` |
| `mouse_logo_led_brightness` | `0660` | Logo brightness `0..255` |
| `mouse_lighting` | `0220` | Write-only lighting vector below |

All non-lighting writes require exact bounded readback and post-operation identity
verification before success. Invalid DPI/stages, trailing values, invalid stage
indices and brightness/colour wraparound are rejected, never clamped or truncated.
Every operation uses the shared session runner, with no protocol-v1 or other-model
fallback. Existing direct-device sysfs formats/behaviour are unchanged.

Lighting values start with `zone:effect`. Zones are `0` thumb-grid, `1` wheel,
`2` logo, and `3` the existing one-row/three-column custom frame. Effects are:

| Effect | Remaining values | Allowed zones |
| --- | --- | --- |
| `0` none, `2` spectrum, `3` random breath | none | `0..2` |
| `1` static, `4` single breath | `r:g:b` | `0..2` |
| `5` dual breath | `r0:g0:b0:r1:g1:b1` | `0..2` |
| `6` reactive | `speed:r:g:b`, speed `1..4` | `0..2` |
| `7` wave | direction `1` or `2` | wheel/logo only |
| `8` activate custom | none | `3` only |
| `9` custom frame patch | `start:end:RGB...`, columns `0..2`, exactly three colour bytes per selected column | `3` only |

Every colour is `0..255`. The full vector is validated before the first command.
Thumb-grid static uses the compat mode-switch then Trinity static sequence;
thumb-grid breath/reactive use `BACKLIGHT_LED`. There are no arbitrary command,
LED-ID, row, packet-length or mouse-model fields for callers to override.

**Lighting success is ACK/identity confirmation only**, not readback of visual
state: the selected protocol exposes no validated effect/colour getter here.
A failure after the first report may leave a partial visual change; there is no
automatic rollback/retry or claim of persisted observed effect. Future consumers
must distinguish requested effect intent from hardware-observed state and wait
for physical visual acceptance. Brightness has a separate actual readback path.
Likewise, `mouse_reported_dpi` remains the last unsolicited announcement, not a
replacement for current `mouse_dpi` or permission to overwrite pending profile
intent; a host setter does not fabricate an unsolicited event.

## Explicit Daemon Session Boundary

`daemon/openrazer_daemon/misc/dock_transport.py` implements on-demand access to
the versioned kernel files. It has no default production caller, internal discovery
loop, D-Bus object, retry timer or persistence callback. A `DockControl` needs an
exact registered physical parent record, a matching control-interface path and a
bookkeeping predicate that checks that exact record. This is not a heuristic for
discovering a dock from saved PID, serial, display name or an arbitrary path.

On the first explicit operation, the real sysfs adapter pins the control directory
and verifies its `device_serial` against the registered physical dock before
opening any mouse file. Subsequent fixed attributes are opened relative to that
directory descriptor, not by re-resolving its pathname, and symlink attributes
are rejected. This prevents a reused path (even with the same serial text) from
redirecting an old session to a replacement. Failed initial verification releases
the pin. Closing the control drains operations then releases its descriptor,
without a cleanup-time serial/mouse query. This is host lifetime anchoring, not a
firmware-atomic guarantee about RF identity between mouse messages.

Explicit discovery requires passive link-up, a canonical verified kernel identity
and passive link-up again. A bound `DockMouseSession` retains an immutable target
and a separate exact-child lifetime predicate. Parent/child guards run before and
after I/O and again after acquiring the parent's operation gate; kernel instance,
generation and serial must all match a read's returned tuple. A replacement read
cannot silently rebind an old child. Writes validate the complete native integer
vector before a single unbuffered write using the original target header. There
is no userspace rewrite/retry or extra post-write readback: the kernel enforces
non-lighting readback, and lighting remains ACK-only.

Only `DockDisconnectedError`, created from validated passive `0\n`, represents a
confirmed link-down. Empty/malformed data and raw sysfs errors (even a raw errno
whose number is `ENOTCONN`) remain unavailable/unknown; consumers must not remove
a child based on the errno number alone. A write/close error can still follow a
physical change and must never become persistable success. The adapter does not
mutate requested profile intent or observed settings caches.

`retire()` is I/O-free and can fence work while collection bookkeeping is locked;
`close()` retires and drains operations **outside** collection locks. All sysfs
operations must run on owned workers, outside both the collection lock and D-Bus
dispatch thread. Caller predicates must perform bookkeeping only. The explicit
worker-owned coordinator below enforces these obligations, identity rechecks,
serial claims, quarantine and cancellation; guarded event wiring remains opt-in.
Constructing/binding/retiring/closing sessions does not query a mouse or change
mode. No receiver monitor, pairing or scanning is inherited.

The unversioned passive `mouse_reported_dpi` file is deliberately not consumed by
this adapter. Only the distinct versioned passive snapshot above can contribute
an identity-bound announced observation; it cannot authorize a child or override
an application's pending DPI request.

## Explicit Worker-Owned Child Registration

`misc/dock_lifecycle.py` consumes the shared `DeviceLifecycle`/`DeviceCollection`,
not a second serial map. `refresh(parent, path)` returns a Future and schedules
all discovery/construction/publication work on an owned worker. Concurrent
requests for that exact parent coalesce to the current result; there is no timer,
automatic second pass, retry, pairing, scan or handover. Explicit cooperative
handover is a distinct request, described below. A future production event
adapter must decide when to request a fresh pass after a coalesced/unavailable
result, rather than assuming that an event starts a later query automatically.

The coordinator reserves the serial before constructing an unpublished, I/O-free
service, then reverifies the complete kernel target before publishing it. Cached
endpoints remain unavailable until the live collection commit is complete.
Parent/child epochs and exact registration ownership fence every stage. A serial
already owned by a receiver, another dock, a constructor or quarantine is rejected
without removing/closing that owner; enrollment alone never makes refresh evict it.

Unknown observations keep an existing child registered and claimed but not ready;
a subsequent matching verified target restores readiness without a new daemon
generation. Confirmed down or a new kernel target retires the old child, detaches
only its exact collection record, unpublishes/drains it, then permits replacement.
Failed cleanup callbacks and serial claims remain quarantined; a replug cannot
bypass that ownership barrier. Cleanup never queries a known-disconnected mouse.

`detach(parent)` fences immediately under collection bookkeeping and returns a
Future for cleanup. Slow factories, RF sessions, publication, cleanup and joins
never hold the collection lock. Workers stay owned through Future callbacks.
Blocking `close()` must run on an external shutdown thread, outside collection
locks and coordinator workers, before the daemon's shared quarantine sweep.
It drains all owned workers and retained resources without automatic RF traffic.

`dbus_services/dock.py` supplies `DockNagaService`, not a physical `RazerDevice`
subclass. The explicit coordinator alone publishes it. It has cached metadata
and mode endpoints returning `org.razer.Error.NotSupported`, with no receiver
monitor, restore, effect sync, power polling, input ownership or cleanup query.
Driver version is supplied from trusted parent registration, not read on the
D-Bus thread. This base service has no settings, lighting, polling-choice or power
methods. The separate settings subclass below does not change that base API.
Default daemon startup and existing physical profiles do not instantiate either
logical service. Guarded event/signal wiring remains separately opted in.

## Async Settings And Requested-Only Persistence

The coordinator now provides explicit `read_setting`, `write_setting` and
`restore_setting` Futures plus an I/O-free `setting_snapshot`. These are internal
backend APIs, also used by the separately opted-in settings subclass below, **not
new methods on the metadata-only D-Bus child**. A request
captures the exact published registration before queuing, then rechecks ownership,
availability and the kernel-bound session after waiting and around I/O. Work is
serialized against discovery/replacement/cleanup on the same parent gate, with at
most 16 setting jobs per child, retaining admission through Future callbacks.
Workers remain owned through completion/construction/start failure/cancellation
and shutdown. Invalid vectors/stale records cannot mutate
another mouse's intent or select defaults. No pairing, scanning or mode I/O is added.

`misc/dock_settings.py` owns requested intent separately from observations:

- Intent is keyed by a validated real serial/setting and has an immutable exact
  process-owned revision token. A stored serial is an intent key, never hardware
  authorization. The live registration and kernel identity remain mandatory.
- Reads return the observed hardware value, not requested/default state, and
  never overwrite pending intent. Confirmation requires the current exact intent;
  superseded queued writes do no I/O. An older in-flight write cannot clear newer
  pending intent or publish a late success into another registration.
- Non-lighting write confirmation relies on the kernel's exact readback contract,
  followed by the daemon's live-record/intent checks. Lighting records
  `acknowledged`, with **no observed visual value**; delivery is not visual proof.
- Unknown transport errors retain the registration/intent, disable readiness and
  clear live observations. A failed physical write is `unconfirmed`, not observed
  success; revalidation and restore must be requested explicitly. Confirmed down
  retires/drains without a cleanup query. No error triggers rewrite/retry/rollback.
- Observations, applied-intent markers and ACK state are memory-only and belong
  to the exact registration. Retirement/restart cannot turn them into current
  hardware state. The unversioned passive announced-DPI file is still not consumed;
  the separate versioned path follows the ordering policy above.

Snapshots distinguish `requested`, `revision`, `observed`, `observation_status`,
`pending` and `requested_persisted`. Pending means the current intent has not been
confirmed/ACK-delivered on that registration; ACK delivery still has no observed
effect/colour. A hardware read alone does not clear an unapplied request. Durable
intent does not mean confirmed hardware state. Memory-only default stores always
report `requested_persisted = false`. For the file-owning candidate, this flag
remembers successful load/fsynced persistence of the current revision and is
cleared for all requests when a storage validation/write failure is detected.
Snapshots perform no file I/O: the flag is not a continuous file-freshness check,
current path-ownership proof, or authorization to skip validation before restore.

A persistent store requires an explicitly chosen, single-owner candidate file;
there is **no default path, implicit legacy load, migration or ConfigParser overlay**.
The bounded schema is:

```json
{"schema_version":1,"requests":[{"serial":"NAGA123","setting":"mouse_poll_rate","values":[8000]}]}
```

Setting names/vectors are exactly the versioned kernel settings above, including
`mouse_poll_rate`. Only requested intent is saved: no observation, success flag,
kernel/daemon token or persistent generation is accepted. Strict load rejects
unknown/duplicate fields and entries, coerced values, unsupported versions/ranges,
more than 512 requests or files over 64 KiB, before changing memory. Loading
cannot overwrite already-live application intent. Both count and byte bounds
must fit; serialization never drops/truncates requests to make them fit.

Explicit load/flush execute on owned workers or an external startup/shutdown
thread, never under collection locks. Intent flush precedes physical writes and
uses a private `0600` temporary, file fsync, atomic replace and directory fsync.
A newer request arriving during flush is not falsely marked persisted by the
older snapshot. Storage failure leaves intent pending and performs no physical
write; even a post-replace directory-sync error is not claimed as durable success.
Queue/start failures retain intent in memory but do not promise durability until
a later explicit flush/restore or shutdown flush succeeds. No such failure
schedules an automatic physical retry. Shutdown flushes intent only, never RF.

The earlier test-only `test.fixture` settings RPCs remain fixtures, not public
advertisements. The additive candidate interface below now uses the same backend.
Fake sysfs models outcomes only, not RF framing/readback; that remains the separate
real-source kernel harness's responsibility. Legacy profile integration is absent.

### Selected Candidate File And Activation Policy

Selected on 2026-10-25: **isolated, explicit-only**. Private embedding arguments
`_candidate_dock_settings=False` and `_candidate_dock_intent_path=None` keep
activation closed. Settings require the separate `_candidate_docks=True` opt-in,
a real boolean settings opt-in, and an explicitly supplied absolute file path.
A path without the settings opt-in is invalid. There is no CLI/config activation,
default path, directory creation, legacy migration or automatic restore.

`misc/dock_cohort.py` owns one `DockSettingsCohort` per opted-in dock manager. Its
constructor is I/O-free. The first managed parent registration starts one owned
load worker and waits outside collection locks and route gates **before parent
construction/device I/O or any settings publication**. A missing file means empty
intent, not a default setting; it is not created until an explicit request needs
persistence. A blocked load blocks publication; a failed load prevents parent I/O
and settings advertisement. Its failed Future is retained: fresh parent epochs,
notifications and corrected file contents cannot cause a silent load retry or
fallback to a memory/legacy store in that manager. Removal/shutdown fence work
and drain the load worker before releasing its resources.

The file's existing directory must be owned by the daemon UID and private
(no group/other permission bits). The final directory/file/lock cannot be symlinks;
state files must be private, owned, single-link regular files. Configuration and
legacy persistence aliases are rejected. A pinned directory and exclusive
nonblocking advisory `.<filename>.lock` ownership are retained until shutdown.
Reads/writes check directory/lock identity and file device/inode/size/mtime/ctime;
replacement or permission changes fail closed. Writes use a private temporary in
the pinned directory, file fsync, atomic replace, directory fsync and replacement
identity checks. Failed temporaries are removed; detected foreign files are not
adopted as our successfully written target. File conflicts do not change mouse
readiness or become `StaleRegistration` errors.

Every explicit write/restore validates storage even when intent was already
persisted and no file rewrite is needed. Storage failure prevents device writes,
preserves memory intent and reports persistence unavailable. Shutdown may flush
requested intent only and reports failure without blocking query-free resource
release. No event/startup/reconnect/handover applies loaded requests. Only an
explicit `restoreSetting` (or an explicit new write) can apply them.

Advisory ownership coordinates cooperating daemon owners; it is not a security
boundary against noncooperating same-UID writers or a filesystem compare-and-swap
transaction. Snapshots do not monitor external edits, and finite file checks
cannot eliminate arbitrary concurrent modification between checks and replace.

### Generation-Bound Settings RPC And Native Client

Only `DockNagaSettingsService` adds `razer.device.dock.settings` to the logical
child; it is not a hardware-registry profile or a physical `RazerDevice` subclass.
The metadata-only service remains unchanged. No legacy unversioned DPI/polling/
lighting setter, battery worker, mode success, input grab or remapping is added.

| Method | Input | Output | Meaning |
| --- | --- | --- | --- |
| `readSetting` | `ts` | `a{sv}` | Expected daemon generation, setting name; hardware read |
| `writeSetting` | `tsaq` | `a{sv}` | Expected generation, name, complete unsigned-16 vector |
| `restoreSetting` | `ts` | `a{sv}` | Explicitly apply the existing requested intent; no missing-value default |
| `getSettingState` | `ts` | `a{sv}` | Bookkeeping only; no file/device read |

Names and vector constraints are exactly the ten kernel settings above, including
`mouse_poll_rate`; vectors have at most 16 values. Every call checks exact live
registration ownership and the caller's nonzero expected generation before
intent mutation. Backend workers recheck after queueing and around device I/O.
Errors use `org.razer.Error.InvalidArgument`, `StaleRegistration`, `Busy`,
`NotSupported`, `NotReady`, `PersistenceUnavailable` or `Unavailable`. File
`ESTALE` means `PersistenceUnavailable`, not a changed mouse registration.

Every snapshot has exactly these version-1 fields (D-Bus variant value types):

| Fields | Type | Meaning |
| --- | --- | --- |
| `schema_version` | `u` | `1` |
| `serial`, `setting` | `s` | Exact mouse serial and requested setting name |
| `generation` | `t` | Exact daemon registration generation |
| `has_requested`, `has_observed` | `b` | Presence, not a zero/default value |
| `requested`, `observed` | `aq` | Complete vectors, empty only when absent |
| `revision` | `t` | Process-local intent revision, zero only when absent |
| `observation_status` | `s` | `unknown`, `observed`, `confirmed`, `acknowledged`, `unconfirmed` |
| `pending`, `requested_persisted` | `b` | Separate applied-on-this-registration and remembered persistence state |

Completion ownership is independent of backend job admission: at most 16 replies
per service, including queued GLib completions. Retirement cancels queued replies
without waiting for GLib; already-dispatching native success/error completions
drain before unpublication. Backend jobs retain their established lifecycle
ownership, reject stale sessions before I/O, and never wait on queued GLib replies
while holding a route gate. Storage/RF work stays off the D-Bus thread.

`RazerDevice.has('dock_settings')` requires introspection of transport metadata and
all four methods. Construction performs no metadata/settings query. Explicit
`.dock_settings` access validates ready dock transport metadata and returns a
`DockSettingsClient` bound to that unique bus owner, serial and generation. Retain
that handle to query intent during unknown readiness; creating a fresh handle
requires ready transport metadata. Recreate clients after transport/owner changes.

The handle exposes `read`, `write`, `restore` and `state`. Before its first write
or restore, it checks the snapshot schema with a bookkeeping-only state request
unless already validated by a successful read/state call. Strict parsing rejects
missing/extra fields, unknown schemas, wrong integer/array widths (including empty
arrays), invalid vectors, inconsistent flags and changed identity. Native results
use Python types, tuples, and `None` for absent requested/revision/observed values.
This is a local candidate API, not default activation or hardware acceptance.

## Explicit Cooperative Receiver-To-Dock Handover

`misc/receiver_handover.py` adds a source-owner protocol; it does **not** enroll
any legacy receiver. A PID/serial match, cached mode state, the receiver's mode
mutex, or its direct-discovery gate does not prove that all settings/dispatch/
background operations can be fenced. Retrofitting this protocol to an already
running legacy `RazerDevice` is not supported. Candidate receiver dispatch and
background startup must opt in before their first published operation, and must
coordinate normal removal/shutdown with this owner rather than invoking legacy
close concurrently. The explicit candidate implementation below provides that
cooperation; guarded receiver event/removal integration is described below.
Explicit reverse handover and guarded dock events are described below; default
production activation remains disabled.

`ReceiverOperations` is bound once to the exact published source owner. Every
source RPC and background operation must use its operation context throughout
the work; pre-binding, replaced, retired and late nested operations fail closed.
Retirement is I/O-free and promptly rejects new admissions. Already admitted work
drains outside collection locks. A source operation must not synchronously wait
for its own handover/drain; request handlers return asynchronously and release
their operation first. These are trusted owner obligations, not guarantees that
can be inferred from arbitrary service metadata.

`CooperativeReceiver` enrollment requires the exact original receiver registration
(`0003:1532:00E8.*`), live epoch/service/serial claim, a fresh operation fence, and
an explicit query-free resource ledger. Other models, wired routes, logical
children, reconstructed records, foreign fences, pending retries and quarantine
cannot enroll/surrender. Identity/epoch/service/fence bindings cannot be rebound.
Enrollment itself does not surrender the source or schedule device traffic.
Ordinary `refresh` still rejects its serial collision even if enrolled.

Only an explicit `handover(parent, path, receiver)` Future requests surrender:

1. Validate the exact source and destination registrations before queueing, and
   recheck after waiting before any destination query. Do not coalesce an explicit
   handover behind a different active refresh/handover request.
2. Verify the full dock target, match its real serial to the source, then verify
   it again before surrender. Unknown/down/malformed/wrong-serial or changed
   pre-surrender observations leave the receiver live and claimed.
3. Fence the source, cancel/detach only its exact registration, and retain its
   serial claim while admitted work, D-Bus unpublication and query-free resources
   drain. Never call normal receiver `close()` (which can query DPI/change mode).
   No collection lock is held across draining, cleanup or publication.
4. Reverify the complete kernel target after source cleanup. Transfer the held
   claim atomically under the shared lock to the exact current unpublished
   slot-1 dock epoch. Other constructors cannot claim the serial during cleanup.
5. Construct the inert child, reverify again, publish and commit as usual. Preserve
   serial-keyed requested intent, but never migrate a source observation or claim
   hardware success merely because handover completed. No automatic restore runs.

The source is intentionally unavailable between fencing and destination commit.
Cleanup failure retains its failed callbacks and claim in shared quarantine and
in the coordinator's ownership list. Explicit cleanup/refresh/shutdown may retry
**resource release only**, never physical writes. Parent removal/shutdown drains
such retained sources without another mouse query. Two docks cannot surrender
the same source twice. Unrelated docks can progress while cleanup is blocked.

Surrender is not reversible firmware switching. Cancellation, target change or
publication failure **after** surrender may leave neither service ready; the
source is not automatically republished, re-paired or rewritten. Successful source
cleanup permits releasing its claim on destination failure; failed cleanup keeps
quarantine. Source/child object-path reuse is permitted only after unpublication.
An old client on the same bus owner still has stale transport/capability state:
it must be recreated on lifecycle/transport change. The strict metadata parser
rejects a dock tuple against its cached physical receiver VID/PID; a daemon-owner
generation is not permission to follow another transport blindly.

Source-side tests use both a dedicated cooperative service and the actual
candidate below, with temporary fake driver files only. No source receiver is
automatically scanned, paired, queried, mode-switched or removed by adding these
primitives. Default production activation remains a gate; no event automatically
requests either handover direction.

## Explicit Candidate Receiver Ownership

`misc/receiver_candidate.py` supplies `CandidateNagaReceiver`, a non-registry
subclass of the compat wireless profile. It reuses the actual endpoint bodies,
mode monitor and battery worker; it does not modify the normal wired/wireless
classes or retrofit a running receiver. Default daemon startup does not select it.

Construction requires `construct_device`'s owned deferred resources, the exact
original-receiver path/epoch, a pinned control directory and a strict 1–22-byte
uppercase alphanumeric serial with one terminal LF. Missing, busy or malformed
serials fail rather than generating an enrollment identity. Attribute access
stays on the pinned directory even if the original pathname is reused.
Construction publishes nothing and defers mode writes, workers and all settings
restores. There is no automatic DPI, polling, brightness or lighting restore.

`CandidateReceiverRegistration` is an explicit **worker-only** transaction. Its
caller must own the shared per-route gate and the worker lifetime. It reserves
the serial, enrolls the exact collection record/fence, rechecks serial identity,
and verifies `3:0` readback when driver mode is requested. It then starts owned
monitor/battery workers and publishes D-Bus. Partial failure retires only its own
record and rolls back query-free; failed resource release remains quarantined.
This is not an asynchronous registration manager or a production udev adapter.

All candidate D-Bus endpoint implementations run on bounded owned workers,
without changing their external signatures or the Python signatures used by
effect/restore helpers. Admission allows at most **16 outstanding jobs**, including
undelivered replies; overflow is `org.razer.Error.Busy`. Cached getters also use
the operation fence. Direct internal Python calls retain `OSError` cancellation;
retired D-Bus calls/replies use `org.razer.Error.NotReady`.

Retirement rejects new work and signals monitor/battery stop without acquiring
the mode mutex, waiting for GLib or doing I/O under the collection lock. Draining
owns both accepted-but-not-yet-running jobs and already-dispatching success/error
callbacks, as well as the full real background-worker lifetimes. Queued replies
are cancelled without waiting for the dispatcher; a late callback can emit only
NotReady, never a stale success or device command. Unpublication, resource cleanup,
pin release and claim release/transfer follow the drain outside collection locks.
Ordinary explicit candidate removal uses the same query-free owner transaction,
never legacy close-time DPI/mode queries.

The candidate retains physical PID `00E8` and the existing direct settings API.
It does not gain `getTransportInfo`, supported-poll-rate advertisement, dock
settings or remapping. The dock child remains metadata-only. Private-bus tests
exercise actual inherited DPI/polling APIs and handover, including a blocked DPI
RPC while GLib remains responsive. Fake-file acceptance is not hardware acceptance.

## Guarded Candidate Receiver Lifecycle

`misc/receiver_lifecycle.py` supplies the asynchronous owner for the transaction
above. It shares the daemon's collection, epochs, per-route gates, serial claims,
discovery-worker map and quarantine, not a second identity namespace. `register`
returns a Future, coalesces the same pending epoch and returns an already committed
identity without reinitializing it. At most 16 registration workers, including
their Future callbacks, may be outstanding. A foreign/pending/quarantined route
fails closed; a PID or serial match never retrofits an existing legacy service.
An explicit new request is needed after failure: no retry timer or legacy fallback
is scheduled by this owner.

The transaction is owned before its worker starts. Requests do not wait for a
route gate, device command or worker completion. Exact-epoch `detach` fences
construction/dispatch immediately, then queues query-free drain on the same
route gate. Thread construction/start failure balances ownership; failed cleanup
retains the transaction and claim until explicit detach/shutdown can retry its
failed release callbacks. Raw construction rollback quarantine remains owned even
if the constructor failed before returning a service. Stale cleanup cannot remove
a newer epoch/record or a claim already transferred to a dock child.

`begin_close` is the I/O-free first shutdown step: reject registration, retire
every owned epoch, stop actual monitor/battery workers and cancel queued RPC
completions **before** the daemon snapshots or joins shared workers. `close` then
joins/drains outside collection locks. It must not run inside an owned worker or
its Future callback. Failed managed cleanup is not swept independently through
the daemon's legacy quarantine path.

The actual daemon has a private embedding/test constructor opt-in,
`_candidate_receivers=True`; its default is **False**. There is no CLI/config
switch, changed package default, or activation on the running daemon. When opted
in, only the original wireless Naga physical profile is selected for this owner;
wired/other profiles retain their existing path. Startup retains the normal
static inventory/permission walk but queues candidate hardware initialization.
The guarded hotplug dispatcher uses pure route/profile selection; full matching
is rechecked on the worker, so disappearance returns a Future error rather than
aborting a collector. Removal and shutdown use the exact owner rather than
normal close-time DPI/mode sampling. Added notifications are emitted on GLib,
deduplicated per registration and rejected after retirement; startup retains its
existing no-added-signal policy. Removed notifications follow successful drain.

Actual private-bus daemon tests cover startup, inherited DPI, removal/re-add and
bounded off-GLib responsiveness while a DPI RPC blocks removal. These use temporary
driver files, disabled host udev/desktop hooks and no installed daemon activation.
The normal receiver mode monitor, physical endpoint implementations and physical
registry remain unchanged.

The explicit reverse transaction below uses this same owner. Ordinary detach
followed by register is not a transfer: it would open a serial-claim gap.

## Explicit Held-Claim Dock-To-Receiver Return

`DockLifecycle.return_to_receiver(identity, receivers, epoch, **kwargs)` returns
a Future through `misc/dock_return.py`. It requires the exact registered dock
child identity/claim, a `ReceiverLifecycle` sharing the same state and collection,
and a current, unclaimed original-receiver route/epoch. Copied identities, legacy
receiver records, foreign managers, busy source discovery/cleanup, pending receiver
retries and quarantined routes fail before any destination command. Ordinary
refresh/register calls do not coalesce behind an explicit return.

The jointly owned worker follows this order:

1. Acquire the **dock-slot gate, then the receiver gate**. Recheck both owners.
   Match the receiver control interface on the worker, pin its directory, and
   construct the actual candidate without reserving the serial or enabling mode,
   settings restores, background workers or D-Bus publication. Repeated strict
   serial reads must match the dock source serial. A destination route claimed
   during preparation fails before surrender; a serial string alone cannot
   publish a prepared candidate.
2. Under the collection lock, fence/detach only that source child, retire its
   settings/session admissions and invalidate its observations. Keep its serial
   claim held. The return transaction exclusively owns the retired child's
   resource ledger/claim; normal parent cleanup cannot release them independently.
3. Release **both** route gates, then wait for all previously admitted source
   setting jobs and their Future callbacks. Queued jobs need the dock gate to
   observe retirement and reject stale I/O. No collection lock or route gate is
   held across this wait. A return requested from a source setting worker/callback
   is rejected, rather than permitting it to wait for its own drain.
4. Reacquire dock-slot then receiver gates, recheck all ownership, and unpublish/
   drain the dock child's query-free resource ledger **without releasing its
   serial claim**. Reverify the pinned receiver identity after source cleanup.
   Atomically transfer the held claim to the exact current unpublished receiver
   epoch; another constructor never gets a free-serial interval.
5. Enroll and activate the prepared receiver only after that transfer. Normal
   candidate serial checks and requested driver-mode `3:0` readback verification
   still apply. Start owned background workers, publish D-Bus, and commit the
   receiver identity to its lifecycle owner. The returned receiver then becomes
   independent of the former dock parent.

Both lifecycle managers and the shared worker set own the same worker through its
Future callbacks. Thread creation/start failures balance every owner and leave
the unused destination epoch retryable. Reverse work counts toward the receiver
registration bound. Neither manager may synchronously shut down from its own
transfer callback. Every acquisition/reacquisition uses the same gate order as
forward handover; neither gate is held while draining admitted settings callbacks.

Parent removal or either manager's shutdown can cancel a pending return without
I/O under collection locks. Parent detach waits for transaction cleanup **before**
taking the dock gate. Destination detach uses its own exact owner. Once return
commits, later removal of the old dock parent does not retire the independent
receiver. A fully drained former receiver owner with no claim, quarantine or
callbacks can be forgotten to allow an explicit receiver/dock/receiver round trip;
no live receiver is evicted to make room.

Failure before surrender leaves the dock child/claim intact. Failure after
surrender never republishes the child, switches pairing or restores settings.
Successful resource release permits releasing the appropriate held/transferred
claim; failed release retains the exact source or destination owner, failed
callbacks and claim in quarantine. A failed release is not silently retried in
the same return request. Explicit detach/cleanup/shutdown may retry resource
release only, without device queries or writes. Pathname reuse cannot redirect
the already prepared receiver's pinned identity/settings operations.

Serial-keyed requested intent is retained without importing dock observations,
confirmed flags or an 8 kHz setting into the receiver. No automatic DPI, polling,
scroll or lighting restore runs. The receiver retains physical PID `00E8` and its
unchanged direct APIs; the dock remains physical `00A4` with a metadata-only
logical `00E8` child. Same-owner object-path reuse does not update an existing
client's cached transport/capabilities: recreate clients after a handover.

This is a host ownership transaction, not firmware-atomic serial routing, a
pairing change or proof of physical input delivery. There is no automatic return,
production event/RPC selector, pairing/scan, dock input grab, cohort persistence
migration, restore or default activation added by this API.

## Explicit Guarded Physical Dock Parent

`misc/dock_candidate.py` provides `CandidateMouseDockPro` and an I/O-free
`CandidateDockRegistration` owner. Neither is a physical registry entry or a
daemon selector; the legacy `RazerMouseDockPro` profile remains unchanged.
The original parent checkpoint is a foundation; guarded event integration is
described in the following section.

The embedding caller must own a registration worker and the physical route gate
through `execute` and cleanup, outside collection locks. The transaction strictly
matches the original `0003:1532:00A4.*` control-interface path, pins that directory,
and reads a canonical real dock serial with `O_NOFOLLOW`. It never generates an
authorization serial. Construction is unpublished and defers mode, brightness
and effect restores even if legacy startup persistence/dual-boot restore is
configured. It starts no mouse monitor, battery worker, watcher or child session.

Only after exact epoch/serial-claim/collection enrollment does activation recheck
the pinned dock serial. The default physical dock has `DRIVER_MODE=False`, so
activation writes no mode. If the embedding configuration explicitly requests
driver mode, activation writes and verifies `3:0`, then rechecks the serial before
publication. This is physical dock mode, not logical mouse mode or RF routing.
No startup effect/brightness restore is performed by activation.

The inherited physical dock endpoints retain their signatures and semantics,
including cached brightness/effect getters; they are not new observed-state
proof. D-Bus calls use the shared bounded `CandidateRPC` dispatcher. All 16
admission slots include outstanding replies, not only endpoint execution. Internal
Python endpoint/effect/suspend helpers retain synchronous calls inside the same
exact-owner admission fence. No mouse DPI, polling, battery, transport metadata,
pairing or relay endpoint is added to the parent.

The full admitted operation retains the directory pin through the endpoint's
open/write and completion, rather than merely guarding `get_driver_path`.
Retirement fences new/nested work without device I/O or mode-mutex waits; it does
not undo a command already admitted to the kernel. Cleanup waits outside the
collection lock for admitted work, accepted-but-not-started RPCs and dispatching
success/error callbacks before unpublication or pin close. Queued GLib replies
are cancelled without needing the GLib loop to run. Pathname reuse cannot redirect
operations to a replacement dock or a reused directory FD.

Cleanup never invokes legacy `RazerDevice.close`, reads mouse state, resets mode
or restores effects. Failed callbacks/claims remain owned in quarantine. A raw
constructor failure is retained as that exact raw service, including failures
after serial reservation; explicit cleanup retries only its ledger. Stale owners
cannot remove a newer collection identity, epoch, foreign quarantine or claim.
The registration owner is deliberately neither `CooperativeReceiver` nor
`ReceiverLifecycle`; a dock parent cannot become a receiver handover source or
destination by sharing the role-neutral admission primitive.

`misc/candidate_rpc.py` was extracted separately from the receiver dispatcher.
The receiver's `_receiver_jobs`, `_receiver_replies`, `_receiver_idle_add` and
`_dispatch_receiver` hooks remain available, with unchanged signatures, reply
shapes, cancellation and admission/drain behavior. The shared helper performs no
enrollment, route selection or physical-profile mutation.

## Guarded Dock Discovery, Notifications And Transport Signals

`RazerDaemon(..., _candidate_docks=False)` adds a private, strict-boolean opt-in.
Its default is false; no CLI/config/package activation is added. Only an opted-in
original `RazerMouseDockPro` route uses `misc/dock_discovery.py:DockDiscovery`.
The ordinary physical registry/profile and all default discovery behavior remain
unchanged. Candidate receiver selection remains a separate false-by-default flag;
enabling docks does not cooperatively enroll or evict any legacy receiver.

The manager shares the daemon's collection, epochs, route gates, claims and
quarantine. Registration allocates an I/O-free owner before starting a tracked
worker. Exact-epoch concurrent requests coalesce; admission permits at most 16
parent owners. Startup is deferred and emits an added notification only once the
parent is committed, not a premature synchronous startup success. Matching,
construction, strict serial checks, version caching and watcher setup run outside
collection locks and GLib dispatch. Failures do not fall back to a legacy profile
or create a retry timer. Thread construction/start failures balance ownership.

Child controls obtain an independently owned directory FD by duplicating the
verified parent's pin inside its admitted operation, after another strict parent
serial check. They never reopen the original physical pathname. A separately
owned passive attribute FD belongs to the watcher. Retirement cannot close or
reuse the parent FD during either acquisition; subsequent parent/child cleanup
drains each independent resource. Removal waits for the parent setup worker and
its callbacks outside route gates, including a descriptor acquired just before
retirement but not yet installed in a watcher ledger.

`misc/dock_notifications.py` acknowledges `POLLPRI`/`POLLERR` readiness by seeking
and reading **only passive `mouse_connected`**. It does not open/read live
`mouse_identity` or other RF getters. Initial readiness and notifications request
verification; a repeated `1\n` is not suppressed, since it can represent a new
kernel identity/generation. Poll waits are bounded to permit query-free stop
signals. Timeouts perform no file reads, RF queries, retries or restores. Lost
watchers/HUP/unknown acknowledgement never manufacture confirmed mouse-down.
There is no automatic watcher reopen or pairing/scan.

Verification uses the existing full kernel-session adapter on workers. At most
16 verification admissions exist, with one per parent plus a coalesced dirty bit.
An admission survives result delivery and **all Future callbacks**, preventing a
blocked callback from admitting an unbounded stream of replacement jobs. Events
during verification/callback drain produce one follow-up after that drain, not
one job per notification. Identity confirmation can itself notify the passive
file; tests cover this without a blind RF polling loop. Manager shutdown is
rejected from its own registration/verification/watch workers or callbacks.

Unknown verification retains the exact registered child and serial claim, marks
it unavailable and invalidates observations. Recovery of the same kernel tuple
restores readiness without replacement/signals. Confirmed down removes only its
child; changed verified tuples retire/drain the old child before publishing a
new exact identity. A serial collision remains busy: passive notifications never
surrender a legacy or cooperative receiver, switch RF routes or restore settings.

Lifecycle hooks queue bookkeeping-only exact-identity changes. A route-coalesced
map and one pending GLib callback reconcile announcements using the actual
collection identity, not serial equality. Stale/unannounced adds/removals and
equal-looking copied identities cannot delete a newer announcement. The existing
no-argument `device_removed`/`device_added` signals represent transport replacement
as a removal/addition pair; no premature new public signal is introduced. Hooks
cover child registration/replacement and explicit forward/reverse handovers,
including failure after source surrender. Unknown state produces no removal.
Recreate clients after the pair: same-owner object-path reuse does not migrate
their cached transport/capabilities.

The logical service gains only an internal `DEVICE_ROLE='logical'` marker, not a
new endpoint. Generic persistence, suspend/resume, effect-sync, physical-interface
aggregation and effect-broadcast loops exclude logical children. Physical dock
and direct-device loops keep their existing behavior; no fake mouse persistence
fields, effect state or workers are added to the child to satisfy those loops.

`begin_close` fences watchers, parent RPCs, child sessions and pending reverse work
before shared worker snapshots/joins. Parent removal waits for child cleanup
without holding either route gate; the established dock-slot-before-receiver
order is unchanged. Child cleanup failures keep the parent ownership/claim until
explicit retry, and generic daemon quarantine cleanup never borrows managed
owners' ledgers. Raw constructor failures are retained without an automatic
same-request release retry. Watcher stop, teardown and retries are query-free.

This is software-validated guarded discovery, not default activation or firmware/
hardware acceptance. Separate opt-in settings/cohort persistence and identity-bound
announced DPI are described above. There is no automatic handover,
mouse settings restore, input grab, remapping, pairing, scan or package promotion.

## Explicit Local Settings-Only Launcher

The source-only `openrazer_daemon.local_dock_runner` is an explicit, separate
local-testing composition, not an ordinary CLI/config/package opt-in. It selects
only the managed dock parent/settings child, with early nonqueued `org.razer`
admission, isolated disabled-startup configuration, requested-only cohort loading,
owned HID monitoring and query-free joined cleanup. It neither enrolls a direct
receiver nor starts remapping or a handover. The normal daemon/physical profiles
retain their existing startup and publication paths.

The optional publication hook is internal lifetime ownership, not a public wire
API or automatic activation. Resource failure retains the process/native lease
owners in quarantine; the launcher cannot certify failed cleanup by disconnecting
or replaying work. See the [local launcher contract](naga-v3-pro-local-launcher.md).
Fake/private-bus acceptance is recorded separately; an attended live test remains
mandatory before physical acceptance or normal usage/package changes.

## Adoption And Scope Boundaries

These contracts select the design needed to start local work; they do not
by themselves implement any phase. Phase 2's internal direct-device lifecycle
foundation is complete. Phase 4's explicit session boundary, metadata parsing,
worker-owned lifecycle, metadata-only logical service and explicit async settings
with requested-only persistence and explicit cooperative receiver-to-dock transfer
are implemented, as are the actual candidate receiver and guarded asynchronous
daemon receiver registration/removal/shutdown integration and explicit held-claim
reverse handover. The guarded physical dock parent, shared bounded dispatcher,
private asynchronous daemon dock discovery/notifications and transport signals
are implemented, as are separately opted-in generation-bound settings, the selected
isolated intent cohort, and bounded identity/sequence-bound passive DPI consumption.
Phase 4's local source/software exit is complete; default activation, Phase 5
consumers, coordinated packages and physical acceptance remain gated. Type and
lifecycle tests must accompany those later integrations.
No additional physical registry profiles, pairing GUI, automatic scans, remote pins, package
versions, or existing tags are changed by this decision.

See the [implementation tracker](naga-v3-pro-dock-8k-implementation-plan.md)
and [validation record](naga-v3-pro-dock-8k-validation.md).
