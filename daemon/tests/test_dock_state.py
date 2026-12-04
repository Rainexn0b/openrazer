# SPDX-License-Identifier: GPL-2.0-or-later

"""Compile real dock state ownership/work with fake kernel primitives and pthreads."""

from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest


STUBS = r"""
#include <assert.h>
#include <errno.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdatomic.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/types.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint64_t u64;
typedef uint16_t __be16;
#undef static_assert
#define static_assert(condition) _Static_assert(condition, #condition)
#define U64_MAX UINT64_MAX
#define ARRAY_SIZE(array) (sizeof(array) / sizeof((array)[0]))
#define container_of(ptr, type, member) ((type *)((char *)(ptr) - offsetof(type, member)))
#define GFP_KERNEL 0
#define BUS_USB 3
#define USB_INTERFACE_PROTOCOL_MOUSE 2
#define le16_to_cpu(value) (value)
#define ERR_PTR(err) ((void *)(intptr_t)(err))
#define PTR_ERR(ptr) ((intptr_t)(ptr))
#define IS_ERR(ptr) ((uintptr_t)(ptr) >= (uintptr_t)-4095)
#define hid_to_usb_dev(hid) ((struct usb_device *)((hid)->dev.parent->parent))
#define to_usb_interface(dev) ((struct usb_interface *)(dev))
#define READ_ONCE(value) __atomic_load_n(&(value), __ATOMIC_RELAXED)
#define WRITE_ONCE(value, data) __atomic_store_n(&(value), (data), __ATOMIC_RELAXED)

struct binding;
struct device;
struct kobject { struct device *device; };
struct device { struct device *parent; void *driver_data; atomic_int refs; struct binding *binding; struct kobject kobj; };
struct usb_device { struct device dev; struct { u16 idVendor, idProduct; } descriptor; };
struct usb_endpoint_descriptor { u8 bEndpointAddress, bmAttributes; };
struct usb_host_endpoint { struct usb_endpoint_descriptor desc; };
struct usb_host_interface { struct { u8 bInterfaceProtocol, bInterfaceNumber, bNumEndpoints; } desc; struct usb_host_endpoint *endpoint; };
struct usb_interface { struct device dev; struct usb_host_interface *cur_altsetting; struct usb_device *usb; };
struct hid_device { struct device dev; unsigned int bus; };
static bool usb_endpoint_is_int_in(const struct usb_endpoint_descriptor *ep)
{
    return (ep->bmAttributes & 3) == 3 && (ep->bEndpointAddress & 0x80);
}
struct list_head { struct list_head *next, *prev; };
#define LIST_HEAD(name) struct list_head name = { &name, &name }
static void list_add(struct list_head *item, struct list_head *head)
{
    item->next = head->next; item->prev = head;
    head->next->prev = item; head->next = item;
}
static void list_del(struct list_head *item)
{
    item->next->prev = item->prev; item->prev->next = item->next;
    item->next = item->prev = NULL;
}
#define list_for_each_entry(pos, head, member) \
    for (struct list_head *node = (head)->next; \
         node != (head) && ((pos) = container_of(node, __typeof__(*(pos)), member), true); node = node->next)
struct kref { int count; };
static void kref_init(struct kref *ref) { ref->count = 1; }
static void kref_get(struct kref *ref) { assert(ref->count > 0); ++ref->count; }
static bool kref_put(struct kref *ref, void (*release)(struct kref *))
{
    assert(ref->count > 0);
    if (--ref->count) return false;
    release(ref);
    return true;
}

struct mutex { pthread_mutex_t native; bool initialized; };
typedef struct { pthread_mutex_t native; } spinlock_t;
#define DEFINE_MUTEX(name) struct mutex name = {PTHREAD_MUTEX_INITIALIZER, true}
static _Thread_local int spin_depth, registry_depth;
static _Thread_local bool teardown_thread;
static struct mutex *registry_mutex, *watched_mutex;
static void (*after_mutex_lock)(struct mutex *);
static void (*before_mutex_unlock)(struct mutex *);
static pthread_mutex_t barrier = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t changed = PTHREAD_COND_INITIALIZER;
static bool reached_mutex, cancel_waiting, pause_work, work_paused, release_work;
static int cases, allocations, frees, cancel_calls;
static bool fail_allocation;

static void mutex_init(struct mutex *lock)
{
    assert(pthread_mutex_init(&lock->native, NULL) == 0); lock->initialized = true;
}
static void mutex_lock(struct mutex *lock)
{
    assert(lock->initialized && !spin_depth);
    if (teardown_thread && lock == watched_mutex) {
        pthread_mutex_lock(&barrier);
        reached_mutex = true; pthread_cond_broadcast(&changed);
        pthread_mutex_unlock(&barrier);
    }
    assert(pthread_mutex_lock(&lock->native) == 0);
    if (lock == registry_mutex) ++registry_depth;
    if (after_mutex_lock) after_mutex_lock(lock);
}
static void mutex_unlock(struct mutex *lock)
{
    if (before_mutex_unlock) before_mutex_unlock(lock);
    if (lock == registry_mutex) --registry_depth;
    assert(pthread_mutex_unlock(&lock->native) == 0);
}
static void spin_lock_init(spinlock_t *lock) { assert(pthread_mutex_init(&lock->native, NULL) == 0); }
static void (*before_spin)(spinlock_t *);
#define spin_lock_irqsave(lock, flags) do { \
    (flags) = 0; if (before_spin) before_spin(lock); \
    assert(pthread_mutex_lock(&(lock)->native) == 0); ++spin_depth; \
} while (0)
#define spin_unlock_irqrestore(lock, flags) do { \
    (void)(flags); --spin_depth; assert(pthread_mutex_unlock(&(lock)->native) == 0); \
} while (0)

struct work_struct {
    void (*fn)(struct work_struct *);
    pthread_mutex_t lock;
    pthread_cond_t done;
    bool pending, running, canceling;
};
static void init_work(struct work_struct *work, void (*fn)(struct work_struct *))
{
    work->fn = fn;
    assert(pthread_mutex_init(&work->lock, NULL) == 0);
    assert(pthread_cond_init(&work->done, NULL) == 0);
}
#define INIT_WORK(work, fn) init_work(work, fn)
static bool schedule_work(struct work_struct *work)
{
    pthread_mutex_lock(&work->lock);
    assert(!work->canceling); /* Producer must close its gate before cancellation. */
    bool queued = !work->pending;
    work->pending = true;
    pthread_mutex_unlock(&work->lock);
    return queued;
}
static void cancel_work_sync(struct work_struct *work)
{
    assert(!spin_depth && !registry_depth);
    pthread_mutex_lock(&work->lock);
    work->canceling = true; work->pending = false;
    if (work->running) {
        pthread_mutex_lock(&barrier);
        cancel_waiting = true; pthread_cond_broadcast(&changed);
        pthread_mutex_unlock(&barrier);
        while (work->running) pthread_cond_wait(&work->done, &work->lock);
    }
    work->pending = false; work->canceling = false;
    ++cancel_calls;
    pthread_mutex_unlock(&work->lock);
}
static void *run_work(void *data)
{
    struct work_struct *work = data;
    pthread_mutex_lock(&work->lock);
    if (!work->pending) { pthread_mutex_unlock(&work->lock); return NULL; }
    assert(!work->running && !work->canceling);
    work->pending = false; work->running = true;
    pthread_mutex_unlock(&work->lock);
    pthread_mutex_lock(&barrier);
    if (pause_work) {
        work_paused = true; pthread_cond_broadcast(&changed);
        while (!release_work) pthread_cond_wait(&changed, &barrier);
    }
    pthread_mutex_unlock(&barrier);
    work->fn(work);
    pthread_mutex_lock(&work->lock);
    work->running = false; pthread_cond_broadcast(&work->done);
    pthread_mutex_unlock(&work->lock);
    return NULL;
}
static void *kzalloc(size_t size, int flags)
{
    assert(flags == 0 && !spin_depth);
    if (fail_allocation) return NULL;
    void *result = calloc(1, size); assert(result); ++allocations; return result;
}
static void kfree(void *ptr);
static struct device *get_device(struct device *dev)
{
    assert(atomic_fetch_add(&dev->refs, 1) > 0); return dev;
}
static void put_device(struct device *dev) { assert(atomic_fetch_sub(&dev->refs, 1) > 1); }
static struct usb_device *usb_get_dev(struct usb_device *usb) { get_device(&usb->dev); return usb; }
static void usb_put_dev(struct usb_device *usb) { put_device(&usb->dev); }
"""

