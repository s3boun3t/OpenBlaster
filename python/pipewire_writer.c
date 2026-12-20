/* SPDX-License-Identifier: GPL-2.0-only
 * Native transport for the Python port. See the lot 1A probe for provenance.
 */
#include <pipewire/pipewire.h>
#include <pipewire/extensions/metadata.h>
#include <spa/param/audio/raw.h>
#include <spa/param/profile.h>
#include <spa/param/props.h>
#include <spa/param/route.h>
#include <spa/pod/builder.h>
#include <spa/utils/json.h>
#include <errno.h>
#include <limits.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>

struct object {
    struct pw_proxy *proxy;
    struct spa_hook hook;
    uint64_t serial;
    uint32_t id, permissions;
    bool permissions_seen, writable;
    bool removed;
};

struct watched_link {
    uint32_t id;
    struct pw_link *proxy;
    struct spa_hook hook;
    struct watched_link *next;
};

struct metadata_duplicate {
    uint32_t id;
    struct metadata_duplicate *next;
};

enum operation {
    ROUTE, PROFILE, ROUTE_VOLUME, ROUTE_MUTE, NODE_SOFT_MUTE, OPTICAL_GAIN, SET_DEFAULT, OPTICAL_MUTE,
    AE9_ROUTE, AE9_PROFILE, AE9_SOURCE,
};

enum route_parameter {
    ROUTE_PARAM = 1 << 0, PROFILE_PARAM = 1 << 1,
    ENUM_ROUTE_PARAM = 1 << 2, ENUM_PROFILE_PARAM = 1 << 3,
    ROUTE_PARAMS = ROUTE_PARAM | PROFILE_PARAM | ENUM_ROUTE_PARAM | ENUM_PROFILE_PARAM,
};

static unsigned route_parameter_bit(uint32_t id)
{
    switch (id) {
    case SPA_PARAM_Route: return ROUTE_PARAM;
    case SPA_PARAM_Profile: return PROFILE_PARAM;
    case SPA_PARAM_EnumRoute: return ENUM_ROUTE_PARAM;
    case SPA_PARAM_EnumProfile: return ENUM_PROFILE_PARAM;
    default: return 0;
    }
}

struct writer {
    struct pw_thread_loop *loop;
    struct pw_context *context;
    struct pw_core *core;
    struct pw_registry *registry;
    struct spa_hook core_hook;
    struct object node, device;
    struct object clock, default_metadata;
    struct spa_hook clock_registry_hook, clock_hook, default_metadata_hook;
    struct metadata_duplicate *metadata_duplicates;
    char default_sink[1024], default_source[1024], node_name[1024];
    uint64_t clock_revision;
    int clock_values[2];
    uint32_t clock_default_permissions, clock_subject_permissions;
    bool clock_watched, clock_seen, default_seen, clock_ambiguous, default_ambiguous;
    bool metadata_initialized, metadata_changed, clock_listening, default_listening;
    bool clock_route_watch, links_listening, capture_links;
    struct pw_registry *mixer_registry;
    struct watched_link *links;
    struct spa_hook node_hook, device_hook, registry_hook, permissions_hook;
    uint64_t revision;
    uint32_t default_permissions;
    unsigned route_readable, route_seen;
    int route_operation;
    bool route_watch, profile_writable;
    bool watch_node, watch_device, on_route, watch_permissions, permissions_seen, watch_failed;
    bool started, disconnected;
    int done, server_error;
};

static void mixer_node_info(void *data, const struct pw_node_info *info)
{
    struct writer *w = data;
    bool renamed = false;
    if (info->change_mask & PW_NODE_CHANGE_MASK_PROPS) {
        const char *name = info->props ? spa_dict_lookup(info->props, PW_KEY_NODE_NAME) : NULL;
        if (!name || strlen(name) >= sizeof(w->node_name))
            name = "";
        renamed = strcmp(w->node_name, name) != 0;
        if (renamed)
            strcpy(w->node_name, name);
    }
    if (info->change_mask & PW_NODE_CHANGE_MASK_PARAMS) {
        w->node.writable = false;
        for (uint32_t i = 0; i < info->n_params; i++)
            if (info->params[i].id == SPA_PARAM_Props)
                w->node.writable = (info->params[i].flags & SPA_PARAM_INFO_WRITE) != 0;
    }
    if (w->route_watch ? (info->change_mask & PW_NODE_CHANGE_MASK_PROPS) != 0
                       : !w->clock_route_watch || renamed)
        w->revision++;
}

static void mixer_device_info(void *data, const struct pw_device_info *info)
{
    struct writer *w = data;
    if (info->change_mask & PW_DEVICE_CHANGE_MASK_PARAMS) {
        w->device.writable = false;
        w->profile_writable = false;
        w->route_readable = 0;
        for (uint32_t i = 0; i < info->n_params; i++) {
            const struct spa_param_info *param = &info->params[i];
            if (param->flags & SPA_PARAM_INFO_READ)
                w->route_readable |= route_parameter_bit(param->id);
            if (param->id == SPA_PARAM_Route)
                w->device.writable = (param->flags & SPA_PARAM_INFO_WRITE) != 0;
            if (param->id == SPA_PARAM_Profile)
                w->profile_writable = (param->flags & SPA_PARAM_INFO_WRITE) != 0;
        }
    }
    if (!w->clock_route_watch || (info->change_mask & (PW_DEVICE_CHANGE_MASK_PARAMS | PW_DEVICE_CHANGE_MASK_PROPS)))
        w->revision++;
    pw_thread_loop_signal(w->loop, false);
}

