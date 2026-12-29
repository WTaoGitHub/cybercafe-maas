// Single-GPU Basalt v0.11.0 G48-A test only. See README.md for ABI and pack constraints.
#define _GNU_SOURCE
#include <cupti_callbacks.h>
#include <cupti_runtime_cbid.h>
#include <generated_cuda_runtime_api_meta.h>

#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#define N 10240
#define START 155189248LL
#define BLOB 1769488LL
#define PACK_SIZE 34384266513LL

static int fdlog = -1;
static int prev[N], seen[N], hi, serial, old_count;
static void *target;
static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
static atomic_int engine;
static ssize_t (*pfn)(int, void *, size_t, off_t);
static ssize_t (*p64)(int, void *, size_t, off64_t);

static long long now_us(void) {
    struct timespec t;
    clock_gettime(CLOCK_REALTIME, &t);
    return (long long)t.tv_sec * 1000000 + t.tv_nsec / 1000;
}

static void diag(const char *fmt, ...) {
    char buf[480];
    va_list args;
    va_start(args, fmt);
    int n = vsnprintf(buf, sizeof buf, fmt, args);
    va_end(args);
    if (n > 0 && (size_t)n < sizeof buf) {
        ssize_t written = write(fdlog, buf, n);
        (void)written;
    }
}

// Track every residency upload, including swaps. Log only large changes and resizes.
static void CUPTIAPI receive(void *unused, CUpti_CallbackDomain dom, CUpti_CallbackId id,
                             const void *data) {
    const CUpti_CallbackData *q = data;
    if (q->callbackSite != CUPTI_API_ENTER) return;
    const cudaMemcpy_v3020_params *m = q->functionParams;
    if (!m || m->kind != cudaMemcpyHostToDevice || m->count != N * sizeof(int) || !m->src) return;
    pthread_mutex_lock(&mu);
    if (target && m->dst != target) goto done;
    const int *res = m->src;
    int count = 0, end = 0, lo = N, top = -1, removed = 0, added = 0;
    for (int j = 0; j < N; ++j) {
        int v = res[j];
        if (v < -1 || v >= N) goto done;
        if (v >= 0) {
            ++count;
            if (v >= end) end = v + 1;
        }
        if (prev[j] >= 0 && v < 0) {
            if (prev[j] < lo) lo = prev[j];
            if (prev[j] > top) top = prev[j];
            ++removed;
        }
        if (prev[j] < 0 && v >= 0) ++added;
    }
    if (!target && (end < 1600 || end > 5200 || count != end)) goto done;
    target = m->dst;
    ++serial;
    if (serial == 1 || removed >= 100 || added >= 100 ||
        (end != hi && ((count == end && old_count == hi) || abs(end - hi) > 8))) {
        diag("T %lld %d %d %d %d %d %d %d %d %d\n", now_us(), serial, hi, end, old_count,
             count, removed, added, removed ? lo : -1, top);
    }
    for (int j = 0; j < N; ++j) {
        prev[j] = res[j];
        if (res[j] >= 0) seen[j] = res[j];
    }
    hi = end;
    old_count = count;
done:
    pthread_mutex_unlock(&mu);
}

// Wait until Basalt has fixed its host memory budget before loading CUPTI.
static void *subscribe_late(void *unused) {
    char path[256];
    snprintf(path, sizeof path, "%s/subscribe", getenv("G48_DIR"));
    for (int i = 0; access(path, F_OK) != 0; ++i) {
        if (i > 3600) return NULL;
        usleep(100000);
    }
    engine = 1;
    snprintf(path, sizeof path, "%s/libcupti.so.13", getenv("G48_DIR"));
    void *lib = dlopen(path, RTLD_NOW | RTLD_LOCAL);
    int a = -1, b = -1;
    if (lib) {
        __typeof__(&cuptiSubscribe) sub = dlsym(lib, "cuptiSubscribe");
        __typeof__(&cuptiEnableCallback) enable = dlsym(lib, "cuptiEnableCallback");
        CUpti_SubscriberHandle handle;
        if (sub && enable) {
            a = sub(&handle, receive, NULL);
            if (a == 0) b = enable(1, handle, CUPTI_CB_DOMAIN_RUNTIME_API,
                                   CUPTI_RUNTIME_TRACE_CBID_cudaMemcpy_v3020);
        }
    }
    diag("INIT %lld %d %d %d\n", now_us(), getpid(), a, b);
    return NULL;
}

__attribute__((constructor)) static void boot(int argc, char **argv, char **env) {
    pfn = dlsym(RTLD_NEXT, "pread");
    p64 = dlsym(RTLD_NEXT, "pread64");
    if (argc < 2 || strcmp(argv[1], "--serve") != 0 || !getenv("G48_DIR")) return;
    char path[256];
    snprintf(path, sizeof path, "%s/events", getenv("G48_DIR"));
    fdlog = open(path, O_CREAT | O_APPEND | O_CLOEXEC | O_WRONLY, 0600);
    if (fdlog < 0) return;
    memset(prev, 0xff, sizeof prev);
    memset(seen, 0xff, sizeof seen);
    pthread_t t;
    if (!pthread_create(&t, NULL, subscribe_late, NULL)) pthread_detach(t);
}

static ssize_t tracked(int fd, void *buf, size_t n, off64_t off, int big) {
    int save = errno, table = 0, id = -1, high = -1, slot = -1, last = -1;
    long long ts = 0;
    if (engine && n == BLOB && off >= START && off < START + N * BLOB && (off - START) % BLOB == 0) {
        struct stat st;
        if (fstat(fd, &st) == 0 && st.st_size == PACK_SIZE) {
            id = (off - START) / BLOB;
            pthread_mutex_lock(&mu);
            table = serial;
            high = hi;
            slot = prev[id];
            last = seen[id];
            pthread_mutex_unlock(&mu);
            ts = now_us();
        }
    }
    errno = save;
    ssize_t res = big ? p64(fd, buf, n, off) : pfn(fd, buf, n, off);
    if (table) {
        save = errno;
        diag("R %lld %lld %d %d %d %d %d %zd\n", ts, now_us(), table, high, id, slot, last, res);
        errno = save;
    }
    return res;
}

ssize_t pread(int fd, void *p, size_t n, off_t o) { return tracked(fd, p, n, o, 0); }
ssize_t pread64(int fd, void *p, size_t n, off64_t o) { return tracked(fd, p, n, o, 1); }
