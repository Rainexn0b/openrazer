# Naga Handover API Producer Receipt — Second Correction (Fake-Provider Only)

Date: 2026-10-28.
Baseline: OpenRazer fix3 `571c9ae3544e411dcdc9bab6a2780b1c66e4f5b3`.
Frozen contract: `docs/naga-handover-api-candidate.md` SHA256
`3b8bb74dae50afa65230145d65b660e25dfb45febd8a2509d9c9eebd99e39507`.
Scope: opt-in isolated fake-provider handover, private D-Bus exporter,
fake-only regressions. Installed services and dual-guard unchanged.
No hardware, enrollment, live service, or package change.

## Supervisor-Reviewed Checkpoint 2026-10-29 (Accepted Bounded Gate)

Supervisor independently read the release/shutdown/fake ledger/tests,
reproduced the earlier bugs, reviewed the corrections, and NOW accepts
the BOUNDED fake-only quarantine-resource-proof gate. Not a real
backend, global API, lifecycle, or activation acceptance.

- Handover scope (isolated HOME/XDG/TMPDIR, no live bus,
  `PYTHONPATH` repo:daemon:pylib): `unittest discover -s daemon/tests
  -p 'test_naga_handover*.py'` => 129 OK, 3.787s (53 core + 76 API).
- Existing 9-module gate => 80 OK, 0.767s.
- Full discover => 226 tests, 4.549s, exactly 1 PREEXISTING error
  (effect_sync edge case 3, TypeError), exit 1 NOT PASS.
- Scoped runtime checks: isolated Ruff E9,F63,F7,F82 PASS; autopep8
  (max 500, ignore E402) empty; py_compile PASS; git diff --check PASS.
- Gate verified: known published/provisional resources closed
  exact-once with positive proof (exact issuer/incarnation/attempt
  nonce/final resource version/exact closed IDs/zero held); sync
  verify exact-None plus post-check with no epoch/claim/published
  contradiction; pin failure still revokes the remote ACK and joins;
  missing/invalid/stale proof, unknown dispatched allocation, and
  exhausted version => cached exact-identity Unavailable with
  quarantine and claim retained, no retry; 2+ waiter cancels never
  cancel owned cleanup. Negative interop force-kills stay fixture
  containment, never physical-release proof. No hardware-effect
  recall or proof.
- Frozen wire SHA256 3b8bb74d...39507 unchanged. All new code
  untracked, uncommitted, not pushed/packaged/installed. Installed
  fix3 baseline only; physical dual guard unchanged; Dock
  excluded/inactive.
- Prior worker-only PASS and held-provisional-clean claims are
  SUPERSEDED only for this gate; history below retained.
- Naga full suite (supervisor-owned, COMPLETED): `env -u
  DBUS_SESSION_BUS_ADDRESS -u DBUS_SYSTEM_BUS_ADDRESS -u
  DBUS_STARTER_ADDRESS -u DBUS_STARTER_BUS_TYPE
  NAGA_HANDOVER_PRODUCER_SOURCE=<explicit producer checkout>
  PYTHONDONTWRITEBYTECODE=1 timeout --signal=TERM --kill-after=15s
  1200s .venv/bin/pytest -q --durations=15` => verbatim `5392
  passed, 2 skipped, 5 deselected, 37 warnings in 722.91s (0:12:02)`,
  exit 0. The 2 skips are coverage-unavailable
  (`tests/test_buildpython_safety.py:26`, no coverage module); 5
  hardware deselected by default (unchanged); 37 dbus_next
  deprecation warnings, not errors. This is the full CURRENT shared
  worktree fake Naga suite including explicit private-bus real
  producer with fake providers, not a pure our-changes ownership or
  snapshot commit claim. Earlier 120/600s timeouts remain historical
  incomplete runs (no hang proved); this 12-minute pass within the
  1200s bound SUPERSEDES the pending full-Naga result. No fix is
  claimed for the earlier early untriaged isolated-HOME failure: it
  was uninvestigated while other-owner concurrent work was in flight.
- Resulting gate statement: Naga FULL fake gate passed; ONLY the
  bounded quarantine-resource gate is accepted. OpenRazer full
  discover still shows the 1 KNOWN preexisting effect_sync edge
  case 3 TypeError, exit 1 (NOT all-projects-green). Focused 129
  producer / 80 gate / 103 Naga plus Ruff format (624 files) and
  pyright 0 results above are unchanged.
