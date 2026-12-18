"""Private PipeWire bench. Build probe first, then dbus-run-session -- python3 banc.py."""
from contextlib import ExitStack
from pathlib import Path
import json
import os
import select
from statistics import median
import subprocess as sp
import tempfile
import time

ROOT = Path(__file__).resolve().parent
assert str(ROOT).startswith("/tmp/open-blaster-lot1a.")
RT = Path(tempfile.mkdtemp(dir=ROOT))
env = dict(os.environ, XDG_RUNTIME_DIR=str(RT), PIPEWIRE_RUNTIME_DIR=str(RT),
           XDG_CONFIG_HOME=str(RT/"config"), XDG_STATE_HOME=str(RT/"state"),
           PIPEWIRE_REMOTE="pipewire-0", PULSE_SERVER=f"unix:{RT/'pulse/native'}",
           ALSA_CONFIG_PATH=str(ROOT/"alsa-null.conf"))
env["PIPEWIRE_DEBUG"]="4"
for key in ("PIPEWIRE_CONFIG_DIR","PIPEWIRE_CONFIG_NAME","PIPEWIRE_CONFIG_PREFIX","PIPEWIRE_MODULE_DIR",
            "PULSE_CLIENTCONFIG","ALSA_CONFIG_DIR"):
    env.pop(key,None)


def event(label, **state):
    print(json.dumps({"test":label,**state},ensure_ascii=False),flush=True)


def call(*args, check=True):
    result = sp.run(args,env=env,text=True,capture_output=True,timeout=8)
    if check and result.returncode:
        raise RuntimeError((args,result.returncode,result.stdout,result.stderr))
    return result


def launch(stack, exe, log, *, pipe=False):
    logfile=stack.enter_context((RT/f"{log}.log").open("w"))
    proc=sp.Popen([exe],env=env,stdin=sp.PIPE if pipe else sp.DEVNULL,
                  stdout=sp.PIPE if pipe else logfile,stderr=logfile,text=True,bufsize=1)
    def stop():
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except sp.TimeoutExpired:
                proc.kill()
                proc.wait()
        for file in (proc.stdin,proc.stdout):
            if file:
                file.close()
    stack.callback(stop)
    return proc


def wait_socket(name):
    for _ in range(120):
        if (RT/name).is_socket():
            return
        time.sleep(.025)
    raise RuntimeError(name)


class Probe:
    def __init__(self, stack,label):
        self.proc=launch(stack,str(ROOT/"probe"),label,pipe=True)
        self.cookie=int(self.read().split()[1])
    def read(self):
        if not select.select([self.proc.stdout],[],[],5)[0]:
            raise TimeoutError(self.proc.pid)
        line=self.proc.stdout.readline().strip()
        assert line, self.proc.poll()
        return line
    def send(self,*args):
        self.proc.stdin.write(" ".join(map(str,args))+"\n")
        return self.read()
    def create(self,kind,name):
        _,ident,serial=self.send(kind,name).split()
        assert int(serial)>0
        return int(ident),int(serial)


def sink_reads(*names):
    sinks=json.loads(call("pactl","-f","json","list","sinks").stdout)
    return {s["name"]:{k:s[k] for k in ("index","mute","state","volume")} for s in sinks if s["name"] in names}


def obj(ident):
    data=json.loads(call("pw-dump",str(ident)).stdout)
    return next((d for d in data if d["id"]==ident),{})


def param(ident,key):
    return obj(ident).get("info",{}).get("params",{}).get(key)


def main():
    conf=RT/"config"/"wireplumber"/"wireplumber.conf.d"
    conf.mkdir(parents=True)
    (conf/"99-private.conf").write_text('wireplumber.profiles = { main = { monitor.alsa = disabled monitor.bluez = disabled monitor.v4l2 = disabled monitor.libcamera = disabled } }\n')
    event("runtime",directory=str(RT))
    with ExitStack() as stack:
        launch(stack,"pipewire","pipewire")
        wait_socket("pipewire-0")
        launch(stack,"wireplumber","wireplumber")
        launch(stack,"pipewire-pulse","pulse")
        wait_socket("pulse/native")
        hub=Probe(stack,"hub")
        helper=Probe(stack,"helper")
        for op,kind,value in (("volume","node",40),("mute","node",1),("balance","node",40),
                              ("rates","alsa",48000),("route","device",2),("profile","device",6)):
            exercise(stack, hub, helper, op, kind, value)
        transitions(stack,hub,helper)
        costs(stack,hub,helper)
        persistence()
    restart()


