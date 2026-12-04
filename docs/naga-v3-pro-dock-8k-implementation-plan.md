# Naga V3 Pro Dock And 8 kHz Implementation Plan

Created: 2026-10-20. Last updated: 2026-10-26.
Status: Phases 0–4 complete locally in source/software; Phase 5 pending.
Implementation was requested after this plan was created. Installation/hardware
operations and remote promotion remain separately gated. See the
[validation record](naga-v3-pro-dock-8k-validation.md) and selected local
[transport/identity contracts](naga-v3-pro-dock-contracts.md).

Checkpoint: 542 isolated source tests pass with zero skips; the original 55 compat
tests pass independently. The integrated accessory lifetime/notification harness
passes 1,872 cases per compiler, including descriptor and callback-drain checks.
The dock protocol core passes 140,157 cases per compiler and the standalone state
harness passes 33 scenarios. The verified-session harness passes 65,715
cases per compiler; the settings-vector harness adds 524,646 cases per compiler.
The eight affected GCC/Clang ASan/UBSan variants pass ten repeated runs; unchanged
protocol helpers retain their earlier repeat evidence. Shared state is
attached to probe/raw/teardown; verified polling, scroll, DPI and lighting relay
are available through candidate kernel sysfs and separately opted-in settings.
Lighting confirms ACK/identity,
not visual effect readback; no hardware acceptance is claimed.
The DPI-extended C tree has fresh strict builds of all four modules against
`7.3.0-5-cachyos` (Clang/LLVM) and `6.18.55-2-cachyos-lts` (GCC);
276 physical profile API/settings inventories match the Phase 2 entry checkpoint,
and generated fixtures/AppStream remain byte-for-byte reproducible. Only the Dock
Pro fixture intentionally gains the passive and verified-session files; other
fixtures and production endpoint inventories remain unchanged. Phase 4 now has an
explicit guarded daemon adapter and a strict, introspection-gated `transport_info`
client property. An explicit worker-owned coordinator now publishes a metadata-only
logical child, revalidates identity, and owns replacement/teardown/quarantine.
Production activation remains closed: all existing physical profiles still lack
the metadata endpoint. The async settings backend now separates durable requested
intent from registration-scoped observations. A separately opted-in,
generation-bound settings child/client now uses an explicitly selected isolated
intent file; no legacy API or default settings advertisement changes. Explicit
cooperative receiver-to-dock handover and an actual non-registry candidate receiver
owner are implemented. Its inherited APIs use
bounded async dispatch, exact-registration fencing and owned monitor/battery
lifetimes, with query-free teardown. Guarded async candidate registration/removal
and shutdown now have a private, false-by-default daemon opt-in. Legacy receivers
remain unenrolled; explicit held-claim reverse handover is now implemented with
joint worker ownership and gate-free admitted-settings drain. An explicit guarded
physical dock parent now reuses the separately extracted bounded RPC dispatcher;
its pinned resource/claim lifetime and query-free rollback are software-tested.
A private false-by-default dock opt-in now owns asynchronous discovery/removal,
passive notifications, bounded/coalesced verification and exact-identity transport
signals. Logical children are excluded from legacy physical loops. The selected
settings policy is requested-only persistence, no legacy migration and explicit-only
restore. Storage load precedes parent I/O/publication; storage conflicts also block
already-persisted restores. Identity/sequence-bound passive DPI now updates only
observations; post-operation floors reject older reports without RF polling or
changes to pending intent. Default activation remains closed. All 354 Phase 4
tests pass 25 repeated runs. These are source/software
results only: Naga Control integration, candidate packages and physical
acceptance are still pending. Detailed results and the compiler-version notice
are retained in the validation record.

## 1. Authority, Scope, And Promotion Policy

`naga-v3-pro-compat` is the gold-standard source baseline. Develop improvements
on top of it; do not replace its files or history with another fork's versions.

| Reference | Immutable revision | Role |
| --- | --- | --- |
| `naga-v3-pro-compat-v1` | `26b0eeb5ed70d638fa3528851adcd5e58369a7f5` | Authoritative baseline and rollback source |
| Swivelgames dock/Naga branch | `8b1b4099c5c2e5b1264001daa56f50c90c1bb154` | Reference implementation, not an upgrade base |

The reference combines Naga PR #2904, dock PR #2817, and 8 kHz PR #2937. It is
53 commits ahead of upstream, including 22 Naga commits and 31 dock-related
commits. Its extra functionality does not supersede our lifecycle/safety fixes.

Rules:

- Implement and validate locally first, on a separate local integration branch
  rooted at the baseline; suggested name: `naga-v3-pro-compat-dock-dev`.
