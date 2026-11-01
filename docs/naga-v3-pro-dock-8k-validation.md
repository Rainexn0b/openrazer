# Local Dock/8 kHz Validation Record

Started: 2026-10-20. Status: Phases 0–3 complete locally in source/software; Phase 4 in progress. This is not a
hardware acceptance or remote-upgrade approval record.

## Source And Worktree Preservation

- Baseline: `naga-v3-pro-compat-v1`,
  `26b0eeb5ed70d638fa3528851adcd5e58369a7f5`.
- Reference: `8b1b4099c5c2e5b1264001daa56f50c90c1bb154`.
- Local branch: `naga-v3-pro-compat-dock-dev`.
- Local worktree: `/home/cyril/Projects/openrazer-dock-dev`.
- Original checkout: `/home/cyril/Projects/openrazer`, still on compat with its
  original uncommitted documentation preserved. Those seven documentation files
  were copied byte-for-byte to this integration tree before tracker updates.
- Naga Control's checkout and its untracked investigation document were not
  modified by this work. Separate concurrent changes were observed there at the
  final checkpoint; they were left untouched. Re-inventory/review that repository
  before Phase 5 rather than overwriting or committing unrelated work.
- No remote refs, baseline tags, packages, services, live device modes, or input
  nodes were changed. Only installed-package/module metadata was read.

## Phase 0 Host Inventory

| Item | Observed value |
| --- | --- |
| Installed driver/daemon/client | All `3.12.1.pr2904.fix2-1` |
| Installed source stamps | All three equal baseline `26b0eeb5...` |
| Running kernel | `7.2.10-1-cachyos` |
| Available alternate headers | `6.18.55-2-cachyos-lts`; both kernel build trees/configs present |
| GCC | `16.2.1 20260810` |
| Clang | `23.1.3` |
| Loaded `razermouse` source version | `E7126168FEFE96940D57F00`, matches on-disk module metadata |
| Loaded `razeraccessory` source version | `8F05FCA690845464FB1F83A`, matches on-disk module metadata |
| Loaded `razerkbd` / `razerkraken` | Not present; no attempt made to load them |
| Build/quality tools | `cc`, `gcc`, `clang`, `make`, `mypy`, `autopep8`, `astyle`, `pylint`, `dbus-run-session` available |

Module metadata/source stamps do not prove physical recovery or input behavior.

## Baseline Tests Before Product Changes

| Suite | Result | Interpretation |
| --- | --- | --- |
| Existing focused compat suite | 55 passed, zero skips | Includes existing source-derived sanitized keyboard/activity C harnesses |
| Full daemon unit discovery | 71 passed, one error, zero skips | Reproduced known `test_notify_run_effect_edge_case_3` error |
| Client unit + historical integration module | Seven passed, 24 errors, zero skips | Every integration test fails in `FakeDevice.create_endpoint` reset with `PermissionError` before its assertions |

The client errors reproduce the known fake-driver bug: reset tries to unlink
endpoints inside a `0555` directory. Do not run the suite as root or relax the
directory permissions to hide this. The real fix and a deterministic reset
regression belong to Phase 1. Re-run all integration assertions after fixing it;
the baseline run cannot establish that those assertions would otherwise pass.

The full daemon error is the pulsate fallback's stale callback, also explicitly
scheduled for Phase 1. Neither failure is accepted as a permanent waiver.

Tests ran with an activation-free private D-Bus configuration (no service
directories), isolated HOME/XDG/TMPDIR, and fake sysfs. The historical client
module was otherwise unchanged; a validation-only subclass disables its real
udev/screensaver/autosave hooks and host group check. It uses an explicit fork
context to preserve those hooks in the historical test's child process. No
installed OpenRazer daemon could be auto-activated on that private bus.

### Durable Local Evidence

Artifacts live under the Git common directory, not the disposable test HOME:

```text
<git-common-dir>/opencode-validations/naga-v3-pro-dock-8k/2026-10-20/
```

Resolve that directory with `git rev-parse --path-format=absolute --git-common-dir`.
JSON test reports include source-file SHA-256 manifests and log hashes; keep
these local raw records for any later promotion review.

| Artifact | SHA-256 |
| --- | --- |
| `baseline-inventory.json` | `54e2de877e06f9d321c6db2e1a4ccca14764c9511f4f00d7f0c2f3f8e7931c2d` |
| `baseline-focused.json` | `3003b28b1b15b8b088d75cf36bed1dbf92fb63a9ba62d30695cc5a259b031d93` |
| `baseline-daemon.json` | `b0c23062504d68d7a6dfb9fc29b8010a2dbb8197cd74af78496ef5d1ff505610` |
| `baseline-client.json` | `76ebaa98ad36a320cf23ae9c49e384efeff03ecedd11aad12c94e9b140178471` |
| Initial `run-tests.py` | `53f6c29fc8df7fdf2a55dcb8849e171e3541a153da998fc87ffb019b592535d6` |

Each suite used `/usr/bin/python3` through that runner with its suite name,
integration worktree as `--root`, and a unique evidence `--label`. Existing
reports are never overwritten. Later runner changes require retaining the
initial version/hash and documenting differences.

## Contract And Support Decisions

The local [transport/identity contracts](naga-v3-pro-dock-contracts.md) define
the proposed additive API, model-versus-USB identity, mode policy, and support
matrix. They are implementation decisions, not published capabilities. Dock
remapping is disabled until capture/ownership gates pass. Wired 6/2-button
mappings remain outside current support rather than being silently enabled.

## Phase 1 Implementation And Results

Final tested product/test source:
`68e48ee33368b8ed1c00461b39394275829cf7fe`. Later documentation-only commits do
not change that tested source. All changes are committed only on the local
integration branch; baseline and remote references remain unchanged.

| Local checkpoint | Change and attribution |
| --- | --- |
| `32c2a078` | Preserve documentation, baseline evidence, and selected local contracts |
| `6da75010` | Shared, payload-length-aware DPI-stage decoder; adapts Dennis/karaktaka's reference protection rather than dropping payload validation |
| `3d8cb493` | Fix reproduced pulsate fallback and random-ripple dispatch; adapts Swivelgames' effect corrections/tests |
| `50b1f73b` | Reset fake endpoints in place, preserving inode and directory permissions; adapts Swivelgames' fake reset fix |
| `d6103ac9` | Persist the successfully selected stage's DPI for subsequent restore; adapts the reference behavior with failure/roundtrip tests |
| `68e48ee3` | Isolated, owned fake-daemon test fixture and source-test runner; repair obsolete client fixture assertions without changing production capabilities |

Pre-fix red regression logs are retained for DPI decoding, effect sync, fake
reset, and stage persistence. The final checks do not exclude those regressions.
The initial persistence-test attempt contained a mock setup error; its corrected
pre-fix run is `red-dpi-persistence-corrected-test.log`, which reproduces missing
persisted DPI and unchanged cached DPI rather than a test-double failure.

The shared decoder clamps to the model's existing maximum and validates the
requested prefix against both actual payload length and fixed storage before
writing any output. Truncation returns `-EIO`; the active-stage byte retains
existing semantics. Its exhaustive harness covers 262,144 response combinations
with **each** of GCC and Clang under ASan/UBSan, plus error propagation.

The stage-persistence tests cover successful writes and 50,000-DPI values,
serialization/restore, failed open/write/close, malformed payloads, unchanged
signatures, and no guessed DPI for an unselected/out-of-range active stage.
This is successful-write persistence, not an assertion that hardware readback
or physical DPI-stage behavior has been accepted on the candidate.

### Recovered Integration Coverage

Once reset was fixed, seven previously hidden, stale fixture expectations became
visible: wrong framebuffer header/layout, an unsupported wheel effect on the
Chroma fixture, outdated game/macro sysfs names, a removed macro-enable API, and
incorrect assumptions about valid M6 macros. These were corrected against
existing APIs and fixture specifications, not by expanding production features.

Wheel coverage now uses an existing V4 X fake alongside the Chroma fake. Full
frame bytes are checked, M6/single-object macro support is explicitly tested,
invalid macro payload/delete cases remain covered, and startup driver mode is
checked instead of calling a removed API. No new macro binding validation policy
was introduced. Ripple checks use bounded frame readiness and deterministic cleanup.

The reusable test fixture owns its spawned daemon, temporary sysfs, pipe handles,
readiness handshake, bounded termination, and log checks. Four negative/fault
tests cover desktop-bus refusal, unexpected ownership, spawn failure, and failed
readiness cleanup. The source runner disables service activation and host system
bus access, isolates HOME/XDG, and fails on skipped tests or an empty suite.

### Final Software Checks

| Check | Result |
| --- | --- |
| Complete isolated daemon/client source run | **122 passed, zero skips**: 84 daemon tests, 14 client/unit/guard tests, 24 client integration tests |
| Original 55 focused compat regressions | Retained and passing inside the full run; independently re-run after the DPI decoder change |
| Kernel modules, current headers | All four compile with `KCFLAGS='-Wall -Werror'`, `LLVM=1`, kernel `7.2.10-1-cachyos` |
| Kernel modules, LTS headers | All four compile with `KCFLAGS='-Wall -Werror'`, GCC, kernel `6.18.55-2-cachyos-lts` |
| C / Python formatting | Project astyle and autopep8 checks pass |
| Typing / lint | Strict client/create-fake-device mypy passes (13 files); project errors-only pylint passes |
| Python byte compilation / whitespace | Pass |
| Generated fixtures / AppStream | All 276 fixture hashes and AppStream unchanged after regeneration |
| PID metadata | All fixture PIDs present in README and udev rules; no live DeviceManager used for this metadata check |

The kernel builds used committed C checkpoint `6da75010`. Its complete driver
tree is identical to the final tested source's driver tree:
`3c5c82bdde4524c01cc5b77758fc89efdb31a89a`. The mainline Kbuild emitted a
toolchain notice: the kernel was built with Clang **23.1.1**, while the available
compiler is **23.1.3**. Compilation and strict source diagnostics passed; do not
describe the build log as warning-free or infer runtime/DKMS acceptance from it.
No modules were loaded. Binary hashes and complete logs are in the build report.

The first generation attempt used a plain archive and failed because the
generator requires `git grep`. It was repeated successfully in a disposable
snapshot with its **own Git index**. No index or generated fixture in a user
checkout was modified to make the check pass.

Reproduce the complete source test run from this worktree with:

```bash
TMPDIR=/tmp/opencode python scripts/ci/test-isolated.py
```

Do not run fake daemon integration tests directly on the desktop bus. The
historical baseline runner remains unchanged for provenance; use the new tracked
runner for the revised fixtures.

### Phase 1 Durable Evidence

These artifacts are stored beside the baseline reports in the Git common
directory described above. Test JSON includes the final source manifest/log hash.

| Artifact | SHA-256 |
| --- | --- |
| `phase1-complete-tests.json` | `c9cd9c4000fd0b1c245768f39c0806a71549cf25cabf3eeef5b00ce2c4fa568d` |
| `phase1-kernel-builds.json` | `c228010e534d71136f1b99b46685865e5d92199bbc2c06e978797df3d00e45e6` |
| `phase1-quality.json` | `09add213e81ef72620bba0c4b2365d38275ee982e6abf58332edb7d41f405c72` |
| `phase1-generation-indexed.json` | `2512c675816f52bc1ce638aaf8fb6189dbc4209b601c6445d63894686e1f4222` |

## Phase 2 Foundation Checkpoint (Historical)

At this checkpoint, protocol/profile/identity boundaries and harness design were
complete but lifecycle consolidation remained open. Phase 2 was not yet complete;
the subsequent completion record is below. Tested source at this checkpoint:
`59f34e148e46914c5dd05391e7d5baac8816e95d`. The original 122-test entry run
passed before these refactors; its source/profile inventory is preserved.

| Local checkpoint | Change |
| --- | --- |
| `560d6663` | Extract the existing packet/class/command matcher shared by mouse/accessory send loops; retain timing, five attempts, legacy busy-as-success, and error mappings |
| `bc20da7f` | Separate reusable Naga settings from physical wired/receiver policies; restrict discovery to locally defined concrete physical device classes; make endpoint registration deterministic/repeatable |
| `d46fb0d9` | Attach immutable internal route/generation records to collection registrations; add exact-record ownership checks and fake D-Bus coverage for both direct Naga profiles |
| `59f34e14` | Correct a test-fixture module-name inference issue for pylint without adding a suppression or changing coverage |

The new GCC/Clang sanitized protocol tests compile the real matcher **and both
real send loops** with fake USB/mutex/delay primitives. They exercise packet,
class, and command mismatches, all 256 response statuses, transport failures,
retry counts, and unchanged legacy correlation fields. They do not claim that
legacy busy handling is safe for a future dock relay; that policy stays separate.

Registry tests exclude imported helpers, unrelated classes, abstract classes,
profiles, private helpers, logical children, and duplicate aliases. The shared
Naga profile contains the existing settings but no direct driver-mode or input
matching policy and no receiver monitor. Physical classes retain their names,
VID/PIDs, direct mode behavior, and capability/settings values.

Internal route records distinguish direct physical IDs from explicit child,
parent-serial, and slot IDs. Per-collection registration generations and exact
record ownership reject stale replug, removed, reconstructed, and cross-collection
identities. These checks are **not yet connected to lifecycle workers**. They do
not implement serial handover, parent-child cascade removal, duplicate-serial
arbitration, or the public `getTransportInfo` contract.

The fake Naga D-Bus test uses both existing direct profiles. It verifies their
50,000-DPI limit, mode endpoints, scroll options, accepted 125/500/1000 Hz writes,
rejected 8000 Hz writes, and absence of transport metadata. It also establishes
an important baseline detail: these direct profiles do not currently advertise
the optional `getSupportedPollRates` endpoint. Client property access raises
`NotImplementedError`. The contract document now distinguishes that current
behavior from its future additive advertisement; the refactor does not add it.

The [accessory harness design](naga-v3-pro-accessory-harness-design.md) specifies
source-derived publication, allocation/attribute/parse/start/mode failures,
reference balance, sibling detach orders, queued work, and teardown checks. It
records the inspected probe defects and Firefly V2 Pro protocol discrepancy.
Its new behavioral regressions must land with Phase 3 fixes, not as xfails or
supposedly passing Phase 2 coverage.

### Validation

| Check | Result |
| --- | --- |
| Complete isolated source run | **135 passed, zero skips**; no ignored destructor exceptions or tracebacks |
| Pre-refactor physical profiles | All 276 class capability/settings inventories unchanged |
| Constructor API/settings comparison | All 276 complete constructors produce the same effective endpoint signatures/callback names and settings with I/O/workers stubbed |
| Existing compat coverage | Original 55 focused regressions retained and passing in the full run |
| Kernel modules | All four build strictly on both current Clang and LTS GCC configurations |
| C/Python formatting, errors-only pylint, strict client typing | Pass; mypy checks 13 files |
| Byte compilation / whitespace | Pass |
| Generated fixtures / AppStream / PID metadata | 276 fixture hashes and AppStream unchanged; no missing README/udev PIDs |

The API inventory uses the same validation-only script on an immutable Phase 2
entry snapshot and current source. D-Bus publication, command methods, worker
factories, and restores are stubbed before constructors run. This compares API
construction, not real transport behavior; the direct Naga fake-bus test supplies
an additional real D-Bus check. No desktop/system bus or live sysfs is used.

The first quality run found pylint could not infer `__name__` on the dynamically
constructed registry-test module. The test now uses its known module-name string;
the complete quality suite and source suite were re-run successfully. Retain
the earlier failed quality report rather than overwriting it.

Kernel builds used `d46fb0d9`; its driver tree equals final source's tree
`62aeb88c53e4531b052610786707904513ca0fd4`. The existing Clang 23.1.1 versus
23.1.3 compiler-version notice remains the only mainline build warning; LTS has
no warnings. These are compilation results, not DKMS/runtime acceptance.

### Durable Evidence

Stored alongside the earlier reports in the Git common directory:

| Artifact | SHA-256 |
| --- | --- |
| `phase2-entry.json` | `b7e2b13528b4fe12a9f33bcb178a32a381de6c148ee2c34a4f400c56dc1a968f` |
| `phase2-source-tests-final.json` | `c2c50d2bb0d140ea24e108c7ed464afc43ea6a29e49f9dedf3ef756dac7b51f7` |
| `phase2-quality-final.json` | `09add213e81ef72620bba0c4b2365d38275ee982e6abf58332edb7d41f405c72` |
| `phase2-kernel-builds.json` | `0df690f6725486c0140274ff6921bce314f3d740b7d85f0a3ba976b53b3aa724` |
| `phase2-generation.json` | `9fea22fce7aae9b4fdcda95ae5503c8e56ce9578771d0648020c7314458d5e5f` |
| `phase2-profile-api.json` | `6ddf8f991918bfd5c03d309047d01776b133b13c2eb27fb55a8fd13bd8b677da` |

### Remaining Work At The Foundation Checkpoint

Existing startup and hotplug paths still duplicate construction/registration and
hold the collection lock across blocking work. Partial-construction rollback and
owned cancellation/joins are not yet consolidated. Keep the existing entry points
until a shared lifecycle helper has explicit tests for late callbacks,
remove-during-construction, unrelated-device progress, failed construction,
serial collisions, and shutdown. Successful-path factoring and any discovered
failure-path repairs must be separately reviewable; do not claim those safety
repairs were already supplied by the profile/identity refactors.

## Phase 2 Lifecycle Completion

Completed: 2026-10-21. Status: complete locally. Final tested product/test source:
`c3d4aefa1dcd7b54e1939d227956c3845a3c455e`. This completes the previously open
lifecycle checkbox; it does not implement or accept the dock kernel transport.

| Local checkpoint | Purpose |
| --- | --- |
| `ccc1c14a` | Behavior-preserving shared construction/registration and serial-read policy; 138 tests passed |
| `8467e9ce` | Separate failure-path fix: constructor resource ownership, resource-only rollback, deferred D-Bus publication, rejected-candidate cleanup; 146 tests passed |
| `b3dd05f5` | Separate failure-path fix: generation fencing, early serial claims, per-route gates, independent owned discovery workers, cancellation/draining, safe collection membership and cleanup quarantine; 175 tests passed |
| `c3d4aefa` | Follow-up safety review: battery/ripple cancellation exits cleanly and key callback state precedes thread start; 178 tests passed |

### Ownership And Lock Boundaries

`misc/device_lifecycle.py` owns discovery generations, route gates, serial claims,
worker/in-flight bookkeeping, and rollback resources. Existing daemon entry points
adapt startup, udev, retries, registration/removal, and shutdown to those primitives.
Profiles do not own a second discovery loop or a dock-specific lifetime manager.

- An add receives its generation when observed, before the collector delay. A
  removed generation cannot return through a queued collector or retry. An
  in-flight constructor is fenced before publication and before subsequent
  construction-time sysfs commands; an already-running USB operation must drain.
- Startup and hotplug share factory and registration paths. Startup's three
  serial attempts, hotplug's single read, 2-second/15-attempt fast retry policy,
  continued 30-second retries, and unrelated-I/O error classification are retained.
- Collection locks protect bookkeeping only, not constructor/serial I/O, sleeps,
  close-time commands, persistence writes, or joins. Per-route gates serialize
  overlapping work on that route while independent routes can progress.
- The collector dispatches independent, owned workers, deduplicated per route
  generation. A slow constructor does not serialize another device in its batch.
  Retry, collector, and discovery thread-start failures release bookkeeping.
- Reserve the serial after the base serial read, before mode writes, restores,
  background services, or D-Bus publication. A collision preserves the existing
  owner and retries the other route. This is not yet automatic dock/receiver handover.
- D-Bus publication is deferred until construction and serial acceptance. Recheck
  the generation before collection commit. A signal error after a committed add
  cannot release that live registration's serial claim.
- Removal retires the generation and detaches membership before blocking cleanup.
  Retain the old serial claim until teardown drains, so a replacement cannot
  overwrite its D-Bus path. Snapshot iteration/broadcast and duplicate-key rejection
  protect the collection; generated fallback serials use a small allocation lock.
- Shutdown cancels timers and queued discovery, drains active construction and
  detached teardown, stops/joins autosave and the udev observer, then closes devices
  and saves persistence. Joins occur outside collection locks; no new workers can
  start after stopping. In-flight kernel/disk I/O cannot be forcibly interrupted.

Discovery-generation records fence attempts; registration-identity records describe
accepted collection objects. Neither record is the future public parent/slot API.
Direct-route mode recovery still uses the compat monitor and its shared mode lock;
no mode success is fabricated and no higher polling rate is advertised.

### Rollback And Failure Handling

The factory retains the allocated object if its initializer raises. It owns each
acquired effect observer, D-Bus registration, battery/key/ripple manager, and Naga
monitor before later failure can abandon it. Worker managers register rollback
before thread start; unstarted workers are not joined. Partial input-file opening
also closes its already opened prefix.

Final review added explicit quiet cancellation exits to battery and ripple
workers and moved key callback-state initialization before thread start. Three
additional pre-fix tests reproduced uncaught cancellation and missing callback
fields; these are now covered without starting real workers or reading input.
Only the lifecycle's explicit cancellation result is handled this way; unrelated
errors are not converted into successful hardware observations.

Rollback is resource-only: do not call a partially initialized subclass's normal
close routine or issue DPI/mode commands to a rejected candidate. Cleanup continues
after an individual error without hiding the original failure. Normal successful
close retains its direct-device DPI/mode behavior.

