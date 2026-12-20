# SPDX-License-Identifier: GPL-2.0-only
"""AE-9 master and application commands against observations and a fake writer."""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import MagicMock, patch

import audio
from audio_writer import AudioWriter, WriteRefused
from overview import displayed_playback_applications


def ae9_sample():
    demo = audio.demo()
    route = audio.PlaybackRoute(
        21, 121, "creative-ae9-speakers", 1, "Enceintes", True, True,
        device_id=20, device_serial=120, profile_device=0, active_index=2,
        profile_confirmed=True, profile_name="output:analog-stereo+input:analog-stereo",
    )
    settings = dict(demo.card.settings, output=audio.Setting("Speakers", ("Speakers", "Headphones"), False),
                    master_volume=audio.Setting(218, tuple(range(255)), False),
                    master_switch=audio.Setting(True, (False, True), False))
    card = replace(demo.card, output="Enceintes", requested_output="Enceintes", settings=settings,
                   pcm=None, pcm_format=None, ae9_running_pcms=frozenset(), ae9_model_confirmed=True,
                   master_writable=True, switch_writable=True)
    target = audio.StreamTarget(30, 130, 121, 7, "ae9", route)
    stream = audio.PlaybackApplication("Player", "AE-9", 48000, target, (.125, .125), False,
                                       sink_nodes=(21,), channels=("FL", "FR"))
    session = replace(demo.session, wireplumber_seen=True, default_output="analogique", volume=(50, False),
                      ae9_analog_route=route, ae9_route_levels=((.125, .125), False, ("FL", "FR")),
                      applications=(stream,), playback_active=False)
    return replace(demo, card=card, session=session, simulated=False, generation=7)


def master_state(before, percent, muted=False):
    settings = dict(before.card.settings,
                    master_volume=replace(before.card.settings["master_volume"],
                                          value=audio.ae9_card.master_pct_to_raw(percent / 100)),
                    master_switch=replace(before.card.settings["master_switch"], value=not muted))
    levels = ((percent / 100) ** 3,) * 2
    return replace(before, card=replace(before.card, settings=settings),
                   session=replace(before.session, volume=(percent, muted),
                                   ae9_route_levels=(levels, muted, ("FL", "FR"))))


def channel_state(before, percentages, *, muted=False):
    names = (audio.ae9_card.SURROUND_CHANNELS if len(percentages) == 6 else audio.ae9_card.STEREO_CHANNELS)
    peak = max(percentages)
    snap = master_state(before, peak, muted)
    route = snap.session.ae9_analog_route
    if len(names) == 6:
        route = replace(route, profile_name=audio.ae9_card.ACP_SURROUND[0], profile=6)
    return replace(snap, session=replace(snap.session, ae9_analog_route=route, channels=len(names),
                                         ae9_route_levels=(tuple((p / 100) ** 3 for p in percentages), muted, names)))