- Preserve existing modified/untracked files. Use a separate worktree or an
  explicitly reviewed local commit rather than silently stashing/discarding work.
- Local commits are useful for reproducible validation. Do not push, move remote
  branches, publish assets/releases, or change existing baseline tags during development.
- Keep `naga-v3-pro-compat-v1`, `naga-v3-pro-legacy`, and the remote consumer pin
  unchanged until a separately approved promotion. Never retag v1.
- Attribute reference-derived changes to their authors and retain license notices.
  Record source commit, selected behavior, adaptations, and validation per change.
- Gold-standard means authoritative source and regression behavior, not a claim
  that every hardware scenario has passed. Previously unverified exact-pin
  idle/wake and mode-switch gates remain open until actually tested.

Target: Naga V3 Pro through Mouse Dock Pro `1532:00A4`, including validated
2/4/8 kHz polling. Preserve wired `00E7` and original receiver `00E8` behavior,
as well as existing dock lighting/accessory behavior. Other new mouse models,
Bluetooth, firmware flashing, and unrelated feature expansion are out of scope.
Initial dock bring-up uses an already-paired Naga; pairing UI is not a prerequisite.

2026-11-02 scope addition: that assumption remains true for the accepted settings
cohort, but the user has separately requested native initial pairing before its
hardware acceptance. Hardware testing is now deferred while that separate feature
is implemented. See the [internal pairing foundation](naga-v3-pro-pairing-foundation.md)
for completed and deliberately unexposed slices; it does not widen this launcher's
defaults or establish pairing hardware support.

## 2. Non-Regression Contract

The following compat behavior and its tests must survive every phase:

- Nonblocking, cancellable wireless discovery; independent discovery of other
  devices and continued retries after initial readiness exhaustion.
- Serial/readiness validation before registration and background resource ownership.
- Verified, rate-limited driver-mode recovery during activity; explicit firmware
  requests cannot be overwritten by stale recovery work.
- Shutdown that releases resources despite unavailable devices, failed reads,
  failed mode writes, or partially started monitors.
- Mouse activity lifetime protection across sibling interfaces and disconnect;
  balanced sysfs removal and safe keyboard probe failure/unwind behavior.
- 50,000-DPI support, stage behavior, all three Naga scroll modes, Smart Reel,
  lighting, and existing public API behavior on wired/receiver transports.
- No broader polling-rate advertisement on wired/original receiver profiles
  merely because the dock supports additional rates.

For Naga Control, retain USB-ancestor identity checks, proxy-before-grab ordering,
frame ordering, held-output cleanup, profile key-down resolution, and the
nonblocking evdev path. OpenRazer remains the only hardware-command backend;
neither GUI nor service may run as root.

## 3. Architecture And Consolidation Work

Refactor the responsibilities exposed by this integration, not the entire project.
Keep behavior-preserving refactors separate from behavior-changing commits.

| Boundary | Intended ownership and consolidation |
| --- | --- |
| Protocol | Reuse common command builders and bounded response decoders instead of duplicating mouse protocol logic in the accessory driver. Bound by both actual response length and fixed storage; reject malformed/unsupported values. |
| Physical dock | Accessory-owned relay, interface-shared state, pairing coordination, notifications, and balanced probe/remove ownership. Initialize private state before publishing sysfs. |
| Logical mouse | Naga capability profile plus dock route; reuse supported Naga capabilities without inheriting the physical receiver's idle monitor. Keep dock LEDs separate from mouse LEDs. |
| Identity | Distinguish physical dock PID/identity, paired mouse PID/serial, slot, route, and lifecycle generation. Expose a machine-readable parent/child relationship; never identify a Naga by display name or dock PID alone. |
| Lifecycle | Integrate dock discovery into the compat readiness/ownership model. Do not add a second unbounded monitor or duplicate registration/removal paths. |
| Desired versus observed state | Keep requested DPI/polling/persistence separate from verified hardware state. Failed writes and unavailable reads must not become successful saved observations. |
| Application | Add an explicit dock transport and capabilities to the existing backend, topology, and readiness contracts; do not scatter PID exceptions or fake driver-mode success across UI/service code. |

Extract new dock logic into cohesive helpers/modules rather than growing
`daemon.py`, `hardware/mouse.py`, or the accessory driver with unrelated state
machines. Preserve existing imports/API entry points where practical. Hardware
class autodiscovery currently scans module contents: helper imports, abstract
profiles, and logical children must not accidentally register as physical devices
or produce duplicate generated fixtures. Add registry/discovery tests.

