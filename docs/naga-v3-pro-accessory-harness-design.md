# Accessory Probe And Teardown Harness Design

Created as a Phase 2 design on 2026-10-20. Updated 2026-10-22: the existing
accessory probe/sysfs/HID lifetime subset is implemented and validated at
`0c9f4a73`; the standalone protocol core and its sanitized harness are validated at
`a71c4a61`. Shared state was validated through `460d54db`; probe/raw/teardown
attachment and passive cached sysfs notifications are validated at `9d251dd7`.
On-demand identity/polling sessions were validated at `b805b276`. Naga-specific
scroll/DPI/lighting vectors and the Phase 3 software exit are validated at
`516a1ed9`, after separate session/parser refactors. Physical firmware acceptance
remains pending. No kernel modules were loaded or connected hardware queried.

## Source-Derived Harness

Follow `daemon/tests/test_keyboard_probe.py` and `test_mouse_activity.py`: compile
the real driver functions, structures, PID definitions, and publication macros
against fake HID/USB/sysfs/allocation/work primitives. Do not copy a corrected
probe into the harness or replace its failure branches with handwritten logic.

The initial translation unit extracts `razer_accessory_init`, probe, disconnect,
and any new attribute-publication/shared-state helpers from
`driver/razeraccessory_driver.c` and its header. Enumerate referenced attributes
and supported PIDs from source, so newly added attributes participate in every
failure-position sweep automatically. Include the real creation/error macro
where used; do not hide its behavior behind an always-successful stub.

Run with GCC and Clang, `-Wall -Wextra -Werror`, ASan/UBSan, and bounded subprocess
timeouts. The isolated source runner must reject missing compilers/skipped tests.
Use fake time and explicit barriers instead of real USB calls or sleep-based
interleavings. Strict kernel builds remain a separate check for real APIs/types.

## State And Observable Trace

Track allocations/frees, live per-interface/shared references, driver-data
pointers, HID parse/start/stop calls, each successful attribute publication, each
attribute removal, work/notification ownership, and fake pending callbacks.

At `device_create_file`, synchronously invoke a representative attribute reader:
the private pointer, initialized mutex, HID/USB identity, and supported route
state must already be valid. At removal, verify that the callback cannot escape
the device lifetime. A simulated blocked reader uses a barrier to prove that
teardown drains it before releasing backing memory.

Successful cleanup must leave no published attributes, reachable freed pointers,
queued callbacks, or unbalanced references. `hid_hw_stop` must match successful
start, never failed parse/start. Probe must return the original nonzero failure,
not a zero or a previous unrelated result. Avoid assuming that generic HID core
cleanup compensates for driver-owned sysfs or work leaks.

## Failure Matrix

| Case | Injection / expected invariant |
| --- | --- |
| Private allocation | `-ENOMEM`, no publications, starts, or retained pointers |
| Shared-state acquisition | Every allocation/ref-acquisition failure unwinds its own reference only |
| First through last attribute | Inject a distinct error at each `device_create_file`; remove only the successfully published prefix, clear private pointers, free once, propagate that error |
| Early attribute read | A reader invoked during creation sees initialized private state; no NULL/freed data |
| Parse failure | Propagate parse error; no start/stop mismatch or surviving publications |
| Start failure | Propagate start error; no stop of an unstarted interface or surviving publications |
| Required mode command | Inject failure only on existing models requiring this command; balance all ownership, preserve the error, do not introduce it for Dock Pro |
| Non-control interface | Preserve default input forwarding and interface policy; no relay/accessory controls on an uncharacterized interface |
| Successful control probe | Existing accessory attributes remain available, no extra physical mouse profile, one balanced disconnect |
| All interface detach orders | Keyboard/mouse/vendor siblings share only the correct USB parent; deleting either owner first cannot free the other's live state |
| Multiple physical docks | Shared state and queued notifications never cross between parents |
| Queued notification / relay work | Retire identity before cancellation; drain work/readers before freeing; late work cannot mutate a replaced slot or removed parent |
| Link down or unavailable | No cleanup query to a known-disconnected mouse; distinguish explicit down from transient read failure |
| Reprobe after failure | No stale pointers, attributes, slot identity, or generation from the previous attempt |

