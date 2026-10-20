# Naga V3 Pro Branch And Tag Tracking

The `Rainexn0b/openrazer` fork uses the following names for the OpenRazer
baselines used by [Naga Control](https://github.com/Rainexn0b/naga-control).
The branches were renamed on 2026-10-10 without changing their commits or history.

| Branch | Former name | Purpose | Head at rename |
| --- | --- | --- | --- |
| [`naga-v3-pro-compat`](https://github.com/Rainexn0b/openrazer/tree/naga-v3-pro-compat) | `test-pr-2904-edualb` | Active PR #2904-derived compatibility baseline for Naga Control | `26b0eeb5` |
| [`naga-v3-pro-legacy`](https://github.com/Rainexn0b/openrazer/tree/naga-v3-pro-legacy) | `add-razer-naga-v3-pro-support` | Earlier custom implementation and its historical validation records | `c92d148a` |

The legacy branch's full head at rename was
`c92d148a5a3bcba50d855dcc06c375307439c4d0`. `master` was not renamed or changed.
Historical reports may retain the former names to identify past test states.

## Compatibility Baseline v1

The annotated source tag
[`naga-v3-pro-compat-v1`](https://github.com/Rainexn0b/openrazer/tree/naga-v3-pro-compat-v1)
points to `26b0eeb5ed70d638fa3528851adcd5e58369a7f5`. It replaces the briefly
created `v1` tag, which was removed to avoid ambiguous upstream-style tag names.
Use the `naga-v3-pro-compat-vN` namespace for future compatibility baseline tags;
do not move an existing baseline tag when its branch advances.

Naga Control's canonical pin is in `buildpython/openrazer_packages/pin.conf`
in its own repository. The v1 baseline remains packaged as
`3.12.1.pr2904.fix2-1`; the rename changes neither the source pin nor package
versions. Builds must continue to use the full commit SHA, not a moving branch
tip. This source tag is not an upstream OpenRazer release or a Naga Control
application release.

To inspect the tagged source in an existing clone:

```bash
git fetch fork
git switch --detach naga-v3-pro-compat-v1
git rev-parse HEAD   # 26b0eeb5ed70d638fa3528851adcd5e58369a7f5
```

See [canonical Arch packaging](../packaging/arch-canonical/README.md) for the
matching driver/daemon/client build and provenance requirements. The new names
do not establish any additional idle/wake or other hardware acceptance.

Future improvements follow the [local dock and 8 kHz implementation plan](naga-v3-pro-dock-8k-implementation-plan.md).
Compat remains the authoritative baseline; reference-derived changes require
local regression/hardware validation and explicit approval before remote promotion.

Local implementation is on `naga-v3-pro-compat-dock-dev` in the separate
`openrazer-dock-dev` worktree. See the [validation record](naga-v3-pro-dock-8k-validation.md)
for completed source checkpoints; this local branch is not the published baseline.