Reuse proven compat primitives where semantics match. Physical receiver and dock
readiness/mode semantics differ; consolidation must not erase those differences.
Do not hold a collection/global lock across sleeps, USB transactions, or worker
joins. Own, cancel, and join every new worker/notification source on teardown;
late work must be fenced by identity/generation before any hardware mutation.

## 4. Implementation Phases

### Phase 0: Freeze Evidence And Agree Contracts

- [x] Record baseline/reference SHAs, existing source changes, package versions,
  source stamps, loaded-module versions, tools, and kernel/header availability.
- [x] Re-run the baseline focused suite and broader daemon/client suites in
  isolated fake environments. Record failures before changing code.
- [x] Preserve the known baseline effect-sync failure
  `test_notify_run_effect_edge_case_3` as a reproduction, not a permanent waiver.
- [x] Establish a local integration branch/worktree without moving remote refs.
- [x] Define the support matrix: existing supported direct combinations plus
  dock 12/6/2-button plates. Missing required evidence is blocked, not passed;
  any narrower release scope must be explicitly agreed and documented.
- [x] Agree the parent/child identity API, supported-poll-rates contract, and
  transport-specific mode/remapping-readiness semantics before implementing callers.

**Exit:** a reproducible baseline report and explicit invariants/support scope.

### Phase 1: Independent Safety And Correctness Improvements

- [x] Port DPI-stage count/buffer bounds protection, preserving validation of
  the response's actual payload length; test malformed, oversized, and truncated reports.
- [x] Correct effect-sync pulsate/random-ripple dispatch with isolated regression tests.
- [x] Review active-stage DPI persistence updates and test restart/profile behavior
  before adopting them; never persist a rejected write as applied.
- [x] Adopt fake-driver reset improvements only with deterministic tests proving
  reset works under its read-only directory layout and clears stale bytes.

Reference starting points: `68ea99b3` (DPI bounds), `2e3cec1b` (effect/test fixes),
and the final reference tree's DPI-stage persistence logic. These are behavior
references, not instructions to cherry-pick dependent commits blindly.

**Exit:** each change has its own regression and all baseline safety tests pass;
the reproduced effect-sync error is fixed rather than excluded.

### Phase 2: Behavior-Preserving Ownership Refactors

- [x] Extract/test protocol parsing and logical transport boundaries identified
  in section 3, without changing existing transport behavior.
- [x] Consolidate registration/removal, partial-construction rollback, and
  cancellation ownership around the existing compat lifecycle.
  Completed with shared construction/serial policy, rollback ownership, observed
  discovery generations, serial claims, per-route gates, and owned worker draining.
  Blocking construction, serial reads, device close, persistence writes, and joins
  run outside the collection lock. Refactoring and failure-path fixes are separate
  commits with red/green evidence in the validation record.
- [x] Introduce explicit identity/generation records and deterministic capability
  registration; test helper/abstract-class exclusion and physical/child separation.
- [x] Design driver failure-injection harness coverage for accessory sysfs
  publication, partial attribute creation, parse/start failure, and teardown.
  Land new behavioral regressions together with their Phase 3 fixes rather than
  leaving a supposedly behavior-preserving refactor with failing tests.

The internal identity records describe registrations and distinguish physical
from explicit parent/slot routes. Discovery generations now fence queued and
in-flight lifecycle work; no public dock transport API or child discovery is
enabled. The [accessory harness design](naga-v3-pro-accessory-harness-design.md)
specifies Phase 3 red/green tests. Its existing-accessory lifetime subset is now
validated; relay/shared-state ownership and transport fixes remain pending.

**Exit:** direct-device behavior, APIs, generated metadata, and focused tests
retain existing transport capabilities and successful-path behavior. Intentional
Phase 1 fixes and separately reviewed Phase 2 lifecycle failure-path repairs have
their own regressions; they are not presented as behavior-preserving refactors.

### Phase 3: Safe Dock Kernel Transport

- [x] Add dock mouse-command relay with validated command/response matching,
  explicit busy/unsupported/timeout results, and appropriate RF command timing.
  - [x] Internal single-packet protocol core with strict correlation/checksum,
    separate status/USB errors, bounded decoding, and 31 ms mouse-command timing.
    Introduction checkpoint: `a71c4a61`; session callers were added separately below.
  - [x] Connect polling/identity to host-fenced on-demand sessions at `b805b276`,
    with whole-operation command locking and per-exchange route checks.
  Physical framing/timing/relay acceptance remains a separate Phase 7 gate;
  software observations/readback are not effective-frequency or firmware-atomic proof.