def read(kind, ident, name):
    if kind=="device":
        return {key:param(ident,key) for key in ("Route","Profile")}
    p=param(ident,"Props")
    relevant=[{k:v for k,v in entry.items() if k in ("mute","channelVolumes","params")}
              for entry in p or []]
    for entry in relevant:
        if "params" in entry:
            flat=entry.pop("params")
            entry["rates"]=next((v for k,v in zip(flat[::2],flat[1::2]) if k=="audio.allowed-rates"),None)
    return relevant


def setter(op, ident, serial):
    cmds={
        "volume":("wpctl","set-volume",str(ident),"75%"),
        "mute":("wpctl","set-mute",str(ident),"1"),
        "balance":("pactl","set-sink-volume",str(serial),"32768","65536"),
        "rates":("pw-cli","set-param",str(ident),"Props",'{ params = [ "audio.allowed-rates" "[ 48000 ]" ] }'),
        "route":("pw-cli","set-param",str(ident),"Route","{ index: 2, device: 3, save: true }"),
        "profile":("wpctl","set-profile",str(ident),"6"),
    }
    out=call(*cmds[op],check=False)
    return {"code":out.returncode,"stderr":out.stderr.strip()}


def exercise(stack,hub,helper,op,kind,value):
    names=[f"{op}-cible",f"{op}-autre",f"{op}-remplace",f"{op}-remplace2"]
    a=hub.create(kind,names[0])
    other=hub.create(kind,names[1])
    target_initial=read(kind,a[0],names[0])
    other_initial=read(kind,other[0],names[1])
    native_bind=helper.send("bind",a[0],int(kind=="device"))
    assert native_bind.split()[3]==str(a[1]), native_bind
    native=helper.send("set",op,value,a[1],helper.cookie,0)
    target_after=read(kind,a[0],names[0])
    other_after=read(kind,other[0],names[1])
    assert target_after!=target_initial and other_after==other_initial,(op,target_initial,target_after)
    event("proxy-ecriture",op=op,cible=a,leurre=other,bind=native_bind,send=native,
          avant=target_initial,apres=target_after,leurre_apres=other_after)

    # Freeze processing on the command connection while the owner removes the object.
    assert helper.send("hold")=="held"
    hub.send("drop",names[0])
    replacing=hub.create(kind,names[2])
    assert a[0]==replacing[0] and a[1]!=replacing[1],(op,a,replacing)
    before=read(kind,replacing[0],names[2])
    # Force sends despite our application's cancellation gate. PipeWire must reject the stale local resource.
    forced=helper.send("set",op,value,a[1],helper.cookie,1)
    after=read(kind,replacing[0],names[2])
    assert after==before and read(kind,other[0],names[1])==other_initial and forced.split()[4]=="0" and int(forced.split()[3])>=1,forced
    event("retrait-apres-bind",op=op,id_initial=a,remplacement=replacing,envoi=forced,
          remplacement_avant=before,remplacement_apres=after,autre_apres=other_initial)
    if a[0]==replacing[0]:
        available=helper.send("bind",a[0],int(kind=="device"))
        refused=helper.send("set",op,value,a[1],helper.cookie,0)
        assert available.split()[3]==str(replacing[1]) and refused.startswith("set -116"),(available,refused)
        assert read(kind,replacing[0],names[2])==before
        effect=setter(op,a[0],a[1])
        resulting=read(kind,replacing[0],names[2])
        assert (resulting==before)==(op=="balance"),(op,effect,before,resulting)
        assert read(kind,other[0],names[1])==other_initial
        event("recyclage-avant-bind",op=op,id_initial=a,remplacement=replacing,bind=available,
              refus=refused,commande_actuelle=effect,remplacement_avant=before,remplacement_apres=resulting,
              autre_apres=other_initial)
    for name in names[1:3]:
        hub.send("drop",name)