- Tracked-tree state: Naga tracked diff is only the other-owner
  `tests/test_installer_inventory_safety.py` 14-line hunk (8+/6-);
  producer tracked only the 5 preexisting doc mods. All task
  handover code and docs stay untracked and UNCOMMITTED with no
  staged paths; frozen hash unchanged. Nothing new pushed,
  packaged, installed, or activated; physical dual-guard priority
  unchanged; Dock excluded. Real provider/input adapters,
  mode/proxy/held-key/grab checks, production composition, and
  attended hardware remain FUTURE gates.
- Recommendation: stop the phase after this receipt. No auto
  additional work, product edits, Git operations, or deployment. A
  real provider adapter must implement positive resource tracking
  as a future gate.

## Changed Paths (New Files Only)

- `daemon/openrazer_daemon/misc/naga_handover_api.py` (321 lines)
- `daemon/openrazer_daemon/misc/naga_handover_broker.py` (379 lines)
- `daemon/openrazer_daemon/misc/naga_handover_host.py` (167 lines)
- `daemon/openrazer_daemon/misc/naga_handover_registry.py` (269 lines)
- `daemon/openrazer_daemon/misc/naga_handover_transaction.py` (215 lines)
- `daemon/openrazer_daemon/misc/naga_handover_shutdown.py` (165 lines)
- `daemon/openrazer_daemon/dbus_services/naga_handover_candidate.py` (325 lines)
- `daemon/tests/naga_handover_api_fakes.py` (47 lines)
- `daemon/tests/test_naga_handover_api.py` (216 lines)
- `daemon/tests/test_naga_handover_api_races.py` (162 lines)
- `daemon/tests/test_naga_handover_api_private_bus.py` (215 lines)
- `daemon/tests/test_naga_handover_api_lifecycle.py` (383 lines)
- `daemon/tests/test_naga_handover_api_bounds.py` (116 lines)
- `daemon/tests/test_naga_handover_api_exporter.py` (399 lines)
- `docs/naga-handover-api-producer-receipt.md` (this file)

No modification to existing candidate core, fakes (53 tests), frozen doc,
daemon, hardware, or packaging. No new default imports or discovery
registrations. All Python files at or below 400 physical lines.

## Second-Correction Fixes (A-G)

A. Stable IDs via single prune: `cache_outcome` only evicts oldest outcome,
never prunes token maps. `snapshot_wire` is the sole pruner, retaining
current/latest routes+removals, pending target/source, published lease/route
(even unresolved), plus all outcome target/source/lease IDs. Owned
`lease_id` exactly matches next fresh Snapshot; source stable; unresolved
published stable across repeats; retired IDs grant no admission.

B. Exact cap validation: `validate_complete` requires exact `source_lease_id`
match including `None` vs hex (NULL with non-NULL original rejected);
`validate_query` (GetOutcome/Abort) uses no-source sentinel and skips source.
Both check peer, name-lease generation, and Begin incarnation vs current hex;
old cached caps after epoch rotation are `Stale`, never reanimated.

C. Exact revoke, coalesced: `note_peer_disconnect` revokes only when sender
equals lock-protected active peer; unrelated `:1.999`/well-known
connect/disconnect ignored. `NameOwnerChanged` for CONSUMER_NAME bumps
generation; unique loss with old nonempty/new empty revokes. One owned
revoke task per pending (`_revoke_ticket` dedup, `call_soon_threadsafe`
only); GLib reads only lock-protected cap, never mutable `_pending`.
`GuardedProvider.publish` checks peer/generation/incarnation/target/old_lease
atomically under lock before delegating; future Begin cannot reauthorize old
provisional.

D. Owned shutdown: `ShutdownOwner` + `run_shutdown` owns one nonthrowing
task, closes admission, revokes, joins owned core/finalizer/revoke tasks via
shield (caller cancel never cancels cleanup), then fence/drain/retire once.
Any fence/drain/retire failure (except `HandoverStale` already-unpublished
treated as success) caches fixed `Unavailable`, keeps current/provisional/
claim/quarantine, never clears on failed retire. Repeat close/joins replay
same error identity, no retry. Withheld gates keep pending task/claim and
loop alive; timeout reports pending but keeps joinable task; never stops
loop with owned tasks.

