# SPDX-License-Identifier: GPL-2.0-only
from dataclasses import replace
from pathlib import Path
import struct
import os
from unittest import TestCase
from unittest.mock import patch, MagicMock

import gi
gi.require_version("Gtk", "4.0")
import audio
from recording_meter import meter_arguments, block_peaks, load_surround_reducer
from test_ae9_master import ae9_sample


def sample():
    snap = ae9_sample()
    inputs = {}
    formats = {}
    for key, pcm in audio.ae9_card.CAPTURE_PCMS.items():
        names = audio.ae9_card.SURROUND_CHANNELS if pcm == 2 else ("FL", "FR")
        binding = audio.CaptureBinding(20, 120, 1, pcm+2, 2 if not pcm else None,
                                       "analog-input" if not pcm else None)
        target = audio.CaptureTarget("AE9", snap.card.pci, key, 40+pcm, 140+pcm, 7, binding,
                                     "ae9", ((20, 1, 120), None), names, key)
        inputs[key] = audio.CaptureSource(target, key, "running", (1.,)*len(names), False,
                                          names, (48000, len(names), "S32LE"))
        formats[key] = ((48000, len(names)), "S32_LE")
    controls = {key: audio.Setting(values[0], values, True, False)
                for key, values in audio.ae9_card.CAPTURE_WRITES.items()}
    return replace(snap, card=replace(snap.card, driver="0.14.1-zxr", capture_settings=controls,
                      capture_formats=formats, ae9_running_pcms=frozenset(f"pcm{i}c" for i in range(4))),
                   session=replace(snap.session, inputs=inputs, ae9_device=(20,120,1,"analog"),
                      default_capture="line", ae9_defaults=(("sink",),("line",),("line",)),
                      ae9_capture_readers=(("token",(42,142)),)))