A failed unpublish or undrained resource retains its cleanup callback and serial
claim in quarantine instead of pretending teardown succeeded. Shutdown retries
that cleanup; a worker that still cannot drain remains an explicit failure, not
permission to reuse its serial. The former log-only worker-stop timeout now raises
an internal cleanup error for this purpose. This intentional failure-path change
is separately tested; a permanently blocked worker may still require process
recovery, and is not claimed as successfully stopped.

### Red/Green And Final Software Evidence

Four registration regressions first reproduced skipped cleanup for missing serial,
serial-read failure, collection-registration failure, and original-error preservation.
Three barrier-driven concurrency tests were also run on immutable `8467e9ce` and
reproduced the old constructor/removal/teardown lock failures. That archival run
only adapted the test initializer to the old daemon's original fields; it did not
change its production methods. Both red logs and the subsequent three worker
cancellation/start-order red regressions are retained.

| Check | Result |
| --- | --- |
| Complete isolated source run | **178 passed, zero skips**; no tracebacks or ignored destructor exceptions |
| Original focused compat run | **55 passed, zero skips**, independently re-run |
| Lifecycle race repeat | **16 tests x 10 runs**, all passed; 160 test invocations, not 160 distinct tests |
| Constructor API/settings inventory | All 276 physical profiles unchanged from lifecycle entry `ff95d037` |
| Generated metadata | All 276 fixture hashes and AppStream unchanged; README/udev PID checks pass |
| Quality | Project astyle/autopep8, errors-only pylint, strict client/create-fake-device mypy (13 files), byte compilation, and whitespace pass |
| Kernel evidence | No C/header/driver changes in this lifecycle work; identical previously built driver tree `62aeb88c53e4531b052610786707904513ca0fd4` |

The new tests cover delayed collectors, stale retries/replug, remove and shutdown
during construction, shutdown during detached teardown, independent collector
batch progress, serial collisions, failed cleanup quarantine/retry, signal failure
after commit, duplicate collection keys, snapshots, fallback serial allocation,
unstarted/failed worker constructors, partial file opens, cancellation before mode
writes, and autosave cancellation. No skips/xfails substitute for required checks.

The final API comparison runs complete constructors with command/publication/worker
hooks stubbed; real fake-bus tests for both direct Naga profiles also still pass.
Strict two-kernel C build evidence is reused only because the entire driver tree
is identical. The earlier Clang compiler-version notice remains documented; no
new build, DKMS install, module load, live daemon restart, or hardware acceptance
is implied by these Python lifecycle results.

### Durable Lifecycle Artifacts

Stored in the same Git common-directory evidence folder as earlier reports. The
final test JSON includes the complete tested source manifest and log hashes.
Work continued past midnight; retain the existing `2026-10-20` artifact directory
for continuity rather than moving or overwriting earlier evidence.

| Artifact | SHA-256 |
| --- | --- |
| `lifecycle-entry.json` | `aed7402b636cdb8007055ab6d9f6ac7c6ee3f19b3d17bb42ec3ca0fdd6a257f7` |
| `lifecycle-worker-final.json` (tests, quality, API comparison, generation, manifest) | `8ae022bae539811cfa1d90a8d480200ac6f4241edd1b7166807cf0b8fe85c3ba` |
| `lifecycle-worker-final-stress.json` | `f9e4a8524a0d2190df7dbeffa6b7c4302a762494e81fd77cf42531e75adacb28` |
| `lifecycle-red-registration.log` | `4bfc6b00d537f17bb31553a695076ea130f0387fcb5824059be0cbc65b1e1127` |
| `lifecycle-red-concurrency.log` | `c8748d1a64352bd994300ceee9e58ffc14b7346d0e5c7d5de6b5a07ae092d705` |
| `lifecycle-red-worker-cancellation.log` | `73f13ebdf39abc619422c2372ec391623feddb382fcae0a2789c9e75493eaca6` |

The earlier 175-test reports (`lifecycle-final-tests.json`, `lifecycle-stress.json`,
`lifecycle-quality.json`, `lifecycle-generation.json`, and `lifecycle-profile-api.json`)
are retained as intermediate evidence, not overwritten. Final tests, quality,
API comparison, regeneration, and all ten stress repeats were rerun on `c3d4aefa`.

## Phase 3 Accessory Safety Foundation

Date: 2026-10-21. Status: existing accessory probe/sysfs/HID lifetime checkpoint
validated locally; **Phase 3 remains incomplete**. Tested and built source:
`0c9f4a7395ab691f9297cf4b3eef0f2306a05f91`.

### Implementation

Private data is initialized and bound before any attribute is published. Cached
brightness defaults are set before visibility, preserving their existing values
and control-interface scope. A bounded per-interface ledger records only
successfully created attributes. Removal unwinds that exact prefix in reverse
order instead of recalculating a second, drifted model table.

This fixes partial-probe leaks, preserves the real attribute/mode/parse/start
error, and removes the free-and-return-zero failure path. An inherited `EEXIST`
file is not removed as if the failed create had acquired it. The ledger has an
explicit 64-attribute capacity, fails closed with `-E2BIG`, and currently needs at
most 32 entries per interface; capacity exhaustion is tested, not unchecked.

The same tracked cleanup fixes the old Firefly V2 Pro teardown protocol mismatch
and missing effect-attribute removals without changing probe's control selector.
Successful teardown drains sysfs, stops HID while private state remains valid,
clears driver data, then frees once. Failed `hid_hw_start` relies on HID core's
own failed-start unwind, not an invalid extra stop. Raw/input callbacks now handle
missing private data or an unconfigured input target without dereferencing NULL.

The driver still uses the existing control-interface rules, interface matching,
legacy accessory command timing/status handling, attribute definitions and creation
sequence. Normal HID forwarding and the existing synthetic PROG1 marker behavior
are preserved; no input translation, mouse model, relay file, mode bypass, or
poll-rate capability was added. Direct mouse, keyboard, and common protocol source
files remain byte-for-byte unchanged from this phase's entry point.

### Source-Derived Harness And Scope

`daemon/tests/test_accessory_probe.py` compiles the real private structure,
initialization, creation/removal helpers and macro, probe, disconnect, device-type
reader, input callbacks, raw event, and match function. PID/attribute definitions
come from source; the tested failure paths are not handwritten replacement probes.

Each compiler executes **1,751 cases** over all 28 accessory PIDs plus an unknown
PID, all three protocol values, allocation failure, every attribute-creation
position with `EACCES`/`ENOSPC`/`EEXIST`, mode/parse/start errors, ledger capacity,
double-disconnect, unrelated/raw payload handling, and missing-input callbacks.
Real type-reader calls run during publication/removal to verify initialized data.

Explicit pthread barriers exercise a reader blocked during attribute removal and
a raw callback blocked during HID quiescence. Other cases cover both sibling
detach orders on an existing multi-interface accessory and two independent Dock
Pro USB parents. They verify balanced ownership and no cross-parent interference.
No sleep-based race timing or core dumps are required.

These are fake sysfs/HID callback-drain contracts, not actual USB, kernfs, HID-core
scheduling, or firmware acceptance. Protocol combinations invoked directly in
the harness are failure-injection inputs, not expanded binding rules. Dock Pro's
existing secondary-interface exclusion is explicitly retained. There is no
interface-shared relay state or notification worker yet, so their reference and
work-cancellation cases remain pending rather than being counted as passed.

The initial red harness attempt incorrectly expected a cached brightness default
on non-control interfaces. That test assumption was corrected to preserve the
baseline scope, before any production fix. The retained corrected red run then
reproduced the actual missing-private-data publication fault with both compilers.
Use `phase3-red-accessory-probe-corrected.log` as the red evidence, not the initial
fixture-assumption failure.

### Software Validation

| Check | Result |
| --- | --- |
| Entry source run | 178 passed before product changes |
| Final isolated source run | **180 passed, zero skips**; no tracebacks or ignored destructor exceptions |
| Original compat focused suite | **55 passed**, independently re-run |
| Accessory C harness | GCC and Clang, `-Wall -Wextra -Werror`, ASan/UBSan; 1,751 cases each |
| Harness repeats | Ten runs of both compilers: 20 sanitized executions, 35,020 case invocations |
| Kernel modules, current headers | All four build with `KCFLAGS='-Wall -Werror'`, `LLVM=1`, `7.2.10-1-cachyos` |
| Kernel modules, LTS headers | All four build with `KCFLAGS='-Wall -Werror'`, GCC, `6.18.55-2-cachyos-lts` |
| Formatting / typing / lint / bytecode / whitespace | Project checks pass; strict client/create-fake-device mypy checks 13 files |
| Generated files / PID metadata | All 276 fixtures and AppStream unchanged; README/udev checks pass |
| Preserved behavior audit | Accessory declarations/creation sequence, control selector, match and command-policy functions unchanged; production daemon/client trees and direct/common driver files unchanged |

Both kernel builds use complete committed driver tree
`8da2d331b81933f67ba67472a7e17603c218a39f`, not the earlier Phase 2 C tree.
The only current-kernel build notice remains Clang 23.1.1 (kernel) versus 23.1.3
(available compiler); the LTS build has no warnings. Complete logs and module hashes
are retained. No modules were loaded or installed.

### Durable Phase 3 Evidence

New phase artifacts are under:

```text
<git-common-dir>/opencode-validations/naga-v3-pro-dock-8k/2026-10-21/
```

Earlier evidence stays in the unchanged `2026-10-20` directory. The test JSON
contains the source manifest and full log hashes; no previous evidence is overwritten.

| Artifact | SHA-256 |
| --- | --- |
| `phase3-entry.json` | `5fc3107fb9ac9d25e057b0295094bd5582b7f72bddaaae552f69b48790346e5f` |
| `phase3-red-accessory-probe-corrected.log` | `15fcf8a13c43fd399c22d2f531a44c7dba8ec2cd00efc4460050dc2a30774f74` |
| `phase3-safety-tests.json` | `c1ea63658baf9ee5cb42484dddc8cd6502be1fe7891e7fe0a49adb7c31863d47` |
| `phase3-safety-kernel-builds.json` | `eb1aa045e7cb0cd8f03304dcb1b34a4b6c4680991079732bed41e1f0badfea2d` |
| `phase3-safety-quality.json` | `581a1a88cf70384ad801988537cbdf91d8e01f6da4d9f550bb51a08a2e543d50` |
| `phase3-safety-generation.json` | `e07e6a87c794a56ee0566cad1b79da78ab688aa15f12210b34cad2398219e713` |
| `phase3-safety-stress.json` | `79f89030cf3b2d10430b8c74cdc958a52a0d5e4f9e6f97571f31229012344a71` |
| `phase3-safety-preserved-behavior.json` | `4aed70933775d1afc2ec31d3edee6ff23a369d806cd9a27c5d9ec8695c7a5d6d` |

## Phase 3 Dormant Dock Protocol Core

Date: 2026-10-22. Status: internal helpers validated locally; **not enabled dock
support**, and Phase 3 remains incomplete. Tested/built source:
`a71c4a613c479678d600cf16fb447dd3fc1714f7`.

### Isolation And Protocol Policy

`driver/razeraccessory_dock.c` and its header form a separate internal protocol
core. The accessory module links this object, but no existing probe, sysfs
attribute, raw callback, daemon, or client calls it. All existing driver source
bodies remain byte-for-byte unchanged from entry `86277bf2`; only the accessory
object link list and new core/test files changed. No interface binding, physical
lighting behavior, input forwarding, optional capability, or direct route changed.

Wire constants/builders follow the attributed immutable reference
`8b1b4099c5c2e5b1264001daa56f50c90c1bb154`: mouse transaction `0x1f`, dock-status
transaction `0x3f`, interface/index 0 and a 31 ms wait. Framing/error policy is a
local strict adaptation, **not** a change to the legacy accessory matcher or
busy-as-success policy. A transfer requires the Dock Pro VID/PID and existing
control-interface shape; callers must own the HID lifetime.

The core rejects nonzero request status/protocol/reserved/remaining-packet fields,
malformed response lengths, transaction/packet/class/command/protocol mismatches,
nonzero reserved bytes, and bad CRC. It distinguishes busy (`EBUSY`), firmware
timeout (`ETIMEDOUT`), unsupported (`EOPNOTSUPP`), other device failure (`EIO`), and
transport errors. It performs one exchange without hidden RF retries. Successful
payload bounds are checked before decoding; error replies need not contain the
success payload, but must still pass framing/checksum validation.

Slot decoding bounds both count and every record; availability must be boolean.
Stored/offline and empty identities remain inventory rather than becoming live
Naga registrations. Serial parsing is bounded to 22 uppercase alphanumeric bytes,
requires nonempty content and output capacity, and cannot emit an unterminated
string. These are syntax/inventory helpers, not serial/model authorization.
Link/DPI notification parsing bounds report sizes and discriminators and preserves
the output on unrelated/malformed reports. It does not consume input or update
any cache. A 50,000-DPI event is decoded, not treated as proof of a Naga identity.

Internal polling choices are exactly `[125, 500, 1000, 2000, 4000, 8000]`. The core
rejects all other requests and unknown response encodings instead of allowing the
legacy builders' 500-Hz default. Hyperpolling writes select the reference's live
slot `1`, not slot `0`. Readback must use the same command family and equal the
requested value. A write ACK alone is insufficient; failed readback leaves the
physical outcome unconfirmed and does not trigger an automatic rewrite.

One command-mutex critical section covers a complete polling operation, including
fallback/write/readback. A plain-family fallback requires an explicitly validated
device-unsupported reply; a USB transfer returning the *same* `EOPNOTSUPP` errno
does not authorize fallback. High rates have no plain-family write fallback.
Passing a device/command mutex does not supply lifecycle identity fencing: the
future owner must hold a stable live slot-1 Naga generation across the operation.
No requested/observed settings are cached or persisted by this core.

### Harness, Red Evidence, And Acceptance Limits

`daemon/tests/test_dock_protocol.py` compiles the **whole real core**, real report
types/constants and common USB, CRC, correlation, report construction, serial and
polling builders. Only kernel USB/sleep/mutex/device primitives are faked. Scripts
assert exact transactions, commands, indices, RF wait, live-slot arguments, and
wire checksums; they prohibit unexpected I/O rather than silently satisfying it.

Each compiler passes **140,157 cases**:

| Harness section | Cases per compiler | Coverage |
| --- | ---: | --- |
| Framing / exchange | 1,259 | Status bytes, bit corruption including reserved, lengths, correlation, request/route checks, send/receive errors, output handling |
| Bounded decoding | 72,797 | Slot count/length combinations, serial length/capacity/byte grammar, exact-size notification buffers under ASan, link states, poll byte/length combinations |
| Polling | 65,554 | Six choices/readbacks, explicit unsupported fallbacks, all other 16-bit requests rejected without USB |
| Error policy | 546 | Device/USB errors, malformed unsupported replies, no forbidden fallback, unconfirmed/mismatched readback |
| Serialization barrier | 1 | Blocked write ACK with a contending reader; one writer/readback critical section before the reader |

GCC and Clang use `-Wall -Wextra -Werror`, ASan/UBSan, and pthreads. Ten repeats of
both variants pass: 100 harness section executions and 2,803,140 case invocations.
The large case count includes exhaustive deterministic input sweeps; it is not a
claim of that many different concurrency schedules or of physical USB coverage.

Retained red evidence is against the **new local draft**, not defects claimed in
the compat baseline: `phase3-relay-red-protocol.log` reproduces the split command
lock and USB-errno-authorized fallback, and `phase3-relay-red-reserved-framing.log`
reproduces acceptance of a corrupted reserved byte. Both compiler variants failed
before the corresponding local fixes. Earlier harness bring-up logs retain a
test-only static-assert macro mismatch and off-by-one serial fixture; those are
not product-defect evidence. Final source/fixture manifests and green logs are
retained separately and earlier artifacts were not overwritten.

No shared references, identity generations, notification worker, sysfs controls,
probe attachment or teardown integration exist yet. Their ownership tests remain
pending. Fake USB models the kernel helper's error contract; no actual firmware
has accepted the strict framing, transactions, polling choices or readbacks yet.
This checkpoint does not enable docked Naga functionality, establish effective
input frequency, validate plate mapping, or permit installation/promotion.

### Full Software Checks And Durable Evidence

| Check | Result |
| --- | --- |
| Entry source run | 180 passed before protocol work |
| Final isolated source run | **182 passed, zero skips**, no tracebacks or ignored destructor exceptions |
| Original compat focused suite | **55 passed**, independently re-run |
| Existing accessory lifetime harness | Both compilers still pass 1,751 cases each |
| Both kernel/header configurations | All four modules build with `KCFLAGS='-Wall -Werror'`; current kernel with Clang/`LLVM=1`, LTS with GCC |
| Project quality checks | C/Python formatting, strict client/create-fake-device typing, pylint, byte compilation and whitespace pass |
| Generated artifacts / metadata | All 276 fixtures and AppStream unchanged; README/udev PID checks pass |
| Source-preservation audit | All existing driver bodies, production daemon/client, installed metadata and packaging trees match phase entry; compat branch/tracking ref and v1 tag remain `26b0eeb5` |

Built driver tree: `e2f4c07f00dc62402edcdbf4257b9d0941f7c014`. Kernels:
`7.2.10-1-cachyos` and `6.18.55-2-cachyos-lts`. The only current-kernel notice is
the existing Clang 23.1.1 (kernel) versus 23.1.3 (available) version difference;
the LTS build has no warnings. Complete build logs and all module hashes are
retained. No package was installed, module loaded, daemon restarted, hardware
operation performed, or implementation commit pushed.

New artifacts are under
`<git-common-dir>/opencode-validations/naga-v3-pro-dock-8k/2026-10-22/`.

| Artifact | SHA-256 |
| --- | --- |
| `phase3-relay-entry.json` | `d121ca736eb4902cdedad2e829f7b44f991d71b2d9da3eeb1cab6786f3c3e24e` |
| `phase3-relay-red-protocol.log` | `6178a1262d55e8f4e2706090c585c60f03dfb3fa7d6c54dba1824e2a58514685` |
| `phase3-relay-red-reserved-framing.log` | `859bf7c0a0b08aa0a2052c1cbafa6b5a93d0836cd398ec23fc034762ff541032` |
| `phase3-relay-tests.json` | `21c76b3cddbf695bfe3e4f754070fa6b029270649c2d8f9cedcb9a9efe245964` |
| `phase3-relay-kernel-builds.json` | `4ade0004e65e1213fcf06dc2d00654dac59e0f0f109be45429cc01ecfb6275b1` |
| `phase3-relay-quality.json` | `581a1a88cf70384ad801988537cbdf91d8e01f6da4d9f550bb51a08a2e543d50` |
| `phase3-relay-generation.json` | `803676d487e66794371233a4c4b9ea042bfc25b6f1060a9307b840de1ba72c73` |
| `phase3-relay-stress.json` | `a8b52bdd7a759f6c5c7d884050f29f2a6029273d49bfbdc6d2585b63ef2a3a84` |
| `phase3-relay-preserved-behavior.json` | `7e63c2c9bb180a5e05d6bbef7f698aa1823118b6a1928830adbeb96ce298af3a` |

## Phase 3 Internal Shared-State And Identity Cache

Date: 2026-10-22. Status: dormant ownership core validated; **Phase 3 remains
incomplete**. Implementation commits: `a936184f` (new core) and `460d54db` (failed
confirmation invalidation). Final tested/built source:
`460d54dbef81e724f3aa6f9775d3344702ebc3ca`.

### Ownership And Observation Policy

`driver/razeraccessory_dock_state.c` and its header implement an internal registry
keyed by the actual USB parent pointer. Every interface acquisition owns one
reference; each shared object pins that USB device. The registry does not hold a
hidden extra reference, and USB-parent driver data is never borrowed/overwritten.
The final reference unlinks the object under the registry mutex, then closes the
producer gate, drains work and releases pins **outside** that mutex. Concurrent
acquisition during old-state draining gets a new instance, not the retiring one.

An exclusive control subscriber pins its HID device. Separate lifecycle and
notification mutexes allow teardown to invalidate the cache before waiting on
a blocked callback, while preventing a new binding until the old work is drained.
The worker never takes the lifecycle/registry mutex. Producers queue under the
state spinlock and cannot schedule after unbind closes the gate. Notifications
coalesce change flags, take a current snapshot in work context, and perform no RF
traffic. The caller must own its reference, quiesce producers before put, and
unbind before removing control attributes/HID resources; callbacks cannot drain
themselves by calling bind/unbind/put.

Cache tokens contain a module-lifetime instance plus per-object generation.
Link transitions, invalidation, control detach/rebind and identity replacement
retire old tokens and clear serial/model/DPI. Repeated unchanged observations do
not create spurious identity generations. Exhaustion never wraps into stale
authority: the object becomes inactive and unusable until a fresh instance can
be allocated. The instance counter also fails closed on exhaustion.

Link-up alone grants no identity. Confirmation accepts only already validated
slot/serial/slot replies with matching, available slot-1 PID `00e8` and a nonempty
bounded serial. Other models/slots remain unsupported. A changed serial retires
cached DPI; identical serial reappearance after link-down still requires a new
generation. DPI is accepted only for the confirmed observation and within
`1..50000` on each axis; it never changes pending application intent or persistence.
A failed current confirmation makes the prior cache **unknown**, not confirmed
down. A late malformed confirmation cannot invalidate a replacement generation.
Failed transfers that never reach confirmation still require adapter invalidation.

These are host cache guards, not firmware-atomic identity proof. Matching PID
inventories cannot detect an unreported same-model swap between USB queries. A
successful instantaneous token check is **not** a lease over later USB traffic.
The future live adapter must establish serial stability, fence queries/settings
on both sides of I/O, and verify identity/readback before reporting applied success.