- [x] Implement reference-counted interface-shared link/DPI/paired-identity state,
  bounded report decoding, and userspace notifications outside interrupt context.
  - [x] Bounded link/DPI decoder; notification reports are forwarded to HID,
    not consumed as translated input.
  - [x] Internal USB-parent-pinned reference registry, control subscription,
    host instance/generation tokens, slot/serial/slot confirmation, cache
    invalidation and worker draining, validated at `460d54db`.
  - [x] Probe/raw/teardown attachment, exclusive interrupt source, balanced
    keepalive open, and passive cached sysfs notifications at `9d251dd7`.
    Only the characterized interface-1/endpoint-`0x82` shape is newly matched;
    keyboard passthrough stays with generic HID. Resume invalidates the cache.
  - [x] On-demand slots/serial/slots/serial/slots verification, per-exchange host
    generation fences, and versioned serial/token-bound polling writes. Verified
    source `b805b276`; finite host checks do not eliminate unreported USB swaps.
- [x] Publish initialized state before sysfs; return actual probe errors and
  unwind attributes, HID ownership, queued work, and references on every failure.
  Do not copy the reference probe's free-and-return-zero failure path.
  - [x] Existing accessory probe/sysfs/HID lifetime foundation, including exact
    owned-prefix rollback, real errors, initialized callback data, and callback
    drain tests. See source checkpoint `0c9f4a73` and its validation record.
  - [x] Extend probe unwind to shared references, subscriber/source pins,
    notification work, and owned HID open/close; test failed acquisition,
    publication, bind, parse/start/open, and callback draining.
  - [x] Gate queries until probe readiness; retain sysfs reader/HID/state lifetime
    through on-demand sessions and reject queued old-generation work.
- [x] Separate physical dock controls from mouse relay controls. Preserve dock
  lighting and default input forwarding; verify interface ownership/capabilities.
- [x] Implement the Naga V3 scroll protocol v2, Smart Reel payload, 50,000-DPI handling,
  and the applicable logo/wheel/thumb-grid relay commands for the V3 mouse.
  Validated source `516a1ed9`: bounded one-to-five-stage DPI vectors, exact scalar
  readback, the 80-byte Smart Reel setter, guarded multi-report thumb-grid static,
  logo/wheel effects, and bounded one-row/three-column custom frames. Entire
  payloads are validated before I/O. Lighting remains ACK-only, not visual proof.
- [x] Add live-slot polling configuration and verified reads, with plain-command
  fallback only when explicitly unsupported. Never silently replace a requested
  unsupported/malformed rate with a default such as 500 Hz.
  - [x] Internal six-rate helpers: slot-1 write, same-family readback, and explicit
    device-unsupported fallback only; the whole operation holds one command mutex.
  - [x] Candidate `mouse_identity` and structured `mouse_poll_rate` sysfs contracts;
    fresh recognized slot/serial checks before/after polling and exact readback.
    No bare-rate write, automatic retry/rollback, persistence or D-Bus capability.
- [x] Preserve all direct receiver activity/sysfs lifetime fixes. Extend C harnesses
  for malformed reports, interface detach order, work cancellation, and probe unwind.

**Exit:** sanitized C harnesses and strict builds pass for all four modules on
both intended GCC/Clang kernel configurations; no modules have been loaded yet.

Phase 3's source/software exit is complete at `516a1ed9`; physical acceptance is
not. Shared transaction/target parser refactors `7b521919` and `21d1aa94` precede
the settings functionality. All direct regressions and pre-existing Python API
inventories remain preserved. Phase 4 daemon/client integration is in progress; Naga
Control, remapping/captures, immutable local packages and coordinated hardware
tests remain pending. Do not install/load or promote based on this checkpoint.
Host cache checks are not USB leases or firmware-atomic identity, and an ACK is
not a visual or effective-frequency measurement.

### Phase 4: Dock Daemon And Python Client

- [x] Register a docked Naga only after stable, recognized slot-1 PID `00E8`
  and a valid mouse serial; unknown/offline/empty slots must not become children.
  Other slots remain inventory-only until their routing is characterized.
  - [x] Explicit canonical kernel-session adapter with exact registered-parent
    guards and kernel serial/token binding (`21dc9b54`), now used by guarded events.
    Physical directory pinning/initial dock-serial verification is a separate
    failure-path fix at `c69993bb`, including pathname-reuse regressions.
  - [x] Worker-owned explicit discovery/publication and parent/child teardown at
    `648273b1`, using shared claims, generations, rollback and quarantine.
  - [x] Explicit non-registry physical dock parent at `918afcc5` with strict pinned serial,
    exact epoch/claim ownership, bounded async inherited dock APIs, deferred
    startup writes and query-free cleanup/quarantine. No child/watcher starts.
    The receiver dispatcher extraction is separate at `354fc31a`; its 208
    pre-existing Phase 4 tests pass unchanged. Its worker/physical route-gate
    ownership is now supplied by the guarded async dock manager.
  - [x] Guarded daemon parent startup/discovery/removal/shutdown at `44c216bc`, passive
    `mouse_connected` watcher and route-coalesced added/removed signals. The private
    strict-boolean `_candidate_docks=False` opt-in has no CLI/config activation.
    Verification admission includes Future callbacks and one dirty follow-up;
    no passive timeout queries, automatic handovers or restores are introduced.