The implemented harness sweeps all 28 accessory PIDs with protocols `0`, keyboard,
and mouse, plus an unknown PID for default handling. Its tracked cleanup covers
the Firefly V2 Pro probe/remove protocol discrepancy without changing the original
Firefly probe control-interface or binding policy. Some protocol combinations
deliberately invoke probe directly for failure injection. Separately, the new
Dock Pro notification binding is intentional and narrowly role/endpoint checked;
uncharacterized siblings remain excluded.

## Protocol And Relay Tests

The Phase 2 matcher tests intentionally preserve **legacy** packet/class/command
correlation and busy-as-success behavior in the direct mouse/accessory loops.
That is not permission to reuse the same policy for dock relay commands.

`daemon/tests/test_dock_protocol.py` now compiles the complete dormant core plus
real common USB/CRC/correlation functions and polling/serial builders. Fake USB
scripts and pthread barriers cover framing, request validation, payload/storage
bounds, inventory decoding, serial grammar, link/DPI decoding, poll-value
validation, RF timing, ACK/readback serialization, and error propagation.

A plain-command polling fallback requires a fully validated device-unsupported
reply, never just an `EOPNOTSUPP` USB errno, malformed data, transient I/O, or busy.
Unknown poll encodings fail instead of becoming 500 Hz, and a successful ACK
without the requested same-family readback does not count as applied success.
Each compiler passes 140,157 cases; ten repeated GCC/Clang runs pass as well.

Slot inventory/serial syntax alone is not live model authorization, and a DPI
event does not prove a mouse identity. The command core is now used only by
explicit on-demand sysfs sessions, with repeated live slot/serial verification
and per-exchange host route fences. The applicable Naga relay commands now use
the same runner; physical framing acceptance remains pending. Continue to
exercise integrated lifetime and direct-device tests when consumers are added.

## Internal Shared-State Harness

`daemon/tests/test_dock_state.py` compiles the whole real state source/header and
the real slot/serial/notification decoders against fake kernel primitives. It
uses a controllable pending/running work model and pthread barriers, not sleeps.
Each compiler passes 31 scenario cases, including simultaneous acquisition,
sibling detach orders, independent physical parents, allocation failure, control
subscription errors, stale/malformed identity results, unknown/down distinction,
DPI invalidation, token exhaustion, blocked notifications, callback requeue,
final-reference cancellation and acquisition of a fresh instance while an old
one drains. Ten repeated GCC/Clang ASan/UBSan runs pass.

The harness verifies USB/HID pins, exact reference balance, no parent-data
overwrites, invalidation before callback waits, and no registry lock held across
work drain. Pattern-initialized stack locals also detect a short serial's
uninitialized trailing bytes. Failed current confirmation retires the cache;
stale malformed confirmation cannot clear a replacement. Work only delivers
coalesced observations in process context; it performs no RF or automatic queries.

These standalone tests accept the internal ownership contract, not real
workqueue/HID/USB scheduling. Probe attachment and notification files are covered
by the integrated harness below, not by these standalone tests alone.
The consumer must own a state reference through every call, quiesce producers
before releasing it, and unbind before removing its attributes/HID resources.
Control subscription is intentionally exclusive; notification-source ownership
is now separately exclusive as well.

## Integrated Probe/Notification Harness

The real probe, publication macro, cleanup, raw, cached readers, notification
callback and resume handler now compile together with the **whole real state
core** and bounded decoders. Kernel ref/work/device primitives are shared with
the standalone state harness; the state implementation is not stubbed out.

Each compiler now passes 1,867 accessory scenarios. This includes all old PID and
attribute-prefix cases, new shared-state/bind/open failures, both source/control
probe and detach orders, physical-parent isolation, resume invalidation and
descriptor-role checks. A descriptor scenario sweeps 12,288 combinations plus
endpoint-count/missing-endpoint cases; these are not counted as 12,288 separate
concurrency scenarios. No attributes or owned open are acquired on passthrough.