### Tests And Retained Red/Green Evidence

`daemon/tests/test_dock_state.py` compiles the entire real state core/header plus
the real bounded decoders. Fake kernel list/refcount/USB/HID/work primitives
track lifetime ownership; pthread barriers exercise blocked callbacks and pending
versus running work. No USB, kernel modules, service activation or sleep-based
race timing is involved. GCC/Clang use `-Wall -Wextra -Werror`, ASan/UBSan and
`-ftrivial-auto-var-init=pattern`.

Each compiler passes **31 scenario cases** across seven harness sections:

| Section | Cases | Main checks |
| --- | ---: | --- |
| References/subscription | 9 | Failed allocation, shared parent, distinct parents, both sibling detach orders, exclusive binding, eight simultaneous acquisitions |
| Identity | 13 | Link versus live identity, serial replacement, unknown versus down, slot/model rejection, parse errors and cross-instance tokens |
| Blocked notification | 2 | Tokens invalidated before waiting; HID pin retained through callback drain; other parents can acquire/release |
| Final release/reacquire | 1 | Queued/running work cancellation without registry lock; new instance survives old-instance cleanup |
| Requeue | 1 | Changes while callback runs are delivered by a later coalesced notification; old snapshots have stale tokens |
| Deferred confirmation | 2 | Delayed valid/malformed results and DPI cannot alter same-serial reconnect or replacement after rebind |
| Exhaustion | 3 | Invalidation, link transition and identity replacement fail closed at generation saturation; instance exhaustion rejected |

The small scenario count includes many assertions and explicit interleavings;
it is not an exhaustive scheduler exploration. Each compiler balances 31 state
allocations and 38 work drains across the seven sections. Ten repeats pass with
both compilers: 140 section executions, 620 scenario invocations. The earlier
140,157-case protocol and 1,751-case accessory lifetime harnesses still pass.

Red logs describe **new local draft issues**, not compat baseline regressions:

- `phase3-state-first-harness.log`: generation saturation cleared identity but
  failed to return overflow or deactivate the object.
- `phase3-state-red-padding-exhaustion.log`: pattern initialization exposed copied
  uninitialized serial-tail bytes; this serial assertion masks the later exhaustion
  test in that run, so the first log is the exhaustion evidence.
- `phase3-state-red-confirm-invalidation.log`: the initial API left a valid old
  identity after malformed current confirmation, relying on future adapters to
  invalidate it. The separate failure-path commit now does this inside the core.

Both compiler variants reproduce the corresponding red assertions and pass with
the final source. Initial `phase3-state-tests.json`, `phase3-state-stress.json`,
and `phase3-state-kernel-builds.json` remain retained for `a936184f`; acceptance
uses the separately named **final** reports for `460d54db`, not those earlier runs.

### Validation And Remaining Attachment Gates

| Check | Final result |
| --- | --- |
| Entry source run | 182 passed |
| Complete isolated source suite | **184 passed, zero skips**, no tracebacks/ignored destructor exceptions |
| Original compat focused suite | **55 passed**, independently re-run |
| Shared-state harness | Both compilers pass all 31 cases and ten repeats |
| Both kernel builds | All four modules build with `KCFLAGS='-Wall -Werror'`, current kernel Clang/`LLVM=1` and LTS GCC |
| Quality checks | Project C/Python formatting, strict client/create-fake-device typing, pylint, bytecode and whitespace pass |
| Metadata | All 276 fixtures/AppStream unchanged; README/udev PID checks pass |
| Preservation | All pre-existing driver bodies, production daemon/client, metadata and packaging trees match this checkpoint's entry; baseline refs/tag unchanged |

Built driver tree: `941643f50cf1ee0a8cc063c0999d4339b171abf4`. Both
`7.2.10-1-cachyos` and `6.18.55-2-cachyos-lts` were rebuilt at the final source.
The current-kernel notice remains Clang 23.1.1 versus 23.1.3; the LTS build has
no warnings. Logs and hashes for all four modules per configuration are retained.

Only the new core/test and accessory object link list changed. There are still
**no probe, raw-event or sysfs callers** of the state core, no new bindings,
notification files or dock capabilities. Real probe acquisition/unwind, interface
role/open/close ownership, actual notification publication/draining, live serial
stability, settings fencing, and firmware acceptance are next gates. This fake
state harness does not substitute for source-derived probe/teardown integration
tests or physical HID/USB workqueue acceptance. No install, load, daemon restart,
hardware operation, implementation push or baseline promotion occurred.

Artifacts remain under
`<git-common-dir>/opencode-validations/naga-v3-pro-dock-8k/2026-10-22/`:

| Artifact | SHA-256 |
| --- | --- |
| `phase3-state-entry.json` | `411823f99d14a0487aae1f5fcc0d6e77f163649a5d437d1fb55430418d98e89f` |
| `phase3-state-first-harness.log` | `b9f405176c42f028a71c67af18af4d3fc97129dab45974a948541e3161fcbb95` |
| `phase3-state-red-padding-exhaustion.log` | `2211d241aaf149b3638f5fb8ce8b46da028237b174d7ccc79ab02c6d64b0fad7` |
| `phase3-state-red-confirm-invalidation.log` | `1e5111e00c79af30890214aa5a0c11b9c8780263b637c06fe42d3f7521c1013f` |
| `phase3-state-final-tests.json` | `90e27fb26b63b9cb0dd8cd215905ce94ac9b2cc02c1a293320aa79b74d014936` |
| `phase3-state-final-kernel-builds.json` | `a6e8239e0936aefe299bac0882704fddf412839245c69a2405fd810aa330420d` |
| `phase3-state-final-quality.json` | `581a1a88cf70384ad801988537cbdf91d8e01f6da4d9f550bb51a08a2e543d50` |
| `phase3-state-final-generation.json` | `32c69438ff079455a6e88f2f37c6efc3cd08f8e7097009985adc7ba9edda1e0e` |
| `phase3-state-final-stress.json` | `960afc9629f052dc08765fb3957342bc7f2ca99e249569c90b7dd61b96d42d36` |
| `phase3-state-final-preserved-behavior.json` | `cd218336ca5bcb083364c4137bd40109b3a0765e95bbadabfa95eb89a72f27ec` |

## Phase 3 Passive Notification Attachment

Date: 2026-10-22. Status: probe/raw/teardown attachment and passive observation
files validated locally; **Phase 3 remains incomplete**. Tested/built source:
`9d251dd76e968fa78de0d5bf846abe646075381c`.

### Intentional Additions And Ownership

Dock Pro control remains interface 0 with the existing control-protocol rules.
The accessory matcher now also accepts **only** interface 1 with exactly one
interrupt-IN endpoint `0x82`, following the immutable reference's notification
route. It does not copy the reference's blanket sibling claim: unexpected
interfaces and keyboard passthrough interface 2 remain with generic HID. This
binding change is intentional functionality, not a behavior-preserving refactor.
The descriptor shape still needs physical acceptance; other shapes fail closed.

Both owned roles acquire the USB-parent-shared state before publication/start.
Only control publishes accessory files. Only the notification role acquires a
keepalive `hid_hw_open`, after successful start and exclusive source binding.
An open failure fails probe with the original error; it is not silent stale
notification support. Successfully owned opens close once, before HID stop.
Failed parse/start are not stopped as though they had succeeded.

Shared state now has a separate exclusive, pinned notification source. Source
ownership and cache updates are checked atomically under its spinlock. Clearing
the source gate before close/stop prevents an already-decoded retiring raw event
from reviving the cache using a fresh control generation. Notification-source
loss invalidates observations to unknown, without a mouse query. Control removal
closes its subscriber gate and drains work **before** removing notification files.
The interface retains its state reference/private pointer until sysfs and raw
callbacks drain. Failed acquisition, publication or binding unwinds only owned
resources, never an existing sibling's subscription/source or inherited file.

Raw link/DPI notifications are processed without requiring a configured input
target, return `0` for normal HID forwarding, and do not enable input translation.
The existing PROG1 marker behavior and other accessory bindings/controls remain.
Resume/reset-resume invalidates cached state without RF, including non-control
resume callbacks. Non-dock resume is a no-op.

### New Passive Sysfs Contract

Two additive read-only (`0440`) files are published on the control interface:

| File | Read result | Meaning |
| --- | --- | --- |
| `mouse_connected` | `1\n` or `0\n`; `EAGAIN` while inactive/unknown | Cached RF link observation only, not live recognized slot/serial authorization |
| `mouse_reported_dpi` | `x:y\n`; `ENODATA` without confirmed identity and valid DPI | Passive observation belonging to the current host generation |

Their readers issue **no USB/RF commands**. Notifications are delivered from the
state worker, never directly from raw interrupt handling. The driver does not
yet perform live identity confirmation, so ordinary bring-up cannot populate a
trusted DPI cache. Positive DPI reader tests inject already-validated fake
slot/serial observations through the real confirmation core, not hardware.
Link-up alone does not authorize mouse registration, remapping, or settings.

The generator and Dock Pro fake fixture gain only these two read-only empty
unknown placeholders. Ordinary files cannot emulate `EAGAIN`/`ENODATA`; the empty
values are not confirmed-down data. All other 275 fixtures and AppStream remain
unchanged. Generated output reproduces all 276 candidate fixtures exactly.
All 276 Python method/settings inventories still match entry: no new public
D-Bus/client capability or profile was advertised by adding these files.

### Integrated Failure/Concurrency Harness

`daemon/tests/test_accessory_probe.py` now compiles the real probe, initialization,
creation macro, cleanup, disconnect, raw/input, cached/type readers, notification
callback and resume handler together with the **entire real state implementation**
and bounded decoders. It shares kernel-primitives fakes with the standalone state
test, not a fake replacement for state ownership.

GCC and Clang each pass **1,812 scenarios**, retaining the original 28 supported
PIDs plus unknown and the automatic attribute-failure sweep. There are now 52
referenced attributes; the maximum owned per interface remains 32. A role scenario
checks 12,288 interface/protocol/endpoint-address/transfer-type combinations plus
endpoint count and missing-endpoint cases. These descriptor combinations are
assertions within a scenario, not thousands of distinct concurrency schedules.

Additional cases cover both source/control probe and detach orders, multiple
physical parents, private/shared allocation, inherited `EEXIST`, all control
attribute-prefix failures with a live sibling, exclusive control/source conflicts,
generation saturation on binding, parse/start failures and exact open-error
propagation. Early readers and queued work run before parse/start completion.
All success/failure cases balance private/state/USB/HID ownership and leave parent
driver data untouched.

Barrier cases block a notification callback, work before its callback, or a raw
source report before state-lock acquisition. Teardown must invalidate gates
before waits, retain backing memory/pins as needed, and drain before freeing.
A late source report after source unbind must leave the surviving controller
unknown. The test runs no RF/USB helper; unexpected command paths cannot be
satisfied by permissive transport stubs.

Named **in-memory source mutations** verify harness sensitivity: omitting source
unbind fails the close-order ownership assertion; bypassing the source-ownership
check fails the unknown-cache assertion after the blocked raw callback. Both
compiler variants reject both mutations. These are deliberate fault injections,
not defects claimed in the compat baseline or accepted source, and no working
files were mutated. The earlier first-harness log predates seven extra cases;
the accepted final manifest/logs contain all 1,812.

### Full Validation And Limits

| Check | Result |
| --- | --- |
| Entry and final isolated source suite | **184 passed, zero skips**; same unittest method count, expanded C harness coverage; no tracebacks/ignored destructor exceptions |
| Original compat focused suite | **55 passed**, independently re-run |
| Sanitized accessory/state/protocol harnesses | GCC and Clang, all passing: 1,812 accessory scenarios, 31 standalone-state scenarios, 140,157 protocol cases per compiler |
| Repeats | Ten runs of all six compiler variants; 60 unittest invocations; 36,240 integrated accessory scenario invocations |
| Both kernel configurations | All four modules build with `KCFLAGS='-Wall -Werror'`, current kernel Clang/`LLVM=1` and LTS GCC |
| Project quality | C/Python formatting, strict client/create-fake-device mypy, pylint, bytecode and whitespace pass |
| Python API/settings inventory | All 276 profiles unchanged |
| Generation | All 276 candidate fixtures/AppStream reproducible; only the two-file Dock Pro fixture delta from entry; README/udev checks pass |
| Preservation audit | Existing attribute declarations/creation order, accessory command policy, direct/common/protocol source, production Python APIs, installed metadata and packaging preserved; baseline refs/tag unchanged |

Built driver tree: `a785a7bab976e3fb6fc0052533acb4af03dc14a5`. Builds use
`7.2.10-1-cachyos` and `6.18.55-2-cachyos-lts`. The only current-kernel notice is
the existing Clang 23.1.1 versus 23.1.3 version difference; LTS has no warnings.
Full logs/module hashes and the 433-file tested source/script/fixture manifest
are retained.

No install, module load, daemon restart, physical hardware operation,
implementation push or promotion occurred. Fake primitives do not establish
actual kernfs/HID/workqueue scheduling or firmware behavior. Live serial stability,
identity-fenced relay settings, 8 kHz controls, scroll/lighting relay behavior,
physical plate input acceptance and daemon/client integration remain pending.
No automatic pairing/scanning, child discovery or input grabbing was added.

Artifacts under
`<git-common-dir>/opencode-validations/naga-v3-pro-dock-8k/2026-10-22/`:

| Artifact | SHA-256 |
| --- | --- |
| `phase3-attachment-entry.json` | `94fa0fbdda2fb13cf28765c4633b51b99fe8fc518e207acd3aab4b4b7736aee5` |
| `phase3-attachment-mutation-source-unbind-omitted.log` | `82642b921b7819a3d8c2ef4db389607d547d0c381d5c7ab1f598b84223f25a4a` |
| `phase3-attachment-mutation-source-gate-bypassed.log` | `906f48f940d2619a7178f2702f89f1bdd0c07c021d06b2f1310ea82fe99be703` |
| `phase3-attachment-tests.json` | `5182e5333c5325eea86428ad7f98852c9fcd654597428706fa4d01e3cd821517` |
| `phase3-attachment-kernel-builds.json` | `c46b44d755008a9fc0ad607d7d59ad9f8d0f0bb2dd0e5f7d361f4d5ac933e53c` |
| `phase3-attachment-quality.json` | `581a1a88cf70384ad801988537cbdf91d8e01f6da4d9f550bb51a08a2e543d50` |
| `phase3-attachment-generation.json` | `6f7608235c4b5d1aab78554b6b9f3536ebaf3317143bae54f80e06d464a41fe2` |
| `phase3-attachment-stress.json` | `d030ab59c99eaf6d2e39f33ffa1b295e3fc7a7a7ed69954f9eafcefbb4022bcb` |
| `phase3-attachment-profile-api.json` | `98e60c0efab2f420dc09daee261342ec47466e52573ba65e030ff7f3741b72f1` |
| `phase3-attachment-preserved-behavior.json` | `30e87d80b2bb865ea8cd0c659eefcdde872f77cd1330f21fbe1fcb2f2de8c3df` |

## Phase 3 Verified Identity And Polling Sessions

Date: 2026-10-22. Status: candidate kernel identity/polling path validated in
software; **Phase 3 is not complete and hardware is not accepted**. Separate
lock-only refactor: `dc8f43f4`. Final functionality/test source:
`b805b276c070b6c59ae099c13db06b231a0b9008`.

### Session And Exposure Contract

The refactor exposes composable locked protocol bodies while preserving the
existing wrappers' validation, wire/status policy, mutex boundaries and return
values; all six previous sanitized variants pass at that commit. Functionality
then adds an optional before/after exchange guard and
`driver/razeraccessory_dock_session.c`, without changing legacy accessory/direct
command policy.

Identity verification is explicit and ordered:
`slots → serial → slots → serial → slots`. Each inventory must recognize an
available slot-1 Naga PID `00e8`; unknown/offline/other models stop before further
relay traffic. Both bounded serial reads must agree. An explicit cached link-down,
wrong control owner or missing notification source blocks queries. The read's
entry generation is captured **before** waiting on the physical command mutex,
not silently re-captured after queued work becomes stale.

The same mutex serializes the whole session against physical accessory commands.
Host route guards run before and after each exchange, including fallback and
poll readback. A write requires a current confirmed serial/token target, fresh
identity verification, exact same-family rate readback, and fresh identity again
before success. A validated unsupported device reply alone permits plain-family
fallback; retirement after that reply still blocks the fallback. No automatic
retry, rewrite, rollback, cache persistence or requested-intent mutation is added.
Failure after a write means **unconfirmed physical outcome**, not applied success.

New control-interface contracts, specified with the feature in the contract
document and real C tests, are:

| File | Mode | Text |
| --- | --- | --- |
| `mouse_identity` | `0440` | `1:instance:generation:1:00e8:SERIAL\n` |
| `mouse_poll_rate` | `0660` | `1:instance:generation:1:00e8:SERIAL:RATE\n` on read/write |

Writes optionally omit the single terminal LF, but must retain canonical nonzero
decimal tokens, schema/slot `1`, logical PID `00e8`, uppercase alphanumeric serial
(1–22 bytes), and one of `125/500/1000/2000/4000/8000`. Bare rates, extra fields,
coerced/signed/overflowing numbers, embedded NUL and unknown encodings fail; there
is no 500-Hz default. Reads return identity with the observation, so a future
child consumer must reject a tuple for another serial rather than adopt it.
Invalid requested targets do no I/O and do not clear another valid observation.

Probe readiness gates the new handlers. No probe, notification worker, raw,
resume or cleanup path starts a query; the two previous passive readers remain
byte-for-byte unchanged. Identity invalidation also notifies the new identity
file from work context. Only the new explicit sysfs handlers invoke sessions.
Physical dock serial/mode/VID:PID and normal HID forwarding remain unchanged.

Kernel instance/generation tokens are module-lifetime guards, not persistent
authorization or the future daemon's public generation. Consumers must discard
them on topology/module/bus-owner changes and retain independent serial/parent
lifecycle fencing. Finite USB exchanges cannot eliminate an **unreported
same-model swap between messages** or undo a command already sent. Host checks
are neither firmware-atomic serial addressing nor proof of effective 8 kHz input.

### Real-Source Harness And Draft Red Evidence

`daemon/tests/test_dock_session.py` compiles all real protocol/state/session cores,
common USB/CRC/correlation and command builders, plus the actual new sysfs handlers.
Scripted USB asserts exact commands/transactions/live-slot arguments and 31 ms
waits while the physical mutex is held, rejecting unexpected I/O. Kernel refs,
work and device primitives use the shared fake model. GCC/Clang use
`-Wall -Wextra -Werror`, ASan/UBSan, pattern-initialized locals and pthread barriers.

Each compiler passes **65,715 session cases**:

| Section | Cases | Coverage |
| --- | ---: | --- |
| Parser | 65,552 | All 16-bit rates and canonical schema/target syntax; additional bound/overflow assertions |
| Success/fallback | 25 | Coherent sysfs output, all six choices, valid plain fallback and high-rate fallback rejection |
| Failures | 83 | Every identity/poll/post-verification stage, USB/status/checksum errors, wrong/offline models, serial disagreement/replacement, exact readback, preserved outputs/cache policy |
| Route fences | 54 | Retirement at every write-session exchange boundary, newer identity preservation, blocked fallback, known down, no source, not ready and unconfirmed identity |
| Queued read | 1 | Explicit pthread barrier: old generation captured before waiting cannot adopt a new identity after acquiring the mutex |

The integrated probe sweep expands automatically to **1,822 cases** per compiler
with 54 referenced attributes, maximum 32 per interface. It retains both detach
orders, failure-position and callback-drain tests. Standalone state (31 cases)
and protocol (140,157 cases) still pass unchanged expectations.

`phase3-session-red-serial-stop.log` reproduces a **new draft** issuing an extra
status query after two serial reads disagreed, with both compilers. Final source
rejects immediately, and the same scripted USB test passes. The first bring-up
log also records GCC rejecting a mixed signed/unsigned sysfs return expression;
it was fixed before the corrected two-compiler behavioral red run. These are not
compat baseline defects. The refactor-only log is retained separately.

The extensive count is mostly deterministic parser/decoder input sweeps, not
independent concurrency schedules. No real USB, kernfs, HID scheduling or firmware
has been exercised. The session handler assumes the adapter's real sysfs active
reader/HID/state lifetime; integrated probe tests separately validate its cleanup
contract. Multiple RF waits and bounded USB timeouts can block a caller: future
daemon work must run outside collection locks and the D-Bus dispatch thread, not
as automatic mouse-activity polling.

### Full Validation And Remaining Gates

| Check | Result |
| --- | --- |
| Entry isolated suite | 184 passed |
| Final isolated suite | **186 passed, zero skips**, no tracebacks/ignored destructor exceptions |
| Original compat focused suite | **55 passed**, independently re-run |
| Repeats | Ten runs of all eight GCC/Clang harness variants (80 unittest invocations); session cases alone total 1,314,300 invocations |
| Kernel builds | All four modules build with `KCFLAGS='-Wall -Werror'` on current Clang/`LLVM=1` and LTS GCC configurations |
| Quality checks | Project C/Python formatting, strict client/create-fake-device mypy, pylint, bytecode and whitespace pass |
| Python API/settings inventory | All 276 physical profiles unchanged |
| Generated metadata | All 276 candidate fixtures/AppStream reproducible; only Dock Pro gains the two additional empty session placeholders; README/udev checks pass |
| Preservation audit | Direct/common drivers, legacy accessory commands, previous attributes/passive readers, interface matching/raw/resume and production Python APIs unchanged; baseline refs/v1 tag preserved |