static void mixer_param(void *data, int seq, uint32_t id, uint32_t index,
                        uint32_t next, const struct spa_pod *param)
{
    struct writer *w = data;
    (void)seq; (void)id; (void)index; (void)next; (void)param;
    w->revision++;
}

static void route_device_param(void *data, int seq, uint32_t id, uint32_t index,
                               uint32_t next, const struct spa_pod *param)
{
    struct writer *w = data;
    if (w->route_watch && param)
        w->route_seen |= route_parameter_bit(id);
    mixer_param(data, seq, id, index, next, param);
    pw_thread_loop_signal(w->loop, false);
}

static const struct pw_node_events mixer_node_events = {
    PW_VERSION_NODE_EVENTS, .info = mixer_node_info, .param = mixer_param,
};

static const struct pw_device_events mixer_device_events = {
    PW_VERSION_DEVICE_EVENTS, .info = mixer_device_info, .param = route_device_param,
};

static void mixer_permissions(void *data, uint32_t index, uint32_t count,
                              const struct pw_permission *permissions)
{
    struct writer *w = data;
    (void)index;
    for (uint32_t i = 0; i < count; i++) {
        const struct pw_permission *entry = &permissions[i];
        if (entry->permissions == PW_PERM_INVALID)
            continue;
        if (entry->id == PW_ID_ANY) {
            w->default_permissions = entry->permissions;
            w->permissions_seen = true;
        } else if (w->default_metadata.proxy && entry->id == w->default_metadata.id) {
            w->default_metadata.permissions = entry->permissions;
            w->default_metadata.permissions_seen = true;
        } else if (entry->id == w->node.id) {
            w->node.permissions = entry->permissions;
            w->node.permissions_seen = true;
        } else if (w->device.proxy && entry->id == w->device.id) {
            w->device.permissions = entry->permissions;
            w->device.permissions_seen = true;
        }
    }
}

static const struct pw_client_events mixer_client_events = {
    PW_VERSION_CLIENT_EVENTS, .permissions = mixer_permissions,
};

static void mixer_link_info(void *data, const struct pw_link_info *info)
{
    struct writer *w = data;
    (void)info;
    w->revision++;
}

static const struct pw_link_events mixer_link_events = {
    PW_VERSION_LINK_EVENTS, .info = mixer_link_info,
};

static void drop_link(struct watched_link *link)
{
    if (link->proxy) {
        spa_hook_remove(&link->hook);
        pw_proxy_destroy((struct pw_proxy *)link->proxy);
    }
    free(link);
}

static void mixer_global(void *data, uint32_t id, uint32_t permissions, const char *type,
                         uint32_t version, const struct spa_dict *props)
{
    struct writer *w = data;
    (void)permissions; (void)version;
    if (strcmp(type, PW_TYPE_INTERFACE_Link) != 0 || !props)
        return;
    /* A bound playback route watches the sink's incoming links. A bound
     * application stream watches its outgoing links. */
    const char *node = spa_dict_lookup(props, (w->on_route || w->capture_links) ? PW_KEY_LINK_INPUT_NODE : PW_KEY_LINK_OUTPUT_NODE);
    if (!node || strtoul(node, NULL, 10) != w->node.id)
        return;
    struct watched_link *link = calloc(1, sizeof(*link));
    if (!link) {
        w->watch_failed = true;
        return;
    }
    link->id = id;
    link->next = w->links;
    w->links = link;
    link->proxy = pw_registry_bind(w->mixer_registry, id, PW_TYPE_INTERFACE_Link, PW_VERSION_LINK, 0);
    if (link->proxy && pw_link_add_listener(link->proxy, &link->hook, &mixer_link_events, w) < 0) {
        pw_proxy_destroy((struct pw_proxy *)link->proxy);
        link->proxy = NULL;
    }
    if (!link->proxy)
        w->watch_failed = true;
    w->revision++;
}

static void mixer_global_remove(void *data, uint32_t id)
{
    struct writer *w = data;
    for (struct watched_link **entry = &w->links; *entry; entry = &(*entry)->next) {
        if ((*entry)->id == id) {
            struct watched_link *link = *entry;
            *entry = link->next;
            drop_link(link);
            w->revision++;
            return;
        }
    }
}

static const struct pw_registry_events mixer_registry_events = {
    PW_VERSION_REGISTRY_EVENTS, .global = mixer_global, .global_remove = mixer_global_remove,
};

static void clear_mixer_watch(struct writer *w)
{
    if (w->watch_node)
        spa_hook_remove(&w->node_hook);
    if (w->watch_device)
        spa_hook_remove(&w->device_hook);
    if (w->watch_permissions)
        spa_hook_remove(&w->permissions_hook);
    if (w->mixer_registry) {
        if (w->links_listening)
            spa_hook_remove(&w->registry_hook);
        pw_proxy_destroy((struct pw_proxy *)w->mixer_registry);
        w->mixer_registry = NULL;
    }
    w->links_listening = false;
    while (w->links) {
        struct watched_link *link = w->links;
        w->links = link->next;
        drop_link(link);
    }
    w->watch_node = w->watch_device = w->watch_permissions = w->on_route = w->watch_failed = false;
    w->clock_route_watch = false;
    w->route_watch = w->profile_writable = false;
    w->route_readable = w->route_seen = 0;
    w->node_name[0] = '\0';
}

