# Explicit Local Dock Settings Launcher

Status: source-only local bring-up implementation. This is a developer contract,
not normal usage, package/default activation or physical acceptance. Live use
still requires a separately announced attended checkpoint. Existing launchers,
units, baseline pins, installed packages and device permissions are unchanged.

## Scope And Explicit Inputs

`openrazer_daemon.local_dock_runner` is a separate module, never selected by the
ordinary daemon CLI, D-Bus activation, configuration or packaging. Its constructor
is inert and its CLI requires every input: `--candidate`, `--address`, `--config`,
`--intent` and `--access-group`. There are no default state paths, respawn/stop-host
commands, module loading, mkdir, root/setid escape, background daemonization or
implicit service activation. Use matching producer/consumer source roots and the
reviewed interpreter/dependency materialization for the later combined test.

The first local backend is **dock-settings-only**: physical `1532:00A4` Dock Pro
and the existing verified slot-1 Naga `00E8` settings child. It does not select
legacy/direct receiver or wired profiles, receiver enrollment, handover/return,
pairing/scans, input capture/grabs or remapping. It cannot replace the normal
daemon's support for other Razer devices during a test. The operator must know
this reduced scope before a live switch. Normal direct profiles and their fix3
identity policy remain unchanged.

The configured access group must already be the unprivileged process's real and
effective primary group. On Arch that can be the existing `openrazer` group;
source installations may use `plugdev`. The launcher does not change groups or
permissions. The existing initial-inventory file-group check and kernel access
permissions remain in force. No broad `input` membership or elevated service is
needed. Any group-scoped invocation belongs to the later attended launch plan.

## Isolated Configuration And Requested Intent

The explicit configuration is an existing owned, private, single-link regular
file in an owned private directory. Bounded no-follow/nonblocking reads reject
symlinks, FIFOs, hardlinks, replacement during reading and payloads over 4 KiB.
Only `General.verbose_logging` and the Startup keys `sync_effects_enabled`,
`devices_off_on_screensaver`, `restore_persistence`, `persistence_dual_boot_quirk`
and `battery_notifier` are permitted, all false. Missing permitted keys receive
false, never legacy defaults. Device/default/unknown sections are rejected.
These finite ownership checks are not a transaction against arbitrary concurrent
changes by a noncooperating same-UID writer.

The separately selected candidate intent file retains the existing
`DockSettingsCohort` owner and schema: requested values only, observations
memory-only, no legacy migration/reset and **no automatic restore**. Its owned
load completes before creating the discovery manager, inventory or device I/O,
even when no dock is present. Failed configuration/load exits through owned
cleanup without opening a monitor or touching devices. Before successful load
there is no manager or live request to flush; cleanup closes only the partial
cohort. Malformed existing intent is never rewritten as empty/default state.

## Bus, Startup And Runtime Ownership

A fresh standalone process is required. The explicit Unix session-bus address
must match the environment; a pre-existing Python shared session connection is
rejected, not adopted or disconnected. One owned worker acquires the native
connection and ordinary `org.razer` name with `DO_NOT_QUEUE`, without replacement,
before allocating/initializing the hardware-owning daemon. An incumbent or an
already-owned/queued reply prevents construction. The raw connection remains
owned even when acquisition fails. Native `exit_on_disconnect` is disabled so
broker loss enters owned cleanup instead of bypassing it with libdbus exit(1).

An opt-in publication hook in `DBusService`/owned construction is used only by
this local composition. Default publication is unchanged. The single publication
owner retains every entered root/parent/child export, including partial failures.
It never constructs per-service `BusName` leases or borrows another connection.
Exact path ownership, in-flight registration and successful unpublication must
drain before name release/connection close. Retirement rejects new publication;
an in-flight operation cannot lose its retained cleanup owner. No bus reconnect,
reacquisition or command replay occurs after loss.

`LocalDockDaemon` does not call the eager legacy daemon constructor. Its I/O-free
allocation establishes the collection/lifecycle and cohort owner; the lifetime
worker then initializes the explicit configuration, cohort, existing managed
dock discovery and root. A bounded owned HID monitor enables notifications before
initial inventory. It uses no evdev nodes or unowned `MonitorObserver` pipes;
pyudev retains public native context/monitor lifetime ownership and borrowed FDs
are never manually closed. Only exact dock HID IDs enter the established worker
dispatcher; pinned parent/child identity validation remains mandatory.

The narrow root exports `getDevices`, `supportedDevices`, `version` and `stop`,
plus existing no-argument lifecycle signals. Getters reject unready/stopping
state. Root publication follows entered initialization; initial inventory is
obtained through GetDevices, not premature added signals. Child availability
still follows the existing independently asynchronous managed lifecycle.

## Stop, Partial Startup And Quarantine

The GLib main thread keeps dispatching while the single lifetime worker performs
startup, waits for stop and tears down. Main-thread SIGINT/SIGTERM/SIGHUP leases
are claimed before worker start; custom incumbents are refused and default/ignored
handlers are restored exactly. A short Python dispatcher pulse permits idle-loop
signal delivery. Stop promptly fences publication and the existing collection/
cohort/managed operations, including interrupted initialization. Late acquisition
or startup results remain owned until joined, never abandoned by cancellation.

Cleanup stops/joins the HID watcher, drains the existing dock manager and shared
workers/in-flight work, checks claims/quarantine/collection, then unpublishes the
root. It never invokes legacy quit/resume/close-time sampling or effect/mode
restore. Shutdown flushes requested intent only through the existing owner. The
publication owner closes only after successful resource proof. Finally the main
thread joins the lifetime worker before restoring native signal leases.

Failed cleanup, uncertain native thread start, failed publication/native release
or failed signal rollback are terminal uncertainty. The process retains owners,
name/connection where still owned, signal leases and the pumping dispatcher,
logs one fixed error and cannot return success. Repeated signals neither retry
resource release nor force-disconnect the cohort. Operator recovery is required;
SIGKILL, foreign signal replacement and noncooperating same-UID code are outside
this cooperative ownership guarantee. A lost broker cannot preserve an already
lost name, but cleanup still drains the retained local resource owners.

## Validation Boundary

All automatic validation uses fakes and activation-free private brokers. Real
signals target only fresh Popen-owned fake children. Synthetic failed children
may be killed for test disposal; that is not a production cleanup certificate.
Native client settings/persistence, startup interruption, blocked/failed cleanup,
incumbent preservation, broker loss, native signal rollback and thread-start
uncertainty have focused coverage. Full producer regression/quality/repeat receipts
are recorded separately in the validation log before accepting the source.

Physical 8 kHz behavior, settings/readback, restore/recovery and desktop acceptance
remain untested. No hardware action, service restart, module load, default usage
update, packaging or publication is authorized by these software results.
