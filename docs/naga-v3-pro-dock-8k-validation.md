# Local Dock/8 kHz Validation Record

Started: 2026-10-20. Status: Phase 0 recorded; Phase 1 next. This is not a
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
- Naga Control's checkout and its untracked investigation document were not modified.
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

## Outstanding Gates

Phase 1 fixes/regressions, ownership refactors, dock implementation, control-panel
changes, candidate kernel builds/packages, and every physical acceptance scenario
are pending. No candidate is installed, approved, or ready for promotion.