static void done(void *data, uint32_t id, int seq)
{
    struct writer *w = data;
    if (id == PW_ID_CORE)
        w->done = seq;
    pw_thread_loop_signal(w->loop, false);
}

static void error(void *data, uint32_t id, int seq, int err, const char *message)
{
    struct writer *w = data;
    (void)seq;
    (void)message;
    w->server_error = err;
    if (id == PW_ID_CORE && err == -EPIPE)
        w->disconnected = true;
    pw_thread_loop_signal(w->loop, false);
}

static const struct pw_core_events core_events = {
    PW_VERSION_CORE_EVENTS, .done = done, .error = error,
};

static void bound_props(void *data, uint32_t id, const struct spa_dict *props)
{
    struct object *object = data;
    const char *serial = props ? spa_dict_lookup(props, PW_KEY_OBJECT_SERIAL) : NULL;
    (void)id;
    if (serial != NULL)
        object->serial = strtoull(serial, NULL, 10);
}

static void removed(void *data)
{
    ((struct object *)data)->removed = true;
}

static const struct pw_proxy_events object_events = {
    PW_VERSION_PROXY_EVENTS, .bound_props = bound_props, .removed = removed,
};

/* Caller holds the loop lock. The wait releases it for the receiver. */
static int barrier(struct writer *w)
{
    if (w->disconnected)
        return -EPIPE;
    int seq = pw_core_sync(w->core, PW_ID_CORE, 0);
    if (seq < 0)
        return seq;
    struct timespec deadline;
    pw_thread_loop_get_time(w->loop, &deadline, 800000000);
    while (!w->disconnected && w->done != seq) {
        int result = pw_thread_loop_timed_wait_full(w->loop, &deadline);
        if (result < 0)
            return result;
    }
    return w->disconnected ? -EPIPE : 0;
}

static void drop(struct object *object)
{
    if (object->proxy != NULL) {
        spa_hook_remove(&object->hook);
        pw_proxy_destroy(object->proxy);
        *object = (struct object){0};
    }
}

static const char *const clock_keys[] = { "clock.force-rate", "clock.force-quantum" };

static int clock_property(void *data, uint32_t subject, const char *key,
                          const char *type, const char *value)
{
    struct writer *w = data;
    if (subject != PW_ID_CORE)
        return 0;
    if (key == NULL) {
        w->clock_values[0] = w->clock_values[1] = -1;
    } else {
        for (size_t i = 0; i < SPA_N_ELEMENTS(clock_keys); i++) {
            if (strcmp(key, clock_keys[i]) != 0)
                continue;
            char *end = NULL;
            long number = value ? strtol(value, &end, 10) : -1;
            w->clock_values[i] = value && end != value && *end == '\0'
                && (!type || *type == '\0') && number >= 0 && number <= INT_MAX ? number : -1;
        }
        if (strncmp(key, "clock.", 6) != 0)
            return 0;
    }
    w->clock_revision++;
    return 0;
}

static const struct pw_metadata_events clock_events = {
    PW_VERSION_METADATA_EVENTS, .property = clock_property,
};

static int default_property(void *data, uint32_t subject, const char *key,
                            const char *type, const char *value)
{
    struct writer *w = data;
    if (subject == PW_ID_CORE && key && !strcmp(key, "default.configured.audio.sink")
            && w->route_watch)
        w->revision++;
    if (subject == PW_ID_CORE && key && w->route_watch &&
            (w->route_operation == AE9_ROUTE || w->route_operation == AE9_PROFILE ||
             w->route_operation == AE9_SOURCE) &&
            (!strcmp(key, "default.audio.source") || !strcmp(key, "default.configured.audio.source")))
        w->revision++;
    bool source = key && !strcmp(key, "default.audio.source");
    if (subject != PW_ID_CORE || (key && !source && strcmp(key, "default.audio.sink") != 0))
        return 0;
    if (!source && (w->clock_route_watch || w->route_watch))
        w->revision++;
    if (!key)
        w->default_source[0] = 0;
    char *current = source ? w->default_source : w->default_sink;
    current[0] = '\0';
    /* SPA decodes escaped NUL into C strings, where it could truncate a key or name. */
    if (key && type && strcmp(type, "Spa:String:JSON") == 0 && value && !strstr(value, "\\u0000")) {
        struct spa_json iter;
        int length;
        const char *token;
        bool seen = false;
        char field[16], name[sizeof(w->default_sink)];
        if (spa_json_begin_object(&iter, value, strlen(value)) > 0) {
            while ((length = spa_json_object_next(&iter, field, sizeof(field), &token)) > 0) {
                if (strcmp(field, "name") != 0)
                    continue;
                if (seen || !spa_json_is_string(token, length)
                        || spa_json_parse_stringn(token, length, name, sizeof(name)) < 0)
                    return 0;
                seen = true;
            }
            if (seen && length == 0)
                strcpy(current, name);
        }
    }
    return 0;
}

static const struct pw_metadata_events default_metadata_events = {
    PW_VERSION_METADATA_EVENTS, .property = default_property,
};

