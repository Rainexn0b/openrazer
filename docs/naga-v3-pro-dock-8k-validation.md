# Local Dock/8 kHz Validation Record

Started: 2026-10-20. Status: Phases 0 and 1 complete; Phase 2 next. This is not a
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

## Outstanding Gates

Phase 2 ownership refactors, dock transport/identity APIs, dock driver support,
control-panel changes, candidate packages, and every physical acceptance scenario
are pending. Phase 1 kernel compilation is not validation of the still-unwritten
dock implementation. The package recipes' original 55-test manifests and Naga
Control pins remain unchanged; coordinated candidate manifest/pin/installer work
is still required before package acceptance. No candidate is installed, approved,
or ready for promotion.
