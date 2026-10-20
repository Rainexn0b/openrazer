# Local Dock/8 kHz Validation Record

Started: 2026-10-20. Status: Phases 0 and 1 complete; Phase 2 in progress. This is not a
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

## Phase 2 Foundation Checkpoint

Status: protocol/profile/identity boundaries and harness design complete; lifecycle
consolidation remains open. **Phase 2 is not complete.** Final tested source:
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

### Remaining Phase 2 Work

Existing startup and hotplug paths still duplicate construction/registration and
hold the collection lock across blocking work. Partial-construction rollback and
owned cancellation/joins are not yet consolidated. Keep the existing entry points
until a shared lifecycle helper has explicit tests for late callbacks,
remove-during-construction, unrelated-device progress, failed construction,
serial collisions, and shutdown. Successful-path factoring and any discovered
failure-path repairs must be separately reviewable; do not claim those safety
repairs were already supplied by the profile/identity refactors.

## Outstanding Gates

Remaining Phase 2 lifecycle work, dock transport/identity APIs, dock driver support,
control-panel changes, candidate packages, and every physical acceptance scenario
are pending. Current kernel compilation is not validation of the still-unwritten
dock implementation. The package recipes' original 55-test manifests and Naga
Control pins remain unchanged; coordinated candidate manifest/pin/installer work
is still required before package acceptance. No candidate is installed, approved,
or ready for promotion.