E. Real async exporter: watch before resolve/recheck, fail-closed on
subscribe. `begin_close` nonblocking (safe on GLib): stops admission,
revokes, removes match/object, releases SERVER `BusName` (not just object),
schedules `broker.aclose` on worker. `aclose` joins broker + admitted RPC
replies asynchronously, caches fixed failure, keeps loop alive on failure.
Caller buses stay caller-owned. `Worker.stop` refuses with pending tasks
(no cancel abandon); `ajoin_then_stop` joins off GLib then stops. Clean
close: `NameHasOwner` false, worker stopped only after join. Second close
while pending reports pending, not false success; second after failure
replays same error.

F. Bounded 16 with reserve, single permit: exporter `_ingress` is the sole
native gate (no `worker.pending+reply` double count that rejected at 8).
Data limit 15, control (Abort) limit 16 (one reserved slot); overflow `Busy`
fixed before queueing, rejected coro closed (no unawaited warnings). Abort
counts toward 16 (no unbounded bypass) but always has a slot when data full.
Ingress held until GLib delivery, released in `finally`. Native flood with
stalled GLib delivery stays ≤16; control not starved.

G. Single finalizer: one owned nonthrowing `run_finalizer` per pending
caches one immutable outcome with pinned metadata; waiters `shield` it and
replay exact outcome. `GetOutcome` only reads. Caller Complete cancel/timeout
never abandons finalizer; after gate release `GetOutcome` is terminal
`owned`/`quarantined`, never stuck `in_progress`, zero 3.14 shield records.
Abort while Complete pending sets `abort_requested`, joins same finalizer,
yields one deterministic `aborted` (or `owned` if already linearized, no
publish after retire), replay identical. Begin cancel keeps owned finalizer/
join ref even with ≥2 waiters.

Wire kept: invalid wire ACK before delivery retryable (`Stale`, pending
retained); untrustworthy internal ACK terminal quarantine; Abort historical
returns identical cached outcome, no rollback.

## Acceptance

- A owned matches snapshot, unresolved stable: PASS.
- B NULL vs sentinel, epoch stale: PASS.
- C unrelated ignored, single revoke, atomic publish: PASS.
- D fail-retire keeps claim, repeat same error, withheld keeps pending: PASS.
- E real worker/exporter clean release, fail, withheld, stop-refuses, second pending: PASS.
- F native flood ≤16, reserve, single permit (8 not Busy): PASS.
- G cancel-all terminal, abort-complete identical, no logs: PASS.
- Private-bus real marshaling still PASS.

## Test Commands (Isolated HOME/XDG/TMPDIR Under /tmp/opencode)

Focused API (44 tests):

```bash
env -u DBUS_SESSION_BUS_ADDRESS -u DBUS_STARTER_ADDRESS -u DBUS_STARTER_BUS_TYPE HOME=/tmp/opencode/home XDG_RUNTIME_DIR=/tmp/opencode/run XDG_CONFIG_HOME=/tmp/opencode/config XDG_CACHE_HOME=/tmp/opencode/cache XDG_DATA_HOME=/tmp/opencode/data TMPDIR=/tmp/opencode/tmp PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=$PWD:$PWD/daemon:$PWD/pylib /usr/bin/python3 -m unittest discover -s daemon/tests -p 'test_naga_handover_api*.py' -v
```

Exit 0. Verbatim tail:

```text
Ran 44 tests in 2.684s
OK
```

All handover (53 prior + 44 new = 97):

```bash
PYTHONPATH=$PWD:$PWD/daemon:$PWD/pylib /usr/bin/python3 -m unittest discover -s daemon/tests -p 'test_naga_handover*.py'
```

Exit 0:

```text
Ran 97 tests in 2.746s
OK
```

Package gate (80 tests):

```bash
PYTHONPATH=$PWD/daemon:$PWD/pylib /usr/bin/python3 -m unittest daemon.tests.test_daemon_hotplug daemon.tests.test_mouse_monitor daemon.tests.test_keyboard_probe daemon.tests.test_mouse_activity daemon.tests.test_mouse_scroll_wheel pylib.tests.test_mouse_scroll_mode daemon.tests.test_serial_identity daemon.tests.test_serial_handover daemon.tests.test_serial_dbus
```

