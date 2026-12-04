# Naga Transport Handover Candidate (Fake-Only, Wired Priority)

Status: bounded fake-only ownership-handover candidate. Not a product change.
Production dual attachment remains a conflict with no grabs or hardware
mutations. This candidate is never imported, activated, wired, packaged, or
exposed over D-Bus by the daemon, Naga Control, the CLI, or any recipe.
Implementation is a pure ownership prototype, not live application priority.

## Current Validation Receipt (Fake-Only, 2026-10-27)

- The earlier 53-pass output included loop `HandoverStale exception in
  shielded future` records on cancelled-waiter paths. That output is
  superseded and is not accepted as green.
- Current `test_naga_handover*.py` (53 tests) passes with zero loop
  exception-handler records after owned cleanup/join/final callbacks
  settle. Handler capture is validation only; any record fails the test.
- Owned operation tasks finish normally and cache the sanitized result or
  error; waiters join the shielded non-throwing owned task, then the waiter
  coroutine raises the cached error. No task-per-event and no global
  exception-handler override.
- First sanitized error is preserved by exact object identity across the
  initial request, `join`, and repeated `aclose`. Staleness before any
  retirement remains stale; after retirement quarantine holds the claim.
- Strict regression asserts empty handler records for caller-cancel plus
  join, two cancelled waiters, cancel before owned entry (explicit entry
  gate, exact zero late publications), close-waiter cancel, wrong-ACK and
  wrong-provisional cached-error identity, successful handover then close,
  and busy-while-pending. Tests complete owned tasks and gates and join in
  `finally`.
- No hardware, packaging, daemon, D-Bus, CLI, or live-transport claims.
  No real sysfs, device nodes, bus, or daemon activity were used.

## Supervisor Review Checkpoint (2026-10-28)

- Supervisor independently reviewed all 10 candidate Python files and
  reran checks in a fully isolated environment (isolated HOME, XDG,
  TMPDIR, and a no-live-bus session address).
- Handover suite: `test_naga_handover*.py` => 53 tests, OK, with zero
  shielded-future, unretrieved-exception, and unraisable-exception log
  records.
- Package gate: existing 9 daemon/pylib modules => 80 tests, OK.
- Full daemon suite: 150 tests, exit 1, with exactly one known baseline
  failure (`test_notify_run_effect_edge_case_3`, `TypeError` in
  `test_effect_sync.py:143`); no new failures.
- Style and syntax on all 10 candidate Python files: `autopep8
  --max-line-length 500 --ignore E402 --diff` empty; isolated
  `ruff check --select E9,F63,F7,F82` passes; `py_compile` passes;
  `git diff --check` passes.
- Line budget holds: coordinator 393, task owner 60, failures 351,
  races 365, remainder at or below 400 physical lines.
- Scope holds: no production imports or activation; candidate files stay
  untracked, uncommitted, unpackaged, and uninstalled. The installed
  baseline remains the previously authorized fix3 commit, which still
  blocks physical dual attachment. Dock support stays deferred.
- Boundary: this candidate is bounded ownership-handover evidence only.
  A future adapter still needs public contract review, shared-API
  agreement, verified USB minting, mode/proxy/held-key/grab checks,
  daemon lifecycle integration, and an attended one-transport-at-a-time
  hardware gate. No hardware, packaging, or release claims are made.

## Requested Priority

Simulated order only: `wired > mouse_dock_pro (reserved inactive) >
hyperspeed`. The coordinator selects the highest eligible verified route
irrespective of arrival order or current owner. A requested target must
already be a member of the provider verified snapshot and be the highest
priority there; unknown, fabricated, or lower-priority targets are blocked
before any fence. The coordinator never appends requested routes into
provider inventory. Dock input is reserved by constant only and is always
unsupported/blocked; no `00A4` child is inspected, created, or grabbed.

Production behavior is unchanged: attaching wired while the receiver owns the
same serial still defers through the existing serial guard and retry
machinery. This candidate proves a coherent order for a future contract and
activation review; it does not silently remove the installed guard and does
not claim installed priority.

## What The Simulation Proves

- Dual inventory `(receiver, wired)` with no owner: requesting the receiver
  is blocked as lower priority; only wired is admitted. With wired held,
  a hyperspeed candidate is blocked as lower priority.
- Admission pins a frozen verified snapshot (incarnation, native revision,
  routes, verified removals, exact published lease object, retained claim).
  The published object is compared by identity, not by route values, so a
  superseded lease or stale incarnation never fast-paths as a noop.
- No unsafe clear-current removal API exists. Verified wired removal is
  snapshot evidence (`removals` bound to the exact old lease); the same
  fence, owned cleanup with bound ACK, drain, and query-free retire path
  runs before any fallback. Absence from the eligible list is not removal;
  an unknown higher route blocks fallback with no side effects.
- One pending operation at a time; busy belongs to the owned operation,
  not the waiter. A new request while the owned cleanup is still pending
  reports busy with no second cleanup and no late publication. Each
  operation carries its own ticket and stale flag. Caller cancellation
  marks its operation stale and fences but never cancels the owned task.
  `join` shields the owned task and replays the cached outcome; repeated
  caller cancellation never kills owned cleanup. `aclose` after a completed
  transition cleans the current owner exactly once; `aclose` after a
  failure replays the same cached sanitized failure without retry.
  Sync `invalidate` only fences and marks stale; it does not clean held
  state by itself. The future adapter must always await `close`/`join` to
  release held outputs and grabs. Peer cancellation fails closed.