static void clock_global(void *data, uint32_t id, uint32_t permissions, const char *type,
                         uint32_t version, const struct spa_dict *props)
{
    struct writer *w = data;
    (void)version;
    const char *name = props ? spa_dict_lookup(props, PW_KEY_METADATA_NAME) : NULL;
    if (strcmp(type, PW_TYPE_INTERFACE_Metadata) != 0 || !name)
        return;
    bool is_default = strcmp(name, "default") == 0;
    if (!is_default && strcmp(name, "settings") != 0)
        return;
    if (w->metadata_initialized)
        w->metadata_changed = true;
    bool *seen = is_default ? &w->default_seen : &w->clock_seen;
    if (*seen) {
        *(is_default ? &w->default_ambiguous : &w->clock_ambiguous) = true;
        struct metadata_duplicate *duplicate = malloc(sizeof(*duplicate));
        if (duplicate) {
            *duplicate = (struct metadata_duplicate){id, w->metadata_duplicates};
            w->metadata_duplicates = duplicate;
        }
        return;
    }
    *seen = true;
    struct object *object = is_default ? &w->default_metadata : &w->clock;
    object->id = id;
    object->permissions = permissions;
    object->proxy = pw_registry_bind(w->registry, id, type, PW_VERSION_METADATA, 0);
    if (!object->proxy)
        return;
    pw_proxy_add_listener(object->proxy, &object->hook, &object_events, object);
    struct spa_hook *hook = is_default ? &w->default_metadata_hook : &w->clock_hook;
    const struct pw_metadata_events *events = is_default ? &default_metadata_events : &clock_events;
    *(is_default ? &w->default_listening : &w->clock_listening) =
        pw_metadata_add_listener((struct pw_metadata *)object->proxy, hook, events, w) >= 0;
}

static void clock_global_remove(void *data, uint32_t id)
{
    struct writer *w = data;
    if (w->clock_seen && id == w->clock.id)
        w->clock.removed = true;
    if (w->default_seen && id == w->default_metadata.id)
        w->default_metadata.removed = true;
    if (w->clock.removed || w->default_metadata.removed)
        w->metadata_changed = true;
    for (struct metadata_duplicate *entry = w->metadata_duplicates; entry; entry = entry->next) {
        if (entry->id == id) {
            w->metadata_changed = true;
            break;
        }
    }
}

static const struct pw_registry_events clock_registry_events = {
    PW_VERSION_REGISTRY_EVENTS, .global = clock_global, .global_remove = clock_global_remove,
};

static bool clock_ready(struct writer *w)
{
    return !w->disconnected && !w->metadata_changed && w->clock_listening
        && w->clock.proxy && w->clock.serial && !w->clock.removed
        && !w->clock_ambiguous && w->clock_values[0] >= 0 && w->clock_values[1] >= 0;
}

static bool clock_default_matches(struct writer *w)
{
    return !w->metadata_changed && w->default_listening && w->default_metadata.serial
        && !w->default_metadata.removed && !w->default_ambiguous
        && w->node_name[0] && strcmp(w->node_name, w->default_sink) == 0;
}

int ob_pw_read_clock(struct writer *w, uint64_t *revision, int *rate, int *quantum)
{
    pw_thread_loop_lock(w->loop);
    int status = barrier(w);
    if (status == 0 && clock_ready(w)) {
        *revision = w->clock_revision;
        *rate = w->clock_values[0];
        *quantum = w->clock_values[1];
    } else if (status == 0) {
        status = -ESTALE;
    }
    pw_thread_loop_unlock(w->loop);
    return status;
}

static void clock_permissions(void *data, uint32_t index, uint32_t count,
                              const struct pw_permission *permissions)
{
    struct writer *w = data;
    (void)index;
    for (uint32_t i = 0; i < count; i++) {
        const struct pw_permission *entry = &permissions[i];
        if (entry->permissions == PW_PERM_INVALID)
            continue;
        if (entry->id == PW_ID_ANY)
            w->clock_default_permissions = entry->permissions;
        else if (entry->id == PW_ID_CORE)
            w->clock_subject_permissions = entry->permissions;
        else if (entry->id == w->clock.id) {
            w->clock.permissions = entry->permissions;
            w->clock.permissions_seen = true;
        }
    }
}

static const struct pw_client_events clock_client_events = {
    PW_VERSION_CLIENT_EVENTS, .permissions = clock_permissions,
};

/* Caller holds the loop lock across preparation and emission. */
int ob_pw_prepare_clock(struct writer *w)
{
    if (!clock_ready(w))
        return -ESTALE;
    struct pw_client *client = pw_core_get_client(w->core);
    struct spa_hook hook = {0};
    w->server_error = 0;
    w->clock.permissions_seen = false;
    w->clock_default_permissions = w->clock_subject_permissions = PW_PERM_INVALID;
    int status = pw_client_add_listener(client, &hook, &clock_client_events, w);
    if (status < 0)
        return status;
    status = pw_client_get_permissions(client, 0, UINT32_MAX);
    if (status >= 0)
        status = barrier(w);
    spa_hook_remove(&hook);
    if (status < 0 || w->server_error < 0)
        return status < 0 ? status : w->server_error;
    if (!w->clock.permissions_seen)
        w->clock.permissions = w->clock_default_permissions;
    uint32_t subject = w->clock_subject_permissions == PW_PERM_INVALID
        ? w->clock_default_permissions : w->clock_subject_permissions;
    if (w->clock.permissions == PW_PERM_INVALID || subject == PW_PERM_INVALID
            || (w->clock.permissions & PW_PERM_RWX) != PW_PERM_RWX
            || !PW_PERM_IS_M(subject) || !clock_ready(w))
        return -EACCES;
    return 0;
}

