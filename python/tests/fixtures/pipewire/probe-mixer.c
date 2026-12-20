/* Disposable PipeWire test client. Only use with the private lot 1A server. */
#include <pipewire/pipewire.h>
#include <spa/monitor/utils.h>
#include <spa/pod/iter.h>
#include <spa/node/command.h>
#include <spa/param/props.h>
#include <spa/param/route.h>
#include <spa/param/profile.h>
#include <spa/pod/builder.h>
#include <spa/pod/parser.h>
#include <assert.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

struct fixture {
    struct pw_proxy *owner;
    struct spa_device device;
    struct spa_hook_list hooks;
    char name[64];
    int32_t profile, route, port;
    bool save,profile_save,profile_serial,route_serial;
    float channels[6];
    uint32_t channel_count;
    bool muted;
};

struct probe {
    struct pw_thread_loop *loop;
    struct pw_core *core;
    struct pw_registry *registry;
    struct spa_hook core_hook, registry_hook, proxy_hook;
    struct pw_proxy *bound;
    struct fixture fixtures[64];
    uint32_t cookie;
    int completed, errors;
    bool disconnected, removed, held;
    uint64_t serial;
    const char *remote_type;
    struct { uint64_t serial; bool device; } global[4096];
};

static void done(void *data, uint32_t id, int seq) {
    struct probe *p=data;
    if (id==PW_ID_CORE) p->completed=seq;
    pw_thread_loop_signal(p->loop, false);
}
static void info(void *data, const struct pw_core_info *value) {
    ((struct probe *)data)->cookie=value->cookie;
}
static void core_error(void *data, uint32_t id, int seq, int res, const char *message) {
    struct probe *p=data;
    fprintf(stderr,"core error id=%u seq=%d res=%d %s\n",id,seq,res,message);
    p->errors++;
    if (id==PW_ID_CORE && res==-EPIPE) p->disconnected=true;
    pw_thread_loop_signal(p->loop,false);
}
static const struct pw_core_events core_events={
    PW_VERSION_CORE_EVENTS,.info=info,.done=done,.error=core_error,
};
static void global(void *data,uint32_t id,uint32_t permissions,const char *type,
                   uint32_t version,const struct spa_dict *props) {
    struct probe *p=data;
    const char *s=props ? spa_dict_lookup(props,PW_KEY_OBJECT_SERIAL) : NULL;
    if (id<SPA_N_ELEMENTS(p->global) && s) {
        p->global[id].serial=strtoull(s,NULL,10);
        p->global[id].device=!strcmp(type,PW_TYPE_INTERFACE_Device);
    }
}
static void global_remove(void *data,uint32_t id) {
    struct probe *p=data;
    if (id<SPA_N_ELEMENTS(p->global)) p->global[id].serial=0;
}
static const struct pw_registry_events registry_events={
    PW_VERSION_REGISTRY_EVENTS,.global=global,.global_remove=global_remove,
};
static void bound_props(void *data,uint32_t id,const struct spa_dict *props) {
    struct probe *p=data;
    const char *s=props ? spa_dict_lookup(props,PW_KEY_OBJECT_SERIAL) : NULL;
    if (s) p->serial=strtoull(s,NULL,10);
    fprintf(stderr,"bound callback id=%u serial=%" PRIu64 "\n",id,p->serial);
}
static void removed(void *data) { ((struct probe *)data)->removed=true; }
static const struct pw_proxy_events proxy_events={
    PW_VERSION_PROXY_EVENTS,.bound_props=bound_props,.removed=removed,
};
static bool sync_core(struct probe *p) {
    if (p->held) { p->held=false; pw_thread_loop_unlock(p->loop); }
    if (p->disconnected) return false;
    int target=pw_core_sync(p->core,PW_ID_CORE,0);
    if (target<0) return false;
    struct timespec deadline;
    pw_thread_loop_get_time(p->loop,&deadline,1500000000);
    while (!p->disconnected && p->completed!=target) {
        if (pw_thread_loop_timed_wait_full(p->loop,&deadline)<0) return false;
    }
    return !p->disconnected;
}
static int dev_listener(void *data,struct spa_hook *hook,const struct spa_device_events *events,void *user) {
    struct fixture *f=data;
    struct spa_hook_list save;
    struct spa_param_info parameters[]={SPA_PARAM_INFO(SPA_PARAM_Route,SPA_PARAM_INFO_READWRITE),
                                         SPA_PARAM_INFO(SPA_PARAM_Profile,SPA_PARAM_INFO_READWRITE),
                                         SPA_PARAM_INFO(SPA_PARAM_EnumRoute,SPA_PARAM_INFO_READ),
                                         SPA_PARAM_INFO(SPA_PARAM_EnumProfile,SPA_PARAM_INFO_READ)};
    struct spa_device_info i=SPA_DEVICE_INFO_INIT();
    i.change_mask=SPA_DEVICE_CHANGE_MASK_PROPS | SPA_DEVICE_CHANGE_MASK_PARAMS;
    i.params=parameters;
    i.n_params=SPA_N_ELEMENTS(parameters);
    const struct spa_dict_item props[]={{PW_KEY_DEVICE_NAME,f->name}};
    const struct spa_dict dict=SPA_DICT_INIT_ARRAY(props);
    i.props=&dict;
    spa_hook_list_isolate(&f->hooks,&save,hook,events,user);
    spa_device_emit_info(&f->hooks,&i);
    spa_hook_list_join(&f->hooks,&save);
    return 0;
}
static int dev_sync(void *data,int seq) {
    struct fixture *f=data;
    spa_device_emit_result(&f->hooks,seq,0,0,NULL);
    return 0;
}
static int dev_enum(void *data,int seq,uint32_t id,uint32_t start,uint32_t max,const struct spa_pod *filter) {
    struct fixture *f=data;
    uint8_t bytes[512];
    struct spa_pod_builder b=SPA_POD_BUILDER_INIT(bytes,sizeof(bytes));
    struct spa_pod *param;
    const int32_t routes[]={0,2,7};
    const int32_t profiles[]={0,6};
    unsigned count=id==SPA_PARAM_EnumRoute?3:id==SPA_PARAM_EnumProfile?2:1;
    for (unsigned iter=start;iter<count && iter-start<max;iter++) {
        spa_pod_builder_init(&b,bytes,sizeof(bytes));
        if (id==SPA_PARAM_Route || id==SPA_PARAM_EnumRoute) {
            int32_t route=id==SPA_PARAM_EnumRoute?routes[iter]:f->route;
            const char *name=route==2?"headphone":route==7?"other":"speaker";
            int32_t devices[]={3};
            struct spa_pod_frame frame;
            spa_pod_builder_push_object(&b, &frame, SPA_TYPE_OBJECT_ParamRoute, id);
            spa_pod_builder_add(&b, SPA_PARAM_ROUTE_index,SPA_POD_Int(route),
                SPA_PARAM_ROUTE_direction,SPA_POD_Id(SPA_DIRECTION_OUTPUT),
                SPA_PARAM_ROUTE_name,SPA_POD_String(name),
                SPA_PARAM_ROUTE_available,SPA_POD_Id(SPA_PARAM_AVAILABILITY_yes),
                SPA_PARAM_ROUTE_device,SPA_POD_Int(f->port),
                SPA_PARAM_ROUTE_devices,SPA_POD_Array(sizeof(int32_t),SPA_TYPE_Int,1,devices),
                SPA_PARAM_ROUTE_profiles,SPA_POD_Array(sizeof(int32_t),SPA_TYPE_Int,2,profiles),
                SPA_PARAM_ROUTE_save,SPA_POD_Bool(f->save), 0);
            spa_pod_builder_prop(&b, SPA_PARAM_ROUTE_props, 0);
            spa_pod_builder_add_object(&b, SPA_TYPE_OBJECT_Props, SPA_PARAM_Props,
                SPA_PROP_channelVolumes, SPA_POD_Array(sizeof(float), SPA_TYPE_Float, f->channel_count, f->channels),
                SPA_PROP_mute, SPA_POD_Bool(f->muted));
            param=spa_pod_builder_pop(&b, &frame);
        } else if (id==SPA_PARAM_Profile || id==SPA_PARAM_EnumProfile) {
            int32_t profile=id==SPA_PARAM_EnumProfile?profiles[iter]:f->profile;
            param=spa_pod_builder_add_object(&b,SPA_TYPE_OBJECT_ParamProfile,id,
                SPA_PARAM_PROFILE_index,SPA_POD_Int(profile),
                SPA_PARAM_PROFILE_name,SPA_POD_String(profile==6?"surround":"stereo"),
                SPA_PARAM_PROFILE_available,SPA_POD_Id(SPA_PARAM_AVAILABILITY_yes),
                SPA_PARAM_PROFILE_save,SPA_POD_Bool(f->profile_save));
        } else return -ENOENT;
        struct spa_result_device_params result={id,iter,iter+1,param};
        spa_device_emit_result(&f->hooks,seq,0,SPA_RESULT_TYPE_DEVICE_PARAMS,&result);
    }
    return 0;
}
static int dev_set(void *data,uint32_t id,uint32_t flags,const struct spa_pod *param) {
    struct fixture *f=data;
    if (id==SPA_PARAM_Route) {
        int32_t route,port=f->port; bool save=false;
        if (spa_pod_parse_object(param,SPA_TYPE_OBJECT_ParamRoute,NULL,
             SPA_PARAM_ROUTE_index,SPA_POD_Int(&route),
             SPA_PARAM_ROUTE_device,SPA_POD_OPT_Int(&port),
             SPA_PARAM_ROUTE_save,SPA_POD_OPT_Bool(&save))<0) return -EINVAL;
        const struct spa_pod_prop *property = spa_pod_find_prop(param, NULL, SPA_PARAM_ROUTE_props);
        if (property) {
            const struct spa_pod *props = &property->value;
            const struct spa_pod_prop *volumes = spa_pod_find_prop(props, NULL, SPA_PROP_channelVolumes);
            const struct spa_pod_prop *mute = spa_pod_find_prop(props, NULL, SPA_PROP_mute);
            if (volumes && spa_pod_is_array(&volumes->value)) {
                uint32_t count;
                const void *values = spa_pod_get_array(&volumes->value, &count);
                if (!values || (count != 2 && count != 6))
                    return -EINVAL;
                memcpy(f->channels, values, count * sizeof(f->channels[0]));
                f->channel_count = count;
            }
            if (mute)
                spa_pod_get_bool(&mute->value, &f->muted);
        }
        f->route=route; f->port=port; f->save=save;
        fprintf(stderr,"fixture %s Route=%d device=%d save=%d\n",f->name,route,port,save);
    } else if (id==SPA_PARAM_Profile) {
        int32_t profile; bool save=false;
        if (spa_pod_parse_object(param,SPA_TYPE_OBJECT_ParamProfile,NULL,
              SPA_PARAM_PROFILE_index,SPA_POD_Int(&profile),
              SPA_PARAM_PROFILE_save,SPA_POD_OPT_Bool(&save))<0) return -EINVAL;
        f->profile=profile; f->profile_save=save;
        fprintf(stderr,"fixture %s Profile=%d\n",f->name,profile);
    } else return -ENOTSUP;
    if (id==SPA_PARAM_Route) f->route_serial=!f->route_serial;
    else f->profile_serial=!f->profile_serial;
    struct spa_param_info parameters[]={
        SPA_PARAM_INFO(SPA_PARAM_Route,SPA_PARAM_INFO_READWRITE|(f->route_serial?SPA_PARAM_INFO_SERIAL:0)),
        SPA_PARAM_INFO(SPA_PARAM_Profile,SPA_PARAM_INFO_READWRITE|(f->profile_serial?SPA_PARAM_INFO_SERIAL:0)),
        SPA_PARAM_INFO(SPA_PARAM_EnumRoute,SPA_PARAM_INFO_READ),
        SPA_PARAM_INFO(SPA_PARAM_EnumProfile,SPA_PARAM_INFO_READ)
    };
    struct spa_device_info i=SPA_DEVICE_INFO_INIT();
    i.change_mask=SPA_DEVICE_CHANGE_MASK_PARAMS;
    i.params=parameters; i.n_params=SPA_N_ELEMENTS(parameters);
    spa_device_emit_info(&f->hooks,&i);
    return 0;
}
static const struct spa_device_methods device_methods={
    SPA_VERSION_DEVICE_METHODS,.add_listener=dev_listener,.sync=dev_sync,.enum_params=dev_enum,.set_param=dev_set,
};
static struct fixture *get_fixture(struct probe *p,const char *name,bool create) {
    for (size_t i=0;i<SPA_N_ELEMENTS(p->fixtures);i++) {
        struct fixture *f=&p->fixtures[i];
        if (f->owner && !strcmp(f->name,name)) return f;
        if (create && !*f->name) { snprintf(f->name,sizeof(f->name),"%s",name); return f; }
    }
    return NULL;
}
static void create(struct probe *p,const char *name,bool device,bool alsa) {
    struct fixture *f=get_fixture(p,name,true);
    assert(f && !f->owner);
    if (device) {
        f->channels[0] = f->channels[1] = 1.f;
        f->channel_count = 2;
        struct pw_properties *props=pw_properties_new(PW_KEY_DEVICE_NAME,name,PW_KEY_MEDIA_CLASS,"Audio/Device",NULL);
        spa_hook_list_init(&f->hooks);
        f->device.iface=SPA_INTERFACE_INIT(SPA_TYPE_INTERFACE_Device,SPA_VERSION_DEVICE,&device_methods,f);
        f->owner=pw_core_export(p->core,SPA_TYPE_INTERFACE_Device,&props->dict,&f->device,0);
        pw_properties_free(props);
    } else {
        struct pw_properties *props=pw_properties_new(PW_KEY_FACTORY_NAME,alsa?"api.alsa.pcm.sink":"support.null-audio-sink",
            PW_KEY_NODE_NAME,name,PW_KEY_NODE_DESCRIPTION,name,PW_KEY_MEDIA_CLASS,"Audio/Sink",
            "audio.position","[ FL FR ]",
            "api.alsa.path","null","device.string","null","api.alsa.disable-mixer-path","true",
            "device.api",alsa?"alsa":"ob-fixture","audio.channels","2",
            "audio.allowed-rates","[ 48000 96000 192000 ]","adapter.auto-port-config","{ mode = dsp monitor = true position = preserve }",NULL);
        f->owner=pw_core_create_object(p->core,"adapter",PW_TYPE_INTERFACE_Node,PW_VERSION_NODE,&props->dict,0);
        pw_properties_free(props);
    }
    assert(f->owner && sync_core(p));
    uint32_t id=pw_proxy_get_bound_id(f->owner);
    printf("created %u %" PRIu64 "\n",id,id<SPA_N_ELEMENTS(p->global)?p->global[id].serial:0);
}
static void bind_id(struct probe *p,uint32_t id,bool device) {
    if (p->bound) pw_proxy_destroy(p->bound);
    p->remote_type=device?PW_TYPE_INTERFACE_Device:PW_TYPE_INTERFACE_Node;
    p->serial=0; p->removed=false;
    p->bound=pw_registry_bind(p->registry,id,p->remote_type,device?PW_VERSION_DEVICE:PW_VERSION_NODE,0);
    if (p->bound) pw_proxy_add_listener(p->bound,&p->proxy_hook,&proxy_events,p);
    bool ok=sync_core(p);
    printf("bound %d %u %" PRIu64 " %d\n",ok,p->bound?pw_proxy_get_bound_id(p->bound):SPA_ID_INVALID,
           p->serial,p->removed);
}
static void set(struct probe *p,const char *op,int value,uint64_t serial,uint32_t cookie,bool force) {
    int result=-ESTALE,before=p->errors;
    bool removed_before=p->removed;
    if (p->bound && (force || (p->serial==serial && p->cookie==cookie && !p->removed && !p->disconnected))) {
        uint8_t bytes[512];
        struct spa_pod_builder b=SPA_POD_BUILDER_INIT(bytes,sizeof(bytes));
        struct spa_pod *param;
        if (!strcmp(op,"route")) {
            param=spa_pod_builder_add_object(&b,SPA_TYPE_OBJECT_ParamRoute,SPA_PARAM_Route,
                SPA_PARAM_ROUTE_index,SPA_POD_Int(value),SPA_PARAM_ROUTE_device,SPA_POD_Int(3),
                SPA_PARAM_ROUTE_save,SPA_POD_Bool(true));
            result=pw_device_set_param((struct pw_device *)p->bound,SPA_PARAM_Route,0,param);
        } else if (!strcmp(op,"profile")) {
            param=spa_pod_builder_add_object(&b,SPA_TYPE_OBJECT_ParamProfile,SPA_PARAM_Profile,
                SPA_PARAM_PROFILE_index,SPA_POD_Int(value),SPA_PARAM_PROFILE_save,SPA_POD_Bool(true));
            result=pw_device_set_param((struct pw_device *)p->bound,SPA_PARAM_Profile,0,param);
        } else if (!strcmp(op,"suspend") || !strcmp(op,"start")) {
            struct spa_command cmd=SPA_NODE_COMMAND_INIT(!strcmp(op,"suspend")?SPA_NODE_COMMAND_Suspend:SPA_NODE_COMMAND_Start);
            result=pw_node_send_command((struct pw_node *)p->bound,&cmd);
        } else {
            if (!strcmp(op,"mute"))
                param=spa_pod_builder_add_object(&b,SPA_TYPE_OBJECT_Props,SPA_PARAM_Props,SPA_PROP_mute,SPA_POD_Bool(value));
            else if (!strcmp(op,"rates")) {
                char rates[32];
                snprintf(rates,sizeof(rates),"[ %d ]",value);
                struct spa_pod_frame object,structure;
                spa_pod_builder_push_object(&b,&object,SPA_TYPE_OBJECT_Props,SPA_PARAM_Props);
                spa_pod_builder_prop(&b,SPA_PROP_params,0);
                spa_pod_builder_push_struct(&b,&structure);
                spa_pod_builder_string(&b,"audio.allowed-rates");
                spa_pod_builder_string(&b,rates);
                spa_pod_builder_pop(&b,&structure);
                param=spa_pod_builder_pop(&b,&object);
            } else {
                float gain=value/100.0f;
                float channels[]={gain,!strcmp(op,"balance")?1.0f:gain};
                param=spa_pod_builder_add_object(&b,SPA_TYPE_OBJECT_Props,SPA_PARAM_Props,
                    SPA_PROP_channelVolumes,SPA_POD_Array(sizeof(float),SPA_TYPE_Float,2,channels));
            }
            result=pw_node_set_param((struct pw_node *)p->bound,SPA_PARAM_Props,0,param);
        }
    }
    bool ok=sync_core(p);
    printf("set %d %d %d %d %d\n",result,ok,p->errors-before,removed_before,p->removed);
}
int main(void) {
    const char *rt=getenv("PIPEWIRE_RUNTIME_DIR");
    const char *remote=getenv("PIPEWIRE_REMOTE");
    if (!rt || strncmp(rt,"/tmp/open-blaster-lot1a.",strlen("/tmp/open-blaster-lot1a.")) || !remote || strcmp(remote,"pipewire-0"))
        return 2;
    pw_init(NULL,NULL);
    struct probe p={0};
    p.loop=pw_thread_loop_new("ob-probe",NULL);
    struct pw_context *context=pw_context_new(pw_thread_loop_get_loop(p.loop),NULL,0);
    assert(context && pw_thread_loop_start(p.loop)==0);
    int status=0;
    pw_thread_loop_lock(p.loop);
    p.core=pw_context_connect(context,NULL,0);
    assert(p.core);
    pw_core_add_listener(p.core,&p.core_hook,&core_events,&p);
    p.registry=pw_core_get_registry(p.core,PW_VERSION_REGISTRY,0);
    pw_registry_add_listener(p.registry,&p.registry_hook,&registry_events,&p);
    assert(sync_core(&p));
    printf("ready %u\n",p.cookie); fflush(stdout);
    pw_thread_loop_unlock(p.loop);
    char line[256];
    while (fgets(line,sizeof(line),stdin)) {
        char op[64]={0},arg[64]={0}; int n=0,force=0; uint64_t serial=0; uint32_t cookie=0;
        sscanf(line,"%63s %63s %d %" SCNu64 " %" SCNu32 " %d",op,arg,&n,&serial,&cookie,&force);
        pw_thread_loop_lock(p.loop);
        if (!strcmp(op,"node") || !strcmp(op,"device") || !strcmp(op,"alsa"))
            create(&p,arg,!strcmp(op,"device"),!strcmp(op,"alsa"));
        else if (!strcmp(op,"hold")) { pw_thread_loop_lock(p.loop); p.held=true; puts("held"); }
        else if (!strcmp(op,"drop")) {
            struct fixture *f=get_fixture(&p,arg,false);
            assert(f);
            pw_proxy_destroy(f->owner); f->owner=NULL;
            printf("dropped %d\n",sync_core(&p));
        } else if (!strcmp(op,"bind")) bind_id(&p,(uint32_t)strtoul(arg,NULL,10),n);
        else if (!strcmp(op,"set")) set(&p,arg,n,serial,cookie,force);
        else if (!strcmp(op,"cookie")) printf("cookie %u %d\n",p.cookie,p.disconnected);
        else if (!strcmp(op,"query")) {
            struct fixture *f=get_fixture(&p,arg,false);
            assert(f);
            printf("state %d %d %d %d\n",f->profile,f->route,f->port,f->save);
        } else if (!strcmp(op,"quit")) { pw_thread_loop_unlock(p.loop); break; }
        else { status=2; pw_thread_loop_unlock(p.loop); break; }
        fflush(stdout);
        pw_thread_loop_unlock(p.loop);
    }
    pw_thread_loop_stop(p.loop);
    pw_core_disconnect(p.core);
    pw_context_destroy(context);
    pw_thread_loop_destroy(p.loop);
    return status;
}