Built driver tree: `189b14350b3704c33c30f53e8d79f69f304bed43`, rebuilt at the
final feature source against `7.2.10-1-cachyos` and `6.18.55-2-cachyos-lts`.
The only current-kernel notice remains Clang 23.1.1 versus 23.1.3; LTS has no
warnings. Module/log hashes and a 436-file tested source/script/fixture manifest
are retained. Fake files cannot emulate session errors/validation or RF traffic.

Phase 3 still needs Naga-specific scroll-v2/Smart Reel, DPI configuration and
applicable lighting relay commands with equivalent fencing/regressions. Public
dock transport metadata, daemon/client children, handover, persistence and input
remapping are still absent. Physical protocol/rate/plate acceptance, packaging,
installation and remote promotion remain separately gated. No packages/modules
were installed/loaded, daemon restarted, hardware operated or implementation
commits pushed.

Artifacts under
`<git-common-dir>/opencode-validations/naga-v3-pro-dock-8k/2026-10-22/`:

| Artifact | SHA-256 |
| --- | --- |
| `phase3-session-entry.json` | `2d89cf362afb5f9909bab65a16f49a19fdb1cd9b721cb5e669ba16a9b7cfc3bb` |
| `phase3-session-refactor-tests.log` | `ddc92db972c0422044203a2342abb8096198f03e489c8778b3d0b79c98463c17` |
| `phase3-session-red-serial-stop.log` | `950adb42d5908d928baa47349d95cd5512b0cb744274893a743b4be8ac2041b9` |
| `phase3-session-tests.json` | `07f12c0dd48e4ef6af214c271a7a62a50a83266a1ce6ad1c0b9a45ad1643e386` |
| `phase3-session-kernel-builds.json` | `dbf3072a24fb5d23b2e1310b33fcd393dd071a4d98830b6eed48f5882316ed2e` |
| `phase3-session-quality.json` | `581a1a88cf70384ad801988537cbdf91d8e01f6da4d9f550bb51a08a2e543d50` |
| `phase3-session-generation.json` | `92b0388545adb947495fa887ed30afedbe6d777d4fab10f75c5f300aa84a939c` |
| `phase3-session-stress.json` | `5f25cb13b7946d2d2b9abcce58de8c434108d38c14cb83eb7b071833b03b4660` |
| `phase3-session-profile-api.json` | `19399175d982ff460fd004d80f6d5807233c9c9d9b6e31b06d8ff9213b09cc69` |
| `phase3-session-preserved-behavior.json` | `3e75cd4b22b0399fba5fb645b82bed3fa32d7d7b3427daa5193df2c6f5855464` |

## Phase 3 Settings Relay And Software Completion

Date: 2026-10-22. Status: **Phase 3 source/software exit complete**; hardware
acceptance remains pending. Final tested/built source:
`516a1ed9fb88c3243f3627bc7679db7ca6f6a995`. Separate preceding refactors are
`7b521919` (one guarded session transaction runner) and `21d1aa94` (shared
canonical target header/serial parsers). Both retain prior session expectations
before the new settings implementation is added.

### Implemented Candidate Kernel Settings

`driver/razeraccessory_dock_settings.c` reuses the compat command builders and
immutable reference wire policy for the recognized slot-1 Naga V3 only. The
direct/common/protocol/state sources are byte-for-byte unchanged from this
checkpoint's entry. There is no older-mouse/scroll-v1 fallback or raw caller
control of commands, LED IDs, packet length or storage selectors.

- **DPI:** exact `100..50000` X/Y coordinates, never silent clamp/wraparound.
- **Stages:** exactly 1–5 pairs plus a valid active index; bounded seven-byte wire
  records with checked indices, storage and length. No truncated/extra input is
  silently dropped. All stage counts and active indices are exercised.
- **Scroll:** v2 `0..2` mode, boolean acceleration and the Naga V3 Smart Reel
  setter's full **80-byte** argument block; no v1/default downgrade.
- **Brightness:** separate thumb-grid/wheel/logo controls with exact bounded
  value readback and storage/LED correlation.
- **Lighting:** applicable none/static/spectrum/breath/reactive effects, wheel/logo
  wave, and bounded one-row/three-column custom frames. Thumb-grid static sends
  the compat mode-switch then Trinity static report; thumb-grid breath/reactive
  use `BACKLIGHT_LED`, rather than blindly copying the generic relay family.

Nine new candidate files use the existing versioned
`1:instance:generation:1:00e8:SERIAL` guard followed by a canonical decimal value
vector. Eight are read/write (DPI, stages, three scroll controls, three brightness
controls); lighting is write-only. The full vector is validated before any I/O,
including zero values where allowed and all RGB/frame bounds. The contract
document accompanies the feature and defines each shape/effect code.

The shared session runner keeps one physical command mutex, entry-generation
capture, repeated live slot/serial checks, every-exchange route guards, and
post-operation identity confirmation. All non-lighting writes require exact
readback before success. Existing polling formats/policy remain unchanged.
New consumers cannot omit a serial/token guard or turn malformed input into a
default value. All queries remain explicitly on-demand, not automatic probe,
worker, resume, pairing, scanning or cleanup operations.

**Lighting is ACK/identity-confirmed, not visually verified.** No validated
effect/colour getter is claimed. A failure during a multi-report sequence can
leave a partial visual change; no rollback/retry or observed-effect persistence
is authorized. The last unsolicited DPI announcement remains separate from a
current DPI query or pending application intent. Finite host serial checks are
still not firmware-atomic routing or proof of effective polling frequency.

### Source-Derived Settings And Failure Tests

`daemon/tests/test_dock_settings.py` extends the common scripted session fixture,
compiling all four real cores, actual generic sysfs handlers and compat builders.
Independent USB scripts assert request class/command/size/full payload and
31 ms waits while the physical command mutex is held. No real I/O is available.

Each GCC/Clang ASan/UBSan variant passes **524,646 settings cases**:

| Section | Cases | Coverage |
| --- | ---: | --- |
| Values/parser | 524,294 | All 16-bit values across the eight readable settings, canonical guards/vectors and no changed output on invalid input |
| Wire/round trips | 61 | Real sysfs reads/writes, 50,000 DPI, every stage count/active index, applicable zone/effect payloads and custom-frame segments |
| Errors | 186 | Every settings/readback/post-verification stage, USB/checksum/busy errors, unequal readback, malformed stage reports, uncertain first/second lighting report |
| Retirement | 96 | Every exchange of Smart Reel and two-report thumb static under down/source/control/replacement events; newer observations preserved |
| Bounds | 9 | Every decoder length, storage correlation, stale/malformed targets, frame/colour/operation bounds and no I/O on rejection |

Most of the large count is deterministic exhaustive value sweeps, not different
scheduler interleavings. Named **in-memory mutations** shortening Smart Reel to
the generic two-byte setter or removing the stage payload-length check fail
both compiler variants. Those logs demonstrate harness sensitivity, not compat
defects or changes to accepted working files. Initial bring-up logs predate 23
additional wire/error scenarios; final acceptance uses the complete manifest.

The integrated accessory harness now passes **1,867 cases per compiler**, sweeping
63 referenced attributes with a maximum 32 owned by any one interface. Added
attributes automatically participate in publication-failure and live-sibling
unwind cases. Previous protocol (140,157), session (65,715) and state (31) case
expectations remain passing. Shared fixtures reuse fake kernel primitives, not
handwritten replacements for the real state/probe/session failure paths.

### Full Exit Checks And Evidence

| Check | Result |
| --- | --- |
| Entry / final isolated suite | 186 before work; **188 passed, zero skips** at final source, no tracebacks/ignored destructor exceptions |
| Original compat focused suite | **55 passed**, independently re-run |
| Repeats | Ten runs of all ten GCC/Clang harness variants; 100 unittest invocations, including 10,492,920 settings case invocations |
| Strict kernel builds | All four modules pass `KCFLAGS='-Wall -Werror'` on current Clang/`LLVM=1` and LTS GCC headers |
| Quality | Project C/Python formatting, strict client/create-fake-device typing, pylint, bytecode and whitespace pass |
| Python APIs/settings | All 276 profile inventories unchanged; production daemon/client Python source unchanged |
| Generated metadata | All 276 candidate fixtures/AppStream reproduce exactly; only Dock Pro gains nine setting placeholders; README/udev PID checks pass |
| Preservation | Existing commands, attributes/handlers/publication order, interface/raw/cleanup lifetimes and baseline refs/v1 tag preserved; no automatic query caller added |

Final built driver tree: `026ff958541880a26ca9a118c0147faa8d7d2cf2`, for
`7.2.10-1-cachyos` and `6.18.55-2-cachyos-lts`. The current-kernel notice remains
Clang 23.1.1 versus 23.1.3; LTS has no warnings. Module/log hashes and the 439-file
tested source/script/fixture manifest are retained. Fake files are empty
placeholders, not implementations of the kernel's errors or guarded semantics.

**Next: Phase 4 daemon/client integration.** Phase 3 completion is software-only
and does not bypass the capture/remapping, immutable package/cohort or coordinated
activation gates. The user has connected a Naga and dock; neither was queried or
operated during this work. No validation action is needed from the user yet.
Read-only captures and physical settings/visual/frequency acceptance will be
explicitly coordinated at their later checkpoints. No install, module load,
daemon restart, implementation push or promotion occurred; compat/v1 remain
at `26b0eeb5`.

Artifacts under
`<git-common-dir>/opencode-validations/naga-v3-pro-dock-8k/2026-10-22/`:

| Artifact | SHA-256 |
| --- | --- |
| `phase3-settings-entry.json` | `5852778acf3578bdadbc66e737e70fb9ffef635e67ad319d57d5be5effc79bab` |
| `phase3-settings-refactor-tests.log` | `056a7709d3756a3710ded5644bc98eaced616dadac17c576e3b46f32ca3b1728` |
| `phase3-settings-parser-refactor-tests.log` | `024160528ac719e15b1ac9adc7bc714d16112c4c7be4b502c6dfe4944195775a` |
| `phase3-settings-mutation-short-smart-reel.log` | `b6fd9efb9a048070e684619e519a23aebceeee51143329e05750d656e8aa74fa` |
| `phase3-settings-mutation-truncated-stages-accepted.log` | `132b59069bc2bd2281a5e77aaffeaf15b5c47d16a1ed5c614924f22a6189cf85` |
| `phase3-settings-tests.json` | `64e35cb0971ebe77d88876cbbc17adf9fa44882f1e037e57b9539af756c817a5` |
| `phase3-settings-kernel-builds.json` | `0c142bc4cf5c9c7bffb2b43e07f6c4b5d122deae770fb26470d23f77c7acada0` |
| `phase3-settings-quality.json` | `581a1a88cf70384ad801988537cbdf91d8e01f6da4d9f550bb51a08a2e543d50` |
| `phase3-settings-generation.json` | `5732ca8c9aac732304c2014ae14e7cd7d4ebd0414cfcd56b734a46622c0abb19` |
| `phase3-settings-stress.json` | `9ec69f461563e1c53947ac87eb1301e3fc2e35292bf95a6ada89e77a7369aca6` |
| `phase3-settings-profile-api.json` | `1c0da036c93181887e4f5824077d0df1eb6ff9e75a3c2a92490770d47ff09a51` |
| `phase3-settings-preserved-behavior.json` | `1159f25c78160efcc31554a4a7ca334e92d66e10047a32f556c22990648b09f2` |

## Phase 4 Explicit Transport Boundary And Client Metadata

Date: 2026-10-22. Status: **first Phase 4 boundary checkpoint only**, not the
Phase 4 lifecycle/publication exit. Tested source:
`c69993bb24b3079ceaa17ea454cecbe7a86d24f0`, after entry
`965eb3d161a02099f3e8df937c112288a5f16055`. The explicit daemon session adapter is
`21dc9b54`; metadata encoding and the additive client property are `eb09580d`.
Physical directory pinning/verification is a separate failure-path fix at
`c69993bb`. None changes existing physical profiles or the discovery/collection
lifecycle. These are new functionality, not behavior-preserving refactors.

### Implemented Boundary

- `misc/dock_transport.py` requires an exact registered physical parent, matching
  control-interface path and lifetime predicate. Explicit discovery requires
  passive link-up, a canonical verified identity and passive link-up again.
  Binding retains the kernel instance/generation/serial and a separate exact-child
  guard. It neither discovers parents heuristically nor publishes children.
- The real sysfs adapter lazily pins the control directory and verifies its
  physical dock serial before the first mouse-file access. Attributes are opened
  relative to that descriptor, with symlinks rejected. Pathname reuse cannot
  redirect the session, even if the replacement presents the same serial text.
  Failed serial verification releases the pin before any relay access; control
  close drains operations and releases the pin without further queries.
- Every sysfs operation is guarded before/after I/O and after waiting for the
  per-parent operation gate. Returned tuples must match the bound kernel target;
  replacements are not silently adopted. Full native setting vectors are checked
  before a single unbuffered write. Short/uncertain writes and close errors never
  trigger retry, rewrite or rollback. Kernel handlers retain exact non-lighting
  readback; lighting still confirms ACK/identity only, not visual state.
- Only validated passive `0\n` yields `DockDisconnectedError`. Raw errors,
  malformed/empty responses and unknown state stay unavailable, even if a raw
  error's number happens to be `ENOTCONN`. No failure becomes a fabricated zero
  setting or permission to remove an unrelated child.
- Separate I/O-free `retire()` and draining `close()` prepare for worker
  cancellation. Callers must release the collection lock before draining.
  All sysfs calls/drains must run
  outside collection locks and the D-Bus dispatch thread; the future lifecycle
  adapter must enforce that scheduling. The boundary has no timers, background
  monitor, implicit restore, persistence or mode writes. Unversioned announced
  DPI is not treated as an identity-bound current setting.
- `misc/transport.py` encodes the selected registered route with explicit D-Bus
  variant widths. The client adds an introspection-gated, uncached
  `transport_info` property with strict field/type/range/route validation and
  native results. Physical `00A4` remains distinct from logical `00E8`;
  dock mode control/remapping flags remain false. Old daemons remain unsupported,
  without model-name/PID guesses or metadata calls during client construction.

**No production caller or advertisement is wired yet.** All 276 profile
endpoint/settings inventories remain identical, including the absence of
`getTransportInfo` and direct Naga supported-poll-rate advertisement. The client
has one intentional additive false capability key with existing endpoints; this
does not change their D-Bus APIs or enable dock settings/remapping. The private
test service is not registered as a hardware profile.

### Tests And Preservation

The 32 added tests cover canonical bounded parsing, all setting shapes and stage
indices, typed metadata, exact parent ownership, immutable binding, every adapter
I/O retirement boundary, stale kernel tuples, short writes and close errors.
Barrier-driven tests prove retirement drains an in-flight read and rejects a
writer already waiting at the I/O gate, without holding the collection lock
across I/O. Temporary regular files exercise the real bounded reader/unbuffered
writer, physical parent validation and inode anchoring across pathname replacement;
scripted files do not pretend to emulate actual kernel RF semantics.

Real variant marshalling preserves `u/q/y/t/b` widths. A dedicated activation-free
private-bus fixture exercises the actual client introspection and `a{sv}` response.
An old client cannot follow a replacement unique bus owner, even when serial and
generation metadata are identical; a fresh client succeeds. No test connects to
the desktop/system bus, host udev, physical HID or a production daemon.

| Check | Result |
| --- | --- |
| Entry / final isolated suite | 188 before work; 218 at the initial boundary; **220 passed, zero skips** after pinning, no ignored exceptions/tracebacks |
| Original compat focused suite | **55 passed** independently |
| New boundary/client repeats | 25 complete final runs of 32 tests, **800 unittest invocations**, all pass; initial 30-test evidence retained separately |
| Quality | Project C/Python formatting, strict client/create-fake-device typing (14 files), pylint, bytecode and whitespace pass |
| Production API/profile preservation | All 276 endpoint/settings inventories identical; no profile advertises transport metadata |
| Source preservation | Discovery, collection, lifecycle, all hardware profiles, D-Bus service implementations, driver, packaging and generated metadata unchanged |
| Strict driver builds | Prior Phase 3 build evidence retained for the identical driver tree; no new kernel build claimed for this Python-only checkpoint |

Named in-memory mutations removing the returned-target fence, accepting
coercible numeric metadata, or re-opening the control path on each operation
fail their targeted tests. No working source file is
modified by those experiments. An initial mutation-runner restoration mistake
was instrumentation-only and is recorded separately; it is not an accepted-source
test failure or a compat defect. Accepted source matches the 446-file tested
manifest. The unchanged driver tree is `026ff958541880a26ca9a118c0147faa8d7d2cf2`;
its previous strict current/LTS build artifacts remain applicable.

**Next:** worker-owned discovery/publication, exact-serial receiver handover,
parent/child teardown, unsupported mode endpoint semantics, notification handling
and requested-versus-observed persistence. Phase 4 remains open. No validation
action is needed from the user yet; connected hardware was not queried or changed.
No candidate installation, module load, production daemon restart, pairing/scan,
implementation push or baseline promotion occurred. Compat/v1 remain `26b0eeb5`;
Naga Control and package pins/manifests are untouched.

Artifacts under
`<git-common-dir>/opencode-validations/naga-v3-pro-dock-8k/2026-10-22/`:

| Artifact | SHA-256 |
| --- | --- |
| `phase4-boundary-entry.json` | `8c639dbbe0350cf9db90aa1e6fcb1aa02183213943f7d323295b9793a76435ae` |
| `phase4-boundary-tests.json` | `7143f3ab7e170820292f5dd00d627172dd9b097a649347c9dedd67f464ab64c9` |
| `phase4-boundary-final-tests.json` | `6a1c8df0c9753fae7b73a0522c98a38904509a0e0bbbad584575dcecb1f17852` |
| `phase4-boundary-final-stress.json` | `622cd2bd8187f3643bbd8cbd5c680d837a27723200bd589d779fc1434984abe7` |
| `phase4-boundary-final-quality.json` | `a766d8c23b3fec5d5350c8235b389d7afe3238e8751b1fd8e52974e76c8461a1` |
| `phase4-boundary-final-preservation.json` | `7727e6bda871b7ade949f8c34677e3838a6df6847d9037dd388d9b40133070fc` |
| `phase4-boundary-final-mutation-target-fence.log` | `bc3220ed6900063101fe54dfb782b6a662c98397787234e87b167fd92db98df7` |
| `phase4-boundary-final-mutation-numeric-coercion.log` | `eb659154795323a6fa6441e0cfbfcd4d63dac927adbd1a45c9969fecd5bba0e9` |
| `phase4-boundary-final-mutation-reopen-root.log` | `49e6ce71da15b5c7682f5ecc5d26d0fa7f622179e191df9e72953c164ebb7d5a` |
| `phase4-boundary-mutation-runner-draft.log` | `4f5346799c8eae571a238adeb3010f0d5122be60af5eb757b6be04b31447bfd1` |

## Phase 4 Worker-Owned Registration And Logical Service

Date: 2026-10-22. Status: **explicit coordinator/logical-service checkpoint**,
not the full Phase 4 exit or production activation. Tested source:
`ab9016bf93f47f574df7eaaaeb3cb4d4007cd8a7`, after entry `5d887d06`.
Worker coordination is `648273b1`; the inert logical service is `ab9016bf`.
All five changed files are new. Existing direct discovery, collection, lifecycle,
hardware profiles and client implementation are byte-for-byte unchanged.

### Registration And Ownership

`misc/dock_lifecycle.py` takes the existing `DeviceLifecycle`/`DeviceCollection`.
It uses their actual generation, claim and quarantine primitives, not a parallel
serial registry. Explicit `refresh` requests return Futures and coalesce while
one request is running; they do not start timers, automatic retries or a later
query pass. All control I/O, factories, publication and draining run outside the
collection lock. A worker stays owned through its Future callbacks; shutdown
from such a callback is explicitly rejected rather than self/cross-joining.

Each new child follows: verified kernel target → serial reservation → inert
unpublished construction → complete target re-verification → D-Bus publication →
live collection commit. Endpoints cannot become ready before that final commit.
Parent/child cancellation and exact registration ownership fence construction,
publication and replacement. A constructor cannot use its session prematurely.
Existing serial owners, including receivers and quarantined constructors, are
preserved on collision; no cooperative receiver handover is implemented yet.

Unknown errors keep the existing registration/claim but disable readiness. A
matching verified observation restores the same daemon generation. Confirmed
down or a different kernel tuple retires only the old exact record and drains
its resources before replacement. `detach` fences promptly and returns a Future
for cleanup, without waiting under the collection lock. Failed cleanup callbacks
and claims remain quarantined; replug cannot bypass prior ownership. Successful
callbacks are not repeated with a failed unpublish. Blocking `close` drains on an
external shutdown thread, before any shared daemon quarantine sweep, with no
cleanup-time mouse queries.

### Inert Service And Private-Bus Acceptance

`dbus_services/dock.py` defines `DockNagaService`, not a physical `RazerDevice`
profile. It inherits no original-receiver monitor, mode writes, effect sync,
battery polling, restores or close-time queries. Cached metadata uses the actual
collection identity; equal-looking stale records and unknown/closed registrations
return `org.razer.Error.NotReady`. `getVidPid` remains physical `1532:00A4`, with
logical `00E8` in typed transport metadata. The cached driver version must be
supplied from trusted parent registration.