def transitions(stack,hub,helper):
    d=hub.create("device","etat_carte")
    other=hub.create("device","etat_leurre")
    helper.send("bind",d[0],1)
    old=read("device",d[0],"etat_carte")
    setter("profile",d[0],d[1])
    # Change semantic context on the very same object, then send the old route request.
    prof=read("device",d[0],"etat_carte")
    changed=helper.send("set","route",2,d[1],helper.cookie,0)
    new=read("device",d[0],"etat_carte")
    assert old["Profile"]!=prof["Profile"] and new["Route"]!=old["Route"]
    external=call("pw-cli","set-param",str(d[0]),"Route","{ index: 7, device: 3, save: true }")
    route_external=read("device",d[0],"etat_carte")
    assert route_external["Route"][0]["index"]==7,route_external
    relay=helper.send("set","route",2,d[1],helper.cookie,0)
    assert read("device",d[0],"etat_carte")==new
    event("changement-sur-meme-device",cible=d,avant=old,profil_externe=prof,envoi=changed,
          route_acceptee=new,seconde_route_externe=route_external,ecrasement=relay,leurre=read("device",other[0],"etat_leurre"))

    a=hub.create("node","jeu_cible")
    b=hub.create("node","jeu_leurre")
    starter=stack.enter_context(sp.Popen(["pw-cat","--playback","--raw","--target","jeu_cible",
               "--rate","48000","--channels","2","--format","s16","-"],
               env=env,stdin=stack.enter_context(open("/dev/zero","rb")),
               stdout=sp.DEVNULL,stderr=sp.DEVNULL))
    stack.callback(lambda: starter.terminate() if starter.poll() is None else None)
    for _ in range(50):
        if sink_reads("jeu_cible").get("jeu_cible",{}).get("state")=="RUNNING": break
        time.sleep(.04)
    before=sink_reads("jeu_cible","jeu_leurre")
    assert before["jeu_cible"]["state"]=="RUNNING",before
    helper.send("bind",a[0],0)
    offset=(RT/"pipewire.log").stat().st_size
    op=call("pactl","suspend-sink",str(a[1]),"1",check=False)
    after=sink_reads("jeu_cible","jeu_leurre")
    false=call("pactl","suspend-sink",str(a[1]),"0",check=False)
    later=sink_reads("jeu_cible","jeu_leurre")
    pulse=(op.returncode,false.returncode)
    bound=helper.send("set","suspend",0,a[1],helper.cookie,0)
    rebound=helper.send("set","start",0,a[1],helper.cookie,0)
    end=sink_reads("jeu_cible","jeu_leurre")
    live=obj(a[0]).get("info",{}).get("state")
    with (RT/"pipewire.log").open() as log:
        log.seek(offset)
        states=[line.strip() for line in log if "node_update_state" in line and "jeu_" in line]
    event("suspension-vrai-flux-prive",cible=a,leurre=b,avant=before,pulse=pulse,
          apres_suspend=after,apres_false=later,proxy_commands=[bound,rebound],apres_proxy=end,etat_natif=live,journal_serveur=states)
    starter.terminate()
    starter.wait(timeout=3)
    old=hub.create("node","veille-ancienne")
    assert helper.send("bind",old[0],0).split()[3]==str(old[1])
    helper.send("hold")
    hub.send("drop","veille-ancienne")
    new=hub.create("node","veille-remplacement")
    assert old[0]==new[0] and old[1]!=new[1],(old,new)
    forced=helper.send("set","suspend",0,old[1],helper.cookie,1)
    assert int(forced.split()[3])>=1 and forced.split()[4]=="0",forced
    outcomes=[call("pactl","suspend-sink",str(old[1]),state,check=False) for state in ("1","0")]
    assert all(p.returncode for p in outcomes)
    event("suspension-id-recycle",ancienne=old,remplacement=new,refus_proxy=forced,
          pulse=[(p.returncode,p.stderr.strip()) for p in outcomes],
          remplacement_et_leurre=sink_reads("veille-remplacement","jeu_leurre"))