class CaptureTest(TestCase):
    def test_six_channels_are_not_playback(self):
        snap = sample()
        target = snap.capture_meter_target("what_u_hear")
        self.assertTrue(snap.ae9_capture_reader_state(target, "token"))
        args = meter_arguments(target, "token")
        self.assertIn("FL,FR,FC,LFE,RL,RR", args)
        self.assertNotIn("stream.capture.sink", " ".join(args))
        self.assertIn("142", args)
        for rate in (44100, 176400, 192000):
            formats = dict(snap.card.capture_formats, what_u_hear=((rate,6),"S32_LE"))
            self.assertIsNone(replace(snap, card=replace(snap.card,capture_formats=formats))
                              .capture_meter_target("what_u_hear"))
        self.assertFalse(replace(snap,generation=8).ae9_capture_reader_state(target,"token"))

    def test_separate_controls(self):
        snap = sample()
        for key in snap.session.inputs:
            target = snap.capture_target(key)
            self.assertIsNotNone(target)
            for control, value in (("mic_gain", 2), ("mic_volume", 99), ("capture_bits", "32-bit")):
                self.assertEqual(audio.ae9_capture_allowed(snap,target,control,value), key=="mic")
            for control, value in (("mic_gain", 3), ("mic_volume", 100), ("mic_gain", True),
                                   ("phantom", True), ("monitor", True), ("mic_jack", True)):
                self.assertFalse(audio.ae9_capture_allowed(snap,target,control,value))
            self.assertTrue(audio.ae9_capture_allowed(snap,target,"mute",True))
            self.assertFalse(audio.ae9_capture_allowed(snap,replace(target,serial=999),"mute",True))
            self.assertEqual(audio.ae9_capture_allowed(snap,target,"default",snap.session.ae9_defaults),
                             key!="line")
        self.assertEqual(snap.session.default_capture,"line")
        self.assertFalse(audio.capture_session_controls(snap,"what_u_hear","balance"))

    def test_gtk_coupled_microphone_uses_one_volume_and_mute(self):
        from overview import Gdk, Gio, GLib, Gtk, Overview
        from test_widget_lifetime import descendants
        if not Gdk.Display.get_default():
            self.skipTest("Affichage GTK requis")
        app = Gtk.Application(application_id="org.openblaster.TestAe9UnifiedCapture",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1920, 1080))
        self.addCleanup(window.close)
        for meter in (window.meter, window.playback_meter, window.optical_meter):
            self.enterContext(patch.object(meter, "start"))
        snap = sample()
        controls = dict(snap.card.capture_settings,
                        mic_volume=replace(snap.card.capture_settings["mic_volume"], value=98))
        mic = replace(snap.capture_source("mic"), gains=(.96 ** 3,) * 2)
        snap = replace(snap, card=replace(snap.card, capture_settings=controls),
                       session=replace(snap.session, default_capture="mic",
                                       inputs=dict(snap.session.inputs, mic=mic)))
        window.render(snap)
        window.render(replace(snap))
        window.show_page("recording")

        def widget(name):
            return next(w for w in descendants(window.workspace) if w.get_name() == name)

        volume = widget("audio-control-capture-mic-volume")
        mute = widget("audio-control-capture-mic-mute")
        self.assertTrue(volume.is_ancestor(window.panels[3]))
        self.assertTrue(mute.is_ancestor(window.panels[3]))
        self.assertEqual(volume.get_value(), 96)
        self.assertFalse(any(w.get_name() == "audio-control-ae9-capture-alsa"
                             for w in descendants(window.workspace)))
        with patch.object(window, "worker", MagicMock()), patch.object(window, "queue_request") as queue:
            with patch.object(GLib, "timeout_add", wraps=GLib.timeout_add) as timer:
                volume.set_value(95)
                GLib.source_remove(window.level_timers[volume])
                timer.call_args.args[1]()
            queue.assert_called_once_with(snap.capture_target("mic"), capture_key="volume", value=95)
            queue.reset_mock()
            mute.emit("clicked")
            queue.assert_called_once_with(snap.capture_target("mic"), capture_key="mute", value=True)
            queue.reset_mock()
            # A Cinnamon-style readback updates the same control and does not
            # produce another command or an ALSA scalar write.
            updated = replace(snap, card=replace(snap.card, capture_settings=dict(controls,
                mic_volume=replace(controls["mic_volume"], value=97))),
                session=replace(snap.session, inputs=dict(snap.session.inputs,
                    mic=replace(mic, gains=(.95 ** 3,) * 2))))
            window.render(updated)
            self.assertIs(widget("audio-control-capture-mic-volume"), volume)
            self.assertEqual(volume.get_value(), 95)
            queue.assert_not_called()
        window.show_page("mixer")
        self.assertEqual(widget("audio-control-capture-mic-volume").get_value(), 95)
        window.show_page("recording")
        # A source without the qualified analog-input binding keeps the
        # separately exposed hardware control rather than assuming coupling.
        unqualified = replace(updated, session=replace(updated.session,
            inputs=dict(updated.session.inputs, mic=replace(mic, target=replace(mic.target, binding=None)))))
        window.render(unqualified)
        self.assertTrue(widget("audio-control-ae9-capture-alsa").is_ancestor(window.panels[3]))
        self.assertTrue(widget("audio-control-capture-mic-volume").is_ancestor(window.panels[2]))

    def test_capture_client_and_replacement(self):
        snap = sample()
        source = snap.capture_target("line")
        node = audio.Node(88, {"object.serial": 188, "application.name": "Recorder"},
                          {"params":{"Props":[{"mute":False,"channelMap":["MONO"],"channelVolumes":[.125]}]}})
        links = {source.node_id:{88}}
        raw = {k:replace(s,target=replace(s.target,generation=None)) for k,s in snap.session.inputs.items()}
        app, = audio.ae9_capture_apps(raw,[node],{88},links,links)
        target = replace(app.target,generation=7)
        snap = replace(snap,session=replace(snap.session,capture_apps=(replace(app,target=target),)))
        self.assertEqual(audio.application_level(snap,target), ((.125,),False,("MONO",)))
        self.assertIsNone(audio.application_level(replace(snap,generation=8),target))
        self.assertIsNone(audio.application_level(snap,replace(target,serial=89)))
        self.assertFalse(tuple(audio.ae9_capture_apps(raw,[node],set(),links,links)))

    def test_native_six_peaks(self):
        path = Path(os.environ["OPENBLASTER_TEST_PEAKS"])
        self.assertEqual(path, Path(audio.__file__).with_name("pipewire_writer.so"))
        reducer = load_surround_reducer(path)
        self.assertIsNotNone(reducer)
        block = struct.pack("<12h", -32768,5,-12,9,0,500,0,-10,17,100,2,-300)
        prior = (1,5,21,0,0,0)
        self.assertEqual(reducer(block,len(block),*prior), block_peaks(block,len(block),*prior))
        with self.assertRaises(ValueError):
            reducer(block,22,*prior)

    def test_six_links_confirm_identity_and_reject_swaps(self):
        snap = sample()
        reader = audio.Node(88, {"openblaster.capture.token":"token", "openblaster.meter":True,
                                 "media.class":"Stream/Input/Audio"}, {})
        channels = snap.capture_target("what_u_hear").channels
        links = [(42,88,10+i,20+i) for i in range(6)]
        ports = {base+i:name for base in (10,20) for i,name in enumerate(channels)}
        owners = {k:42 if k<20 else 88 for k in ports}
        def prove():
            return dict(audio.ae9_capture_readers(snap.session.inputs,[reader],{42:{88}},links,ports,owners))["token"]
        self.assertEqual(prove(),(42,142))
        ports[20],ports[25]=ports[25],ports[20]
        self.assertIsNone(prove())
        ports[20],ports[25]=ports[25],ports[20]
        owners[11]=99
        self.assertIsNone(prove())

    def test_default_requires_explicit_request_and_correct_revision(self):
        snap=sample()
        target=snap.capture_target("mic")
        previous=snap.session.ae9_defaults
        changed=replace(snap, session=replace(snap.session,default_capture="mic",
                        ae9_defaults=(("sink",),("mic",),("mic",))))
        writer=MagicMock()
        token=audio.CURRENT.set(writer)
        self.addCleanup(audio.CURRENT.reset,token)
        with patch.object(audio,"observe",side_effect=[snap,changed]):
            self.assertTrue(audio.change_capture(target,key="default",value=previous)[1])
        writer.enqueue.assert_not_called()
        with patch.object(audio,"observe",side_effect=[snap,snap,changed]):
            self.assertEqual(audio.change_capture(target,key="default",value=previous),(changed,None))
        self.assertEqual(writer.enqueue.call_args.args[2:],(audio.Operation.AE9_SOURCE,"line","mic"))
        writer.enqueue_mixer.assert_not_called()

    def test_gain_and_mute_paths_are_separate(self):
        snap=sample()
        writer=MagicMock()
        token=audio.CURRENT.set(writer)
        self.addCleanup(audio.CURRENT.reset,token)
        for key in ("line","optical","mic","what_u_hear"):
            source=snap.capture_source(key)
            inputs=dict(snap.session.inputs)
            inputs[key]=replace(source,muted=True)
            after=replace(snap,session=replace(snap.session,inputs=inputs))
            with patch.object(audio,"observe",side_effect=[snap,snap,snap,after]):
                self.assertEqual(audio.change_capture(source.target,key="mute",value=True),(after,None))
            self.assertEqual(writer.bound.call_args.kwargs["ae9_scope"],
                             "capture_route" if key=="mic" else "capture_node")
            self.assertEqual(writer.enqueue_mixer.call_args.kwargs,{"gains":None,"muted":True})
        writer.write_alsa_bound.assert_not_called()

    def test_stream_volume_without_mute_and_source_replacement(self):
        snap=sample()
        source=replace(snap.capture_target("mic"),generation=None)
        target=audio.StreamTarget(98,198,source.serial,7,"ae9",capture=source)
        app=audio.PlaybackApplication("Recorder","ACM",48000,target,(1.,),None,channels=("MONO",))
        before=replace(snap,session=replace(snap.session,capture_apps=(app,)))
        after=replace(before,session=replace(before.session,capture_apps=(replace(app,volumes=(.125,)),)))
        writer=MagicMock()
        token=audio.CURRENT.set(writer)
        self.addCleanup(audio.CURRENT.reset,token)
        with patch.object(audio,"observe",side_effect=[before,before,after]):
            self.assertEqual(audio.change_application(target,application="volume",value=50),(after,None))
        writer.watch_mixer.assert_called_once_with(writer.bound.return_value.__enter__.return_value,
                                                   on_route=False,watch_links=2)
        self.assertEqual(writer.enqueue_mixer.call_args.kwargs,{"gains":(.125,),"muted":None})
        with patch.object(audio,"observe",side_effect=[before,snap]):
            self.assertTrue(audio.change_application(target,application="volume",value=50)[1])
        writer.enqueue_mixer.assert_called_once()

    def test_driver_rate_matrix(self):
        rates = audio.ae9_card.capture_rates
        for key in ("line", "optical"):
            self.assertEqual(rates(key, {}), (44100,48000,88200,96000,192000))
        for key in ("mic", "what_u_hear"):
            self.assertEqual(rates(key, {}), (48000,96000))
        settings = {"voice":audio.Setting(True, (), False)}
        self.assertEqual(rates("mic",settings), (48000,96000))
        for key,value in (("echo",True),("noise",True),("smart",True),("mic_eq","Preset 1"),("morph","Male")):
            state = {**settings,key:audio.Setting(value, (), False)}
            self.assertEqual(rates("mic",state),(48000,))
            self.assertEqual(rates("what_u_hear",state),(48000,96000))