- [x] Export explicit dock/child identity metadata and transport capabilities,
  preserving existing `getVidPid` semantics rather than disguising the dock as USB `00E8`.
  - [x] Selected metadata encoder, strict native client parser/property and
    private-bus owner-change tests (`eb09580d`). Guarded discovery now publishes
    the metadata-only or separately opted-in settings child; default advertisement
    remains disabled. Direct polling and physical profile endpoint inventories are unchanged.
  - [x] Metadata-only logical child service at `ab9016bf`, published only through
    the explicit coordinator; no settings, polling-choice, power or lighting
    endpoint is advertised by that base class. The opt-in settings subclass below
    is separate; existing physical profiles remain unchanged.
- [x] Fence identity changes and serialize exact-serial receiver handover. Do not
  remove another mouse, create duplicate D-Bus objects, or register stale children.
  Exact-record parent/child fencing, replacement, serial collision rejection and
  quarantine are tested. Normal refresh collisions never remove/close a receiver
  or another dock.
  - [x] Explicit cooperative receiver-to-dock path at `90af5766`: verify destination,
    fence/drain source, retain/transfer its claim atomically, reverify/publish child.
    Query-free cleanup and quarantine are covered by scripted/private-bus tests.
  - [x] Explicit actual candidate receiver transaction enrolls dispatch/background
    ownership before publication; real inherited APIs, mode/battery workers,
    bounded off-GLib RPCs and query-free rollback/drain are tested (`239b9fc3`).
    Separate shared-fence/exact-retirement fix: `fa56e044`; private-fixture
    cleanup-hook refactor: `3891310a`.
  - [x] Guarded daemon candidate selection/asynchronous registration/removal and
    shutdown coordination; private Python opt-in only, no CLI/config activation.
    Default legacy dispatch and mode-monitor behavior remain unchanged (`3a3d868f`).
    Transaction setup/execution extraction is separately committed at `141636da`.
  - [x] Explicit held-claim reverse handover at `452ce063`: pinned receiver
    preparation, exact source fencing, gate-free admitted-settings/callback drain,
    query-free source cleanup, atomic claim transfer and verified receiver startup.
    All acquisitions use dock-before-receiver order; both managers own the worker
    through Future callbacks. Separate construction/enrollment refactor: `7f93a97a`.
    Matching PID/serial never permits eviction of a legacy receiver; ordinary
    detach/register is not used as a transfer.
  - [x] Wire guarded dock discovery/transport-change signals, including both
    explicit handover directions. Private-bus actual-daemon round trips preserve
    exact claims/identities and emit removal/addition pairs. Neither direction
    is automatic; public request selection remains deferred to consumer policy.
- [x] Treat temporary I/O failures as unknown, not confirmed disconnection;
  propagate that distinction through kernel and daemon rather than masking errors as zero.
  The explicit adapter/coordinator preserve raw errors, keep unknown children
  registered but unavailable, and retire confirmed down/replacement. Guarded
  daemon events now propagate this distinction without false removal signals.