/* Caller holds the loop lock. PipeWire checks the live permissions again. */
int ob_pw_enqueue_clock(struct writer *w, uint64_t revision, uint64_t route_revision, int key, int value)
{
    if (key < 0 || key >= (int)SPA_N_ELEMENTS(clock_keys) || value < 0)
        return -EINVAL;
    if (!clock_ready(w) || w->clock_revision != revision)
        return -ESTALE;
    if (!w->node.proxy || w->node.removed || !w->device.proxy || w->device.removed
            || !w->clock_route_watch || w->revision != route_revision
            || !clock_default_matches(w))
        return -EAGAIN;
    char text[24];
    snprintf(text, sizeof(text), "%d", value);
    return pw_metadata_set_property((struct pw_metadata *)w->clock.proxy, PW_ID_CORE,
                                    clock_keys[key], NULL, text);
}

void ob_pw_close(struct writer *w)
{
    if (w->started)
        pw_thread_loop_stop(w->loop);
    clear_mixer_watch(w);
    drop(&w->device);
    drop(&w->node);
    if (w->clock_watched)
        spa_hook_remove(&w->clock_registry_hook);
    if (w->clock_listening)
        spa_hook_remove(&w->clock_hook);
    drop(&w->clock);
    if (w->default_listening)
        spa_hook_remove(&w->default_metadata_hook);
    drop(&w->default_metadata);
    while (w->metadata_duplicates) {
        struct metadata_duplicate *entry = w->metadata_duplicates;
        w->metadata_duplicates = entry->next;
        free(entry);
    }
    if (w->registry)
        pw_proxy_destroy((struct pw_proxy *)w->registry);
    if (w->core != NULL)
        pw_core_disconnect(w->core);
    if (w->context != NULL)
        pw_context_destroy(w->context);
    if (w->loop != NULL)
        pw_thread_loop_destroy(w->loop);
    free(w);
}

/* Ownership of fd passes to the native client, even on failure. */
struct writer *ob_pw_open(int fd)
{
    pw_init(NULL, NULL);
    struct writer *w = calloc(1, sizeof(*w));
    if (w == NULL) {
        close(fd);
        return NULL;
    }
    w->loop = pw_thread_loop_new("open-blaster-writer", NULL);
    if (w->loop != NULL)
        w->context = pw_context_new(pw_thread_loop_get_loop(w->loop), NULL, 0);
    if (w->context == NULL || pw_thread_loop_start(w->loop) < 0) {
        close(fd);
        ob_pw_close(w);
        return NULL;
    }
    w->started = true;
    pw_thread_loop_lock(w->loop);
    w->core = pw_context_connect_fd(w->context, fd, NULL, 0);
    int status = -EPIPE;
    if (w->core != NULL) {
        status = pw_core_add_listener(w->core, &w->core_hook, &core_events, w);
        if (status >= 0) {
            w->registry = pw_core_get_registry(w->core, PW_VERSION_REGISTRY, 0);
            status = w->registry ? pw_registry_add_listener(
                w->registry, &w->clock_registry_hook, &clock_registry_events, w) : -EIO;
        }
        if (status >= 0) {
            w->clock_watched = true;
            w->clock_values[0] = w->clock_values[1] = -1;
            status = barrier(w);
            /* Registry callbacks bind Metadata proxies while this first sync is in flight. */
            if (status == 0)
                status = barrier(w);
            w->metadata_initialized = true;
        }
    }
    pw_thread_loop_unlock(w->loop);
    if (status < 0) {
        ob_pw_close(w);
        return NULL;
    }
    return w;
}

int ob_pw_check(struct writer *w)
{
    pw_thread_loop_lock(w->loop);
    int status = barrier(w);
    if (status == 0 && w->metadata_changed)
        status = -ESTALE;
    pw_thread_loop_unlock(w->loop);
    return status;
}

static int bind_object(struct writer *w, struct object *object, uint32_t id, bool device)
{
    object->id = id;
    object->proxy = pw_registry_bind(w->registry, id,
                                    device ? PW_TYPE_INTERFACE_Device : PW_TYPE_INTERFACE_Node,
                                    device ? PW_VERSION_DEVICE : PW_VERSION_NODE, 0);
    if (object->proxy == NULL)
        return -ESTALE;
    pw_proxy_add_listener(object->proxy, &object->hook, &object_events, object);
    /* Initial param flags arrive with the bind acknowledgement. */
    int status = device
        ? pw_device_add_listener((struct pw_device *)object->proxy, &w->device_hook, &mixer_device_events, w)
        : pw_node_add_listener((struct pw_node *)object->proxy, &w->node_hook, &mixer_node_events, w);
    *(device ? &w->watch_device : &w->watch_node) = status >= 0;
    return status;
}

void ob_pw_unbind(struct writer *w)
{
    pw_thread_loop_lock(w->loop);
    clear_mixer_watch(w);
    drop(&w->device);
    drop(&w->node);
    pw_thread_loop_unlock(w->loop);
}

int ob_pw_bind(struct writer *w, uint32_t node_id, uint64_t node_serial,
               uint32_t device_id, uint64_t device_serial)
{
    pw_thread_loop_lock(w->loop);
    int status = -ESTALE;
    if (!w->disconnected && !w->metadata_changed && w->node.proxy == NULL && w->device.proxy == NULL) {
        w->server_error = 0;
        status = bind_object(w, &w->node, node_id, false);
        if (status >= 0 && device_serial != 0)
            status = bind_object(w, &w->device, device_id, true);
        if (status >= 0)
            status = barrier(w);
        if (status == 0 && (w->server_error < 0 || w->node.removed ||
                           w->node.serial != node_serial || node_serial == 0 ||
                           w->device.removed || w->device.serial != device_serial))
            status = -ESTALE;
    }
    pw_thread_loop_unlock(w->loop);
    return status;
}