Exit 0:

```text
Ran 80 tests in 0.959s
OK
```

Full daemon suite:

```bash
PYTHONPATH=$PWD/daemon:$PWD/pylib /usr/bin/python3 -m unittest discover -s daemon/tests -p 'test_*.py'
```

Exit 1 with exactly one pre-existing error:

```text
Ran 194 tests in 3.708s
FAILED (errors=1)
ERROR: test_notify_run_effect_edge_case_3 (test_effect_sync.EffectSyncTest.test_notify_run_effect_edge_case_3)
TypeError: 'NoneType' object is not subscriptable
```

No new failures; baseline preserved.

Style and syntax on 15 new Python files:

```bash
autopep8 --max-line-length 500 --ignore E402 --diff <15 files>
```

Exit 0, empty.

```bash
/home/cyril/Projects/Naga-controlpanel/.venv/bin/ruff check --isolated --select E9,F63,F7,F82 <15 files>
```

Exit 0: `All checks passed!`

```bash
/usr/bin/python3 -m py_compile <15 files>
```

Exit 0.

Physical lines all `<=400` as listed above.

```bash
git diff --check
```

Exit 0.

## Unrun Checks

- `pyright` and full `pytest` not run as worker gate; supervisor reruns.
  No live GUI/service, daemon restart, sysfs, device, or unattended hardware
  tests. `pylint` blocked (host `astroid` broken).

## Risks and Follow-Up

- Atomic publish holds registry lock across fake `publish` (fast); real
  backend must keep final guard short and non-blocking.
- Abort-before-ACK quarantines candidate core (frozen) and blocks future
  Begin on same broker; flood tests use fresh brokers to avoid carry.
  Documented here, not weakened.
- Stable retire on exporter close is direct `retire_unpublish` exactly once
  with retained claim and quarantine, no false ACK.
- Cross-repo native interop pending supervisor run of real exporter to real
  native consumer before acceptance.

## Blockers

None. If any contract point cannot be met without weakening, work stops and
reports instead. No Git mutations performed.

## Recovery 2026-10-29 — Native Shutdown/Worker Ownership Only

Scope: producer native close/worker barrier only. No API redesign,
no hardware activation, no transaction/registry/schema/core edits.
Broker core 53 untouched. Frozen wire/identity unchanged.

Changed (OpenRazer, untracked, uninstalled):

- `daemon/openrazer_daemon/misc/naga_handover_host.py` (382 lines):
  `submit` blocks data when closing but keeps control for release gates.
  `stop` closes data admission first, snapshots `all_tasks` on the worker
  loop plus concurrent futures, refuses with `pending owned tasks` before
  any `loop.stop`/`join`/`close`, never joins own thread. `ajoin` polls
  futures plus loop tasks with shielded queries, timeout returns False
  without cancelling. `ajoin_then_stop` closes data admission first,
  polls with control capacity, sets closed only on empty, re-checks,
  stops loop via `call_soon_threadsafe`, joins thread in executor
  (never blocks GLib, never joins self), closes loop. Failed joins keep
  loop/claims joinable. Done tasks have exceptions retrieved (nonthrowing).
- `daemon/openrazer_daemon/misc/naga_handover_shutdown.py` (192 lines):
  `run_shutdown` still nonthrowing, joins core/fin/revoke via shield,
  re-checks revoke, then fence/drain/retire. Any retire failure preserves
  claim/current and quarantines with fixed `Unavailable`, except Stale
  with provider `published is None` (explicit fake bookkeeping proof of
  no owner) which clears local current but keeps quarantine and succeeds.
  No Stale-as-clean otherwise, no false clean ACK.
- `daemon/openrazer_daemon/dbus_services/naga_handover_candidate.py`
  (397 lines): `begin_close` is query-free/nonblocking on GLib — closes
  admission, clears owner, revokes cap, dispatches `broker.aclose` as
  control, never touches match/object/name, nonthrowing (failed submit
  caches fixed `close join failed`). `aclose` shields `wrap_future`
  (timeout reports `close pending`, never cancels underlying), waits
  drained via async poll (`_ingress` with sleep, no `Event.wait` on loop,
  no dangling executor threads), then attempts all three native cleanups
  despite errors, marks flags only on success, caches first fixed error
  and replays same identity, exactly once. Second while pending reports
  pending, second after failure replays same error. 16 ingress/control
  reserve unchanged.