- [x] Preserve requested settings through unavailable restores; update observed
  polling from hardware and confirm writes before saving success. Handle DPI reports
  without unnecessary RF traffic or overwriting explicitly pending application intent.
  - [x] Explicit bounded async read/write/restore jobs at `32b86ecc`; exact live
    registration/kernel target/intent fences, no automatic retries or defaults.
    Separate admission-lifetime fix `06841ef7` retains the bound through Future
    callbacks and balances thread construction/start failures; draft red evidence
    is retained separately from the final 286-test checkpoint.
  - [x] Requested-only candidate persistence at `7bb0aa81`; observations and
    confirmation flags are memory-only. Memory-only default stores claim no durability.
  - [x] Select isolated, explicit-only candidate persistence: an explicit absolute
    file path and private owned directory, no migration/default path or automatic
    restore. Single-owner load/validation precedes parent I/O and settings publication;
    failed load is sticky, with no fallback/retry. File/lock/directory replacement
    guards also apply to already-persisted restores. Observations remain memory-only.
    The behavior-preserving intent-I/O extraction is separately committed at `bfac03dc`.
  - [x] Add a separately opted-in generation-bound settings RPC subclass and strict
    native `.dock_settings` client, with bounded asynchronous replies and query-free
    snapshots. Only this subclass advertises six supported poll rates; no legacy
    unversioned setters, physical profiles or metadata-only service APIs change.
    Private `_candidate_dock_settings=False` additionally requires opted-in docks
    and `_candidate_dock_intent_path`; no CLI/config/default activation is added.
    Tested settings/cohort/client implementation: `ddbde6b3`.
  - [x] Integrate identity/sequence-bound announced DPI without overwriting pending
    intent or requesting RF traffic. Add cached-only `mouse_dpi_observation`, with
    no unversioned fallback, a separately owned watcher and bounded callback-held
    passive admission. Explicit DPI/stage operations fence older reports; failed
    fences/uncertain operations rebase without publishing the first later sample.
    Samples never authorize a child, confirm pending requests or modify persistence.
    Kernel/fixture checkpoint: `f9a6e9fc`; daemon/software-exit checkpoint: `33bbaa28`.
- [x] Keep the dock's mode independent. A child's unsupported/no-op mode write
  must not masquerade as verified Naga software mode. Define an explicit capability/result.
  The logical service returns `org.razer.Error.NotSupported` for both mouse mode
  endpoints without issuing any dock/mouse command; metadata declares no mode control.
- [ ] If pairing is included, use asynchronous scan/result/explicit-pair steps.
  Do not adopt the blocking `pairAnyNearbyMouse` convenience method. Scanning
  must be explicit, warn of input interruption, and never start automatically.
  Pairing is deliberately not included in this already-paired, settings-only scope;
  this optional future feature does not block the Phase 4 software exit.

**Exit:** isolated fake D-Bus/client tests prove discovery, replacement,
handover, mode semantics, failed writes, persistence, and clean shutdown.

The Phase 4 software exit includes guarded asynchronous dock and receiver
discovery/removal/shutdown, passive notifications, exact-identity transport signals
and separately opted-in logical settings. All three private boolean
opt-ins default to false; the intent path defaults to absent, with no CLI/config/default
activation. Child controls duplicate verified parent pins rather than reopen
reusable paths. Watchers and managed work are
fenced before shared worker joins; logical children never enter legacy physical
effect, persistence or suspend/resume loops. Both explicit handover directions
are integrated with signals but are never requested by notification events.
Generation-bound settings RPCs require explicit isolated-file selection and load
before device I/O/publication. Restores are explicit only; no startup, reconnect,
notification or handover applies saved requests. DPI-only events consume coherent
cached samples without verification/RF queries and cannot revive unknown children.
Default activation, Naga Control, candidate packaging and hardware acceptance remain gated.
The logical dock child inherits no receiver monitor, pairing/scan or remapping;
ordinary physical profiles retain their exact APIs and startup behavior.

### Phase 5: Naga Control Settings And Polling

Work in the separate Naga Control repository on a local candidate branch.
Follow its `AGENTS.md` and handoff documents. Update its explicit transport
scope/architecture contract to include a verified docked Naga, not arbitrary dock mice.

- [ ] Extend topology/domain/IPC and backend selection for a distinct dock transport.
  Correlate physical `00A4` ancestry with a live paired Naga PID/serial and the
  correct OpenRazer child. Reject unknown mice, stale identities, and ambiguous docks.
- [ ] Keep hardware settings access independent from permission to grab/remap input;
  allow initial settings-only validation without weakening remapping gates.
- [ ] Replace hard-coded polling choices in profile/TOML validation and GUI with
  supported values plus runtime transport capability checks. Support older saved
  configurations; an unsupported desired rate must be visibly pending/rejected,
  never silently clamped or applied to a different transport.
- [ ] Handle dock/receiver/cable transitions as generation changes that fence
  stale operations. Preserve profile intent and fail open on identity uncertainty.
- [ ] Display dock transport, requested versus observed polling, and unsupported
  mode controls accurately; do not report readiness solely because discovery succeeded.

**Exit:** fake discovery, backend, configuration/migration, IPC, and GUI tests
pass; wired/receiver remain unchanged. Dock input grabs are still disabled.

### Phase 6: Dock Input And Remapping

- [ ] Capture all dock event interfaces read-only, with no grabs and one active
  mouse transport. Record sanitized interface/scan signatures for every target plate.