Both mouse mode endpoints return `org.razer.Error.NotSupported` without I/O.
Mode control, dedicated-macro/input ownership and remapping remain false.
Settings, polling-choice, lighting and power methods are absent. This service is
metadata-only, not a fully enabled Naga settings device or hardware acceptance.

The tests publish the **actual service through the actual coordinator** using
the pinned real adapter against temporary regular files, on an activation-free
private bus. The public `RazerMouse` client validates metadata and sees unsupported
mode semantics. Unknown/down/replacement changes exercise actual unpublication,
readiness and new generations. A barrier blocks a discovery worker while a
separate D-Bus ping succeeds, proving GLib dispatch is not waiting on that I/O.
Fixture shutdown checks that workers, claims and quarantine all drain cleanly.

There is still **no production activation/event hook**. Existing daemon startup,
udev/sysfs event handling and physical profiles do not instantiate this manager
or service. Added/removed signal delivery is not wired. A future event adapter
must decide when to request a fresh pass after coalescing/unavailability and must
coordinate teardown before the existing shared shutdown/quarantine logic. None
of the tests queries host sysfs/HID, host udev, a desktop bus or connected devices.

### Checks And Evidence

| Check | Result |
| --- | --- |
| Entry / final isolated suite | 220 before work; **252 passed, zero skips**, no ignored exceptions/tracebacks |
| Original compat focused suite | **55 passed** independently |
| New lifecycle/service tests | 25 scripted/barrier ownership tests, 3 inert-service tests, 4 actual private-bus/client tests |
| Combined Phase 4 repeats | 25 runs of all 64 boundary/lifecycle tests: **1,600 unittest invocations**, all pass |
| Quality | Project C/Python formatting, strict client/create-fake-device typing, pylint, bytecode and whitespace pass |
| Physical APIs/profiles | All 276 endpoint/settings inventories unchanged; none advertises transport metadata |
| Preservation | Driver, packaging, installed/generated metadata, physical profiles, existing discovery/collection/lifecycle and production client source unchanged |
| Strict kernel builds | Existing Phase 3 evidence retained for the identical driver tree; no new build claimed for this Python-only change |

The source manifest covers 451 source/script/fixture files. Driver tree remains
`026ff958541880a26ca9a118c0147faa8d7d2cf2`. Named in-memory mutations that retain
readiness on unknown state, skip target-change rejection, or omit quarantine
registration fail their targeted tests. These experiments do not edit working
files and are harness-sensitivity evidence, not compat defects. Temporary files
and fake kernel primitives still do not prove USB scheduling, RF atomicity,
effective polling frequency, visual effects or captured input semantics.

**Next:** coordinated exact-serial receiver handover, async settings with
requested-versus-observed persistence, production event/signal wiring and the
announced-DPI policy. Phase 4 remains open. No user hardware validation is needed
yet. Nothing was installed/loaded, no production daemon restarted, no pairing or
scan issued, and no implementation pushed/promoted. Compat/v1 still resolve to
`26b0eeb5`; package manifests/pins and Naga Control are untouched.

Artifacts under
`<git-common-dir>/opencode-validations/naga-v3-pro-dock-8k/2026-10-22/`:

| Artifact | SHA-256 |
| --- | --- |
| `phase4-lifecycle-entry.json` | `1ed2195ddd2b184ecdf1a1ceeac0b36a3f96e75e14d7a1e794aacfb3e60eb40f` |
| `phase4-lifecycle-tests.json` | `9e359404d4719948c6bcbcf61570d3181555f68260e1b06cdc22e69d07d24972` |
| `phase4-lifecycle-stress.json` | `26fd0490f66ce05623c8faca277ba3ea852870a2c3fde94f051c9d13619d0edb` |
| `phase4-lifecycle-quality.json` | `b6e2300fb5525af64fdfa2aa23bcfb52a3f9a0b6da8a01ebe80b512a6d9882f7` |
| `phase4-lifecycle-preservation.json` | `58b23bc9dbd7e5f9eddaf5e37f99ea7ad01b9f917041b24245404672e8228a66` |
| `phase4-lifecycle-mutation-unknown-readiness.log` | `c1df6228fe25f8951fb81078b17468b59e469f7c0411fefc0abc97c837806c4b` |
| `phase4-lifecycle-mutation-identity-recheck.log` | `cab2b7bacb97f77a5c46742eca90d74894088f5b218bd1d4fc2c5b9ab0890b89` |
| `phase4-lifecycle-mutation-quarantine.log` | `fa351761d6524517860979086a4c6ae84d3e3bb1831b35f44eabb9cf1d8edefd` |

## Phase 4 Async Settings And Requested Intent

Date: 2026-10-22. Status: **explicit backend checkpoint**, not production settings
advertisement or the full Phase 4 exit. Final tested source:
`06841ef72d6d2b30a06ebcff3d05eba30cd0d5e9`, after entry `f87b2224`.
The behavior-preserving ownership/worker extraction `9e91e6e4` is separate from
requested-only persistence `7bb0aa81`, async requests `32b86ecc` and the final
callback-admission failure fix `06841ef7`. All 64 existing Phase 4 tests passed
after the refactor, before the new functionality was added.

### Backend Semantics

The coordinator supplies explicit read/write/restore Futures. They capture exact
published child ownership, recheck after waiting, and run under the same parent
operation gate as discovery/replacement/cleanup. Each child admits at most 16
setting jobs, including workers still completing Future callbacks. Construction,
start failure, cancellation and shutdown all retain/release that ownership.
Bookkeeping and snapshots are I/O-free; no collection lock spans device/file I/O.

`misc/dock_settings.py` keeps requested intent and physical observations separate.
Intent has an immutable exact process-owned revision; observations belong to one
exact live collection record. Reads return hardware values, never defaults or
requested values, and cannot overwrite pending application intent. Superseded
queued requests do no I/O. Newer intent accepted during a read/write cannot be
masked by the older result, nor can a retired route confirm into a replacement.

Requested-only flush precedes physical writes. Transport failure keeps intent
pending, clears live observations, disables readiness, and records an uncertain
write as `unconfirmed`. Confirmed down retires/drains without a cleanup query.
Revalidation and restore are explicit: no retry, rollback, default rate, clamp,
automatic startup restore or pairing/scan is introduced. Non-lighting write
confirmation relies on the kernel's exact readback and subsequent live-record/
intent checks. Lighting is `acknowledged` with no observed visual value.

The candidate file has only schema version plus validated serial/setting/value
requests. It contains **no observations, success flags, ACK markers, kernel/daemon
tokens or generations**. Default stores are memory-only and claim no durability;
a persistent store needs an explicitly selected single-owner path. There is no
legacy ConfigParser overlay, automatic load, migration or chosen production path.
Load rejects coercion, duplicate/unknown fields or entries, wrong schemas,
unsupported ranges, more than 512 requests or files over 64 KiB, without partial
installation or overwrite of live intent. Both count and byte bounds must fit.

File writes use an owned `0600` temporary, file fsync, atomic replace and directory
fsync. A short write or replace/sync failure cannot become persisted success.
Even an error after replace leaves durability unconfirmed and performs no physical
write. A newer request arriving during flush is not falsely marked persisted by
the older snapshot. Queue/start failure retains memory intent but does not promise
durability until a later explicit flush/restore or shutdown flush succeeds.
Shutdown flushes requested intent only, never hardware. Snapshots expose requested,
observed, pending, observation status and requested-durability separately.

### Tests, Admission Fix And Limits

The 34 added tests include 20 scripted/barrier request tests, 11 store tests and
3 private-bus async tests. All supported setting vectors use the real adapter
and independent scripts; tests cover new intent during queued/in-flight writes,
late reads, unknown/down, retirement, explicit restore, bounded admission, storage
failures, requested-only reload, file bounds and descriptor/temporary ownership.

Test-only `test.fixture` RPCs exercise the actual coordinator/store through GLib
completion. A blocked write leaves D-Bus ping/snapshots responsive. A fake ABI can
change its physical value then fail, while the real backend still reports pending,
unconfirmed state and does not retry. The logical service itself is unchanged and
continues to advertise **metadata only**. The fake ABI models sysfs outcomes, not
RF framing/readback; separate real-source sanitized kernel tests cover that layer.
No connected device, host sysfs/HID, host udev or desktop bus is accessed.

Final review found that draft `32b86ecc` released an admission slot before Future
callbacks drained. A clean barrier regression reproduces over-admission in that
candidate, **not the compat baseline**. The separate fix keeps admission through
callbacks and balances thread construction/start failures. The initial red runner
also had secondary cleanup assertions; the retained `-clean` log drains all work
and reports only the admission failure. Final tests include both new regressions.
The initial 284-test/96-test-repeat evidence remains separate from final acceptance.

| Check | Result |
| --- | --- |
| Entry / final isolated suite | 252 before work; **286 passed, zero skips**, no ignored exceptions/tracebacks |
| Original compat focused suite | **55 passed** independently |
| Combined Phase 4 repeats | 25 runs of all 98 tests: **2,450 unittest invocations**, all pass |
| Quality | Project C/Python formatting, strict client/create-fake-device typing, pylint, bytecode and whitespace pass |
| Preservation | All 276 physical endpoint/settings inventories, metadata-only service, production client, driver, package/installed metadata and existing direct lifecycle unchanged |
| Driver builds | Prior strict Phase 3 evidence applies to the identical driver tree; no new kernel build claimed for Python-only work |

The final tested manifest covers 455 source/script/fixture files. Driver tree is
still `026ff958541880a26ca9a118c0147faa8d7d2cf2`. Named in-memory mutations that
overwrite intent from a read, bypass exact intent ownership, persist a success
marker, or mark a newer revision durable from an older flush fail their targeted
tests. The store source is unchanged between those experiments and final source;
working files were never mutated. Fake acceptance still does not prove physical
RF behavior, effective polling frequency, visual RGB state or captured input.

**Next:** coordinated exact-serial receiver handover, production event/signal and
settings RPC wiring, cohort-selected persistence activation/migration and the
identity-bound announced-DPI policy. Phase 4 remains open. Production activation
and settings advertisement are closed; no user hardware validation is needed yet.
No install, module load, production daemon restart, physical device operation,
implementation push or baseline promotion occurred. Compat/v1 remain `26b0eeb5`;
package pins/manifests and Naga Control are untouched.

Artifacts under
`<git-common-dir>/opencode-validations/naga-v3-pro-dock-8k/2026-10-22/`:

| Artifact | SHA-256 |
| --- | --- |
| `phase4-settings-entry.json` | `caa0afc5f40bc2a58f7e3e8c342d95a961cd2d0dfdd42930ea799a490fb38817` |
| `phase4-settings-refactor-tests.log` | `025386b34ba6dc4e9fbe355dba4df90fb0f3bace540d1537cb60c6f50efb6ddf` |
| `phase4-settings-tests.json` | `449f200bdba1b3712f8143f550a4b267b9271950418f9d1f82434d6e5d632837` |
| `phase4-settings-final-tests.json` | `65194a752cad935cbea5bb119ccc92eecabf0e1e8a970ff93273396cd1a0a2e4` |
| `phase4-settings-final-stress.json` | `2e352c8fc02d4f6e687b52bba7b723d79a4dd60a96f902de8391b7dff32c5b3d` |
| `phase4-settings-final-quality.json` | `40b342dd051679c0b1603122a10bfa9bfd10ef9cc6797cc00b7491685dcd5bdc` |
| `phase4-settings-final-preservation.json` | `cc443ef521e18e5581ce0e4e23cc234584bc020cf5e017c13c5df3e78cdcb4fc` |
| `phase4-settings-red-callback-admission-clean.log` | `dcf36802a8c170d22a86e6312a9cd2d9749c2675db18326f54b8df1e4157751e` |
| `phase4-settings-mutation-read-overwrites-intent.log` | `3cc2287df8da178f2b6ed7a82257b6d363085d29c449ef9bcfcc7080285b5713` |
| `phase4-settings-mutation-intent-ownership.log` | `4aab00c8acc36cc3b4e741848909e208f99e134655aaab685feb830bed9de1ff` |
| `phase4-settings-mutation-persisted-success-marker.log` | `ae6e1c33348ccadc71ef9311df3afab8b0108849d969e05604f27ea1b0f271ac` |
| `phase4-settings-mutation-persisted-newer-revision.log` | `b467eff1f4bb6b49e5c2252bf08ee4a5f7ad6c4c6bf56b42330076510b62f52e` |

## Phase 4 Explicit Cooperative Receiver-To-Dock Handover

Date: 2026-10-23. Status: **opt-in source-owner protocol and one-way transfer**,
not production receiver enrollment, reverse handover or the full Phase 4 exit.
Tested source: `90af5766ef4f9f8d56afaca20ac05d7e50fab8f1`, after entry
`0284393b`. The separate private-fixture startup extraction is `2ef185ff`;
all 98 previous Phase 4 tests passed with their original expectations before
adding the new handover scenarios. Functionality/tests are at `90af5766`.

### Source Cooperation Is Mandatory

The legacy receiver has no complete operation-drain fence across all dispatch and
background work. Its mode mutex or discovery gate alone is not such a fence.
**No existing production receiver is enrolled or evicted.** A source must opt in
from the beginning of its published lifetime; this protocol cannot retrospectively
prove that an already-running legacy device has no untracked work. Actual candidate
receiver dispatch/background startup and removal integration remain separate work.

`misc/receiver_handover.py` provides single-binding `ReceiverOperations` admission,
I/O-free retirement and external draining. Every source operation must participate
for its full work lifetime. Late/nested admissions after retirement fail closed;
already-admitted work drains without holding the collection lock. A source
operation must not wait synchronously for its own handover/drain. The coordinator
already returns Futures; production handlers must honor that asynchronous boundary.

`CooperativeReceiver` enrollment requires the exact live original-receiver record,
epoch, service, serial claim, fresh operation fence and explicitly query-free
cleanup ledger. It rejects wired/other-model/child routes, reconstructed records,
foreign fences, pending retries and quarantine. Bindings are read-only. PID/serial
alone grants no opt-in. The normal receiver `close()` path, which can read DPI and
change mode, is never used for surrender. Ordinary `refresh` still rejects every
serial collision, including an enrolled receiver, unless handover is explicit.

### Transfer And Failure Ordering

`DockLifecycle.handover` schedules one explicit owned worker. It checks exact
source/destination ownership before scheduling and rechecks a queued source
before any destination query. It does not coalesce a surrender request behind
another active refresh/handover. Full destination target verification occurs
twice before source surrender, including exact serial matching. Unknown/down,
malformed or changed pre-surrender observations leave the receiver registered.

Once surrendered, the source rejects new work, its exact collection registration
is detached/cancelled, and its serial claim remains held while operations,
unpublication and resource cleanup drain. A competing constructor cannot claim
that serial during cleanup. The destination is verified again after source drain;
the held claim transfers atomically to the exact current unpublished dock slot-1
epoch. Then the existing inert-child construction, target recheck, publication
and collection commit run. No new settings restore or physical write is introduced.

Failed source callbacks remain owned/quarantined with the serial claim; successful
callbacks are not repeated with a failed unpublish/resource callback. Parent
detach/shutdown drains retained sources without a new mouse query. Explicit
resource-release retries are not physical-command retries. Two docks cannot
surrender the same source twice; unrelated docks can progress during slow cleanup.
Lock ordering is destination gate then source gate; any future reverse transfer
must not introduce reverse-order acquisition.

Surrender is deliberately not an automatic firmware transport switch or reversible
transaction. Cancellation, changed destination or child failure after surrender
can leave neither endpoint ready. The source is never automatically republished,
re-paired, mode-written or restored. A destination failure after successful source
cleanup releases its claim; failed cleanup retains quarantine. Serial-keyed requested intent stays pending,
without importing source observations or reporting settings success from transfer.

### Acceptance And Preservation

The 28 added tests include 26 primitive/scripted/barrier cases and 2 private-bus
tests using a **dedicated cooperative test receiver**, not the physical profile.
They cover active operations, wrong identities/models, stale queued work,
pre/post-surrender cancellation, shutdown, claim exclusion, resource/unpublish
failure, competing docks, epoch replacement and unrelated progress. The actual
coordinator/source fence and logical service transfer a real D-Bus object path
only after source unpublication. GLib stays responsive while a source operation
is blocked and new source admissions fail closed.

The same bus owner/path can now represent a different physical transport. An old
client's cached physical receiver VID/PID is rejected by strict parsing of the
new dock metadata; a fresh client sees physical `00A4`, logical `00E8` and a new
daemon generation. No stale display-name or object-path inference is accepted.
Production lifecycle/transport-change signals still need to tell consumers to
recreate clients. The metadata-only child still advertises no settings or polling
choices; no input/remapping or visual/frequency acceptance is inferred.

| Check | Result |
| --- | --- |
| Entry / final isolated suite | 286 before work; **314 passed, zero skips**, no ignored exceptions/tracebacks |
| Original compat focused suite | **55 passed** independently |
| Combined Phase 4 repeats | 25 runs of all 126 tests: **3,150 unittest invocations**, all pass |
| Quality | Project C/Python formatting, strict client/create-fake-device typing, pylint, bytecode and whitespace pass |
| API preservation | All 276 physical profile endpoint/settings inventories unchanged; logical service/production client advertisements unchanged |
| Source preservation | Direct discovery/collection/lifecycle, receiver monitor and profiles, settings store, kernel adapter, driver, packaging and installed/generated metadata unchanged |
| Kernel builds | Retain strict Phase 3 evidence for the identical driver tree; no new build claimed for this Python-only checkpoint |

The tested manifest covers 458 source/script/fixture files. Driver tree remains
`026ff958541880a26ca9a118c0147faa8d7d2cf2`. Named in-memory mutations accepting
retired admissions, bypassing exact enrollment or accepting uncharacterized claim
destinations fail targeted tests. These are harness-sensitivity evidence, not
baseline defects or edits to working files. Test-only source work/temporary
sysfs files do not prove physical receiver scheduling, RF atomicity, effective
polling or input capture semantics.

**Next:** production candidate receiver cooperation (including dispatch/background
and removal ownership), reverse handover, event/signal/settings RPC wiring,
cohort persistence activation/migration and identity-bound announced DPI.
Phase 4 remains open. No hardware validation is needed yet; connected devices
were not queried or changed. No install, module load, production daemon restart,
pairing/scan, implementation push or baseline promotion occurred. Compat/v1 remain
`26b0eeb5`; package pins/manifests and Naga Control are untouched.

Artifacts under
`<git-common-dir>/opencode-validations/naga-v3-pro-dock-8k/2026-10-23/`:

| Artifact | SHA-256 |
| --- | --- |
| `phase4-handover-entry.json` | `4f26f65c93ea6b416c164cf1ef8d1a81a3d6ffe0f9e8f4fcfb69462bf62c70df` |
| `phase4-handover-fixture-refactor-tests.log` | `9a08b7d874dfce74950380561627aa21ea55258f09543e0f2b06ab4f59b19e16` |
| `phase4-handover-tests.json` | `8cfcb078eca9c198ddfbad2a8858a9225161ee56abf56a21020c5fe8d31a00de` |
| `phase4-handover-stress.json` | `1ba57db235a0658258ce04e9a55b2d3aa332f8129a38874aa288844de8354bdb` |
| `phase4-handover-quality.json` | `ba1feb5836b552e33d4aef6faaa7c5901ea2aec7af8b421d30ae69c23dfcf670` |
| `phase4-handover-preservation.json` | `ee77e6ea3c00c9a5453ace4f36e7345262b1f7a17f9cbc05a173b26b17128a8c` |
| `phase4-handover-mutation-retired-admission.log` | `6db1866e9e301556cb5317229ad9538e97659a476a614c1d827f327cb5d459da` |
| `phase4-handover-mutation-exact-enrollment.log` | `a1772c65b88da07333b3251894b167e739683589977fd1c9b75a9765f11d8f0f` |
| `phase4-handover-mutation-destination-route.log` | `af5dbb912251dd4762fdaeb98b663398501495f8ba80cd02d462f0ab6cf9add2` |

## Phase 4 Actual Candidate Receiver Ownership

Date: 2026-10-25. Status: **explicit actual candidate receiver implemented and
software-validated**, not production activation or the Phase 4 exit. Tested source:
`239b9fc34a05f72807739470825c08ac8dd21e10`, following the separately committed
fixture cleanup-hook refactor `3891310a` and shared-fence/exact-retirement fix
`fa56e044`. Entry `f9193e4a` passed all 314 existing tests before this work.

### Explicit Construction, Dispatch And Teardown

`misc/receiver_candidate.py` adds a non-registry subclass reusing the actual compat
wireless endpoint implementations. The original wired/wireless constructors,
monitor, battery worker and base dispatch are unchanged. Only the candidate
bypasses eager wireless startup, deferring mode writes, monitor/battery workers
and all settings restores during unpublished construction. It requires an owned
deferred resource ledger, exact original-receiver epoch/path, pinned directory,
and strict real serial; no generated serial can authorize enrollment.

The worker-only `CandidateReceiverRegistration` transaction reserves the serial,
enrolls the exact collection record/fence, rechecks identity, verifies requested
driver mode through `3:0` readback, starts owned workers and publishes D-Bus.
Callers must own the shared per-route gate and construction worker lifetime.
There is no production selector or asynchronous candidate-registration manager
invoking this API. It never enrolls an already-running legacy receiver.

Actual inherited D-Bus endpoints run off GLib on owned workers. External D-Bus
signatures and Python signatures used by effect/restore helpers remain intact.
Admission is bounded at 16 outstanding jobs, including undelivered callbacks.
Internal Python calls retain `OSError` cancellation; retired D-Bus completions
return `org.razer.Error.NotReady`. Cached getters are fenced too.

