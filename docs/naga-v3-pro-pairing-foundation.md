# Initial Dock Pairing: Internal Protocol Foundation

2026-11-02. First software slice of the separately authorized initial-pairing
milestone. **Not a runnable pairing feature yet.** Hardware tests are deferred.
The accepted settings-only checkpoint remains
`cb31d2417cceeec28509f361be7f81f3706eca94`; installed sources/modules, launchers,
packages and defaults are not changed. The first foundation left public API
inventories alone; the dated follow-up below adds explicit kernel files only.

## Implemented Scope

- Independent strict `05 37` announcement decoder: exactly sixteen bytes,
  characterized start/completion flags, bounded count, big-endian model PIDs,
  zero padding and invalid PID rejection. Duplicate PIDs are retained, not
  deduplicated into apparent uniqueness. Committed fixtures contain only public
  protocol fields and explicitly labeled synthetic Naga entries.
- Initial-only scan/select primitives reuse the existing common HyperPolling
  builders and strict dock transport. The full slot inventory must be nonempty
  and every slot must explicitly be empty (`available=0`, `pid=ffff`). Stored or
  offline pairings block mutations. There is no replacement or unpair operation.
- The existing transport gains one narrow `00/86`, three-byte status route on
  transaction `ff`. Other commands cannot use that route. Firmware BUSY requires
  a correlated, CRC-validated reply; a USB `EBUSY` cannot become progress/success.
- Shared state owns a separate, nonwrapping scan generation tied to the physical
  instance, control owner and exclusive notification source. Start must precede
  completion in the current admitted scan; results expire on a thirty-second boot
  clock lease. A new source/control lifetime or resume/invalidation retires old
  tokens. Passive snapshots do no device I/O and never manufacture live identity.
- Internal explicit scan/select/reconcile sessions hold the existing physical
  command mutex. Each mutation is sent once. At most 64 status exchanges wait for
  completion; every exchange checks source/lifetime and boot-clock expiry before
  and after I/O, including the existing stable-serial verification sequence.
- Pair selection requires a complete single `00e8` result and explicit isolation
  acknowledgement. Success requires slot/serial/slot/serial/slot verification and
  a final full inventory rejecting other occupied slots. An ACK or cached PID is
  not success. The captured unsupported `00/b9` is not used as an apply test.
- Uncertain outcomes clear hardware authority, preserve no applied observation,
  block ordinary mouse sessions and do not retry, unpair or roll back. Explicit
  reconciliation reads inventory/identity only; an empty result retires the scan
  generation before another independently requested scan. Cleanup performs no
  device queries. Stale failures cannot clear replacement state.

## 2026-11-02 Follow-Up: Kernel API And Internal Async Owner

- The existing per-interface probe ledger now publishes/removes `pairing_state`
  (passive cached read) and explicit write-only `pairing_scan`, `pairing_select`,
  `pairing_reconcile` files on the Dock Pro control interface. No probe, read,
  notification, retry or timer initiates a scan/pair. The fake-driver inventory and
  generator metadata track these kernel files. Nothing is installed or loaded.
- Status is canonical `1:instance:scan:phase:count[:pid...]:identity:serial-or--`
  followed by LF. Phases are idle/scanning/results/pairing/verifying/verified/
  uncertain (`0..6`); candidates appear only in results and identity only when
  verified. Requests are `1:instance:scan`, with `:00e8:isolated` required for
  selection. The parser rejects noncanonical/overflowing fields and extra bytes.
- Raw nearby input goes through the strict decoder and captures the independent
  scan token before decoding. Late work cannot enter a replacement scan. Status
  and verified identity are copied atomically under the state lock.
- `dock_pairing_types.py`, `dock_pairing_transport.py` and `dock_pairing.py` are
  internal, not startup hooks. They require an exact physical parent, transferred
  pin, parent admission and a topology predicate that must return literal true.
  Allocation and cached snapshots do no I/O. Explicit operations use one bounded
  worker admission; scan waiting is capped at fifteen seconds and 151 cached
  status reads including the initial postwrite read, never repeated RF scans.
- Failed/cancelled dispatch retains uncertainty and suppresses late identities.
  Passive refresh may recover a kernel token but cannot clear local uncertainty;
  explicit reconciliation reads current status before its one read-only-in-firmware
  reconciliation request. No automatic query follows a failed write/cancellation.