- [ ] Verify DPI controls, F17/held modifier behavior, top buttons, tilt, side
  buttons, pointer/buttons, and high-resolution wheel; do not assume direct-receiver signatures.
- [ ] If dock reports need Naga-specific translations, implement them inside
  OpenRazer's driver using captured evidence. Do not add raw HID commands to Naga Control.
- [ ] Extend identity revalidation, signature tables, permissions, and source
  discovery narrowly. A dock permission rule must not become permission to grab
  another paired mouse; revalidate pairing identity across open/grab and handover.
- [ ] Define and prove real dock remapping readiness without forcing the dock
  into the direct mouse's `3:0` mode or simply disabling the existing safety gate.
- [ ] Exercise proxy-before-grab, passthrough, held-output release, profile
  key-down resolution, overflow, reconnect, handover, and shutdown with fakes first.

**Exit:** each supported dock plate has capture-backed mappings and safe
fake-tested forwarding. Physical remapping validation remains an explicit next gate.

### Phase 7: Local Reproducible Packages And Full Validation

- [ ] Select complete committed candidate SHAs for both repositories. Preserve
  source manifests, test output, package logs, hashes, `.BUILDINFO`, and source stamps.
- [ ] Add a local-only immutable-source build path: a local Git mirror pinned
  to the full commit SHA is preferred. The current recipe requires a pushed
  GitHub commit; do not push just to satisfy that recipe. Keep public builds
  pinned to the authorized fork, and forbid mutable working-tree file overlays.
- [ ] Build all three matching driver/daemon/client packages with a distinct
  candidate version. Review shared build/test manifest consolidation, retaining
  downstream compiler, Python-minor, provenance, and fixed-cohort security guards.
- [ ] Extend the current 55-test focused manifest deliberately for new regressions;
  do not simply remove exact-count/no-skip checks. Validate both recipe consumers.
- [ ] Test candidate-only Naga Control pins/installer guards locally against
  valid, mixed, stale, malformed, and tampered package cohorts. Do not change the
  published baseline or use a stale installer guard to approve a new source cohort.
- [ ] Finish all software gates in section 5 before installing anything.
- [ ] Coordinate hardware testing with the user, preserve all three rollback
  archives and app/config backups, close clients, and stop other remappers.
  Use a visible package-manager transaction; never a root GUI or raw `make install`.
- [ ] Verify actual installed source stamps and loaded module versions after
  coordinated activation. Reboot is the conservative option; no unattended live unload/reload.
- [ ] Complete the physical acceptance matrix below on the exact packaged candidate.
  Any candidate change invalidates affected results and requires appropriate retesting.

**Exit:** a complete local candidate acceptance record, or an explicit blocked/failure report.

### Phase 8: Review And Separately Approved Promotion

- [ ] Review the final delta against v1, attribution, architectural decisions,
  test evidence, supported combinations, known limits, and rollback procedure.
- [ ] Require explicit approval before pushing the candidate, advancing remote
  compat, publishing packages, or adopting the downstream candidate pin.
- [ ] Only after approval, promote the exact validated source/package cohort and
  coordinate Naga Control's full SHA, version, installer guards, and release metadata.
- [ ] Create a new immutable namespaced baseline tag, provisionally
  `naga-v3-pro-compat-v2`, only for the approved revision. Existing v1 remains unchanged.
  Do not silently rebuild or replace validated artifacts under the same version.

**Exit:** an explicitly approved upgrade, not merely a locally passing feature branch.

## 5. Validation And Evidence Requirements

### Software Gates

- Re-run all existing focused compat regressions with no missing tests or skips;
  retain source-derived keyboard/activity harnesses with both compilers and
  AddressSanitizer/UndefinedBehaviorSanitizer where applicable. Add accessory
  lifetime/protocol harnesses; fake mutexes are not proof of real IRQ safety.
- Run complete daemon/client suites, new dock tests, and negative identity/mode
  tests. D-Bus tests must use a private bus, fake sysfs, and isolated HOME/XDG
  directories; they must never attach to the user's live daemon or udev stream.
- Build all four kernel modules with `KCFLAGS='-Wall -Werror'` against both
  supported kernel/header toolchain configurations, including Clang/LLVM where required.
- Run project C/Python formatting, supported typing/lint checks, PID checks,
  Python compilation, whitespace checks, and generated metadata/fixture checks.
  Run destructive fixture generators and index-mutating CI scripts only in
  disposable validation snapshots, not in a checkout containing user changes.
- Run Naga Control's `ruff check .`, `ruff format --check .`, `pyright`, and
  full default hardware-free `pytest` suite. Keep Qt outside hardware/domain
  layers, Python files within its 400-line limit, and its event path nonblocking.