Retirement is I/O-free: it signals real mode/battery workers without acquiring
the mode mutex under the collection lock, rejects late work and cancels queued
replies without waiting for GLib. Drain includes accepted jobs before worker
operation admission, full background-worker lifetimes, and already-dispatching
success/error callbacks. Only then may unpublication, query-free cleanup and
directory/serial-claim release or transfer complete. Stale retirement never
deletes a newer collection record or epoch. No legacy close-time DPI query or
mode rewrite is used, including construction/publication rollback.

### Added Acceptance And Draft Failure Evidence

The **27 new tests** comprise 25 unit/barrier tests and 2 actual private-bus tests.
They exercise inherited DPI/polling APIs, verified mode startup, every dynamic
wrapper/signature, reply shapes, cached calls, strict serials, directory-path reuse,
query-free rollback, real monitor/battery draining, worker construction/start
failures, queue bounds and callback races. A runtime snapshot verifies candidate
construction changes none of the 276 physical classes' attributes/method tables.

Private-bus tests construct the real candidate against temporary driver files,
then hand its path/claim to the existing metadata-only dock child. A blocked DPI
RPC leaves GLib responsive; retirement rejects its late completion and transfer
waits for source drain. The fresh child reports physical `00A4`, logical `00E8`;
an old client cannot infer a capability change. No actual receiver was operated.

`phase4-receiver-red-rpc-drain.log` retains two failures in the **new uncommitted
draft**, not defects attributed to compat: an admitted error callback could
outlive the operation fence, and an accepted job could be missed before its
worker entered that fence. The same regressions pass after adding an explicit
accepted-job drain alongside the operation fence. The red run also passed runtime
physical-API isolation and real background-worker start-failure rollback checks.

### Final Checks And Preservation

| Check | Result |
| --- | --- |
| Entry / final isolated suite | 314 before work; **341 passed, zero skips**, no ignored exceptions/tracebacks |
| Original compat focused suite | **55 passed** independently |
| Combined Phase 4 repeats | **25 runs of 153 tests**, 3,825 passing unittest invocations |
| Quality | Project C/Python formatting, strict client/create-fake-device mypy (14 files), errors-only pylint, bytecode and whitespace pass |
| API/settings inventory | All **276 physical profiles unchanged**; candidate adds no transport metadata or supported-poll-rate advertisement |
| Source/metadata preservation | Production selection/discovery/collection, direct profiles/base endpoints, monitor/battery implementations, dock coordinator/settings/adapter, driver, packaging and generated metadata unchanged |
| Kernel builds | Retain strict Phase 3 builds for identical driver tree `026ff958541880a26ca9a118c0147faa8d7d2cf2`; no fresh module build claimed |

The repeat batch hit its outer shell's 120-second limit after 24 completed passes.
Those runs/logs were retained unchanged; only iteration 25 was completed separately.
The interruption record preserves the 24-run report and its hash. No failed or
skipped test was waived, and the final report contains all 25 successful runs.

System Pylint `4.0.7` declares Astroid `>=4.0.2,<=4.1.dev0`, but installed Astroid
is `4.3.4`; affected imports crash with an unsupported `asname` inference argument.
Final **project-wide** lint passed with the same Pylint and isolated Astroid
`4.0.4`, installed from a retained hashed wheel into an owned temporary directory.
No system/project package was changed. The earlier targeted lint/environment
report is retained but does not substitute for the final whole-project result.

The final 461-file source/script/fixture manifest matches the committed source
byte-for-byte; the checkpoint record binds the pre-commit test reports to that
commit. Software/fake-file results do not establish RF atomicity, effective
polling, visual lighting behavior or physical input/remapping acceptance.

**Next:** asynchronous production candidate registration/removal ownership,
reverse handover, event/signal/settings RPC wiring, cohort persistence activation
and identity-bound announced DPI. Production activation stays closed. No install,
module load, production daemon restart, hardware operation, pairing/scan,
implementation push or baseline promotion occurred. Compat/v1 remain `26b0eeb5`;
package pins/manifests, Naga Control and unrelated original-checkout work are
untouched. Any future hardware work still needs an announced controlled checkpoint.

Artifacts under
`<git-common-dir>/opencode-validations/naga-v3-pro-dock-8k/2026-10-25/`:

| Artifact | SHA-256 |
| --- | --- |
| `phase4-receiver-entry.json` | `427f6ee59d9d1ee84e408940b4fdb332988f77f66bf2517d5d63fb023ce8f421` |
| `phase4-receiver-red-rpc-drain.json` | `9685f05b888e1e1cf5d409f7c55ede9942f237b0166b1b79ae773dd255a9e2fd` |
| `phase4-receiver-red-rpc-drain.log` | `902c923446bd1883cb87e7cc994811c935ebccb038920aea8c2977c35c47cc95` |
| `phase4-receiver-final-tests.json` | `fb16f62ab8c34574616b5da92c07503c959b9e41ae14aa115cd7a889f67a259c` |
| `phase4-receiver-final-stress.json` | `dcf9b8aeb731bd9d4f053b16e7229591cf205c672193a7c00fbc31299a1a3f2b` |
| `phase4-receiver-stress-interruption.json` | `e64ae5b0862b524c4f62065f7cdfd75a1519d08010832b0df32c188dc2c43e91` |
| `phase4-receiver-final-quality.json` | `2ce3aabfef5bc8127fe3250e4996e9b80bc595d6614496cdeb9f1c3443c6844a` |
| `phase4-receiver-final-preservation.json` | `61fdad82adcbe3c2708e6d4d39625449cdada26f90c89701077c4e146a65034c` |
| `phase4-receiver-checkpoint.json` | `c7fa7260abab7dc1eecd80af1fa34f01ce649e05bcd3b0756337598a4b1ab8f4` |

## Phase 4 Guarded Candidate Receiver Lifecycle

Date: 2026-10-25. Status: **async receiver ownership and guarded daemon integration
implemented**, with default activation still closed. Tested implementation:
`3a3d868f1ffd8cd94fab15d1abc054f1fad81792`, following the behavior-preserving
transaction setup/execution extraction `141636da`. All 153 previous Phase 4 tests
passed with unchanged expectations at the refactor checkpoint. Entry documentation
is `7ff0e192`; its prior 341-test result is retained, not repeated as new work.

### Shared Async Owner And Actual Daemon Hooks

`misc/receiver_lifecycle.py` owns the actual candidate transaction before a
discovery worker starts. It shares the daemon's exact epochs, collection, gates,
serial claims, discovery-worker map and quarantine. Same-epoch registration
coalesces, and an already committed registration returns its identity without
another initialization. Outstanding registration admission remains bound at 16
through Future callbacks. A canceled queued request performs no construction;
thread construction/start failures balance shared/local ownership.

Exact-epoch detach immediately fences dispatch and construction, then drains on
an owned worker outside the collection lock. Cleanup failure retains the owner,
failed release callbacks and claim for explicit detach/shutdown, including raw
construction quarantine before a service could be returned. There is no automatic
cleanup retry loop, physical retry, legacy fallback or PID/serial-based retrofit.
Stale removal preserves replacement records/epochs and a serial claim already
transferred to a live dock child.

The real daemon now has a private Python-only `_candidate_receivers=True` opt-in;
the default is **False**, with no CLI/config or package activation. Its guarded
startup/discovery path queues the candidate owner, and guarded removal/shutdown
never invokes legacy DPI/mode-querying close. The guarded hotplug selector is
pure; full matching/construction runs on the worker. Startup retains the normal
static inventory/permission walk, without waiting for candidate hardware commands.
Added notifications are scheduled on GLib, deduplicated by exact registration and
discarded after retirement. Startup retains its no-added-signal policy. Removal
notifies only after successful cleanup and does not sample legacy persistence.

Shutdown first retires all owned transactions and signals real mode/battery
workers and queued RPC completions, **before** snapshotting/joining shared workers.
It then drains outside collection locks; failed managed quarantine is not swept
independently by the legacy shutdown loop. Default physical discovery/retry,
endpoint implementations and receiver monitor/battery behavior are unchanged.

### Acceptance And Draft Correction

The **25 new tests** comprise 23 unit/barrier tests and 2 real-daemon private-bus
tests. Coverage includes coalescing, cancellation, worker/Future callback ownership,
claim retention, raw-construction and unpublication quarantine, exact replacement
preservation, legacy collision rejection, source-to-dock transfer/removal safety,
and shutdown with pending RPC replies but no dispatcher progress.

The private-bus tests start the actual opted-in daemon against temporary driver
files, with host udev/desktop hooks disabled. They exercise startup, inherited DPI,
removal/re-add and normal daemon stop. A blocked DPI call runs off GLib; removal
promptly removes its collection registration and rejects late success while the
main loop remains responsive, then drains once released. No connected device or
installed daemon participates in these tests.

The first draft passed 365 tests and 25 repeats of 177 Phase 4 tests. Review then
added a disappearing-path regression: profile matching could raise on the
collector/request thread, potentially interrupting unrelated discovery. The
retained `phase4-receiver-lifecycle-red-event-match.log` reproduces that **new draft**
error, not a compat defect. Full matching now runs on the worker and reports its
error through the Future; the corrected final suite includes that regression.
Earlier reports remain retained and do not substitute for final-source results.

Initial isolated lint also rejected an overly broad `object` annotation for the
owned transaction. It now names `CandidateReceiverRegistration`; final whole-project
Pylint passes with the retained isolated Astroid 4.0.4 setup. No system packages
were changed. Expected injected resource-release warnings are fault-test output,
not ignored destructor exceptions or acceptance waivers.

### Final Checks And Remaining Gates

| Check | Result |
| --- | --- |
| Complete isolated suite | **366 passed, zero skips**, no ignored exceptions/tracebacks |
| Original compat focused suite | **55 passed** independently |
| Combined Phase 4 repeats | **25 runs of all 178 tests**, 4,450 passing unittest invocations |
| Quality | Full Python formatting, strict client/create-fake-device typing (14 files), errors-only pylint, bytecode and whitespace pass |
| API/settings preservation | All **276 physical profile inventories unchanged**; no new physical registry entry, metadata or polling-choice advertisement |
| Source/metadata preservation | Direct profile/base endpoints, collection/shared lifecycle, monitor/battery implementations, dock coordinator/settings/adapter, driver, generated metadata and packaging unchanged |
| Default activation | False-by-default private opt-in checked in source and tests; CLI/config/package activation unchanged |
| Kernel builds | Retain strict Phase 3 builds for identical driver tree `026ff958541880a26ca9a118c0147faa8d7d2cf2`; no fresh build claimed |

The final 464-file source/script/fixture manifest matches the implementation
commit byte-for-byte. The checkpoint record binds that commit to the final test,
repeat, quality and preservation reports and verifies their retained log hashes.

**Reverse handover remains unavailable.** Ordinary detach followed by register
would open a serial-claim gap. The next transaction must retain the source claim
through exact child fencing, admitted-work/resource draining and destination
verification, using the existing dock-slot-before-receiver gate order. This
checkpoint does not silently compose an unsafe reverse path or activate discovery
of dock parents/children in production.

Default activation, reverse handover, dock notification/signals/settings RPCs,
cohort persistence and identity-bound announced DPI remain pending. Package
manifests/pins and Naga Control are untouched. No install, module load, production
daemon restart, hardware operation, pairing/scan, push or baseline promotion
occurred. Compat/v1 remain `26b0eeb5`. Any hardware work still requires an announced
controlled validation checkpoint.

Artifacts under
`<git-common-dir>/opencode-validations/naga-v3-pro-dock-8k/2026-10-25/`:

| Artifact | SHA-256 |
| --- | --- |
| `phase4-receiver-lifecycle-refactor.json` | `219836c7b8404f9a7c2e0375e6ddfd6d076d98f4aa08fc54b4cbb831878093d9` |
| `phase4-receiver-lifecycle-red-event-match.json` | `91cea865f67cd440546abc5c4f05aec3af064a771b827f566dd682a920d64dbf` |
| `phase4-receiver-lifecycle-red-event-match.log` | `13f820002c925827f876d1515b31f59514aaa6e93c6b62dc015970e25e9f1141` |
| `phase4-receiver-lifecycle-final-tests.json` | `cef16b61726aceb8099385568f7b9a6af47e73f2391c7c86b51e93969089f183` |
| `phase4-receiver-lifecycle-final-stress.json` | `efdbd84b7e41a7fc4986fbf23174f4485d2aa64a32c32f8c272874c631df0c58` |
| `phase4-receiver-lifecycle-final-quality.json` | `c8b6653ff8250fb942ad2af5b6c204311871812b38fcaeacb373fbb1d61b4580` |
| `phase4-receiver-lifecycle-preservation.json` | `4a9c5101b589867a1b18f5c2ec5e9e7de9ecba2a2d7d3c8e3fff24f4904bf877` |
| `phase4-receiver-lifecycle-checkpoint.json` | `8ed3944658871ac1bb165a1e581e37e7db0544ec9322005e7d74f560619ac78d` |

## Phase 4 Explicit Held-Claim Reverse Handover

Date: 2026-10-25. Status: **explicit dock-to-receiver return implemented and
software-validated**, not automatic firmware switching, production dock activation
or the Phase 4 exit. Tested source:
`452ce063c972f1b4329bd58578c7ffd26645e04f`, after the separate construction/
enrollment extraction `7f93a97a`. All 178 previous Phase 4 tests passed unchanged
at that refactor. Entry is `47730b19`; the preceding 366-test evidence is retained.

### Held Ownership, Ordered Gates And Source Drain

`DockLifecycle.return_to_receiver` delegates to `misc/dock_return.py`. Only an
explicit request with the exact registered dock child/claim, shared receiver
lifecycle and current unclaimed original-receiver epoch can start it. Copied
records, foreign managers, active discovery/cleanup and live/pending/quarantined
receiver routes fail closed. No PID/serial collision silently evicts a receiver.
There is no default event/RPC selector for return, and the daemon is unchanged.

The worker acquires dock-slot then receiver gates, rechecks ownership, and
constructs the actual receiver inertly on a pinned directory. Strict serial
reads must match the source before surrender. Preparation reserves no serial,
publishes nothing, writes no mode and starts no worker/restore. A serial string
alone cannot publish the prepared service. Destination ownership is rechecked
through preparation, not only at request entry or after source cleanup.

Surrender fences the exact dock child/session and invalidates its observations,
while retaining its serial claim in the shared map. The transaction exclusively
owns that retired child's ledger/claim. It releases **both** route gates before
waiting for admitted source settings jobs, including queued jobs and their Future
callbacks. Queued stale settings can therefore enter the dock gate and reject
their I/O. Returns requested from a source setting worker/callback are rejected
rather than permitting a self-drain wait.

After reacquiring dock-slot then receiver gates, the transaction unpublishes and
drains the source query-free without releasing its claim, then rechecks the pinned
receiver serial. Atomic claim transfer to the exact current unpublished receiver
epoch precedes enrollment, verified requested `3:0` mode startup, background
workers and publication. Other constructors never see a free-serial interval.
Both lifecycle managers and the shared worker map own the same worker through
Future callbacks. Ordinary refresh/register do not coalesce behind the return.

Parent detach cancels pending work promptly, then waits for transaction cleanup
outside the dock gate. Shutdown of either manager also cancels/joins without a
gate cycle. After commit, the receiver is independent of its former dock parent.
A fully drained former forward receiver owner can be forgotten without I/O for
an explicit receiver/dock/receiver round trip; live owners are never pruned.

Failure before surrender preserves the source. Failure afterward never republishes
it or performs an automatic restore. Successful cleanup permits releasing the
appropriate held/transferred claim; failed source or destination cleanup retains
the exact owner, callbacks and claim in quarantine. Explicit resource-release
retry is query-free; a failed release is not silently retried in the same request.
Requested serial-keyed intent remains pending without importing observations or
an 8 kHz setting into the direct receiver. No dock query, pairing/scan, remapping,
firmware-route switch or settings restore is part of return.

### Acceptance And Draft Red Evidence

The **30 new tests** include 28 unit/barrier tests and 2 private-bus tests. They
cover claim continuity, queued settings/callback drain without either gate,
exact source/destination replacement, serial disagreement before/after surrender,
pinned pathname reuse, mode-write cancellation, source/destination quarantine,
thread creation/start failure, joint Future callback ownership, parent independence
and shutdown of either manager. Actual inherited receiver DPI/polling/mode APIs
remain intact; no metadata or supported-poll-rate advertisement is added.

Private-bus tests use the actual metadata-only dock service and candidate receiver
against temporary driver files. They exercise return, forward handover and a
second return on the same owner/object path with fresh clients and generations.
GLib remains responsive while source unpublication blocks; the source claim stays
held and the receiver is not published early. Old clients do not acquire the
replacement transport's capabilities implicitly. No connected hardware participates.

The retained `phase4-reverse-red-destination-collision.log` reproduces a **new draft**
bug: a destination record installed during preparation could be rejected only
after surrendering the still-valid source. The final checkpoint rejects this
collision before surrender and preserves both the source and foreign record.
This is not attributed to the compat baseline.

A separate validation-only in-memory mutation prematurely releases the source
claim immediately after fencing. The continuity barrier test rejects it with the
expected missing-claim failure. Its script, log and hashes are retained; no working
file was mutated, no failure was waived, and this is harness-sensitivity evidence,
not a defect in the accepted source.

### Final Checks And Limits

| Check | Result |
| --- | --- |
| Complete isolated suite | **396 passed, zero skips**, no ignored exceptions/tracebacks |
| Original compat focused suite | **55 passed** independently |
| Combined Phase 4 repeats | **25 runs of all 208 tests**, 5,200 passing unittest invocations |
| Quality | Full Python formatting, strict client/create-fake-device typing (14 files), whole-project errors-only pylint, bytecode and whitespace pass |
| API preservation | All **276 physical profile endpoint/settings inventories unchanged**; physical registry and metadata-only child API unchanged |
| Source preservation | Daemon activation/CLI, physical profile/base endpoints, shared collection/lifecycle, original monitor/battery implementations, dock kernel adapter/settings store, driver, packaging and generated metadata unchanged |
| Kernel builds | Retain strict Phase 3 builds for identical driver tree `026ff958541880a26ca9a118c0147faa8d7d2cf2`; no fresh module build claimed |

Final lint uses Pylint 4.0.7 with isolated Astroid 4.0.4 and a temporary cache;
the incompatible installed Astroid combination was not used, and no system package
was changed. The final 467-file source/script/fixture manifest matches the tested
implementation commit byte-for-byte. The checkpoint binds that commit to reports
and verifies every final test/repeat/quality log hash.

These are host ownership/software results, not proof of firmware-atomic routing,
effective polling, physical input delivery or visual lighting state. Default
activation, dock events/transport-change signals, settings RPCs, cohort persistence
and identity-bound announced DPI remain pending, as do Naga Control, coordinated
candidate packages and all hardware acceptance. No install, module load, production
daemon restart, hardware operation, pairing/scan, implementation push or baseline
promotion occurred. Compat/v1 remain `26b0eeb5`; unrelated checkout work and package
pins/manifests are untouched. Announce a controlled checkpoint before any future
hardware action.

Artifacts under
`<git-common-dir>/opencode-validations/naga-v3-pro-dock-8k/2026-10-25/`:

| Artifact | SHA-256 |
| --- | --- |
| `phase4-reverse-refactor.json` | `52402fff0e074cb260bdebbb3a798c5e673cccbbe146dfe033896244741ca709` |
| `phase4-reverse-red-destination-collision.json` | `9c5401dfd7043a3c2052a0cc78314ebf360e5004fd986ed9e34bf2a473d319d4` |
| `phase4-reverse-red-destination-collision.log` | `c8e2a305eebe37dbea37e48f6629cbad2844b82859dc99c9f106e10851b66e7a` |
| `phase4-reverse-mutation-held-claim.json` | `6c2c7b943f9d7421cdfb93f102aae2460de291e5c99a972397593aba93a199ad` |
| `phase4-reverse-mutation-held-claim.py` | `b79ef05ec9d68f740466da8ab016275d13660236f22d2598283ed733e4fd5e71` |
| `phase4-reverse-mutation-held-claim.log` | `d73aca1fd704192371c5abab2bcfecf888637c91d8e61352b62203d893b88252` |
| `phase4-reverse-final-tests.json` | `d03627aab9e39b584a12032e2c11d3c903dc07b7b91dc1b587ab9535bab9ae6d` |
| `phase4-reverse-final-stress.json` | `0d88b0371a76c232aa7012f5192d82a37d950af76be0cd39249a7815fe95cea1` |
| `phase4-reverse-final-quality.json` | `f96a6b968fd60a110e7c1a3456a6d6fe635cbd59e779607d48deec970cf70999` |
| `phase4-reverse-preservation.json` | `be4cbe5119758cde74dadea7c50ee8d709349f44bd9a10624a6699a034bb4855` |
| `phase4-reverse-checkpoint.json` | `48103c5181dd6b64bb2a267c7ab7572541b917778b6b87f7a3385efcf2c5be44` |

## Phase 4 Guarded Physical Dock Parent Foundation

Date: 2026-10-25. Status: **explicit parent transaction implemented**, not dock
event/signal integration or the Phase 4 exit. Entry: `1cba40a2`. The receiver's
bounded async RPC machinery was first extracted separately at `354fc31a`; all
208 existing Phase 4 tests passed unchanged at that behavior-preserving refactor.
Receiver signatures, private dispatch hooks and admission/drain semantics remain
intact. This does not refactor or activate daemon discovery.
Tested implementation: `918afcc5870fa9506cda3ebab91576eedb814713`.

