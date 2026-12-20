# SPDX-License-Identifier: GPL-2.0-only
from dataclasses import replace
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import audio
from cards import ae9
from test_ae9_dsp import sample, changed
import test_ae9_outputs as outputs


def setup_sample(layout="5.1"):
    snap = sample()
    readings = dict(snap.card.settings)
    for key, (name, kind) in ae9.SETUP_CONTROLS.items():
        low, high, step = ae9.SETUP_RANGES.get(key, (0, 1, 1))
        choices = list(ae9.LAYOUTS) if key == "speakers" else ["Off", "AKG M220"]
        control = audio.mixer.Control(909, name, kind, items=choices, min=low, max=high, step=step)
        value = {"speakers": layout, "speaker_crossover": 80, "headphone_profile": "Off"}.get(
            key, False if kind == ae9.BOOLEAN else 0)
        readings[key] = ae9.mixer_readback(key, control, value)
    return replace(snap, card=replace(snap.card, settings=readings))


class SetupTest(TestCase):
    def test_channels_and_modes(self):
        self.assertEqual(len(ae9.SETUP_CONTROLS), 19)
        for layout, codes in zip(("2.0","2.1","4.0","4.1","5.1"), ("01","013","0145","01345","012345")):
            snap = setup_sample(layout)
            for i in range(6):
                for name in ("level", "distance"):
                    key = f"speaker_{name}_{i}"
                    self.assertEqual(bool(audio.choices_for(snap, key)), str(i) in codes)
            self.assertFalse(any(audio.choices_for(changed(snap, direct=True), k) for k in ae9.SETUP_CONTROLS))

    def test_redirect(self):
        snap = setup_sample()
        self.assertFalse(audio.choices_for(snap, "speaker_crossover"))
        snap = changed(snap, speaker_redirect=True)
        self.assertEqual(audio.choices_for(snap, "speaker_crossover"), tuple(range(50,201,10)))
        self.assertEqual(audio.choices_for(snap, "speaker_level_0"), tuple(range(-12,13)))
        self.assertEqual(audio.choices_for(snap, "speaker_distance_5"), tuple(range(501)))

    def test_silent_before_links_and_no_permutation(self):
        from types import SimpleNamespace
        layout = ae9.SURROUND_CHANNELS
        self.assertFalse(any(audio.channel_block(layout, None, 1000)))
        for ch in layout:
            samples = struct.iter_unpack("<6h", audio.channel_block(layout, ch, 1000))
            peak = [max(map(abs, values)) for values in zip(*samples)]
            self.assertEqual([i for i, v in enumerate(peak) if v], [layout.index(ch)])
            self.assertLessEqual(max(peak), 128)
        sink = SimpleNamespace(id=12)
        node = SimpleNamespace(id=7, info={"state":"running"},
                               props={"media.class":"Stream/Output/Audio", "openblaster.test.token":"test",
                                      "node.dont-fallback":True, "node.dont-move":True, "node.dont-reconnect":True})
        ports = {1:"RL", 2:"RL"}
        args = ("test", sink, [node], [(7,12,1,2)], {7:{12}}, ports, {1:7,2:12})
        self.assertEqual(audio.test_links(*args), ("RL",))
        ports[1] = "SL"
        self.assertFalse(audio.test_links(*args))
        ports[1] = "RL"
        args[4][7].add(19)
        self.assertFalse(audio.test_links(*args))

    def test_fir_names_slots_and_identity(self):
        profile = setup_sample().card.settings["headphone_profile"]
        names = ("Off", *reversed(audio.HP_KEYS), "Perso", "Custom 2", "Custom 3", "Custom 4")
        profile = replace(profile, choices=names)
        image = struct.pack("<III", 0x4c46584d,0x40000,1024) + bytes(4096) + struct.pack("<III",0x4c46584d,0,0)
        with (TemporaryDirectory() as folder, patch.object(audio.ae9,"module_param",return_value="local.1=Perso"),
              patch.object(Path,"read_text",return_value=folder)):
            root = Path(folder)/"creative-ae9/hp"
            root.mkdir(parents=True)
            (root/"AKGM220.bin").write_bytes(image)
            slot = root/"local.1.bin"
            slot.write_bytes(image)
            before = audio.ae9_fir_inventory(profile)
            self.assertEqual([x[:2] for x in before], [("AKG M220","AKGM220"),("Perso","local.1")])
            slot.write_bytes(image[:20]+b'x'+image[21:])
            self.assertNotEqual(before, audio.ae9_fir_inventory(profile))
            slot.write_bytes(image[:-1])
            self.assertEqual(audio.ae9_fir_inventory(profile), before[:1])
            with patch.object(audio.ae9,"module_param",return_value="local.1=Other"):
                slot.write_bytes(image)
                self.assertEqual(audio.ae9_fir_inventory(profile), before[:1])

    def test_speaker_descriptor_and_limited_driver(self):
        name, kind = ae9.SETUP_CONTROLS["speakers"]
        ctl = audio.mixer.Control(8, name, kind, items=["2.0", "2.1"])
        self.assertTrue(ae9.scalar_descriptor("speakers",ctl))
        self.assertFalse(ae9.scalar_descriptor("speakers",replace(ctl,items=["5.1"])))
        name, kind = ae9.SETUP_CONTROLS["speaker_crossover"]
        ctl = audio.mixer.Control(1001, name, kind, min=50,max=200,step=10)
        self.assertFalse(ae9.scalar_descriptor("speaker_crossover",replace(ctl,step=1)))
        self.assertIsNone(ae9.mixer_readback("speaker_crossover",ctl,55).value)

    def test_testable_layout_and_route_changes(self):
        snap = setup_sample()
        self.assertEqual(audio.testable_channels(snap), ("FL","FR"))
        fixture = outputs.Ae9OutputsTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        full = outputs.with_route(snap,fixture.surround,"Enceintes")
        full = replace(full,session=replace(full.session,channels=6,
                       ae9_route_levels=((.125,)*6,False,ae9.SURROUND_CHANNELS)))
        self.assertEqual(audio.testable_channels(full),ae9.SURROUND_CHANNELS)
        self.assertEqual(audio.testable_channels(changed(full,speakers="4.0")),("FL","FR","RL","RR"))
        self.assertFalse(audio.testable_channels(replace(full,session=replace(full.session,
                         ae9_defaults=(("one","two"),(),())))))
        hp = outputs.with_route(snap,fixture.phones,"Casque")
        hp = replace(hp,card=replace(hp.card,output="Casque"))
        self.assertFalse(audio.testable_channels(changed(hp,line_virtual=True)))
        self.assertEqual(audio.choices_for(hp,"headphone_profile"), ("Off",))
        self.assertFalse(audio.choices_for(hp,"speaker_level_0"))
        self.assertNotEqual(audio.ae9_setup_basis(hp), audio.ae9_setup_basis(snap))

    def test_fir_delayed_external_change(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        fixture = outputs.Ae9OutputsTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        hp = outputs.with_route(setup_sample(),fixture.phones,"Casque")
        hp = replace(hp,card=replace(hp.card,output="Casque",ae9_firs=(("AKG M220","AKGM220","hash"),)))
        after = changed(hp,headphone_profile="AKG M220")
        name,kind = ae9.SETUP_CONTROLS["headphone_profile"]
        for reported in (after, replace(after,card=replace(after.card,ae9_firs=())),setup_sample()):
            handle = MagicMock()
            handle.controls = {name:audio.mixer.Control(88,name,kind,items=["Off","AKG M220"])}
            handle.get.return_value=0
            handle.set.side_effect=lambda ctl,value,*,write:write("handle","element")
            fixture.writer.closing.wait.return_value=False
            with (patch.object(audio,"alsa_target_card",return_value=SimpleNamespace(id="AE9")),
                  patch.object(audio.mixer,"Mixer",side_effect=[handle, MagicMock()]),
                  patch.object(audio,"observe",side_effect=[hp,hp,reported])):
                _,error=audio.change_setting(hp.playback_target(),setting="headphone_profile",value="AKG M220",
                                             mint_expected=audio.ae9_setup_basis(hp))
                self.assertEqual(error is None,reported is after)
                fixture.writer.closing.wait.assert_called_with(.75)

    def test_stale_channel_confirmation_creates_no_process(self):
        from threading import Event
        fixture = outputs.Ae9OutputsTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        snap=setup_sample()
        with (patch.object(audio,"observe",return_value=changed(snap,speakers="2.0")),
              patch.object(audio.subprocess,"Popen") as start):
            _,error=audio.test_channels(snap.playback_target(),("FL",),Event(),None,
                                        expected=audio.ae9_setup_basis(snap))
            self.assertTrue(error)
            start.assert_not_called()

    def test_gtk_live_calibration_and_consent(self):
        app=outputs.Gtk.Application(application_id="org.openblaster.TestAe9Setup",
                                    flags=outputs.Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        win=outputs.Overview(app,True,(1920,1080))
        self.addCleanup(win.close)
        for meter in (win.meter,win.playback_meter,win.optical_meter):
            self.enterContext(patch.object(meter,"start"))
        snap=changed(setup_sample(),speaker_redirect=True)
        win.render(snap)
        win.render(replace(snap))
        win.show_page("playback")
        controls={key:widget for widget,key in win.setting_widgets if isinstance(key,str)}
        panels=win.panels
        win.render(changed(snap,speaker_distance_3=170,speaker_crossover=100))
        self.assertEqual(win.panels,panels)
        self.assertEqual(controls["speaker_crossover"].get_value(),10)
        self.assertEqual(controls["speaker_distance_3"].get_value(),170)
        with (patch.object(outputs.Gtk,"AlertDialog") as dialog,patch.object(win,"queue_request") as queue):
            dialog.return_value.choose_finish.return_value=1
            win.request_setting("line_virtual",True)
            queue.assert_not_called()
            win.render(changed(snap,speakers="2.0"))
            dialog.return_value.choose.call_args.args[-1](dialog.return_value,None)
            queue.assert_not_called()
            self.assertFalse(next(w for w,k in win.setting_widgets if k=="speaker_distance_3").get_sensitive())

    def test_local_peq_never_installs_firmware(self):
        import peq
        bands,notes=peq.parse_apo("Filter 1: ON PK Fc 1000 Hz Gain -3 dB Q 1")
        self.assertFalse(notes)
        self.assertAlmostEqual(peq.curve(bands,[1000])[0],-3)
        self.assertEqual(peq.parse_apo(peq.to_apo(bands))[0],bands)
        self.assertTrue(peq.to_csv(bands).startswith("frequency,gain"))