Explicit barriers block a sysfs notification, running work before its callback,
and a source raw report before its state-lock acquisition. Removal must close
gates before draining each one, retain private/shared memory and HID pins for
the required lifetime, and leave other owners usable. Named in-memory source
mutations (omitted source unbind, bypassed source gate) fail both compiler
variants; those are harness-sensitivity evidence, not baseline defects or edits
to accepted source. The current repeat checkpoint includes all five harnesses
(ten compiler variants) described here.

## Verified Session Harness

`daemon/tests/test_dock_session.py` compiles the real protocol/state/session/settings
cores, real common USB/CRC/report builders and the actual identity/polling sysfs
handlers. USB scripts assert exact commands, transactions, slot selector and
31 ms wait while the single physical command mutex is held. No permissive I/O
stub can satisfy an unexpected exchange. Each compiler passes 65,715 cases,
mostly exhaustive 16-bit rate parsing plus protocol/session scenarios.

Coverage includes strict versioned write parsing, agreeing serials around live
slot observations, only slot-1 Naga authorization, all six rates, legal plain
fallback, exact readback, errors at every session stage, preserved output on
failure, no rewrite after an unconfirmed ACK, and no I/O for a stale/mismatched
target. Route retirement at every write-session exchange boundary must stop the
next command and preserve newer down/replacement observations. A pthread barrier
proves a queued read captures its generation before waiting on the command mutex.
Readiness/no-source/link-down/no-identity checks fail without a mouse query.

The retained draft red run reproduces an extra query after the two serials
disagreed; final source stops immediately. Ten repeated runs of all ten
compiler/harness variants pass. Host-side checks and fake readback do not prove
firmware-atomic serial routing, effective 8 kHz input or physical acceptance.

## Naga Settings Vector Harness

`daemon/tests/test_dock_settings.py` extends the scripted session fixture without
copying any driver implementation. It compiles all four real cores and actual
generic sysfs handlers with the existing compat builders. Independent scripts
assert exact command/class/length/payload, including the 80-byte Smart Reel block,
all stage counts/active indices, 50,000 DPI and lighting zone/family differences.
Each compiler passes 524,646 cases; most are exhaustive value/parser sweeps, not
different race schedules. Lighting ACKs are not claimed as observed visual state.

All scalar/DPI/stage writes require exact readback, plus the runner's identity
verification. Every relevant exchange boundary is retired under test, including
both reports of thumb-grid static. Full-vector validation rejects malformed or
out-of-range input before any I/O; bounded decoder tests preserve caller output
on truncation/storage/index/coordinate failures. Partial lighting failures stop
immediately without retry/rollback. Named in-memory mutations shortening Smart
Reel or accepting truncated stages fail both compiler variants; accepted source
and working files remain unchanged. All ten variants pass ten repeated runs.

Phase 3's software gate is complete. The tests still model kernel primitives;
they do not prove physical USB/kernfs scheduling, firmware semantics, visual RGB
results or measured polling frequency. Hardware remains a later coordinated gate.

## Known Baseline Defects And Landing Policy

Before `0c9f4a73`, accessory probe published sysfs before binding driver data, freed state
on parse/start/attribute failure while returning the initial zero result, did
not unwind partially created attributes there, and directly returned on a required
mode-write failure. Those defects are now covered by the source-derived safety
harness and fixed locally; they were not accepted as passing baseline behavior.

The implemented probe regressions landed with their fix. Land each remaining
relay/shared-state regression together with its Phase 3 ownership fix. Keep the
real-body harness extraction current when helpers are factored;
record red/green evidence locally. Never xfail/skip a required lifetime check or
mark the Phase 3 gate complete using this design document alone.

See the [implementation tracker](naga-v3-pro-dock-8k-implementation-plan.md)
and [validation record](naga-v3-pro-dock-8k-validation.md).