### Explicit Ownership And Pin Lifetime

`misc/dock_candidate.py` adds a non-registry `CandidateMouseDockPro` and I/O-free
`CandidateDockRegistration` owner. The embedding caller must own the worker and
physical route gate through execution/cleanup, without collection locks across
I/O. There is no daemon caller, dock opt-in, watcher, timer or child construction
in this checkpoint. Existing receiver and dock-child lifecycles are unchanged.

The transaction matches the original `0003:1532:00A4.*` control-interface path,
pins its directory and strictly reads the real dock serial with `O_NOFOLLOW`.
Unpublished construction skips mode/brightness/effect startup writes, including
configured legacy persistence and dual-boot restores. It starts no mouse monitor,
battery worker or input grab. Serial claims use the shared lifecycle map, never a
generated authorization serial or a second serial map.

After exact epoch/claim/collection enrollment, activation verifies the pinned
serial again. Default `DRIVER_MODE=False` produces no mode write. An explicitly
configured physical dock driver mode is written as `3:0` and read back, with
another serial verification before publication. No automatic brightness/effect
restore occurs. Mouse mode, RF pairing/routing and physical input delivery are
not established by physical dock mode.

Existing physical lighting, matrix, metadata and mode APIs retain their signatures
and semantics. Cached brightness/effect getters remain cached; this is not an
observed-state upgrade. D-Bus endpoints run on bounded owned RPC workers; all 16
slots include undelivered replies. Internal effect/suspend helpers use the same
admission fence synchronously. No mouse DPI/polling/battery, transport metadata,
supported-poll-rate, relay or pairing endpoint is added to the parent.

The full admitted endpoint retains its physical directory pin through open/write
and completion. A check only at `get_driver_path` is insufficient: after that
check an admitted open must not target a closed/reused FD. Retirement performs
bookkeeping only, without mode-mutex waits, and rejects new/nested work. It cannot
undo an already-admitted kernel command. Cleanup drains accepted-but-not-started
RPCs and dispatching success/error completions before unpublication or pin close,
without collection locks. Queued GLib replies cancel without requiring GLib to run.
Pinned operations never follow a reused physical pathname to a replacement dock.

Teardown never calls legacy device close, queries mouse state, resets mode or
restores settings. Failed callbacks/claims remain owned for explicit query-free
retry. Constructor failures, including failure after serial reservation, retain
the exact raw service/pin rather than replacing it with an empty owner. Exact
identity/epoch/claim and quarantine checks preserve replacement records and
foreign cleanup owners. The dock owner is neither a cooperative receiver nor a
receiver lifecycle; sharing the role-neutral admission primitive does not make
the parent eligible for either receiver handover role.

### Focused And Sensitivity Coverage

The **35 new tests** comprise 33 unit/barrier tests and 2 private-bus tests.
Unit/barrier tests cover unpublished write-free construction, strict serials,
serial symlinks, path/interface rejection, default and explicit mode behavior,
before-activation serial changes, registry/endpoint-table preservation, physical
lighting payloads, collision rejection, pathname reuse, exact stale retirement,
publication failure, raw constructor quarantine and explicit retry. They also
cover the 16-slot bound, thread creation/start failure, accepted-but-not-started
RPCs, cancelled queued replies, dispatching success/error callbacks and a blocked
open/write retaining its pin through retirement.

The private-bus fixture uses the actual candidate parent and Python client,
temporary driver files and an activation-free bus. It verifies physical PID
`00A4`, inherited lighting/brightness, absent mouse capabilities and a responsive
GLib loop during blocked physical I/O. Explicit retirement rejects the late I/O;
fixture teardown drains owned jobs/pins. This is not an actual-daemon discovery
or notification-watcher acceptance test; those remain to be implemented.

`phase4-dock-parent-mutation-pin-drain` is a validation-only in-memory omission
of the parent's operation/job drain. The pin-lifetime barrier rejects it because
cleanup escapes before the admitted open/write finishes. No working source file
is mutated and no accepted-source failure is waived.

`phase4-dock-parent-red-foreign-quarantine` retains a separate **new-draft** red
regression: failed cleanup could overwrite a foreign quarantine record. Its test
is attached in memory to the draft harness before being retained in the accepted
suite. The final owner preserves the foreign record while retaining its own
failed callbacks, including raw-constructor failures. The retained
`phase4-dock-parent-accepted-sensitivity.json` reruns that original reproduction
green and the pin-drain mutation red against the accepted source manifest. This
finding is not attributed to the immutable compat baseline. Earlier 429-test/
241-test-per-repeat reports are superseded by the final checkpoint, not reused
as evidence for the two additional quarantine regressions or their refined
implementation.

### Accepted Checks

| Check | Result |
| --- | --- |
| Complete isolated suite | **431 passed, zero skips**, no ignored exceptions/tracebacks |
| Original focused compat suite | **55 passed** independently |
| Combined Phase 4 repeats | **25 runs of all 243 tests**, 6,075 passing unittest invocations |
| Quality | Full Python formatting, strict typing over 14 existing client/create-fake-device files, whole-project errors-only Pylint, bytecode and whitespace pass |
| API preservation | All **276 physical profile endpoint/settings inventories unchanged**, including runtime parent-construction checks |
| Source preservation | All previous tests, daemon/CLI/activation, physical profiles/base, shared collection/lifecycle, forward/reverse owners, dock child/session/settings and existing generated metadata/fixtures unchanged |
| Kernel builds | Retain strict Phase 3 builds for identical driver tree `026ff958541880a26ca9a118c0147faa8d7d2cf2`; no fresh module build claimed |

Lint uses isolated Pylint 4.0.7/Astroid 4.0.4 and temporary caches, not the
incompatible installed Astroid combination. No system package is changed.
The final **471-file** source/script/fixture manifest matches the tested source
commit byte-for-byte. The checkpoint verifies every accepted test/repeat/quality
and sensitivity log hash and binds that source revision to its artifact reports.

Artifacts under
`<git-common-dir>/opencode-validations/naga-v3-pro-dock-8k/2026-10-25/`:

| Artifact | SHA-256 |
| --- | --- |
| `phase4-parent-rpc-refactor-final.json` | `a76c06d745ece3c37f62e57e6a444bf69b627f3495511435456c7569fa6aee11` |
| `phase4-dock-parent-accepted-tests.json` | `9bb4209a72afb5d08d582cd192552aefbd233adb8a79b66f028ee81e4ccf1364` |
| `phase4-dock-parent-accepted-stress.json` | `3170714eeefd75b29647e6c25e5101024c60c900fd058715c7898fe8d88454f2` |
| `phase4-dock-parent-accepted-quality.json` | `4663957a44b421fa927b0e83dbf4f01d135d0c84f89f843871dc5f41ee722ba9` |
| `phase4-dock-parent-accepted-preservation.json` | `7f7f249ca96f2ea6e782dd14cd0b619aea2b49ea91d8aa7065e49a057bf14941` |
| `phase4-dock-parent-accepted-sensitivity.json` | `a8488e21fe404bafd028c46736267fb05ac7684a7572372fea3e4ce7d667933f` |
| `phase4-dock-parent-red-foreign-quarantine.py` | `087913dc7b513ab52bf989b30915e606016f14f46208533c3cc313f8d21a545f` |
| `phase4-dock-parent-red-foreign-quarantine.json` | `ddee116968d02c6fa4d91ffea9fd522e073db5a295052c5191835e4b9aa4ced5` |
| `phase4-dock-parent-red-foreign-quarantine.log` | `327063b02a4a3c999bb3d929df10f14cca99bc5fb5c6428c6199ae4f092def74` |
| `phase4-dock-parent-mutation-pin-drain.py` | `934b4040f4cc79a4f0a36298bb7d823e6b2582af3f9cf4fc3c174baee1e332b9` |
| `phase4-dock-parent-checkpoint.json` | `633b56cd7cb13d6f4c207c095a54af2875b96d1f625fd4e62e9b700fe51277e6` |

### Remaining Integration And Limits

The next parent/event work needs an async registration/removal/shutdown owner,
private false-by-default dock selection, passive `mouse_connected` notifications,
bounded/coalesced verification and exact-identity transport-change signals. Passive
readiness acknowledgement must not perform a live RF identity query. Repeated
up values can represent a new generation, while identity confirmation can itself
notify the passive file; both need explicit coalescing/self-notification tests.
Unknown child state must retain registration/claim without false removal.

Logical children still need exclusion from legacy physical effect, persistence
and suspend/resume loops. Watchers/managed work must be fenced before daemon joins.
Settings RPCs, cohort persistence/restore policy and identity-bound announced DPI
remain deferred. Naga Control, candidate packaging and hardware acceptance are
unchanged gates. No installation, module load, daemon restart, hardware operation,
pairing/scan, implementation push or baseline promotion is performed here. Announce
a controlled hardware checkpoint before requesting any connected-device action.

## Phase 4 Guarded Dock Discovery, Passive Events And Transport Signals

Date: 2026-10-25. Status: **guarded candidate discovery/events implemented and
software-validated**, not default activation, settings RPC activation or the
Phase 4 exit. Entry: `e3947063`, following the separately tested physical parent
and shared RPC foundations. No behavior-preserving receiver-manager refactor is
bundled into this functionality checkpoint; receiver transactions/fences remain
unchanged. Existing tests are retained byte-for-byte.
Tested implementation: `44c216bcf3e6ce41bce8d07cc729ff0110900f25`.

### Owned Parent And Child Integration

`RazerDaemon(..., _candidate_docks=False)` is a private, strict-boolean Python
opt-in. Both dock and receiver opt-ins default to false; no CLI/config/package
activation is added. Opted-in original Dock Pro routes use `DockDiscovery` and
the existing `CandidateDockRegistration`, rather than legacy construction or
automatic retries. Parent owners, construction, matching, publication, rollback,
watchers and removal workers share the daemon's exact epochs, gates, claims,
collection and quarantine. Concurrent exact-epoch registration coalesces, with
at most 16 managed parent owners. Startup returns without waiting for device I/O
and later announces the committed parent/child through GLib.

Child controls duplicate the verified physical parent's pinned directory inside
its admitted operation, after another strict parent serial check. They own that
independent FD rather than reopening a reusable physical pathname. The passive
watcher owns a separate attribute FD. Removal fences immediately and waits for
the setup worker/callbacks before draining resources or releasing the physical
claim, covering an FD acquired just before retirement but not yet enrolled in
the watcher ledger. All setup/device I/O and blocking cleanup run outside
collection locks; parent/child route gates are not held across each other's waits.

`DockLifecycle.begin_close` fences child sessions and pending reverse work without
I/O. Daemon shutdown stops watchers and managed work before shared worker joins.
Child cleanup failures keep parent ownership/claims for explicit query-free retry;
generic daemon quarantine cleanup skips managed parent/child owners. Constructor
quarantine is not automatically retried in the failed registration request.
Physical RPC cleanup still drains admitted opens/writes before closing its pin.
The established dock-slot-before-receiver order and held-claim handovers remain
unchanged apart from lifecycle notification hooks.

### Passive Readiness And Bounded Verification

`DockNotifications` acknowledges sysfs readiness using only passive
`mouse_connected`, never the RF-verifying `mouse_identity` file. It makes an
initial verification request and acknowledges subsequent `POLLPRI`/`POLLERR`
events. A repeated `1\n` is not discarded: it can represent a new kernel
identity/generation. The bounded poll wait permits query-free stop signalling;
timeouts do not read files, query RF, retry writes or restore settings. Unknown
acknowledgement or a lost watcher does not itself confirm mouse disconnection.

Workers use the existing strict kernel-session adapter for identity verification.
There are at most 16 verification admissions, with one per parent and one
coalesced dirty bit. Admission lasts through result delivery and **all Future
callbacks**, not merely the endpoint or Future result. Notifications during a
blocked verification/callback produce one follow-up after drain. The harness
includes an identity-confirmation self-notification and 1,000-event bursts,
without a timer-driven RF loop or an unbounded stream of callback-held workers.

Unknown verification retains the exact child and serial claim but marks it
unavailable and invalidates observations. Recovering the same kernel tuple
preserves its daemon identity without signals. Confirmed down retires only that
child. A changed verified tuple drains/unpublishes the old child before publishing
a new exact identity. A receiver serial collision remains busy and never triggers
automatic surrender, enrollment, pairing, input grabbing or settings restore.

### Exact Transport Notifications And Physical-Loop Separation

Bookkeeping-only lifecycle hooks queue route-coalesced changes onto one pending
GLib callback. Announcements compare exact collection identities across both
receiver and dock maps. Existing no-argument `device_removed`/`device_added`
signals represent a transport replacement as a removal/addition pair. Copied,
stale or unannounced identities cannot remove a newer announcement; unknown state
produces no false removal. Hooks cover registration/replacement and both explicit
handover directions, including source surrender before a destination failure.
There is no new public handover selector or automatic event-to-handover mapping.

The logical service gains only an internal `DEVICE_ROLE='logical'` marker; all
its methods/decorators remain unchanged, verified by AST comparison. Legacy
effect-sync, suspend/resume, persistence, sibling-interface aggregation and
collection effect broadcasts exclude logical children. No fake physical fields,
effect state, battery worker or persistence schema are added to the child.
Physical dock APIs still report physical `00A4`; the logical child separately
identifies validated mouse `00E8` through metadata. Direct receiver/wired APIs
still advertise neither transport metadata nor supported-poll-rate endpoints.

### Acceptance And Sensitivity

The **36 new tests** comprise 32 unit/barrier tests and 4 actual-daemon private-bus
tests. They cover exact/coalesced registration, finite parent/verification
admission, independent pins, pathname reuse, blocked setup/removal, raw constructor
quarantine, watcher/thread failures, query-free retirement/retry, callback-held
admission, stale identities, unknown/recovery/down/replacement, signal coalescing,
logical-loop filtering and shutdown fencing before joins.

The actual daemon uses temporary dock/receiver files, an activation-free bus and
a test-owned pipe to drive the real passive watcher/acknowledgement logic. Tests
exercise distinct physical parent and metadata-only child objects, unknown state,
same-up generation replacement and a responsive GLib loop while live verification
blocks. Explicit receiver/dock/receiver round trips emit transport pairs; a
passive notification while the receiver owns the serial does not evict it. Fresh
clients observe the replacement APIs, and removal of the former parent after
return leaves the independent receiver alive. These are not connected-device
sysfs-notification, firmware-routing or input-delivery acceptance results.

Two retained validation-only in-memory mutations test harness sensitivity:
releasing verification admission before callbacks, and suppressing subsequent
passive up notifications. The callback/burst and duplicate-up tests reject them
with intentional failures. Their scripts, logs and source hashes are retained;
working source files are not mutated and no accepted-source failure is waived.

| Check | Result |
| --- | --- |
| Complete isolated suite | **467 passed, zero skips**, no ignored exceptions/tracebacks |
| Original focused compat suite | **55 passed** independently |
| Combined Phase 4 repeats | **25 runs of all 279 tests**, 6,975 passing unittest invocations |
| Quality | Full Python formatting, strict typing over 14 existing client/create-fake-device files, whole-project errors-only Pylint, bytecode and whitespace pass |
| API preservation | All **276 physical profile endpoint/settings inventories unchanged**; logical child method/decorator ASTs unchanged |
| Source preservation | Physical profiles/base, receiver transactions/lifecycle/fences, direct monitor/battery implementations, requested-intent store, client library, prior tests, generated fixtures/metadata, driver and packaging unchanged |
| Kernel builds | Retain strict Phase 3 builds for identical driver tree `026ff958541880a26ca9a118c0147faa8d7d2cf2`; no fresh module build claimed |

Final lint uses isolated Pylint 4.0.7/Astroid 4.0.4 and temporary caches; no system
package is changed. The source-bound checkpoint verifies the accepted test,
repeat, quality and sensitivity log hashes and binds the full tested manifest to
the implementation revision. Its **475-file** source/script/fixture manifest
matches that tested implementation commit byte-for-byte.

Artifacts under
`<git-common-dir>/opencode-validations/naga-v3-pro-dock-8k/2026-10-25/`:

| Artifact | SHA-256 |
| --- | --- |
| `phase4-dock-events-final-tests.json` | `5388140c70892a5282e5837c55bda79a14bbb1babcae54d5df774e743d9de872` |
| `phase4-dock-events-final-stress.json` | `f6766f04181b1781dc699ddaf8af8eec5f597344a6207e6cedd1ec46a8cc9ddc` |
| `phase4-dock-events-final-quality.json` | `4e22b9a9dbb1c835d7bda52b7e96866694e214f0ad1dd930cde073199a577cdf` |
| `phase4-dock-events-preservation.json` | `02e63eee241135d65d6643fbdf61de70b9615fb50a3b70a617325184ef0d995e` |
| `phase4-dock-events-profile-api.log` | `6ec576974c6ab0d27370480af70407b8f072c624f0a03e09c8b42b263be5ab17` |
| `phase4-dock-events-sensitivity.json` | `2cc7676a99241c0cad945ff05b37336b9ae24180e5d99b7bc09c63d7baf46248` |
| `phase4-dock-events-mutation-admission.py` | `609c020f6d8b329975c433385385233e842dbb5af77910e59bd074c2cab4b84a` |
| `phase4-dock-events-mutation-duplicate-up.py` | `dae825ca7c3a00faf29f153687fb3994e7033783fb5beeded073649adcdb6497` |
| `phase4-dock-events-sensitivity-admission.log` | `9cfbdfc840c0b307da70e216f9492e9d0d76ef30edc3c71830e44e2588a8d59a` |
| `phase4-dock-events-sensitivity-duplicate-up.log` | `91747af4fca0e2ff46ac410217a66c43aec164e6164cfa48b891ec0f1ddb9e29` |
| `phase4-dock-events-checkpoint.json` | `1521a146e64d646a0b2a99e72a5f7f34e79112af63d6ee9aa6f4ef4771390b53` |

### Limits And Next Gates

Default activation remains closed. Settings RPC advertisement, cohort intent
persistence/restore policy and identity-bound announced DPI are still pending,
as are Naga Control, coordinated candidate packaging and all hardware acceptance.
The child remains metadata-only and the default candidate store is memory-only,
with no durability claim or automatic restore. No candidate installation, module
load, production daemon restart, connected-hardware operation, pairing/scan,
implementation push or baseline promotion occurred. Compat/v1 remain `26b0eeb5`;
unrelated checkout work and package pins/manifests are untouched. Announce a
controlled hardware checkpoint before requesting any connected-device action.

## Phase 4 Isolated Intent Cohort And Generation-Bound Settings

Date: 2026-10-25. Status: **opt-in settings service/client and selected isolated
file policy implemented and software-validated**, not default activation or the
full Phase 4 exit. Entry: `bfac03dc`, following accepted discovery documentation
`397ff333`. The behavior-preserving intent-file I/O extraction is separately
committed at `bfac03dc`; all **279 existing Phase 4 tests passed unchanged** before
the functionality was added. Tested implementation:
`ddbde6b3cdadeb9e5d07935b04ff7a971785eee3`. The exact implementation revision and
tested source manifest are bound by `phase4-settings-rpc-checkpoint.json`.

### Selected Policy And Owned Startup

The user selected **isolated, explicit-only** persistence: explicitly supplied
separate candidate file, requested values only, no legacy migration, observations
memory-only, and restores only on explicit request. Private settings/path options
default to false/absent, additionally require opted-in docks, and add no CLI/config
or package activation. Legacy persistence and the metadata-only service are unchanged.

`DockSettingsCohort` allocates without I/O. Before any parent construction/device
I/O or settings publication, managed registration waits for its one owned load
worker outside collection locks and route gates. Missing files start empty without
creating a file or choosing defaults. Failed loads retain a failed Future: even a
fresh parent epoch or corrected file cannot silently retry or fall back to legacy/
memory settings. Retirement during load prevents device construction/publication;
shutdown joins the load worker before closing its file resources.

The existing directory must be private and owned. A pinned directory and exclusive
advisory lock retain one cooperating owner. Strict file validation rejects symlinks,
hardlinks, wrong owner/permissions, legacy aliases and malformed state. Directory,
lock and target replacement checks bracket reads/writes; file writes use a private
temporary, file fsync, atomic replace, directory fsync and replacement-identity
checks. Foreign changes are not deliberately adopted or overwritten. Advisory
locking is not a same-UID adversarial security boundary or atomic file compare-
and-swap; finite checks do not eliminate arbitrary noncooperating writer races.

The already-persisted restore path also checks storage before its no-change flush
shortcut. Thus external file changes cannot be skipped merely because a revision
was previously durable. Detected storage validation/write failures clear remembered
`requested_persisted` flags, retain intent, perform no device write and report
`org.razer.Error.PersistenceUnavailable`, not a stale mouse registration. Snapshots
remain bookkeeping-only, not continuous file-freshness/ownership checks. Storage
failure does not fabricate a transport change or erase a valid hardware observation.
Shutdown reports persistence failure while still releasing query-free resources.

Loading, startup, reconnect, notifications and either explicit handover never
apply saved requests. An explicit restore/new write is required. Loaded requests
start pending with no observations/ACKs; lighting remains ACK-only with no visual
readback. The file contains no kernel/daemon generation, observation or success marker.

### Additive Service And Strict Native Handle