- `daemon/tests/test_naga_handover_api_exporter.py` (399 lines):
  releases `exp3` via `aclose` plus `ajoin_then_stop` before flood so the
  well-known name is free (new close releases in `aclose`, not `begin`).
- NEW `daemon/tests/test_naga_handover_api_shutdown.py` (398 lines):
  worker refuse-then-join with destructive-hook guard and control
  capacity, async preferred, exporter timeout-not-cancel plus later join,
  heartbeat async, two waiter cancels, failed-retire keep/replay same,
  gated provisional 0 publish, zero loop records.

Naga test-only (no product modules, no interop docs):

- `tests/transport_handover_interop_server.py` (400 lines): worker probe
  now attempts `stop` WHILE the shielded child is alive, intercepts
  `loop.stop`/`join`/`close` to record without abandoning, restores,
  releases via control, then joins. `tracked==0`, `alive`, `raised`,
  plus `destructive==[]` for the fixed barrier. Cancel/heartbeat probes
  now set `_guard`/`_ingress` for the new async close.
- `tests/test_transport_handover_interop_shutdown.py` (396 lines):
  asserts `destructive==[]`, adds two-waiter cancel then later `owned`
  with single publish and no retry, plus failed-retire keep/quarantine
  with identical replay and 0 publish.
- NEW `tests/transport_handover_interop_probes.py` (129 lines):
  native `WorkerHost` from explicit producer root, sync refuse before
  destructive, async preferred, control capacity, zero loop records.

Evidence:

```bash
PYTHONPATH=$PWD:$PWD/daemon:$PWD/pylib /usr/bin/python3 -m unittest discover -s daemon/tests -p 'test_naga_handover*.py'
# Ran 104 tests in 3.487s / OK (97 frozen + 7 new shutdown)
PYTHONPATH=$PWD/daemon:$PWD/pylib /usr/bin/python3 -m unittest daemon.tests.test_daemon_hotplug ... test_serial_dbus
# Ran 80 tests in 0.754s / OK
PYTHONPATH=$PWD/daemon:$PWD/pylib /usr/bin/python3 -m unittest discover -s daemon/tests -p 'test_*.py'
# Ran 201 tests in 4.231s / FAILED (errors=1)
# ERROR test_notify_run_effect_edge_case_3 (test_effect_sync) TypeError None subscriptable (preexisting, unchanged)
NAGA_HANDOVER_PRODUCER_SOURCE=/home/cyril/Projects/openrazer .venv/bin/pytest -q tests/test_transport_handover_interop.py tests/test_transport_handover_interop_shutdown.py
# 17 passed in 5.14s (3 former reds now green: cancel not-cancelled, worker refused, beats>=3; plus 2 new)
NAGA_HANDOVER_PRODUCER_SOURCE=... .venv/bin/pytest -q tests/transport_handover_interop_probes.py
# 2 passed
.venv/bin/pytest -q tests/test_transport_handover_wire.py ... test_transport_handover_private_bus.py
# 69 passed
autopep8 --max-line-length 500 --ignore E402 --diff <5 producer files> -> exit 0 empty
ruff check --isolated --select E9,F63,F7,F82 <5 producer files> -> All checks passed
py_compile <5> -> OK; wc -l all <=400; git diff --check -> exit 0
Naga: ruff check + format --check + pyright 0 errors on 3 helpers; py_compile OK; wc -l 129/396/400
```

Unrun: full `pytest` suite as worker gate (supervisor 600s timeout not
waived, not rerun). No live DBUS, no hardware/sysfs/device, no
GUI/service/daemon restart/install, no Git mutations, no credentials.

Limits: exporter close still needs GLib running for reply delivery;
drained poll needs ingress to hit zero via GLib idle. Worker sync `stop`
blocks up to 2s for task snapshot (test thread only, never GLib).
Shutdown with `published None` but provisional held still reports success
with quarantine preserved (0 publish); only generic retire failure or
Stale with live owner reports `Unavailable`. No broad pass claimed
beyond the listed focused gates.

## Provider-Quarantine Release Proof 2026-10-29 — FAKE-ONLY Shutdown Gate