def costs(stack,hub,helper):
    name="cout"
    a=hub.create("node",name)
    vals={}
    for mode in ("wpctl","helper-court","helper-lie"):
        if mode=="helper-lie":
            helper.send("bind",a[0],0)
        times=[]
        for i in range(10):
            start=time.perf_counter_ns()
            if mode=="wpctl":
                assert setter("volume",a[0],a[1])["code"]==0
            elif mode=="helper-court":
                with ExitStack() as temporary:
                    short=Probe(temporary,"cout-court")
                    assert short.cookie==hub.cookie
                    assert short.send("bind",a[0],0).split()[3]==str(a[1])
                    assert short.send("set","volume",40+i,a[1],short.cookie,0).split()[3]=="0"
                    elapsed=time.perf_counter_ns()-start
            else:
                assert helper.send("set","volume",40+i,a[1],helper.cookie,0).split()[3]=="0"
            times.append(round((elapsed if mode=="helper-court" else time.perf_counter_ns()-start)/1e6,3))
        vals[mode]={"mediane_ms":median(times),"mesures_ms":times}
    event("cout-commandes-hors-relecture",resultats=vals)


def persistence():
    # Earlier route writes included a successful bound action and a stale numeric ID.
    # Check what actually reached the private policy store after its debounce.
    files={}
    for _ in range(140):
        files={file.name:file.read_text(errors="replace") for file in (RT/"state").rglob("*")
               if file.is_file() and file.name in {"default-routes","default-profile"}}
        if "route-remplace:profile:" in files.get("default-routes","") and "profile-remplace=" in files.get("default-profile",""):
            break
        time.sleep(.025)
    event("persistance-fichier-wp",etat_prive=files)
    route_file=files.get("default-routes","")
    assert 'route-remplace:profile:stereo=["headphone"]' in route_file,files
    assert "route-autre:profile:" not in route_file,files
    assert "profile-remplace=surround" in files["default-profile"],files
    assert "profile-autre=" not in files["default-profile"],files


def restart():
    saved=None
    with ExitStack() as retained:
        for attempt in range(2):
            with ExitStack() as stack:
                launch(stack,"pipewire",f"restart-{attempt}")
                wait_socket("pipewire-0")
                hub=Probe(stack,f"restart-hub-{attempt}")
                target=hub.create("node","reprise")
                peer=hub.create("node","reprise-autre")
                helper=Probe(retained if not attempt else stack,f"restart-helper-{attempt}")
                binding=helper.send("bind",target[0],0)
                if saved is not None:
                    old,previous=saved
                    assert helper.cookie!=old.cookie and previous==target,(old.cookie,helper.cookie,target)
                    for _ in range(20):
                        broken=old.send("cookie")
                        if broken.endswith(" 1"):
                            break
                        time.sleep(.025)
                    assert broken.endswith(" 1"),broken
                    ancien=old.send("set","mute",1,previous[1],old.cookie,1)
                    refused=helper.send("set","mute",1,previous[1],old.cookie,0)
                    assert refused.startswith("set -116") and ancien.split()[2]=="0",(refused,ancien)
                    launch(stack,"pipewire-pulse","pulse-restart")
                    wait_socket("pulse/native")
                    before=sink_reads("reprise","reprise-autre")
                    numeric=call("pactl","set-sink-mute",str(previous[1]),"1",check=False)
                    after=sink_reads("reprise","reprise-autre")
                    assert not before["reprise"]["mute"] and after["reprise"]["mute"] and not after["reprise-autre"]["mute"]
                    event("redemarrage-et-reutilisation-serie",ancien_cookie=old.cookie,nouveau_cookie=helper.cookie,
                          cible=target,leurre=peer,ancien_proxy=broken,envoi_ancien=ancien,bind=binding,
                          refus=refused,code_pulse=numeric.returncode,avant=before,apres=after)
                saved=helper,target
            assert not (RT/"pipewire-0").exists()


if __name__=="__main__":
    main()