static struct spa_pod *mixer_props(struct spa_pod_builder *b, const float *gains,
                                  uint32_t count, bool mute)
{
    struct spa_pod_frame props;
    spa_pod_builder_push_object(b, &props, SPA_TYPE_OBJECT_Props, SPA_PARAM_Props);
    if (count)
        spa_pod_builder_add(b, SPA_PROP_channelVolumes,
                           SPA_POD_Array(sizeof(float), SPA_TYPE_Float, count, gains), 0);
    else
        spa_pod_builder_add(b, SPA_PROP_mute, SPA_POD_Bool(mute), 0);
    return spa_pod_builder_pop(b, &props);
}

static void push_route(struct spa_pod_builder *b, struct spa_pod_frame *route,
                       int32_t index, int32_t device)
{
    spa_pod_builder_push_object(b, route, SPA_TYPE_OBJECT_ParamRoute, SPA_PARAM_Route);
    spa_pod_builder_add(b, SPA_PARAM_ROUTE_index, SPA_POD_Int(index),
                       SPA_PARAM_ROUTE_device, SPA_POD_Int(device),
                       SPA_PARAM_ROUTE_save, SPA_POD_Bool(true), 0);
}

static struct spa_pod *route_param(struct spa_pod_builder *b, enum operation operation,
                                  int32_t index, int32_t device, float left, float right)
{
    struct spa_pod_frame route;
    push_route(b, &route, index, device);
    if (operation != ROUTE) {
        float gains[] = { left, right };
        spa_pod_builder_prop(b, SPA_PARAM_ROUTE_props, 0);
        mixer_props(b, gains, operation == ROUTE_VOLUME ? 2 : 0, left != 0);
    }
    return spa_pod_builder_pop(b, &route);
}

void ob_pw_lock(struct writer *w)
{
    pw_thread_loop_lock(w->loop);
}

void ob_pw_unlock(struct writer *w)
{
    pw_thread_loop_unlock(w->loop);
}

/* Caller holds the loop lock before testing write admission. */
int ob_pw_enqueue_route(struct writer *w, uint64_t revision, int operation, int32_t index,
                        int32_t device, float left, float right)
{
    const bool ae9 = operation == AE9_ROUTE || operation == AE9_PROFILE;
    if (operation < ROUTE || (!ae9 && operation > NODE_SOFT_MUTE)
            || (ae9 && (index < 0 || device < 0 || left != 0 || right != 0)))
        return -EINVAL;
    const bool soft = operation == NODE_SOFT_MUTE;
    struct object *destination = soft ? &w->node : &w->device;
    uint32_t permission = destination->permissions_seen ? destination->permissions : w->default_permissions;
    if (!w->route_watch || operation != w->route_operation || w->revision != revision || w->watch_failed
            || !w->node.proxy || !w->device.proxy || (!ae9 && !clock_default_matches(w)))
        return -ESTALE;
    if (ae9)
        operation = operation == AE9_ROUTE ? ROUTE : PROFILE;
    if (w->route_seen != ROUTE_PARAMS || w->route_readable != ROUTE_PARAMS
            || !(operation == PROFILE ? w->profile_writable : destination->writable))
        return -ENOTSUP;
    if ((!destination->permissions_seen && !w->permissions_seen)
            || !PW_PERM_IS_W(permission) || !PW_PERM_IS_X(permission))
        return -EACCES;
    int status = -ESTALE;
    if (!(w->disconnected || w->metadata_changed || w->node.removed || w->device.removed) &&
        w->node.serial != 0 && w->device.serial != 0) {
        uint8_t bytes[256];
        struct spa_pod_builder b = SPA_POD_BUILDER_INIT(bytes, sizeof(bytes));
        struct spa_pod *param;
        w->server_error = 0;
        if (soft) {
            if ((left != 0 && left != 1) || right != 0)
                return -EINVAL;
            param = spa_pod_builder_add_object(&b, SPA_TYPE_OBJECT_Props, SPA_PARAM_Props,
                                               SPA_PROP_softMute, SPA_POD_Bool(left != 0));
            return param ? pw_node_set_param((struct pw_node *)w->node.proxy, SPA_PARAM_Props, 0, param)
                         : -ENOSPC;
        }
        uint32_t id;
        if (operation == PROFILE) {
            id = SPA_PARAM_Profile;
            param = spa_pod_builder_add_object(&b, SPA_TYPE_OBJECT_ParamProfile, id,
                      SPA_PARAM_PROFILE_index, SPA_POD_Int(index),
                      SPA_PARAM_PROFILE_save, SPA_POD_Bool(true));
        } else {
            id = SPA_PARAM_Route;
            param = route_param(&b, operation, index, device, left, right);
        }
        if (param != NULL)
            status = pw_device_set_param((struct pw_device *)w->device.proxy, id, 0, param);
    }
    return status;
}