Scope: close the provider-quarantine cleanup gate with a positive
release proof. No new public wire, bus, JSON keys, statuses, or
`remapping_ready`; no Naga domain/ports or frozen core-contract edits;
no real provider/input adapters, full integration, deployment, or Dock.

Changed (OpenRazer, untracked, uninstalled; all at or below 400 lines):

- NEW `daemon/openrazer_daemon/misc/naga_handover_release.py` (96 lines):
  producer-private cooperative release/verification protocol plus the
  strict immutable `ResourceReleaseProof` (exact issuer/incarnation/
  nonce identity, native-int generation/version, opaque closed set,
  zero remainder; all tokens `repr=False`; fixed errors `from None`).
  Missing protocol or proof is `Unavailable` plus sticky quarantine;
  `published None` alone and incarnation match are never sufficient.
- UPDATE `daemon/openrazer_daemon/misc/naga_handover_shutdown.py`
  (271 lines): joins admitted core/finalizer/revoke work first, then
  fences/drains the provider even when current is `None`, retires the
  current lease once, closes only known owned fake resources
  query-free, and returns clean only on an exact proof plus a fresh
  final bookkeeping check. Every failed attempt keeps the first fixed
  `Unavailable` object; repeats never retry; claim and quarantine are
  kept even after a confirmed cleanup.
- UPDATE `daemon/tests/naga_handover_fakes.py` (123 lines, re-export):
  `FakeProviderOwner` moved to NEW
  `daemon/tests/naga_handover_provider_fakes.py` (358 lines) with
  independent fake resource tracking (opaque identities, resource
  epoch, owned/closed, unknown/inflight) and injectable
  failures/stale proofs/gates. Initial published allocation, tracked
  admission/provisional, publish-transfer, retire-close-once, and
  release-unpublished-provisional-close-once; failed close keeps the
  resource held and unknown can never mint a clean proof.
- NEW `daemon/tests/test_naga_handover_api_release.py` (319 lines)
  and `test_naga_handover_api_release_races.py` (166 lines): positive
  invalidated-provisional cleanup, empty/dirty current-`None` handling,
  unknown rejection, missing/forged/stale/epoch-gated proofs, failed
  retire/close with attempted other closes, repeats, waiter cancels,
  gated activation, and proof-matches-state, all with zero loop
  records. Existing `test_naga_handover_api_lifecycle.py` (389 lines)
  gains only truthful epoch-test retire closes so the old clean
  shutdowns carry an actual zero-resource proof; no weakened
  assertions.

Naga test-only (no product modules):

- NEW `tests/test_transport_handover_interop_release.py` (283 lines):
  real producer plus real native client with fake provider; gated
  provisional peer-loss/abort then shutdown is clean only with
  diagnostic proof of zero held resources; unknown/failed release
  reports error, never clean, with force-kill recovery documented as
  failed-quarantine handling rather than a physical release.
- UPDATE `tests/transport_handover_interop_server.py` (396 lines):
  helper-extracted ledger/set-fail marshaling plus release gates,
  inject controls, and shutdown-detail proof diagnostics; split to
  stay at or below 400 lines.
- NEW `tests/transport_handover_interop_release_helpers.py`
  (127 lines): pure control marshaling and clean/failed proof
  assertions, stdlib only, shared by server and tests.

Evidence (worker, fake-only, isolated HOME/XDG/TMPDIR, no live bus):

```bash
PYTHONPATH=$PWD:$PWD/daemon:$PWD/pylib /usr/bin/python3 -m unittest discover -s daemon/tests -p 'test_naga_handover*.py'
# Ran 118 tests in 3.847s / OK (53 core + 65 API incl. 14 new release)
PYTHONPATH=$PWD/daemon:$PWD/pylib /usr/bin/python3 -m unittest daemon.tests.test_daemon_hotplug ... test_serial_dbus
# Ran 80 tests in 1.219s / OK
autopep8 --max-line-length 500 --ignore E402 --diff <7 producer files> -> exit 0 empty
ruff check --isolated --select E9,F63,F7,F82 <7 producer files> -> All checks passed
py_compile <7> -> OK; wc -l all <=400; git diff --check -> exit 0 (untracked only)
NAGA_HANDOVER_PRODUCER_SOURCE=/home/cyril/Projects/openrazer .venv/bin/pytest -q tests/test_transport_handover*.py tests/transport_handover_interop_probes.py
# 103 passed (98 prior + 5 new release)
Naga: ruff check PASS; ruff format --check PASS; py_compile OK on 3 helpers
```

