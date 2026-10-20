# Accessory Probe And Teardown Harness Design

Status: Phase 2 design, 2026-10-20. The behavioral tests below land **with** the
Phase 3 fixes; this document does not claim that current accessory probe safety
is accepted. No devices need to be attached and no kernel modules are loaded.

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

Sweep all supported accessory PIDs with protocols `0`, keyboard, and mouse for
probe/remove symmetry, plus an unsupported PID for default handling. Make the
existing Firefly V2 Pro probe/remove protocol discrepancy an explicit Phase 3
regression rather than quietly altering unrelated behavior in Phase 2.

## Protocol And Relay Tests

The Phase 2 matcher tests intentionally preserve **legacy** packet/class/command
correlation and busy-as-success behavior in the direct mouse/accessory loops.
That is not permission to reuse the same policy for dock relay commands.

Phase 3 tests must add actual payload-length/storage bounds, relay slot and
identity validation, request/response matching for the characterized protocol,
busy versus successful results, timeout/unsupported errors, and RF timing. A
plain-command polling fallback is legal only on explicit unsupported, never on
malformed data, transient I/O, or busy. Exercise legacy accessory controls in the
same fake run to detect regressions to dock lighting and default input forwarding.

## Known Baseline Defects And Landing Policy

Current accessory probe publishes sysfs before binding driver data, frees state
on parse/start/attribute failure while returning the initial zero result, does
not unwind partially created attributes there, and directly returns on a required
mode-write failure. These are inspected defects, not passing hardware evidence.

Land each corresponding failing regression together with its Phase 3 ownership
fix. Keep the real-body harness extraction current when helpers are factored;
record red/green evidence locally. Never xfail/skip a required lifetime check or
mark the Phase 3 gate complete using this design document alone.

See the [implementation tracker](naga-v3-pro-dock-8k-implementation-plan.md)
and [validation record](naga-v3-pro-dock-8k-validation.md).