class Ae9MasterTest(TestCase):
    def setUp(self):
        self.before = ae9_sample()
        self.target = self.before.playback_target()
        self.fake = MagicMock()
        self.fake.watch_mixer.return_value = 41
        self.connection = self.fake.bound.return_value.__enter__.return_value
        self.scope = audio.CURRENT.set(self.fake)
        self.addCleanup(audio.CURRENT.reset, self.scope)

    def test_sbc_curve_and_driver_descriptor(self):
        raw_to_pct = audio.ae9_card.master_raw_to_pct
        pct_to_raw = audio.ae9_card.master_pct_to_raw
        self.assertEqual((raw_to_pct(0), round(100 * raw_to_pct(218)), raw_to_pct(254)), (0., 50, 1.))
        self.assertEqual((pct_to_raw(0.), pct_to_raw(.5), pct_to_raw(1.)), (0, 218, 254))
        self.assertTrue(all(pct_to_raw(raw_to_pct(raw)) == raw for raw in range(1, 255)))
        self.assertTrue(audio.can_balance(self.before, self.target))
        ctl = audio.mixer.Control(14, audio.MASTER, audio.mixer.TYPE_INTEGER, max=254)
        self.assertTrue(audio.ae9_card.master_descriptor(ctl, ctl.type))
        for changes in (dict(count=2), dict(step=1), dict(max=255), dict(device=2), dict(writable=False)):
            self.assertFalse(audio.ae9_card.master_descriptor(replace(ctl, **changes), ctl.type))

    def test_master_uses_route_once_even_without_playback(self):
        self.assertIsNotNone(self.target)
        for kwargs, after, gains, mute in (
                ({"percent": 25}, master_state(self.before, 25), (.015625, .015625), None),
                ({"muted": True}, master_state(self.before, 50, True), None, True)):
            with self.subTest(kwargs=kwargs), patch.object(audio, "observe", side_effect=[self.before, self.before, after]):
                self.fake.reset_mock()
                self.assertEqual(audio.change_playback(self.target, **kwargs), (after, None))
                self.fake.bound.assert_called_once_with(7, 21, 121, 20, 120, ae9_scope="master")
                self.fake.enqueue_mixer.assert_called_once_with(self.connection, 41, 2, 0, gains=gains, muted=mute)
                self.fake.finish.assert_called_once()

    def test_balance_and_six_volumes_share_one_master_route(self):
        stereo = channel_state(self.before, (50, 25))
        centered = channel_state(stereo, (50, 50))
        with patch.object(audio, "observe", side_effect=[stereo, stereo, centered]):
            target = stereo.playback_target()
            self.assertEqual(audio.change_playback(target, balance=0), (centered, None))
            self.fake.enqueue_mixer.assert_called_once_with(self.connection, 41, 2, 0,
                                                            gains=(.125, .125), muted=None)
        before = channel_state(self.before, (50, 50, 32, 25, 30, 40))
        for direct, sbx in ((True, False), (False, False), (False, True)):
            settings = before.card.settings | {"direct": audio.Setting(direct, (False, True), True),
                                                "sbx_master": audio.Setting(sbx, (False, True), True)}
            mode = replace(before, card=replace(before.card, settings=settings))
            target = mode.playback_target()
            self.assertTrue(audio.can_balance(mode, target))
            for change, values in (({"balance": 50}, (25, 50, 32, 25, 30, 40)),
                                   ({"channel_volume": ("LFE", 20)}, (50, 50, 32, 20, 30, 40)),
                                   ({"channel_volume": ("FC", 60)}, (50, 50, 60, 25, 30, 40)),
                                   ({"trims": (100,) * 6}, (50,) * 6)):
                expected = channel_state(mode, values)
                self.fake.reset_mock()
                with self.subTest(direct=direct, sbx=sbx, change=change), patch.object(audio, "observe", side_effect=[mode, mode, expected]):
                    self.assertEqual(audio.change_playback(target, **change), (expected, None))
                    actual = self.fake.enqueue_mixer.call_args.kwargs["gains"]
                    self.assertTrue(audio.confirmed_gains(actual, expected.session.ae9_route_levels[0]))
                    self.fake.enqueue_mixer.assert_called_once()
                    self.fake.enqueue_route.assert_not_called()
                    self.fake.write_alsa_bound.assert_not_called()

    def test_channel_proportions_survive_master_zero_and_external_changes(self):
        before = channel_state(self.before, (50, 25, 30, 20, 40, 35))
        target = before.playback_target()
        # Lowering the sole loudest channel lowers the hardware master to
        # the next peak without increasing any of the other five channels.
        lowered = channel_state(before, (30, 25, 30, 20, 40, 35))
        with patch.object(audio, "observe", side_effect=[before, before, lowered]):
            self.assertEqual(audio.change_playback(target, channel_volume=("FL", 30)), (lowered, None))
            self.assertEqual(self.fake.enqueue_mixer.call_args.kwargs["gains"], lowered.session.ae9_route_levels[0])
        zero = channel_state(before, (0,) * 6)
        self.fake.mixer_balances = {}
        audio.remember_mixer_balances(self.fake, before)
        with patch.object(audio, "observe", side_effect=[before, before, zero]):
            self.assertEqual(audio.change_playback(target, percent=0), (zero, None))
        audio.remember_mixer_balances(self.fake, zero)
        expected = channel_state(before, (40, 20, 24, 16, 32, 28))
        with patch.object(audio, "observe", side_effect=[zero, zero, expected]):
            self.assertEqual(audio.change_playback(target, percent=40), (expected, None))
        self.assertTrue(audio.confirmed_gains(self.fake.enqueue_mixer.call_args.kwargs["gains"],
                                              expected.session.ae9_route_levels[0]))
        self.fake.reset_mock()
        basis = audio.level_readback(before, target, "balance")
        external = channel_state(before, (50, 30, 30, 20, 40, 35))
        with patch.object(audio, "observe", return_value=external):
            self.assertTrue(audio.change_playback(target, channel_volume=("FC", 20), expected_level=basis)[1])
        with patch.object(audio, "observe", side_effect=[before, external]):
            self.assertTrue(audio.change_playback(target, balance=0)[1])
        self.fake.enqueue_mixer.assert_not_called()

    def test_acm_level_change_is_displayed_while_acp_catches_up(self):
        changed = master_state(self.before, 25, True)
        pending = replace(changed, session=self.before.session)
        self.assertEqual(audio.playback_level(pending), (25, True))
        target = pending.playback_target()
        self.assertFalse(target.volume)
        self.assertFalse(target.mute)
        self.assertIsNone(audio.playback_gains(pending))
        with patch.object(audio, "observe", return_value=pending):
            self.assertTrue(audio.change_playback(self.target, percent=30)[1])
        self.fake.enqueue_mixer.assert_not_called()
        self.assertEqual(audio.playback_level(changed), (25, True))
        self.assertTrue(changed.playback_target().volume)

    def test_bounds_noop_and_stale_gesture(self):
        with patch.object(audio, "observe", return_value=self.before):
            for kwargs in ({"percent": -1}, {"percent": True}, {"percent": 101}, {"muted": 1},
                           {"balance": 101}, {"balance": True}, {"channel_volume": ("FC", 50)},
                           {"channel_volume": ("FL", 101)}, {"percent": 10, "muted": True}):
                self.assertTrue(audio.change_playback(self.target, **kwargs)[1])
            self.assertIsNone(audio.change_playback(self.target, percent=50)[1])
        basis = audio.level_readback(self.before, self.target, "volume")
        with patch.object(audio, "observe", return_value=master_state(self.before, 35)):
            self.assertTrue(audio.change_playback(self.target, percent=20, expected_level=basis)[1])
        self.fake.bound.assert_not_called()

    def test_external_changes_and_generation_refuse_before_send(self):
        for later in (master_state(self.before, 26), master_state(self.before, 50, True),
                      replace(self.before, generation=8), replace(self.before, card=None),
                      replace(self.before, card=replace(self.before.card, requested_output="Casque"))):
            with self.subTest(later=later.generation), patch.object(audio, "observe", side_effect=[self.before, later]):
                self.assertTrue(audio.change_playback(self.target, percent=25)[1])
        self.fake.enqueue_mixer.assert_not_called()

    def test_after_refusal_result_is_read_without_replay(self):
        self.fake.finish.side_effect = WriteRefused("expired")
        with patch.object(audio, "observe", side_effect=[self.before, self.before, self.before]):
            self.assertEqual(audio.change_playback(self.target, percent=25), (self.before, "expired"))
        self.fake.enqueue_mixer.assert_called_once()

    def test_stream_scope_filters_event_and_refuses_recycled_moved_or_gone_target(self):
        stream, = self.before.session.applications
        muted = replace(self.before, session=replace(self.before.session, applications=(replace(stream, muted=True),)))
        with patch.object(audio, "observe", side_effect=[self.before, self.before, muted]):
            self.assertEqual(audio.change_application(stream.target, application="mute", value=True), (muted, None))
        self.fake.bound.assert_called_once_with(7, 30, 130, 20, 120, ae9_scope="stream")
        self.fake.enqueue_mixer.assert_called_once_with(self.connection, 41, 0, 0, gains=None, muted=True)
        self.fake.reset_mock()
        for entries in ((), (replace(stream, target=None),),
                        (replace(stream, target=replace(stream.target, serial=230)),),
                        (replace(stream, title="Muffin", media_role="event"),)):
            state = replace(self.before, session=replace(self.before.session, applications=entries))
            with patch.object(audio, "observe", side_effect=[self.before, state]):
                self.assertTrue(audio.change_application(stream.target, application="mute", value=True)[1])
        self.fake.enqueue_mixer.assert_not_called()
        for role in ("event", "Notification"):
            self.assertEqual(displayed_playback_applications(replace(
                self.before.session, applications=(replace(stream, media_role=role),))), ())

    def test_terminal_scope_closes_on_second_send_or_invalidation(self):
        writer = AudioWriter()
        writer.card_identity = ("ae9", "AE9", 1, self.before.card.pci, None, None, None, "1102:0010", "1102:0071")
        writer.lib = MagicMock()
        writer.lib.ob_pw_check.return_value = writer.lib.ob_pw_bind.return_value = 0
        writer.connection = 1
        writer.generation = 7
        writer.identity = (1, 2)
        with patch("audio_writer.socket_identity", return_value=writer.identity):
            with writer.bound(7, 21, 121, 20, 120, ae9_scope="master") as conn:
                with self.assertRaises(WriteRefused):
                    writer.engage(writer.lib.ob_pw_enqueue_route, connection=conn)
                writer.engage(writer.lib.ob_pw_enqueue_mixer, connection=conn)
                with self.assertRaises(WriteRefused):
                    writer.engage(writer.lib.ob_pw_enqueue_mixer, connection=conn)
            with writer.bound(7, 21, 121, 20, 120, ae9_scope="master") as conn:
                writer.invalidate_card()
                with self.assertRaises(WriteRefused):
                    writer.engage(writer.lib.ob_pw_enqueue_mixer, connection=conn)
        writer.lib.ob_pw_enqueue_mixer.assert_called_once()
        writer.lib.ob_pw_enqueue_route.assert_not_called()