HARNESS = r"""
static int notifications;
static unsigned int notified_changes;
static struct razer_dock_snapshot notified;
static bool block_notify, notify_entered, release_notify;

static void kfree(void *ptr)
{
    struct razer_dock_state *state = ptr;
    assert(!registry_depth && !spin_depth && !state->control && !state->source && !state->snapshot.active);
    assert(!state->entry.next && !state->entry.prev);
    assert(!state->work.pending && !state->work.running && !state->work.canceling);
    assert(pthread_mutex_destroy(&state->lifecycle.native) == 0);
    assert(pthread_mutex_destroy(&state->notify_lock.native) == 0);
    assert(pthread_mutex_destroy(&state->lock.native) == 0);
    assert(pthread_mutex_destroy(&state->work.lock) == 0);
    assert(pthread_cond_destroy(&state->work.done) == 0);
    ++frees; free(ptr);
}

struct fixture {
    struct usb_device usb;
    struct usb_host_interface alt;
    struct usb_interface intf;
    struct hid_device hid;
    struct razer_dock_state *state;
};

static struct razer_dock_snapshot snapshot(struct razer_dock_state *state)
{
    struct razer_dock_snapshot result;
    razer_dock_state_snapshot(state, &result);
    return result;
}

static void notify(struct hid_device *hid, const struct razer_dock_snapshot *value, unsigned int changes)
{
    assert(!spin_depth && !registry_depth && value->active && changes && !(changes & ~7));
    assert(atomic_load(&hid->dev.refs) == 2);
    ++notifications; notified = *value; notified_changes = changes;
    /* A subscriber may take a passive snapshot without a callback-lock cycle. */
    if (hid->dev.driver_data) {
        struct razer_dock_snapshot live = snapshot(hid->dev.driver_data);
        assert(live.token.instance == value->token.instance);
    }
    pthread_mutex_lock(&barrier);
    if (block_notify) {
        notify_entered = true; pthread_cond_broadcast(&changed);
        while (!release_notify) pthread_cond_wait(&changed, &barrier);
    }
    pthread_mutex_unlock(&barrier);
}

static void init(struct fixture *f)
{
    memset(f, 0, sizeof(*f));
    f->usb.descriptor.idVendor = 0x1532; f->usb.descriptor.idProduct = 0x00a4;
    f->usb.dev.driver_data = f; /* Parent-owned data must not be repurposed. */
    atomic_init(&f->usb.dev.refs, 1); atomic_init(&f->hid.dev.refs, 1);
    f->alt.desc.bInterfaceProtocol = 2;
    f->intf.cur_altsetting = &f->alt; f->intf.dev.parent = &f->usb.dev;
    f->hid.bus = BUS_USB; f->hid.dev.parent = &f->intf.dev;
}

static void acquire(struct fixture *f)
{
    f->state = razer_dock_state_get(&f->usb);
    assert(!IS_ERR(f->state) && f->state && atomic_load(&f->usb.dev.refs) == 2);
}

static void bind(struct fixture *f)
{
    f->hid.dev.driver_data = f->state;
    assert(razer_dock_state_bind(f->state, &f->hid, notify) == 0);
    assert(snapshot(f->state).active && !snapshot(f->state).identity_valid);
    assert(atomic_load(&f->hid.dev.refs) == 2);
}

static void finish(struct fixture *f)
{
    razer_dock_state_put(f->state); f->state = NULL;
    assert(atomic_load(&f->usb.dev.refs) == 1 && atomic_load(&f->hid.dev.refs) == 1);
    assert(f->usb.dev.driver_data == f);
    ++cases;
}

static struct razer_report slots(u16 pid, bool live)
{
    struct razer_report response = { .data_size = 4, .arguments = {1, live, pid >> 8, pid} };
    return response;
}

static struct razer_report serial(const char *text)
{
    struct razer_report response = { .data_size = 22 };
    assert(strlen(text) <= 22); memcpy(response.arguments, text, strlen(text)); return response;
}

static struct razer_dock_snapshot confirm(struct fixture *f, const char *name)
{
    struct razer_report inventory = slots(0xe8, true), identity = serial(name);
    struct razer_dock_snapshot result;
    assert(razer_dock_state_confirm(f->state, snapshot(f->state).token, &inventory, &identity, &inventory, &result) == 0);
    assert(result.identity_valid && result.pid == 0xe8 && result.link == RAZER_DOCK_LINK_UP);
    assert(!strcmp(result.serial, name));
    for (size_t i = strlen(name) + 1; i < sizeof(result.serial); ++i) assert(result.serial[i] == 0);
    assert(razer_dock_state_check(f->state, result.token) == 0);
    return result;
}

static int link_report(struct razer_dock_state *state, struct razer_dock_token token, bool up)
{
    u8 bytes[16] = {5, 9, up ? 3 : 2};
    return razer_dock_state_report(state, token, bytes, sizeof(bytes));
}

static int dpi_report(struct razer_dock_state *state, struct razer_dock_token token, u16 x, u16 y)
{
    u8 bytes[16] = {5, 2, x >> 8, x, y >> 8, y};
    return razer_dock_state_report(state, token, bytes, sizeof(bytes));
}

static void test_references(void)
{
    assert(PTR_ERR(razer_dock_state_get(NULL)) == -ENODEV);
    struct fixture a, b; init(&a); init(&b);
    a.usb.descriptor.idVendor = 1;
    assert(PTR_ERR(razer_dock_state_get(&a.usb)) == -ENODEV);
    a.usb.descriptor.idVendor = 0x1532; a.usb.descriptor.idProduct = 0xe8;
    assert(PTR_ERR(razer_dock_state_get(&a.usb)) == -ENODEV);
    a.usb.descriptor.idProduct = 0xa4;
    fail_allocation = true;
    assert(PTR_ERR(razer_dock_state_get(&a.usb)) == -ENOMEM);
    assert(atomic_load(&a.usb.dev.refs) == 1 && razer_dock_states.next == &razer_dock_states);
    fail_allocation = false;
    for (int reverse = 0; reverse < 2; ++reverse) {
        acquire(&a); acquire(&b);
        struct razer_dock_state *sibling = razer_dock_state_get(&a.usb);
        assert(sibling == a.state && sibling != b.state && sibling->ref.count == 2);
        assert(snapshot(sibling).token.instance != snapshot(b.state).token.instance);
        fail_allocation = true;
        assert(razer_dock_state_get(&a.usb) == sibling); /* Existing acquisition never allocates. */
        razer_dock_state_put(sibling); fail_allocation = false;
        if (reverse) {
            razer_dock_state_put(a.state); a.state = sibling;
        } else razer_dock_state_put(sibling);
        bind(&a); bind(&b);
        assert(razer_dock_state_bind(a.state, &b.hid, notify) == -ENODEV);
        assert(razer_dock_state_unbind(a.state, &b.hid) == -ENOENT);
        finish(&b); finish(&a);
    }
    razer_dock_state_put(NULL);
    ++cases;
}

static void test_subscription(void)
{
    struct fixture f; init(&f); acquire(&f);
    assert(razer_dock_state_bind(f.state, NULL, notify) == -EINVAL);
    assert(razer_dock_state_bind(f.state, &f.hid, NULL) == -EINVAL);
    f.alt.desc.bInterfaceNumber = 1;
    assert(razer_dock_state_bind(f.state, &f.hid, notify) == -EOPNOTSUPP);
    f.alt.desc.bInterfaceNumber = 0; f.alt.desc.bInterfaceProtocol = 1;
    assert(razer_dock_state_bind(f.state, &f.hid, notify) == -EOPNOTSUPP);
    f.alt.desc.bInterfaceProtocol = 2; f.hid.bus = 0;
    assert(razer_dock_state_bind(f.state, &f.hid, notify) == -ENODEV);
    f.hid.bus = BUS_USB;
    bind(&f);
    assert(razer_dock_state_bind(f.state, &f.hid, notify) == -EBUSY);
    struct razer_dock_token old = snapshot(f.state).token;
    assert(razer_dock_state_unbind(f.state, &f.hid) == 0);
    assert(!snapshot(f.state).active && atomic_load(&f.hid.dev.refs) == 1);
    assert(razer_dock_state_check(f.state, old) == -ENODEV);
    int count = notifications; run_work(&f.state->work); assert(notifications == count);
    assert(razer_dock_state_unbind(f.state, &f.hid) == -ENOENT);
    bind(&f);
    assert(razer_dock_state_check(f.state, old) == -ESTALE);
    run_work(&f.state->work);
    assert(notifications == count + 1 && notified_changes == 7 && !notified.identity_valid);
    finish(&f);
}

static void test_sibling_detach(void)
{
    for (int control_first = 0; control_first < 2; ++control_first) {
        struct fixture f; init(&f); acquire(&f); bind(&f);
        struct razer_dock_state *sibling = razer_dock_state_get(&f.usb);
        struct razer_dock_snapshot current = confirm(&f, "AA123456");
        assert(sibling == f.state && atomic_load(&f.usb.dev.refs) == 2);
        if (control_first) {
            assert(razer_dock_state_unbind(f.state, &f.hid) == 0);
            razer_dock_state_put(f.state); f.state = sibling;
            assert(!snapshot(sibling).active && !snapshot(sibling).identity_valid);
            assert(razer_dock_state_check(sibling, current.token) == -ENODEV);
            bind(&f);
            assert(razer_dock_state_check(sibling, current.token) == -ESTALE);
            struct razer_dock_snapshot fresh = confirm(&f, "AA123456");
            assert(fresh.token.instance == current.token.instance && fresh.token.generation != current.token.generation);
        } else {
            razer_dock_state_put(sibling);
            assert(razer_dock_state_check(f.state, current.token) == 0);
            assert(dpi_report(f.state, current.token, 800, 1600) == 1);
        }
        finish(&f);
    }
}

static void test_identity(void)
{
    struct fixture f; init(&f); acquire(&f); bind(&f);
    struct razer_dock_token old = snapshot(f.state).token;
    assert(razer_dock_state_check(f.state, old) == -ENODATA);
    assert(dpi_report(f.state, old, 800, 800) == -ENODATA);
    assert(link_report(f.state, old, true) == 1);
    assert(razer_dock_state_check(f.state, old) == -ESTALE);
    old = snapshot(f.state).token;
    assert(link_report(f.state, old, true) == 0);
    assert(razer_dock_state_check(f.state, old) == -ENODATA); /* Link alone is not identity. */
    struct razer_dock_snapshot current = confirm(&f, "AA123456");
    assert(razer_dock_state_check(f.state, old) == -ESTALE);
    assert(dpi_report(f.state, current.token, 50000, 50000) == 1);
    assert(snapshot(f.state).dpi_sequence == 1);
    assert(dpi_report(f.state, current.token, 50000, 50000) == 0);
    assert(snapshot(f.state).dpi_sequence == 2); /* Equal values are still new reports. */
    assert(dpi_report(f.state, current.token, 0, 800) == -ERANGE);
    assert(dpi_report(f.state, current.token, 50001, 800) == -ERANGE);
    assert(snapshot(f.state).dpi_sequence == 2);
    struct razer_dock_snapshot same = confirm(&f, "AA123456");
    assert(same.token.generation == current.token.generation && same.dpi_valid);
    run_work(&f.state->work);
    assert(notified.identity_valid && notified.dpi_valid && notified.dpi_x == 50000);
    assert(dpi_report(f.state, current.token, 800, 800) == 1);
    run_work(&f.state->work); assert(notified_changes == RAZER_DOCK_CHANGE_DPI);
    same = confirm(&f, "BB123456");
    assert(same.token.generation != current.token.generation && !same.dpi_valid);
    assert(same.dpi_sequence == 0);
    assert(dpi_report(f.state, current.token, 1600, 1600) == -ESTALE);
    assert(link_report(f.state, current.token, false) == -ESTALE);
    assert(link_report(f.state, same.token, false) == 1);
    current = snapshot(f.state);
    assert(!current.identity_valid && !current.dpi_valid && current.pid == 0 && !current.serial[0]);
    assert(current.link == RAZER_DOCK_LINK_DOWN);
    struct razer_report inventory = slots(0xe8, true), identity = serial("BB123456");
    assert(razer_dock_state_confirm(f.state, current.token, &inventory, &identity, &inventory, &same) == -ENODEV);
    assert(razer_dock_state_invalidate(f.state, current.token) == 0);
    current = snapshot(f.state);
    assert(current.link == RAZER_DOCK_LINK_UNKNOWN && !current.identity_valid);
    same = confirm(&f, "BB123456");
    assert(razer_dock_state_check(f.state, current.token) == -ESTALE);
    assert(razer_dock_state_invalidate(f.state, current.token) == -ESTALE);
    assert(same.identity_valid);
    finish(&f);
}

static void test_dpi_sequence_exhaustion(void)
{
    struct fixture f; init(&f); acquire(&f); bind(&f);
    struct razer_dock_snapshot current = confirm(&f, "AA123456");
    f.state->snapshot.dpi_sequence = U64_MAX - 1;
    assert(dpi_report(f.state, current.token, 800, 1600) == 1);
    assert(snapshot(f.state).dpi_sequence == U64_MAX && snapshot(f.state).dpi_valid);
    assert(dpi_report(f.state, current.token, 800, 1600) == -EOVERFLOW);
    assert(snapshot(f.state).dpi_sequence == U64_MAX && !snapshot(f.state).dpi_valid);
    assert(dpi_report(f.state, current.token, 1600, 3200) == -EOVERFLOW);
    struct razer_dock_snapshot next = confirm(&f, "BB123456");
    assert(next.token.generation != current.token.generation && next.dpi_sequence == 0);
    assert(dpi_report(f.state, next.token, 800, 1600) == 1);
    assert(snapshot(f.state).dpi_sequence == 1);
    finish(&f); ++cases;
}

static void test_confirmation_failures(void)
{
    for (int failure = 0; failure < 10; ++failure) {
        struct fixture f; init(&f); acquire(&f); bind(&f);
        struct razer_dock_snapshot prior = confirm(&f, "AA123456"), output;
        memset(&output, 0xa5, sizeof(output));
        struct razer_report before = slots(0xe8, true), after = before, identity = serial("BB123456");
        int expected;
        if (failure == 0) { before.arguments[0] = 0; expected = -ENODEV; }
        else if (failure == 1) { after.arguments[1] = 0; expected = -ENODEV; }
        else if (failure == 2) { after.arguments[3] = 0x99; expected = -ESTALE; }
        else if (failure == 3) { before.arguments[3] = after.arguments[3] = 0x99; expected = -EOPNOTSUPP; }
        else if (failure == 4) { before.data_size = 3; expected = -EMSGSIZE; }
        else if (failure == 5) { after.arguments[1] = 2; expected = -EPROTO; }
        else if (failure == 6) { identity.arguments[0] = 0; expected = -ENODATA; }
        else if (failure == 7) { identity.arguments[0] = '/'; expected = -EPROTO; }
        else if (failure == 8) { before.arguments[1] = after.arguments[1] = 0; before.arguments[2] = after.arguments[2] = 0xff;
                                 before.arguments[3] = after.arguments[3] = 0xff; expected = -ENODEV; }
        else { before.arguments[0] = after.arguments[0] = 2; before.data_size = after.data_size = 7;
               before.arguments[3] = after.arguments[3] = 0x99; before.arguments[4] = after.arguments[4] = 1;
               before.arguments[6] = after.arguments[6] = 0xe8; expected = -EOPNOTSUPP; } /* Slot 2 is not a relay route. */
        assert(razer_dock_state_confirm(f.state, prior.token, &before, &identity, &after, &output) == expected);
        const u8 *bytes = (u8 *)&output;
        for (size_t i = 0; i < sizeof(output); ++i) assert(bytes[i] == 0xa5);
        /* A failed confirmation cannot leave the previous identity authorized,
         * including parser failures. It is unknown, not a proven link-down.
         */
        assert(!snapshot(f.state).identity_valid && snapshot(f.state).link == RAZER_DOCK_LINK_UNKNOWN);
        assert(razer_dock_state_check(f.state, prior.token) == -ESTALE);
        finish(&f);
    }
    struct fixture a, b; init(&a); init(&b); acquire(&a); acquire(&b); bind(&a); bind(&b);
    struct razer_dock_snapshot first = confirm(&a, "AA123456"), second = confirm(&b, "AA123456");
    assert(razer_dock_state_check(b.state, first.token) == -ESTALE);
    assert(razer_dock_state_check(a.state, second.token) == -ESTALE);
    assert(razer_dock_state_invalidate(b.state, first.token) == -ESTALE);
    finish(&a); finish(&b);
}

static void *unbind_thread(void *data)
{
    struct fixture *f = data;
    teardown_thread = true;
    assert(razer_dock_state_unbind(f->state, &f->hid) == 0);
    return NULL;
}

static void test_blocked_notification(void)
{
    struct fixture f; init(&f); acquire(&f); bind(&f);
    struct razer_dock_snapshot current = confirm(&f, "AA123456");
    pthread_t worker, unbinder;
    block_notify = true; watched_mutex = &f.state->notify_lock;
    assert(pthread_create(&worker, NULL, run_work, &f.state->work) == 0);
    pthread_mutex_lock(&barrier);
    while (!notify_entered) pthread_cond_wait(&changed, &barrier);
    pthread_mutex_unlock(&barrier);
    assert(pthread_create(&unbinder, NULL, unbind_thread, &f) == 0);
    pthread_mutex_lock(&barrier);
    while (!reached_mutex) pthread_cond_wait(&changed, &barrier);
    pthread_mutex_unlock(&barrier);
    assert(!snapshot(f.state).active && !snapshot(f.state).identity_valid);
    assert(razer_dock_state_check(f.state, current.token) == -ENODEV);
    assert(dpi_report(f.state, current.token, 1600, 1600) == -ENODEV);
    assert(atomic_load(&f.hid.dev.refs) == 2); /* Still pinned while callback is blocked. */
    struct fixture other; init(&other); acquire(&other); finish(&other); /* Registry not held by drain. */
    pthread_mutex_lock(&barrier);
    release_notify = true; pthread_cond_broadcast(&changed);
    pthread_mutex_unlock(&barrier);
    assert(pthread_join(worker, NULL) == 0 && pthread_join(unbinder, NULL) == 0);
    assert(atomic_load(&f.hid.dev.refs) == 1);
    block_notify = false; watched_mutex = NULL;
    bind(&f); assert(razer_dock_state_check(f.state, current.token) == -ESTALE);
    finish(&f);
}

static void test_notification_requeue(void)
{
    struct fixture f; init(&f); acquire(&f); bind(&f);
    struct razer_dock_snapshot first = confirm(&f, "AA123456");
    pthread_t worker; int count = notifications;
    block_notify = true;
    assert(pthread_create(&worker, NULL, run_work, &f.state->work) == 0);
    pthread_mutex_lock(&barrier);
    while (!notify_entered) pthread_cond_wait(&changed, &barrier);
    pthread_mutex_unlock(&barrier);
    struct razer_dock_snapshot replacement = confirm(&f, "BB123456");
    assert(razer_dock_state_check(f.state, first.token) == -ESTALE);
    assert(dpi_report(f.state, replacement.token, 50000, 50000) == 1);
    assert(link_report(f.state, replacement.token, false) == 1);
    pthread_mutex_lock(&barrier);
    release_notify = true; pthread_cond_broadcast(&changed);
    pthread_mutex_unlock(&barrier);
    assert(pthread_join(worker, NULL) == 0);
    assert(notifications == count + 1 && notified.token.generation == first.token.generation);
    assert(f.state->work.pending);
    block_notify = false;
    run_work(&f.state->work);
    assert(notifications == count + 2 && !notified.identity_valid && !notified.dpi_valid);
    assert(notified.link == RAZER_DOCK_LINK_DOWN && notified_changes == 7 && !f.state->work.pending);
    finish(&f);
}

struct deferred_identity {
    struct razer_dock_state *state;
    struct razer_dock_token token;
    bool ready, release;
};
static void *deferred_confirm(void *data)
{
    struct deferred_identity *query = data;
    struct razer_report inventory = slots(0xe8, true), identity = serial("AA123456");
    pthread_mutex_lock(&barrier);
    query->ready = true; pthread_cond_broadcast(&changed);
    while (!query->release) pthread_cond_wait(&changed, &barrier);
    pthread_mutex_unlock(&barrier);
    struct razer_dock_snapshot output;
    memset(&output, 0xa5, sizeof(output));
    assert(razer_dock_state_confirm(query->state, query->token, &inventory, &identity, &inventory, &output) == -ESTALE);
    identity.arguments[0] = '/';
    assert(razer_dock_state_confirm(query->state, query->token, &inventory, &identity, &inventory, &output) == -EPROTO);
    assert(dpi_report(query->state, query->token, 50000, 50000) == -ESTALE);
    const u8 *bytes = (u8 *)&output;
    for (size_t i = 0; i < sizeof(output); ++i) assert(bytes[i] == 0xa5);
    return NULL;
}
static void test_deferred_identity(void)
{
    for (int rebind = 0; rebind < 2; ++rebind) {
        struct fixture f; init(&f); acquire(&f); bind(&f);
        struct razer_dock_snapshot first = confirm(&f, "AA123456");
        struct deferred_identity query = { .state = f.state, .token = first.token };
        pthread_t deferred;
        assert(pthread_create(&deferred, NULL, deferred_confirm, &query) == 0);
        pthread_mutex_lock(&barrier);
        while (!query.ready) pthread_cond_wait(&changed, &barrier);
        pthread_mutex_unlock(&barrier);
        if (rebind) {
            assert(razer_dock_state_unbind(f.state, &f.hid) == 0);
            bind(&f);
        } else {
            assert(link_report(f.state, first.token, false) == 1);
            assert(link_report(f.state, snapshot(f.state).token, true) == 1);
        }
        struct razer_dock_snapshot replacement = confirm(&f, rebind ? "BB123456" : "AA123456");
        assert(dpi_report(f.state, replacement.token, 800, 1600) == 1);
        pthread_mutex_lock(&barrier);
        query.release = true; pthread_cond_broadcast(&changed);
        pthread_mutex_unlock(&barrier);
        assert(pthread_join(deferred, NULL) == 0);
        assert(razer_dock_state_check(f.state, replacement.token) == 0);
        assert(snapshot(f.state).dpi_x == 800 && snapshot(f.state).dpi_y == 1600);
        finish(&f);
    }
}

static void *final_put_thread(void *data)
{
    razer_dock_state_put(data);
    return NULL;
}

static void test_final_put_reacquire(void)
{
    struct fixture f; init(&f); acquire(&f); bind(&f);
    struct razer_dock_token old = snapshot(f.state).token;
    pthread_t worker, releaser;
    pause_work = true;
    assert(pthread_create(&worker, NULL, run_work, &f.state->work) == 0);
    pthread_mutex_lock(&barrier);
    while (!work_paused) pthread_cond_wait(&changed, &barrier);
    pthread_mutex_unlock(&barrier);
    assert(pthread_create(&releaser, NULL, final_put_thread, f.state) == 0);
    pthread_mutex_lock(&barrier);
    while (!cancel_waiting) pthread_cond_wait(&changed, &barrier);
    pthread_mutex_unlock(&barrier);
    /* No reference to old state remains: do not call its API while final put drains. */
    struct razer_dock_state *fresh = razer_dock_state_get(&f.usb);
    assert(!IS_ERR(fresh) && fresh != f.state && snapshot(fresh).token.instance != old.instance);
    assert(atomic_load(&f.usb.dev.refs) == 3); /* Both objects pin the same USB parent. */
    assert(razer_dock_state_bind(fresh, &f.hid, notify) == 0);
    assert(razer_dock_state_check(fresh, old) == -ESTALE);
    pthread_mutex_lock(&barrier);
    release_work = true; pthread_cond_broadcast(&changed);
    pthread_mutex_unlock(&barrier);
    assert(pthread_join(worker, NULL) == 0 && pthread_join(releaser, NULL) == 0);
    assert(atomic_load(&f.usb.dev.refs) == 2 && atomic_load(&f.hid.dev.refs) == 2);
    f.state = fresh; pause_work = false;
    finish(&f);
}

struct acquisition { struct usb_device *usb; struct razer_dock_state *state; pthread_barrier_t *ready; };
static void *acquire_thread(void *data)
{
    struct acquisition *a = data;
    a->state = razer_dock_state_get(a->usb); assert(!IS_ERR(a->state));
    int result = pthread_barrier_wait(a->ready); assert(result == 0 || result == PTHREAD_BARRIER_SERIAL_THREAD);
    result = pthread_barrier_wait(a->ready); assert(result == 0 || result == PTHREAD_BARRIER_SERIAL_THREAD);
    razer_dock_state_put(a->state);
    return NULL;
}
static void test_parallel_acquisition(void)
{
    struct fixture f; init(&f);
    pthread_barrier_t ready; assert(pthread_barrier_init(&ready, NULL, 9) == 0);
    struct acquisition a[8]; pthread_t threads[8];
    for (int i = 0; i < 8; ++i) {
        a[i] = (struct acquisition){ .usb = &f.usb, .ready = &ready };
        assert(pthread_create(&threads[i], NULL, acquire_thread, &a[i]) == 0);
    }
    int result = pthread_barrier_wait(&ready); assert(result == 0 || result == PTHREAD_BARRIER_SERIAL_THREAD);
    for (int i = 0; i < 8; ++i) assert(a[i].state == a[0].state);
    assert(a[0].state->ref.count == 8 && atomic_load(&f.usb.dev.refs) == 2);
    result = pthread_barrier_wait(&ready); assert(result == 0 || result == PTHREAD_BARRIER_SERIAL_THREAD);
    for (int i = 0; i < 8; ++i) assert(pthread_join(threads[i], NULL) == 0);
    assert(atomic_load(&f.usb.dev.refs) == 1 && pthread_barrier_destroy(&ready) == 0);
    ++cases;
}

static void test_token_exhaustion(void)
{
    struct fixture f;
    for (int operation = 0; operation < 3; ++operation) {
        init(&f); acquire(&f); bind(&f); confirm(&f, "AA123456");
        f.state->snapshot.token.generation = U64_MAX - 1; /* Quiescent fault injection only. */
        struct razer_dock_token token = snapshot(f.state).token;
        if (!operation) assert(razer_dock_state_invalidate(f.state, token) == -EOVERFLOW);
        else if (operation == 1) assert(link_report(f.state, token, false) == -EOVERFLOW);
        else {
            struct razer_report inventory = slots(0xe8, true), identity = serial("BB123456");
            struct razer_dock_snapshot output;
            assert(razer_dock_state_confirm(f.state, token, &inventory, &identity, &inventory, &output) == -EOVERFLOW);
        }
        assert(!snapshot(f.state).identity_valid && !snapshot(f.state).active);
        assert(razer_dock_state_check(f.state, token) == -EOVERFLOW);
        assert(razer_dock_state_unbind(f.state, &f.hid) == 0);
        assert(razer_dock_state_bind(f.state, &f.hid, notify) == -EOVERFLOW);
        finish(&f);
    }
    u64 saved = razer_dock_next_instance; razer_dock_next_instance = U64_MAX;
    assert(PTR_ERR(razer_dock_state_get(&f.usb)) == -EOVERFLOW);
    razer_dock_next_instance = saved;
}

int main(int argc, char **argv)
{
    const struct rlimit no_core = {0, 0}; assert(setrlimit(RLIMIT_CORE, &no_core) == 0);
    assert(argc == 2); registry_mutex = &razer_dock_states_lock;
    if (!strcmp(argv[1], "references")) { test_references(); test_subscription(); test_parallel_acquisition(); test_sibling_detach(); }
    else if (!strcmp(argv[1], "identity")) { test_identity(); test_confirmation_failures(); test_dpi_sequence_exhaustion(); }
    else if (!strcmp(argv[1], "notification")) test_blocked_notification();
    else if (!strcmp(argv[1], "drain")) test_final_put_reacquire();
    else if (!strcmp(argv[1], "requeue")) test_notification_requeue();
    else if (!strcmp(argv[1], "deferred")) test_deferred_identity();
    else if (!strcmp(argv[1], "exhaustion")) test_token_exhaustion();
    else assert(!"Unknown harness suite");
    assert(allocations == frees && razer_dock_states.next == &razer_dock_states && !registry_depth && !spin_depth);
    printf("%d fake dock state %s cases passed (%d allocations balanced; %d work drains)\n", cases, argv[1], allocations, cancel_calls);
    return 0;
}
"""