- Wrong, unknown, or mismatched cleanup ACKs are terminal once the
  transition is entered: the provider is quarantined, the claim is held,
  with no second cleanup or activation. Wrong or replayed provisional
  data and wrong, replayed, or mismatched published leases are terminal.
- After retirement the exact snapshot (incarnation, revision, routes,
  removals, claim, published None, not quarantined) is reverified; any
  topology change suppresses publication and quarantines. Activation
  returns a provisional (physical effect done, not yet publicly owned); a
  separate commit publishes it as the exactly-one owner only after a final
  stale check. Invalidation during dispatched physical work fences,
  quarantines the provisional, retains the claim, and suppresses new
  publication. No late published owner is asserted.
- Ordered ledger: `fence < outputs-release < grab-stop-ACK < provider-drain
  < retire-unpublish < target-reverify < single-activate < publish`.
  Old owners are unpublished before target activation; at most one
  published owner exists at any time. Held outputs and grabs clear on
  every admitted cleanup and close path. Quarantined state intentionally
  holds the serial claim and any fenced provisional with no new writes;
  that hold is the barrier, not a leak. The first sanitized failure is
  cached and replayed on later `aclose`/`join` without retrying uncertain
  cleanup or hardware effects.
- Both fences are attempted even if the first fails; mapper cleanup still
  runs to release held outputs, then the terminal barrier is cached. No
  clean provider retire is claimed when the provider fence failed; the
  claim is retained. A contradictory snapshot (exact same route present
  and removed) is rejected at construction with no side effects. All
  public failures are fixed strings with no serials, paths, or raw causes
  (`from None` everywhere).

## What It Does Not Prove

Ownership transfer success is ownership-ready only. A future Naga adapter
must still verify driver mode, fresh physical identity, proxy readiness, no
held keys, and grab races. Invalidation during dispatched physical work may
complete I/O; the limit is documented above. This prototype proves no
hardware atomicity and authorizes no evdev grabs, uinput work, filesystem
inspection, D-Bus publication, or mode writes.

## Provenance And Validation Limits

Synthetic canonical `/sys/devices/...` records are test-only. Lexical
`PurePosixPath` checks reject `.`, `..`, repeated slashes, virtual, input,
and event names and require a USB ancestor with a dashed final component,
but they are not physical provenance. Incarnation tokens must be exact
`object()` instances checked by identity. A future adapter must mint
verified USB records from live ancestors and revalidate around actual I/O.
No real sysfs, device nodes, bus, or daemon activity were used.

## Safety Rules Observed

- Only stdlib plus `serial_identity.is_trustworthy_naga_serial` in pure
  types. Typed routes bind exact VID/PID/transport, trustworthy serial,
  nonzero native-int per-route generation, exact opaque incarnation, and
  exact USB-ancestor identity. Topology revision is separate from
  per-route generation. Sensitive fields are `repr=False`.
- Initial and current owners come from injected verified provider
  bookkeeping, never real client construction. Provider hooks are explicit
  fake-only cooperative and query-free; legacy close, mode I/O, and normal
  constructors are never invoked.
- Fakes separate inventory, exactly-one published owner, retained claim,
  provisional, publication, and a sticky provider quarantine flag checked
  on admission; a fresh coordinator under the same incarnation cannot
  bypass it, and no new hardware writes occur while held. Only explicit
  future operator recovery with a new verified owner may clear it; the
  candidate exposes no reset. Errors are fixed strings; raw messages
  never appear in formatted tracebacks.
- Loop confinement is explicit; no lock is held across blocking callbacks;
  no task per input event. One owned task per handover or close; waiters
  join via shield only. Sync fence/invalidate never create blocking work
  and `invalidate` alone does not clean held state; explicit async
  `aclose`/`join` provides the barrier and owns the release.

## Pending Before Any Activation

- Public contract review for any real handover API.
- Attended hardware gate with one transport at a time; no live operations
  were authorized in this worker.
- Future adapter bridges: verified USB minting, mode/proxy/held-key/grab
  checks, and daemon lifecycle integration.

## Layout

- `daemon/openrazer_daemon/misc/naga_handover_identity.py`: verified
  records, strict validation, priority.
- `daemon/openrazer_daemon/misc/naga_handover_transition.py`: frozen
  verified snapshot (incarnation, revision, routes, removals, published,
  claim, quarantined).
- `daemon/openrazer_daemon/misc/naga_handover_task.py`: single owned
  operation with per-operation ticket/stale state and join barrier.
- `daemon/openrazer_daemon/misc/naga_handover_ports.py`: protocols, ticket,
  ACK, provisional, proof types.
- `daemon/openrazer_daemon/misc/naga_handover_candidate.py`: owned async
  coordinator with join and clean close.
- `daemon/tests/naga_handover_fakes.py`: fake owners, gates, ledger.
- `daemon/tests/test_naga_handover_identity.py`,
  `test_naga_handover_candidate.py`, `test_naga_handover_failures.py`,
  `test_naga_handover_races.py`: fake-only coverage with bound waits.