/* The destination node is serial-bound. Only WirePlumber updates the effective default. */
int ob_pw_enqueue_optical(struct writer *w, uint64_t revision, int operation, const char *expected,
                          const char *destination, float left, float right)
{
    if (!w->route_watch || operation != w->route_operation || w->revision != revision || w->watch_failed
            || w->disconnected || w->metadata_changed || !w->node.proxy || w->node.removed
            || !w->device.proxy || w->device.removed || !w->default_listening || w->default_ambiguous
            || w->default_metadata.removed || !w->default_metadata.serial
            || !expected || strcmp(expected, operation == AE9_SOURCE ? w->default_source : w->default_sink) || !destination || !*destination
            || strcmp(destination, w->node_name) || w->route_seen != ROUTE_PARAMS
            || w->route_readable != ROUTE_PARAMS)
        return -ESTALE;
    struct object *target = (operation == SET_DEFAULT || operation == AE9_SOURCE) ? &w->default_metadata : &w->node;
    uint32_t perm = target->permissions_seen ? target->permissions : w->default_permissions;
    if ((!target->permissions_seen && !w->permissions_seen) || !PW_PERM_IS_W(perm) || !PW_PERM_IS_X(perm))
        return -EACCES;
    if (operation == SET_DEFAULT || operation == AE9_SOURCE) {
        char json[2048] = "{\"name\":";
        int n = spa_json_encode_string(json + 8, sizeof(json) - 10, destination);
        if (!*expected || n < 0 || n >= (int)sizeof(json) - 10)
            return -EINVAL;
        strcpy(json + 8 + n, "}");
        return pw_metadata_set_property((struct pw_metadata *)target->proxy, PW_ID_CORE,
                                        operation == AE9_SOURCE ? "default.configured.audio.source" :
                                        "default.configured.audio.sink", "Spa:String:JSON", json);
    }
    if (!target->writable)
        return -ENOTSUP;
    uint8_t bytes[256];
    struct spa_pod_builder b = SPA_POD_BUILDER_INIT(bytes, sizeof(bytes));
    if (operation == OPTICAL_MUTE) {
        if ((left != 0 && left != 1) || right != 0)
            return -EINVAL;
        const struct spa_pod *param = spa_pod_builder_add_object(&b, SPA_TYPE_OBJECT_Props, SPA_PARAM_Props,
            SPA_PROP_mute, SPA_POD_Bool(left != 0),
            SPA_PROP_softMute, SPA_POD_Bool(left != 0));
        return param ? pw_node_set_param((struct pw_node *)target->proxy, SPA_PARAM_Props, 0, param) : -ENOSPC;
    }
    if (operation != OPTICAL_GAIN || !isfinite(left) || !isfinite(right)
            || left < 0 || right < 0 || left > 1 || right > 1)
        return -EINVAL;
    float gains[] = { left, right };
    struct spa_pod *param = spa_pod_builder_add_object(&b, SPA_TYPE_OBJECT_Props, SPA_PARAM_Props,
        SPA_PROP_channelVolumes, SPA_POD_Array(sizeof(float), SPA_TYPE_Float, 2, gains),
        SPA_PROP_softVolumes, SPA_POD_Array(sizeof(float), SPA_TYPE_Float, 2, gains));
    return param ? pw_node_set_param((struct pw_node *)target->proxy, SPA_PARAM_Props, 0, param) : -ENOSPC;
}

static int watch(struct writer *w, int on_route, int watch_links, int route_operation, uint64_t *revision)
{
    int status = -ESTALE;
    pw_thread_loop_lock(w->loop);
    if (w->disconnected || !w->node.proxy || w->watch_permissions || (on_route && !w->device.proxy))
        goto out;
    w->on_route = on_route;
    w->capture_links = watch_links == 2;
    w->route_watch = route_operation >= 0;
    w->route_operation = route_operation;
    if (!w->route_watch || (route_operation >= NODE_SOFT_MUTE && route_operation <= OPTICAL_MUTE)) {
        struct pw_node *node = (struct pw_node *)w->node.proxy;
        uint32_t props[] = { SPA_PARAM_Props, SPA_PARAM_Format };
        uint32_t count = route_operation == OPTICAL_GAIN || route_operation == OPTICAL_MUTE
            ? SPA_N_ELEMENTS(props) : 1;
        if ((status = pw_node_subscribe_params(node, props, count)) < 0)
            goto out;
    }
    if (w->device.proxy) {
        struct pw_device *device = (struct pw_device *)w->device.proxy;
        uint32_t params[] = { SPA_PARAM_Profile, SPA_PARAM_Route, SPA_PARAM_EnumProfile, SPA_PARAM_EnumRoute };
        uint32_t count = w->route_watch ? SPA_N_ELEMENTS(params) : 2;
        if ((status = pw_device_subscribe_params(device, params, count)) < 0)
            goto out;
    }
    if (watch_links) {
        w->mixer_registry = pw_core_get_registry(w->core, PW_VERSION_REGISTRY, 0);
        if (!w->mixer_registry) {
            status = -EIO;
            goto out;
        }
        status = pw_registry_add_listener(w->mixer_registry, &w->registry_hook, &mixer_registry_events, w);
        if (status < 0)
            goto out;
        w->links_listening = true;
    }
    status = pw_client_add_listener(pw_core_get_client(w->core), &w->permissions_hook, &mixer_client_events, w);
    if (status < 0)
        goto out;
    w->watch_permissions = true;
    status = barrier(w);
    /* Link globals can trigger binds while the first sync is in flight. */
    if (status == 0 && watch_links)
        status = barrier(w);
    if (status == 0 && w->server_error < 0)
        status = w->server_error;
    *revision = w->revision;
out:
    pw_thread_loop_unlock(w->loop);
    return status;
}

int ob_pw_watch_mixer(struct writer *w, int on_route, int watch_links, uint64_t *revision)
{
    return watch(w, on_route, watch_links, -1, revision);
}