Unrun: full producer discover (supervisor owns; last baseline one
preexisting `effect_sync` error), full Naga suite, `pyright`,
live bus/hardware/service/daemon/install, Git mutations.

Limits: this gate proves shutdown release of quarantined provider
resources with fakes only. It does not prove hardware effect recall,
concurrent ingress/shutdown exhaustiveness, real provider/input
adapters, production composition, or deployment readiness. Stop here;
no new public schema or cross-owner contract without authorization.

## First Correction 2026-10-29 — Gate Repro Failures Fixed (Supersedes)

The first attempt above is SUPERSEDED for every shutdown-clean claim
it makes without an exact resource proof. Independent review reproed
three clean-when-dirty bugs plus a version-binding gap; all are fixed
below with no public wire change and no frozen-core edits.

1. `verify_release` returning `False` (or any non-`None`) was ignored
   and shutdown returned clean. The native verification result is now
   a documented sync exact-`None`-only protocol: any `False`, `True`,
   non-`None`, malformed, or awaitable result is `Unavailable` plus
   sticky quarantine. The discarded-awaitable path closes the orphaned
   coroutine without awaiting it.
2. An async `verify` wrapper that awaited, bumped the revision, and
   returned `None` still cleaned. Final verification is now strictly
   synchronous (never awaited), with pin-before-join incarnation
   identity, stability rechecks after join/drain, and a post-verify
   snapshot plus resource-version equality check before the clean ACK.
   Identity moved before the pin blocks any cleanup of foreign new
   provider resources on the old shutdown cap.
3. A failed `activate_provisional` (`fail_provisional`, peer cancel
   after dispatch) left zero tracked resources, so shutdown cleaned.
   The fake now models dispatch: post-validation admission allocates
   an unknown/inflight resource first, and post-dispatch failure or
   peer cancellation leaves it UNKNOWN (held). Pre-validation rejects
   still allocate nothing. Shutdown joins inflight work first, then
   requires the unknown to fail closed.
4. Version gap: `ResourceReleaseProof.generation` was the topology
   revision while `_resource_version` was proof-unused. Generation is
   now the FINAL post-close ownership-mutation version (bumps on every
   allocate/transfer/close, distinct from topology revision); shutdown
   compares it against a freshly read final version with strict
   native-int equality and never against the topology revision. A new
   `current_release_version` proof-read method (producer-private,
   query-free) backs it. `closed` is now validated as the exact known
   closed set: no duplicates, no untracked/foreign/open identities.
   Valid-proof-then-add/close (even back to zero held, topology
   unchanged) stales on the version check; old versions never replay.

Tests: new `fail_provisional`-after-dispatch unknown test (not only
`inject_unknown`), real-orphan `clear_provisional` test (gated loss,
wait held, clear only, no inject), exact-`None`/missing-version
verification tests, epoch-during-drain foreign-block test (release
never attempted, new owner untouched), async/sync mutating-verify
tests, and duplicate/foreign closed-set unit checks. Forged-proof
assertions now distinguish the already-safely-closed retire from the
retained current/claim bookkeeping. All loop-record, repeat-identity,
and no-retry barriers retained.

Evidence (this correction, same isolated fake-only commands):

```bash
PYTHONPATH=$PWD:$PWD/daemon:$PWD/pylib /usr/bin/python3 -m unittest discover -s daemon/tests -p 'test_naga_handover*.py'
# Ran 124 tests in 3.794s / OK (53 core + 71 API incl. 20 release/race)
PYTHONPATH=$PWD/daemon:$PWD/pylib /usr/bin/python3 -m unittest daemon.tests.test_daemon_hotplug ... test_serial_dbus
# Ran 80 tests in 0.949s / OK
autopep8 --max-line-length 500 --ignore E402 --diff <9 producer files> -> exit 0 empty
ruff check --isolated --select E9,F63,F7,F82 <9 producer files> -> All checks passed
py_compile <9> -> OK; wc -l all <=400; git diff --check -> exit 0 (untracked only)
NAGA_HANDOVER_PRODUCER_SOURCE=/home/cyril/Projects/openrazer .venv/bin/pytest -q tests/test_transport_handover*.py tests/transport_handover_interop_probes.py
# 103 passed (98 prior + 5 release with accuracy fixes)
Naga: ruff check PASS; ruff format --check PASS; pyright 0 errors (scoped helper)
```