- Validate package source coherence, exact dependencies, Python-minor bounds,
  checksums, source stamps, installer failures, and rollback as a complete cohort.

There are no permanent waivers for new failures, sanitizer findings, or silently
skipped required coverage. Record unrelated environment failures separately;
missing tools/headers/hardware block the affected gate, not turn it green.

### Physical Acceptance Matrix

Use a backup keyboard and interactive prompts. Never automate wireless sleep or
pairing unattended. Avoid simultaneous cable/receiver/dock routes to the same
mouse except an explicitly coordinated handover case. Record firmware, kernel,
toolchain, USB topology with identifiers redacted, source SHAs, and active package stamps.

| Area | Required acceptance evidence |
| --- | --- |
| Existing baseline transports | Recheck currently supported wired/receiver plate combinations, DPI/stages, scroll, lighting, polling, remapping, and cleanup; no regressions. |
| Dock identity/settings | Correct dock and Naga child, no guessed identity, all declared plate combinations and exposed settings work; dock lighting remains independent. |
| Polling | Verify 125/500/1000/2000/4000/8000 requests and readback on the validated dock profile. Measure effective input delivery for 1/2/4/8 kHz under sustained motion; record timestamps, batching, measurement window, CPU load, and USB scheduling where needed. Define acceptable measurement tolerance before testing; an `8000` property alone is not an 8 kHz pass. |
| Sleep/wake | At least ten natural dock idle/wake cycles and one normal long-idle session without daemon restarts; verify first usable input, later special-button delivery, settings, and recovery latency. Repeat existing receiver recovery checks. |
| Lifecycle | At least five dock reconnect cycles and three daemon restarts in each awake/asleep state; confirm clean publication/removal and automatic recovery. |
| Handover/conflicts | At least five coordinated transitions for each supported dock/receiver/cable path; correct serial ownership, no duplicate clients, stale writes, stuck outputs, or unsafe grabs. Uncharacterized simultaneous routes must fail closed. |
| Remapping/passthrough | Capture-backed controls on each declared dock plate; F13/F14 actions and held F17 output, profile changes while held, overlapping modifiers, motion/click/wheel passthrough, and session permissions. |
| Failure safety | Coordinated disconnect while output is held, normal service stop, process crash, and unavailable mode/link: outputs released and physical input remains usable. Test synthetic overflows and injected failures without mutating real device nodes. |
| Mode ownership | Direct mode-intent protections remain intact; dock child operations do not alter physical dock mode. Unsupported firmware/software switching stays unavailable until separately validated. |
| Rollback | Restore the complete previous package/app cohort and verify loaded/installed provenance, ordinary input, and existing Naga Control behavior. Revalidate the candidate after reactivation. |

Minimum cycle counts are a floor, not proof of indefinite reliability. Any
failure requires diagnosis and relevant repetition after the fix. Missing plate
captures or effective-rate evidence must remain explicitly unsupported/blocked.

### Acceptance Record

Maintain a local, versioned validation report with one row per gate/scenario:
candidate SHAs, command/procedure, expected and observed result, artifact/log
paths and hashes, pass/fail/blocked status, and remaining issue. Store raw input
captures privately; commit only sanitized fixtures and summaries. Validation
artifacts must outlive temporary directories for any proposed promotion.

## 6. Review Observations And References

The initial source review ran 46 selected reference unit tests and seven isolated
fake D-Bus integration tests successfully. Compat's ten-test effect-sync module
reproduced its existing single error. These are review observations, not
candidate or physical Naga/dock acceptance, and must not pre-check phase gates.

- [Baseline branch/tag tracking](naga-v3-pro-branches.md)
- [Compat restoration and safety evidence](pr-2904-merge-ready-restoration-2026-10-05.md)
- [F17 recurrence investigation](naga-f17-recurrence-investigation-2026-10-05.md)
- [Existing canonical package recipe](../packaging/arch-canonical/README.md)
- [Immutable reference tree](https://github.com/Swivelgames/openrazer/tree/8b1b4099c5c2e5b1264001daa56f50c90c1bb154)
- [Naga PR #2904](https://github.com/openrazer/openrazer/pull/2904)
- [Dock PR #2817](https://github.com/openrazer/openrazer/pull/2817)
- [8 kHz PR #2937](https://github.com/openrazer/openrazer/pull/2937)

Naga Control implementation must also follow its own `AGENTS.md`,
`docs/architecture.md`, `docs/integration-findings.md`,
`docs/implementation-plan.md`, and `docs/hardware-validation.md`. This plan
does not retroactively change their recorded hardware acceptance or release pins.