int ob_pw_watch_route(struct writer *w, int operation, uint64_t *revision)
{
    if (operation < ROUTE || operation > AE9_SOURCE)
        return -EINVAL;
    /* The AE-7 callers qualify the default ACP route, regardless of attached streams. */
    return watch(w, true, operation == AE9_SOURCE || (operation >= OPTICAL_GAIN && operation <= OPTICAL_MUTE), operation, revision);
}

int ob_pw_wait_route(struct writer *w, uint64_t *revision, int timeout_ms)
{
    if (timeout_ms <= 0 || timeout_ms > 200)
        return -EINVAL;
    pw_thread_loop_lock(w->loop);
    if (w->revision == *revision && !w->disconnected && !w->device.removed) {
        struct timespec deadline;
        pw_thread_loop_get_time(w->loop, &deadline, (int64_t)timeout_ms * 1000000);
        while (w->revision == *revision && !w->disconnected && !w->device.removed) {
            if (pw_thread_loop_timed_wait_full(w->loop, &deadline) < 0)
                break;
        }
    }
    *revision = w->revision;
    int status = w->disconnected || w->device.removed || w->metadata_changed ? -ESTALE : 0;
    pw_thread_loop_unlock(w->loop);
    return status;
}

int ob_pw_watch_clock_route(struct writer *w, uint64_t *revision)
{
    pw_thread_loop_lock(w->loop);
    /* The bound Device info follows ACP parameter generations. Clock
     * changes themselves can produce unrelated Node and Props events. */
    w->clock_route_watch = true;
    int status = barrier(w);
    if (status == 0 && !clock_default_matches(w))
        status = -EAGAIN;
    *revision = w->revision;
    pw_thread_loop_unlock(w->loop);
    return status;
}

/* Caller holds the same loop lock up to marshal. The barrier drains changes
 * already visible to this client, not future writes on other connections. */
int ob_pw_prepare_mixer(struct writer *w)
{
    if (w->disconnected || w->metadata_changed || !w->watch_permissions || w->watch_failed)
        return -ESTALE;
    w->permissions_seen = w->node.permissions_seen = w->device.permissions_seen = false;
    w->default_metadata.permissions_seen = false;
    w->server_error = 0;
    int status = pw_client_get_permissions(pw_core_get_client(w->core), 0, UINT32_MAX);
    if (status >= 0)
        status = barrier(w);
    return status == 0 && w->server_error < 0 ? w->server_error : status;
}

/* Caller holds the loop lock until the local ioctl has been admitted. */
int ob_pw_check_alsa(struct writer *w, uint64_t revision, int require_default)
{
    int status = barrier(w);
    if (status < 0)
        return status;
    if (w->metadata_changed || w->disconnected || w->watch_failed || w->revision != revision
            || !w->node.proxy || w->node.removed || !w->device.proxy || w->device.removed
            || (require_default && !clock_default_matches(w)))
        return -ESTALE;
    return 0;
}

/* Called after ob_pw_check_alsa, still under the same loop lock. A Metadata
 * event received during that barrier need not change the route revision. */
int ob_pw_check_alsa_clock(struct writer *w, uint64_t revision, int rate, int quantum)
{
    if (!clock_ready(w) || w->clock_revision != revision ||
            w->clock_values[0] != rate || w->clock_values[1] != quantum)
        return -ESTALE;
    return 0;
}

int ob_pw_enqueue_mixer(struct writer *w, uint64_t revision, int32_t index, int32_t device,
                        const float *gains, uint32_t count, int mute)
{
    struct object *object = w->on_route ? &w->device : &w->node;
    uint32_t permission = object->permissions_seen ? object->permissions : w->default_permissions;
    if (w->disconnected || w->metadata_changed || w->node.removed || w->device.removed || w->watch_failed
            || w->revision != revision || !object->proxy)
        return -ESTALE;
    if (!object->writable)
        return -ENOTSUP;
    if ((!object->permissions_seen && !w->permissions_seen)
            || !PW_PERM_IS_W(permission) || !PW_PERM_IS_X(permission))
        return -EACCES;
    if (count > SPA_AUDIO_MAX_CHANNELS || (count && !gains))
        return -EINVAL;
    for (uint32_t i = 0; i < count; i++)
        if (!isfinite(gains[i]) || gains[i] < 0 || gains[i] > 10)
            return -EINVAL;
    uint8_t bytes[1024];
    struct spa_pod_builder b = SPA_POD_BUILDER_INIT(bytes, sizeof(bytes));
    if (w->on_route) {
        struct spa_pod_frame route;
        push_route(&b, &route, index, device);
        spa_pod_builder_prop(&b, SPA_PARAM_ROUTE_props, 0);
        mixer_props(&b, gains, count, mute != 0);
        struct spa_pod *pod = spa_pod_builder_pop(&b, &route);
        return pod ? pw_device_set_param((struct pw_device *)object->proxy, SPA_PARAM_Route, 0, pod) : -ENOSPC;
    }
    struct spa_pod *pod = mixer_props(&b, gains, count, mute != 0);
    return pod ? pw_node_set_param((struct pw_node *)object->proxy, SPA_PARAM_Props, 0, pod) : -ENOSPC;
}

/* Return transport separately from any asynchronous error received. */
int ob_pw_finish(struct writer *w, int *server_error)
{
    pw_thread_loop_lock(w->loop);
    int status = barrier(w);
    *server_error = w->server_error;
    pw_thread_loop_unlock(w->loop);
    return status;
}