Unrun: full producer discover (expect only the known preexisting
`effect_sync` error), full Naga suite and full `pyright` (supervisor
owns), live bus/hardware/service/daemon/install, Git mutations.

## Second Correction 2026-10-29 — Final Gate Hardenings (Supersedes)

The First Correction above stands; this wave fixes four final
review findings with no public wire change and no frozen-core edits.

A. Pin/read failure abandoned the owned remote cleanup: shutdown
   returned before `candidate.invalidate`/`remote.fail_gate`, leaving
   `_pending` set, the ACK gate unset, and repeat closes replaying
   while Abort RPC stayed barred. Revoke/fence plus the remote
   failure gate now ALWAYS run first; the pin read follows; on pin
   failure the primary `Unavailable` is preserved while owned
   core/finalizer/revoke work is still joined (no orphan ACK task, no
   future publish). No foreign cleanup or claim release on pin
   failure. New regression: Begin awaiting cleanup plus
   `fail_snapshot`, close errors, gate unblocked, owned work done,
   same error replayed.
B. Proof `closed` was subset-checked only: omitting real IDs (or an
   empty tuple after actual closes) still cleaned. The provider now
   stores the exact closed-ID set bound to the attempt nonce and final
   version; `verify_release` requires `proof.closed` to equal exactly
   that set (no omission/duplicate/foreign/prior-attempt extra), even
   at zero remaining. An empty proof is valid only when nothing closed
   this attempt. New regressions: omit-one, omit-all, and
   extra-prior-closed-ID wrappers all stale with resources actually
   closed; dup/foreign unit checks against a stored attempt.
C. `next_version` clamped at `UINT64_MAX` and kept certifying reused
   versions. It now raises fail-closed BEFORE further mutation at
   exhaustion, so `current_release_version`/proofs never certify
   freshness past the fence; no wrap or coercion. New regression:
   allocation/close at MAX stays `Unavailable` with no version reuse.
D. Final bookkeeping `snap_g` now independently requires
   `published is None` and claim equal to the initial pin (verify
   `None` alone cannot override a contradictory snapshot). The owned
   `candidate.join` moved before proof/final validation, and no
   await/callback that can mutate resource state runs between the final
   version/snapshot/proof/verify sequence and the clean mark. New
   regressions: contradictory-published with stubbed verify blocked,
   claim swap during the release gate blocked at final (verify ran,
   current retained, same error replayed).

Evidence (this correction, same isolated fake-only commands):

```bash
PYTHONPATH=$PWD:$PWD/daemon:$PWD/pylib /usr/bin/python3 -m unittest discover -s daemon/tests -p 'test_naga_handover*.py'
# Ran 129 tests in 3.873s / OK (53 core + 76 API incl. 5 validation)
PYTHONPATH=$PWD/daemon:$PWD/pylib /usr/bin/python3 -m unittest daemon.tests.test_daemon_hotplug ... test_serial_dbus
# Ran 80 tests in 0.938s / OK
autopep8 --max-line-length 500 --ignore E402 --diff <10 producer files> -> exit 0 empty
ruff check --isolated --select E9,F63,F7,F82 <10 producer files> -> All checks passed
py_compile <10> -> OK; wc -l all <=400; git diff --check -> exit 0 (untracked only)
NAGA_HANDOVER_PRODUCER_SOURCE=/home/cyril/Projects/openrazer .venv/bin/pytest -q tests/test_transport_handover*.py tests/transport_handover_interop_probes.py
# 103 passed (98 prior + 5 release, re-verified, no helper relaxations)
Naga: ruff check PASS; ruff format --check PASS; pyright 0 errors (scoped release files)
```

Unrun: full producer discover (expect only the known preexisting
`effect_sync` error), full Naga suite and full `pyright` (supervisor
owns), live bus/hardware/service/daemon/install, Git mutations. If a
future finding still needs a cross-owner contract or new public
schema, stop and rebrief instead of spinning further.