Only the separately selected `DockNagaSettingsService` exports
`razer.device.dock.settings.{readSetting,writeSetting,restoreSetting,getSettingState}`.
Inputs are expected daemon generation plus setting name (`ts`), with `aq` values
for write (`tsaq`); outputs are strict version-1 `a{sv}` snapshots. The exact live
registration/generation is checked before intent mutation. All ten bounded kernel
vectors are covered; no legacy unversioned mouse setters are retrofitted. Only
this subclass adds six-rate `getSupportedPollRates`; physical profiles and the
metadata-only child retain their original APIs. Mode control/remapping stay false.

At most 16 replies include queued GLib completions, independently of the existing
16-job backend bound. Retirement cancels queued completions without a GLib wait;
dispatching native completions drain before unpublication. Backend ownership stays
with its established lifecycle, without a queued-worker/route-gate deadlock.
Storage/RF operations remain off GLib and outside collection locks.

The introspection-gated `.dock_settings` property constructs an explicit handle
bound to the unique bus owner, serial and daemon generation. It validates ready
transport metadata; a retained handle can query intent while readiness is unknown.
Read/write/restore/state responses reject unknown schemas, changed identities,
missing/extra fields, invalid vectors, wrong integer/array variant widths (including
empty arrays) and inconsistent presence/observation flags. Native values use tuples
and `None`, never missing-value defaults. A bookkeeping-only schema check precedes
the first write/restore unless a previous read/state already validated it.

### Tests, Sensitivity And Preservation

The **49 new tests** comprise 21 file/startup tests (including four discovery/load
barriers), 11 actual-service/backend tests, 10 native parser/client tests and seven
actual-daemon/private-bus tests. They exercise every vector, stale generations,
blocked/failed load, no fallback/retry, storage ownership/conflicts, directory fsync
failure, unknown intent, bounded/cancelled replies and dispatching-completion drain.
Private-bus tests restart separate fake-daemon processes with the same intent file:
requests reload pending without writes, old unique-owner handles fail, and only
explicit restore applies the saved request. Blocked physical writes leave GLib
responsive, and removal rejects late completion. No desktop/system bus, host udev,
physical HID or connected-device sysfs is used.

Three validation-only in-memory guard omissions are rejected by targeted tests:
skipping storage validation on a no-change restore, ignoring the expected client
generation, and omitting the initial cohort-load gate. Each produces exactly one
intended unittest failure, without changing working files. These are sensitivity
experiments, not failures attributed to the compat baseline. Initial draft lint
diagnostics for borrowed fixture fields were fixed with explicit annotations;
partial pre-annotation repeat logs are retained separately, not accepted as the
final source-bound repeat evidence.

| Check | Result |
| --- | --- |
| Complete isolated suite | **516 passed, zero skips**, no ignored exceptions/tracebacks |
| Original focused compat suite | **55 passed** independently |
| Combined Phase 4 repeats | **25 runs of all 328 tests**, 8,200 passing unittest invocations |
| Quality | Whole-project Python/C formatting, strict typing over **15** client/create-fake-device files, whole-project errors-only Pylint, bytecode and whitespace pass |
| Physical APIs | All **276 physical profile endpoint/settings inventories unchanged** |
| Source preservation | All previous tests, physical profiles/base, shared collection/lifecycle, candidate RPC/receiver/handover owners, session adapter, metadata-only service, driver, packaging, scripts and generated metadata/fixtures unchanged |
| Kernel builds | Retain strict Phase 3 evidence for identical driver tree `026ff958541880a26ca9a118c0147faa8d7d2cf2`; no fresh module build claimed |

Lint uses isolated Pylint 4.0.7/Astroid 4.0.4 and temporary caches; no system
package changes. The checkpoint binds the **482-file** source/script/fixture
manifest and verifies accepted log/report hashes against the implementation commit.

Artifacts under
`<git-common-dir>/opencode-validations/naga-v3-pro-dock-8k/2026-10-25/`:

| Artifact | SHA-256 |
| --- | --- |
| `phase4-settings-storage-refactor.json` | `804e8ee3b80df489c0d9ec950b92cef49bac0a7ed0c3789043e61266ccf990b4` |
| `phase4-settings-rpc-final-tests.json` | `fbbdb0390044c8a969ced259e0949c943805b1c20cb65885d78aaa0e8257ad27` |
| `phase4-settings-rpc-final-stress.json` | `4bb5edd78a35640d7849dc4ac7092fefcaba47abbcb64f22077cb752ec181e6e` |
| `phase4-settings-rpc-final-quality.json` | `0eb8f68b933b0a86f713948d616889c52d565edbfaa5ac122f3f5aa57451865f` |
| `phase4-settings-rpc-final-preservation.json` | `3f418b59a1f272373650d52d2db002ac0c13f79da710d45d69d7f83f8aca346a` |
| `phase4-settings-rpc-sensitivity.json` | `0f91196e065bae5c94839ec9e71911a84fa08d599c4a574e6dc975e1dc1ed73f` |
| `phase4-settings-rpc-mutations.py` | `9e48bffbb7080a5102fbe6684f490d25406ba3aab55be2a9f0b456ee930ec876` |
| `phase4-settings-rpc-validator.py` | `89438a335bc07bb78ca5ef30ccd6aa2a11d7def681462411ca8561fe541dc262` |
| `phase4-settings-rpc-checkpoint.json` | `9c9d0ffb25c796ccaa7eabd6757f2de1949c578b7cfe4a447cad3d1a315e32a5` |

**Remaining:** identity-bound announced DPI, default activation policy, Naga Control,
coordinated candidate packaging and all physical acceptance. Phase 4 remains open.
Nothing was installed/loaded, no production daemon restarted, no connected-device
action or pairing/scan occurred, and nothing was pushed/promoted. Fake-daemon
restarts above are private-bus tests only. Compat/v1 remain `26b0eeb5`; unrelated
checkout work and package pins/manifests are untouched. Announce a controlled
hardware checkpoint before requesting any connected-device action.

## Phase 4 Identity-Bound Passive DPI And Software Exit

Date: 2026-10-26. Status: **Phase 4 source/software exit complete with private
opt-ins**, not default activation, Naga Control, packaging or hardware acceptance.
Entry: `f4b8aadb`. Kernel ABI/state/fixture functionality is separately committed
at `f9a6e9fc`; daemon consumption is a separate functionality commit at
`33bbaa28d3264a674eaf640214cf09b7a64143a1`. No unrelated
behavior-preserving refactor is bundled into either change. Exact source and
artifact bindings are recorded by `phase4-dpi-checkpoint.json`.

### Atomic Passive Identity And Sample Ordering

New read-only `mouse_dpi_observation` returns one cached version-1 identity/
sequence/DPI tuple. It performs no USB/RF query, requires a confirmed live Naga
identity, and rejects unavailable/out-of-contract values. The legacy unversioned
format is unchanged and is never a daemon fallback. Each valid announcement,
including equal values, advances a generation-scoped unsigned-64 sequence.
Retirement resets it; exhaustion invalidates samples without wraparound or
fabricating transport ownership. Host setters/getters do not synthesize reports.
The existing bounded decoder, source ownership, spin-locked snapshot, work queue
and teardown ledger are reused; direct mouse/receiver code is unchanged.

Only the opted-in settings cohort enables a separately owned passive watcher
and bounded DPI consumer. DPI-only notifications never request identity/RF
verification, pairing, handover, restore or persistence. One admission per exact
parent plus a dirty bit, at most 16 overall, remains held through Future callbacks.
Jobs use the existing lifecycle slot gate and exact parent/child/kernel-target
guards. Unknown children cannot be revived by DPI. Missing versioned attributes
on older candidates leave settings usable with no watcher or unversioned fallback.

Successful explicit DPI/DPI-stage reads and writes establish a cached-only
sequence floor after their I/O under that same route gate. Older, duplicate or
reordered samples cannot replace newer explicit observations. Failed fence reads
or uncertain physical operations require discarding the next valid rebase sample;
the known floor never decreases. Malformed/absent/foreign samples clear only
announcement-derived observations, not confirmed writes or unrelated readiness.

Newer accepted reports update memory-only `observed` DPI. They preserve requested
values/revision and persistence, cannot clear unapplied intent even when equal,
and never trigger physical writes. The existing settings wire schema/native
parser remains unchanged. This is a last-reported observation, not an RF getter,
apply ACK, firmware timestamp or guarantee about delayed reports/current hardware.
The conservative fence may discard a real concurrent report; explicit reads are
required for verified current DPI. Finite host guards do not establish an RF lease.

### Coverage And Accepted Evidence

The **26 new tests** comprise 21 parser/session/lifecycle/watcher tests and five
actual-daemon/private-bus tests. They cover target/schema/sequence/vector rejection,
pending intent during delayed samples, query/write/stage fences, failed fences,
uncertain writes and explicit revalidation, sequence replay, bounded callback-held
admission, thread failures, queued/in-flight retirement, unknown readiness,
descriptor/thread rollback, missing attributes and watcher self-join rejection.
Private-bus tests drive the real watcher via a test-owned pipe and prove unchanged
intent-file bytes, no extra RF identity reads or setting writes, strict old-sample
rejection and a responsive GLib loop while a passive sample blocks.

The real-source C state harness adds sequence/deduplication/range/retirement/
exhaustion checks. Integrated accessory tests exercise the new sysfs reader,
notification publication and failure/unwind ownership while retaining all prior
assertions. Only those two prior harness files are extended; other previous tests
remain byte-for-byte unchanged. The generator gains one explicit read-only unknown
placeholder entry; only the Dock Pro fixture changes. All 276 fixtures and
AppStream reproduce byte-for-byte in an owned temporary Git copy.

Four retained in-memory mutations are rejected by exactly one intended unittest
failure each: omitting target matching, omitting the post-operation fence,
promoting an equal announcement into applied intent, and permitting sequence
wraparound. The fence experiment also removes only its scripted expected passive
reads, so the failure tests ordering rather than leftover test I/O. Working files
are never mutated. These are sensitivity evidence, not compat-baseline defects.

| Check | Result |
| --- | --- |
| Complete isolated suite | **542 passed, zero skips**, no ignored exceptions/tracebacks |
| Original focused compat suite | **55 passed** independently |
| Combined Phase 4 repeats | **25 runs of all 354 tests**, 8,850 passing unittest invocations |
| Affected sanitized C harnesses | **10 runs of eight GCC/Clang ASan/UBSan tests**, all pass |
| C scenarios | State: **33**; integrated accessory lifetime: **1,872**; verified sessions: **65,715**; setting vectors: **524,646**, per compiler |
| Strict modules | All four modules built with `KCFLAGS=-Wall -Werror` on **7.3.0-5-cachyos / Clang+LLVM** and **6.18.55-2-cachyos-lts / GCC**, no compiler-mismatch notices |
| Quality | Full project Python/C formatting, strict client/create-fake-device typing (15 files), errors-only Pylint, bytecode and whitespace pass |
| Preservation | All **276** physical endpoint/settings inventories, physical profiles/base, daemon/CLI/default opt-ins, receiver/handover owners, settings RPC/native client and isolated file owner unchanged |
| Generation | All **276 fixtures** and AppStream reproduce; only the new Dock Pro passive placeholder and its generator metadata are added |

The available current headers changed since the earlier checkpoints: fresh builds
use `7.3.0-5-cachyos`, not the previously recorded `7.2.10-1-cachyos`. Module files,
hashes and build logs are retained, **not installed or loaded**. Lint uses the
retained isolated Astroid 4.0.4 wheel with Pylint and temporary caches, without
changing system packages. The expanded **496-file** source/script/fixture manifest
also inventories additional tracked build/script files beyond the previous scope.
The compiled and tested driver tree is `4a341cfb76d1bb15da8ce88ce8e9ea5b971e59fd`.

Draft-only fixture cleanup/formatting issues and an initial generator-runner
missing its temporary Git index were corrected. The generator's new metadata
entry was then included in the accepted source. Partial earlier repeats and the
earlier sanitizer batch's whole-source hash mismatch are not final acceptance;
all accepted reports bind the corrected manifest. No accepted-source failure is waived.

Artifacts under
`<git-common-dir>/opencode-validations/naga-v3-pro-dock-8k/2026-10-26/`:

| Artifact | SHA-256 |
| --- | --- |
| `phase4-dpi-accepted-tests.json` | `20b2e9bbb2182d519c596322aa15ea54c8bed15bde3065c660c05a7d5c317e03` |
| `phase4-dpi-accepted-stress.json` | `572a88b576559bea19f5a7aaca5697e741b9fad42c35127759d7c7b9c0cc1fc8` |
| `phase4-dpi-accepted-quality.json` | `5e65c83a1fa635bd483c831bbe88dc2b16eb5a5d986605520c9ca1831c882710` |
| `phase4-dpi-accepted-preservation.json` | `2d3c6b08058f21949e9eb51cab6f59faa5a08fd5a00cbd34bc0293aba2e1cded` |
| `phase4-dpi-kernels.json` | `cc38fc28c41d096660dcb66d59ea8d1bc8cb787bea898be3df506ebc14d7a219` |
| `phase4-dpi-accepted-sanitizers.json` | `806edb378337f47034ba7c5960c318bfce318b2144686c78c8a85a7bc2602cde` |
| `phase4-dpi-accepted-generation.json` | `884987d02e351c1d6a1f0e678baa124b0896b9db276fe6e6c5a6865e5917d163` |
| `phase4-dpi-sensitivity.json` | `237fff838f2fff58d13259206b1d0e8a8341d016320fee2b6c9a3e192e762f50` |
| `phase4-dpi-mutations.py` | `db394bfa8a375cc774a9b27a62a8f5ec842bc39b3736c03f4b285fb141b448fe` |
| `phase4-dpi-validator.py` | `20345b6e715a6729d8d7ea4f7aa7d7a07fb34433e2b8fa3c31a4fd4cef741fbf` |
| `phase4-dpi-checkpoint.json` | `e0b4201cf7bf7480cdb8094cc16f7ea37de234ad824d141965d4d8fcae3e3237` |

Phase 4's local software exit now covers guarded discovery/replacement, both
explicit held-claim handovers, mode semantics, generation-bound settings,
requested-only persistence, identity-bound passive DPI and clean shutdown.
Pairing is deliberately excluded from this already-paired scope. Default activation
remains closed; Naga Control, package cohorts and hardware acceptance are next.
No candidate installation, module load, production daemon restart, connected-device
action, pairing/scan, implementation push or baseline promotion occurred. Compat/v1
remain `26b0eeb5`; unrelated checkout work and package pins/manifests are untouched.
Announce a controlled hardware checkpoint before requesting any connected-device action.

## Installed Fix3 Compatibility Review (2026-11-01)

Local combination preparation found the actual installed cohort is
`3.12.1.pr2904.fix3-1`, source
`571c9ae3544e411dcdc9bab6a2780b1c66e4f5b3`, not the historical fix2 inventory
above. Its driver has no delta from compat-v1, but its daemon additionally rejects
untrustworthy Naga serials before mode writes/resources and prevents duplicate
collection ownership. The immutable compat-v1 tag and package pins remain unchanged.

A fake-file probe through the actual daemon `_construct_device` and registry
Naga classes reproduced a missing part of that policy at dock-dev `617c686`:
generated `UNKNOWN_*` wired serials and overlong wired/wireless serials reached a
mocked mode-write tripwire. No host bus or hardware was used. The refactored
`DeviceLifecycle` already protects duplicate collection, in-flight and quarantined
owners; blindly importing the old collection callback would lose that ownership
model.

The narrow correction composes `misc/serial_identity.py` with owned
`construct_device`'s existing early serial reservation. For `1532:00E7/00E8`, only
1-22 uppercase ASCII alphanumeric characters proceed. Invalid identities raise
retryable `DeviceNotReadyError(EAGAIN)` without embedding the serial in the error,
before reserving a claim, writing mode, starting resources or registering D-Bus.
The existing epoch/duplicate/quarantine transaction is unchanged. Epoch-free owned
construction also validates; other profiles retain their exact reservation
callback and generated-serial behavior. Candidate pinned-serial checks remain
stricter and are not replaced.

Sixteen additive unit/construction tests cover the fix3 predicate, both real
registry classes, generated/overlong/Unicode/empty identities, both duplicate
route orders, in-flight claims, distinct serials, hotplug correction/retry,
retired retry fencing, firmware-requested configuration and non-Naga preservation.
Mode, resources, method publication and restore boundaries are fake. An initial
test-harness mock/signature incompatibility with dynamic D-Bus method copying was
corrected by mocking method registration at that boundary; those draft failures
are retained separately, not treated as acceptance.

Validation: `/usr/bin/python3 scripts/ci/test-isolated.py` passes **558 tests**,
zero skips, including real daemon/native-client integrations on activation-free
private buses. The same four pre-fix probe cases now return `EAGAIN`, zero mode
or background factory calls and no serial claims. Full repository autopep8,
strict client/create-fake-device Mypy and whitespace checks pass. Later local
receipts bind additional quality/repeat checks to the final committed source.
Evidence is retained in Naga Control's Git-private
`opencode-validations/naga-v3-pro-dock-8k/2026-11-01/local-combination/` directory.

This restores a concrete installed-baseline safety property, not physical dock
acceptance. Local source testing precedes release packaging/publication and
usage/default-pin changes by the owner's direction. Working services/modules,
configuration, pairing, handover defaults and packages are untouched. Explicit
daemon embedding/startup review and an attended hardware checkpoint remain gates.

## Explicit Local Settings Launcher Software Gate (2026-11-01)

Implemented the [settings-only local launcher](naga-v3-pro-local-launcher.md) on
the existing dock-dev branch after the installed-fix3 preservation checkpoint
`2364a99203835d419e8d0168b6dde64d53295514`. It is a separate source module, never
the ordinary daemon CLI, a default service/activation entry or a package change.
The existing managed dock parent/settings child and requested-only cohort remain
the hardware/state owners. Direct profiles, receiver enrollment, pairing/scans,
handover/return and remapping are deliberately not selected by this composition.

The new owner reserves ordinary `org.razer` with `DO_NOT_QUEUE` before entering
hardware-owning initialization, refuses shared/incumbent ownership and retains
partial acquisitions. Its opt-in publication hook is default-inert and owns
root/parent/child exports without per-service `BusName` destructor leases. Startup
uses explicit private disabled-feature configuration and a separately selected
intent file, with no legacy load/reset/migration/automatic restore. The bounded
owned HID watcher and all existing managed work drain before root unpublication,
name/bus release and native signal restoration. Legacy eager construction and
quit/resume/close-time device sampling are never invoked.

The first fake checks exposed two real boundaries that were corrected before
acceptance: an unstarted/failed intent load has no manager/live request to flush,
so cleanup closes only that partial cohort; native dbus-python defaults also
allowed libdbus to exit(1) at disconnection, bypassing post-loop proof, so the
owned fresh connection explicitly disables that exit behavior. Additional tests
cover native worker start that raises after acceptance: uncertainty cannot make
the dispatcher block in join, drop late ownership or return clean success.

Final local software receipts (Naga Control's Git-private
`opencode-validations/naga-v3-pro-dock-8k/2026-11-01/local-daemon/`):

- `full-v2.json`: **624 tests pass, zero skips**, through
  `/usr/bin/python3 scripts/ci/test-isolated.py`; includes all prior producer
  suites and twelve actual native runner/client/signal/private-broker scenarios.
- `repeat-v2.json`: **five repeats of all 66 focused tests**, each passing.
- `quality-v2.json`: full project autopep8/C formatting, strict client/fake-device
  Mypy (15 files), errors-only Pylint with isolated retained Astroid 4.0.4, bytecode
  and whitespace pass. All 20 changed/new Python files are at most 400 physical
  lines. The first lint draft's nested test-factory inference issue was corrected
  with explicit typed fixture ownership; no rule was suppressed.
- `guard-probes.json`: four isolated counterfactuals remove nonqueue admission,
  native exit protection, cleanup-before-bus-release or retained quarantine. Each
  is rejected by a direct assertion, with no collection/runtime error, real bus
  or signal mutation. Product files are not edited by these probes.

Every final gate binds the same source inventory, verified unchanged before and
after. No accepted run has a traceback, callback/thread exception, unobserved
future/task or runtime warning. Earlier draft failures are retained separately,
not waived. Only this final receipt text changes after the frozen gates.

Actual native tests use activation-free private brokers and temporary fake driver
files. SIGINT/SIGTERM/SIGHUP target only Popen-owned children. Checks include idle
dispatch, stop during initialization, blocked cleanup with repeated signals,
failed-cleanup quarantine, incumbent preservation without queueing, broker loss,
native settings writes, pending intent after restart, explicit restore and old
client fencing. Clean children have joined resources, restored native handlers,
zero native BusName objects and no cleanup-time queries. Synthetic failed children
are killed only for test disposal, never as a production cleanup certificate.

Naga source, its exact candidate dependency payload and previous installed-source
suite (5,831 passed, 24 skipped, five hardware deselected) are unchanged. No new
Naga full-suite run or physical pass is claimed here. Existing services, loaded
modules, working application/configuration and rollback snapshots remain intact.
Checkpointing/refreshed side-by-side sources do not authorize a live switch.
Packaging, publication, usage/default-pin updates and dock remapping remain
deferred. Announce and obtain readiness for a separate attended hardware checkpoint
before stopping services, loading modules or requesting any connected-device action.

## Outstanding Gates

Default candidate activation,
control-panel changes, candidate packages and every physical acceptance scenario
are pending. Current kernel compilation does not validate those future consumers
or physical firmware behavior. The package recipes' original 55-test manifests and Naga
Control pins remain unchanged; coordinated candidate manifest/pin/installer work
is still required before package acceptance. No candidate is installed, approved,
or ready for promotion.