- Completion commits before delivery; cancellation that loses this race returns
  the committed observation rather than claiming an abort. Admission and the
  supplied parent context remain held through pre-registered Future callbacks.
  All external callbacks run outside the owner lock. Futures carry the busy
  observation at commitment; passive snapshots clear busy only after callback drain.
  Futures become noncancellable at admission: cancellation is an explicit owner
  request, never an unowned `Future.cancel()` callback on the requesting thread.
  A late native entry after uncertain startup cannot reenter a completed Future.
- Shutdown retires, joins entered work and closes the pin without queries. A native
  thread-start ambiguity or failed callback/join/close remains a sticky failure;
  pins stay owned and no clean shutdown/rollback is claimed.

## Pairing-Only Source Embedding And Native API

The next 2026-11-02 slice supplies a separate `LocalPairingProcess` embedding with
explicit `LocalPairingOptions`, exact `PairingDockRegistration`, physical
`PairingTopology`, asynchronous `PairingDockService`, separately bounded native
reply lifetime and strict standalone `DockPairingClient`. The existing singleton
process/publication primitives are reused, not the settings or legacy daemon
constructors. There are no automatic child/settings operations, effects, mode
writes, input owners or persistence. Physical daemon profile and ordinary client
capability inventories are unchanged.

USB/HID monitoring starts before inventory. One initialized, bound Dock Pro USB/
control/notification tuple is pinned, including interface zero mouse protocol and
interface one's single interrupt-IN endpoint `82`. Direct Naga transport presence,
multiple docks, unknown/malformed inventory, unbound siblings and path replacement
reject before pairing. A post-operation topology check suppresses success if the
topology changes during dispatch. Any monitored physical USB/HID change retires
the whole source cohort; reconnect never starts it again automatically.

The pairing-only service inherits neither normal accessory commands nor logical
mouse settings APIs, preventing concurrent inherited effects/mode calls by design.
It registers in the shared physical identity/claim system and retains workers,
queued admission, native callbacks, pins, exports and claims through teardown.
Queued retired reply tickets are inert; entered native delivery must drain. A
scheduling, delivery or cleanup failure leaves sticky quarantine, not an automatic
cleanup retry or rollback claim. No hardware query runs during cleanup.

See [Initial Pairing Native API](naga-v3-pro-pairing-api.md) for exact signatures,
capabilities, snapshot authority, unique-owner client negotiation and source-only
embedding limits. Native tests run the actual composition/service/client against
temporary fake kernel files on an activation-free private bus. This is not a
packaged launcher or user-facing Naga feature. The Naga adapter, source-only process
handoff and wizard remain pending; hardware remains deferred. Ordinary settings-only
startup and its automatic child verifier remain unchanged and separate.

The full consumer plan is `docs/naga-v3-pro-pairing-plan.md` in Naga Control.
The old settings-only plan's exclusions continue to describe that unchanged flow.

## Evidence And Limits

Wire evidence: Dennis/karaktaka's
[PR #2817](https://github.com/openrazer/openrazer/pull/2817) at
`35696749a372c96693885ae95de21357fcbc905d`, built on mekwall's dock support;
[public captures](https://github.com/openrazer/openrazer/pull/2817#issuecomment-4534430023)
are Basilisk `00ab`, not Naga V3. Transactions/timing are not a byte-for-byte match
between that implementation and Synapse. Naga's discovery PID, firmware sequence,
source timing, actual input interruption, cancellation and original-receiver
recovery still require separately approved attended validation.

The protocol does not expose unique pre-pair mouse serials or a firmware scan
generation. Host generations, start/completion ordering and expiry fence cached
host work; they cannot distinguish two identical nearby mice, authenticate an
announcement, eliminate delayed RF reports or create firmware-atomic identity.
Isolation acknowledgement is an operator condition, not physical uniqueness
proof. No firmware abort or automatic rollback is claimed.

The new tests compile actual C with fake USB/kernel primitives, boot clocks and
synthetic HID owners under GCC/Clang ASan/UBSan. They exercise framing, bounds,
preconditions, bounded BUSY, unknown ACKs, serial changes, source/control removal,
expiry after individual exchanges, reconciliation, and existing session/settings
regressions. A software pass is not permission to activate the module or pair a
connected mouse. Final check logs/source manifests are retained separately in
Naga Control's Git-private validation directory for this dated slice.