class DockStateTest(unittest.TestCase):
    def run_harness(self, compiler_name):
        compiler = shutil.which(compiler_name)
        if compiler is None:
            self.skipTest(compiler_name + ' is required for dock state regressions')
        driver = Path(__file__).resolve().parents[2] / 'driver'
        common = (driver / 'razercommon.h').read_text()
        types = common[common.index('union transaction_id_union'):common.index('struct razer_argb_report')]
        definitions = re.search(r'^#define USB_VENDOR_ID_RAZER[^\n]+', common, re.M).group()
        definitions += '\n' + re.search(r'^#define USB_DEVICE_ID_RAZER_MOUSE_DOCK_PRO[^\n]+', (driver / 'razeraccessory_driver.h').read_text(), re.M).group()
        headers = '\n'.join(re.sub(r'^#include[^\n]+', '', (driver / name).read_text(), flags=re.M)
                            for name in ('razeraccessory_dock.h', 'razeraccessory_dock_state.h'))
        source = (driver / 'razeraccessory_dock.c').read_text()
        decoders = []
        for name in ('razer_dock_payload_size', 'razer_dock_decode_slots', 'razer_dock_decode_serial', 'razer_dock_decode_notification', 'razer_dock_decode_nearby'):
            match = re.search(r'^(?:static )?int ' + name + r'\([^\n]*\n\{.*?^\}', source, re.M | re.S)
            self.assertIsNotNone(match, name)
            decoders.append(match.group())
        state = re.sub(r'^#include[^\n]+', '', (driver / 'razeraccessory_dock_state.c').read_text(), flags=re.M)
        unit = '\n'.join([STUBS, definitions, types, headers, *decoders, state, HARNESS])
        with tempfile.TemporaryDirectory(prefix='openrazer-dock-state-') as temporary:
            executable = Path(temporary) / 'dock-state'
            result = subprocess.run([compiler, '-std=gnu11', '-O1', '-g', '-Wall', '-Wextra', '-Werror',
                                     '-fsanitize=address,undefined', '-fno-sanitize-recover=all', '-ftrivial-auto-var-init=pattern', '-pthread',
                                     '-x', 'c', '-', '-o', str(executable)], input=unit, capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            for suite in ('references', 'identity', 'notification', 'drain', 'requeue', 'deferred', 'exhaustion'):
                with self.subTest(suite=suite):
                    result = subprocess.run([str(executable), suite], cwd=temporary, capture_output=True, text=True, timeout=30)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertRegex(result.stdout, r'\d+ fake dock state ' + suite + ' cases passed')
                    print(compiler_name + ': ' + result.stdout.strip())

    def test_state_with_gcc(self):
        self.run_harness('cc')

    def test_state_with_clang(self):
        self.run_harness('clang')
