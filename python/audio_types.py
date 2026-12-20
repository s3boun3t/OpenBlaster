# SPDX-License-Identifier: GPL-2.0-only
"""Audio data shared by the engine and its consumers, without device or GTK access."""
from dataclasses import dataclass, field
import math

import rate_preferences as rates


def volume_percent(gains):
    return round(100 * math.cbrt(max(gains))) if gains else None


@dataclass(frozen=True)
class Setting:
    value: str | int | bool | None
    choices: tuple[str | int | bool, ...]
    writable: bool
    inactive: bool | None = None


@dataclass(frozen=True)
class OutputRoute:
    index: int
    name: str
    output: str


@dataclass(frozen=True)
class CardState:
    key: str
    name: str
    alsa: str
    pci: str | None
    driver: str | None
    output: str | None = None
    processing: str | None = None
    pcm: tuple[int, int] | None = None
    capture: tuple[int, int] | None = None
    mixer_readable: bool = False
    master_raw: int | None = None
    master_enabled: bool | None = None
    master_writable: bool = False
    switch_writable: bool = False
    settings: dict[str, Setting] = field(default_factory=dict)
    pcm_format: str | None = None
    capture_settings: dict[str, Setting] = field(default_factory=dict)
    capture_formats: dict[str, tuple[tuple[int, int] | None, str | None]] = field(default_factory=dict)
    pci_id: str | None = None
    subsystem_id: str | None = None
    module: str | None = None
    dsp_rates: tuple[int, ...] = ()
    ae9_rates: tuple[int, ...] = ()
    ae9_surround: bool = False
    pcm_confirmed: bool = False
    direct_supported: bool | None = None
    requested_output: str | None = None
    master_channels: tuple[int, ...] = ()
    mic_channels: tuple[int, ...] = ()
    mic_enabled: bool | None = None
    mic_writable: bool = False
    mic_switch_writable: bool = False
    pcm_started: str | None = None
    pcm_endpoint: str | None = None
    pcm_released: bool = False
    module_srcversion: str | None = None
    module_build_id: str | None = None
    kernel_release: str | None = None
    driver_observed_date: str | None = None
    mix_pcm_closed: bool = False
    optical_pcm: tuple[tuple[int, int] | None, str | None] | None = None
    ae9_model_confirmed: bool = False
    ae9_diagnostics: tuple[tuple[str, tuple[int, ...]], ...] = ()
    ae9_optical_pcm_audio: bool = False
    ae9_running_pcms: frozenset[str] = frozenset()
    ae9_port_writable: bool = False
    ae9_acm_writes: tuple[str, ...] = ()
    ae9_firs: tuple[tuple[str, str, str], ...] = ()


@dataclass(frozen=True)
class Node:
    id: int
    props: dict
    info: dict

    @property
    def name(self):
        return self.props.get("node.name", "")

    @property
    def title(self):
        return self.props.get("node.description") or self.props.get("node.nick") or self.name


@dataclass(frozen=True)
class PlaybackRoute:
    node_id: int
    serial: int
    name: str
    profile: int
    output: str
    hw_volume: bool
    hw_mute: bool
    device_id: int | None = None
    device_serial: int | None = None
    profile_device: int | None = None
    routes: tuple[OutputRoute, ...] = ()
    alternate_profile: int | None = None
    active_index: int | None = None
    profile_confirmed: bool = False
    profile_name: str = ""
    alternate_outputs: tuple[str, ...] = ()
    alternate_profile_name: str | None = None


@dataclass(frozen=True)
class PlaybackTarget:
    alsa: str
    pci: str
    route: PlaybackRoute
    volume: bool
    mute: bool
    generation: int | None = None
    model: str = "ae7"


@dataclass(frozen=True)
class CaptureBinding:
    device_id: int
    serial: int
    profile: int
    slot: int
    route: int | None
    name: str | None


@dataclass(frozen=True)
class CaptureTarget:
    alsa: str
    pci: str
    source: str
    node_id: int
    serial: int
    generation: int | None = None
    binding: CaptureBinding | None = None
    model: str = "ae7"
    observation: tuple = ()
    channels: tuple[str, ...] = ("FL", "FR")
    name: str = ""


@dataclass(frozen=True)
class CaptureSource:
    target: CaptureTarget
    title: str
    state: str
    gains: tuple[float, ...] | None
    muted: bool | None
    channels: tuple[str, ...] = ()
    node_format: tuple[int | None, int | None, str | None] = (None, None, None)
    stereo_mix: bool = False


@dataclass(frozen=True)
class PlaybackMonitor:
    pci: str
    serial: int
    route: str
    profile: int
    generation: int | None = None
    observation: tuple = ()
    channels: tuple[str, ...] = ("FL", "FR")
    rate: int = 48000


@dataclass(frozen=True)
class StreamTarget:
    node_id: int
    serial: int
    sink_serial: int
    generation: int | None = None
    model: str = "ae7"
    ae9_route: PlaybackRoute | None = None
    capture: CaptureTarget | None = None


@dataclass(frozen=True)
class PlaybackApplication:
    title: str
    destination: str
    rate: int | None
    target: StreamTarget | None
    volumes: tuple[float, ...] = ()
    muted: bool | None = None
    icon_name: str | None = None
    desktop_id: str | None = None
    sink_nodes: tuple[int, ...] = ()
    channels: tuple[str, ...] = ()
    media_name: str | None = None
    serial: int | None = None
    running: bool | None = None
    media_role: str | None = None

    @property
    def system_sound(self):
        return self.media_role is not None and self.media_role.casefold() in ("notification", "event")

    @property
    def percent(self):
        return volume_percent(self.volumes)


@dataclass(frozen=True)
class OpticalLevels:
    """Neither array records which gain was changed last. Keep both for revalidation."""
    software: tuple[float, float]
    advertised: tuple[float, float]
    mute: bool
    soft_mute: bool


@dataclass(frozen=True)
class OpticalPath:
    pci: str
    alsa: str
    device: tuple[int, int]
    profile: int
    combined: int
    analog: tuple[int, int, str]
    analog_route: PlaybackRoute | None
    optical: tuple[int, int, str] | None
    default: str
    pcm: bool
    pcm_format: str | None
    generation: int | None = None


@dataclass(frozen=True)
class Session:
    default_sink: str | None
    analog_sink: str | None
    volume: tuple[int, bool] | None
    input_title: str | None
    streams: tuple[tuple[str, str], ...]
    playback_route: PlaybackRoute | None = None
    channels: int | None = None
    node_format: str | None = None
    node_rate: int | None = None
    optical_sink: str | None = None
    stereo_gains: tuple[float, float] | None = None
    inputs: dict[str, CaptureSource] = field(default_factory=dict)
    applications: tuple[PlaybackApplication, ...] = ()
    monitor: PlaybackMonitor | None = None
    playback_active: bool = False
    default_capture: str | None = None
    graph_rate: int | None = None
    default_output: str | None = None
    wireplumber_seen: bool = False
    analog_node: int | None = None
    optical_node: int | None = None
    optical_rate: int | None = None
    optical_format: str | None = None
    graph_clock: rates.GraphClock | None = None
    zxr_linked_streams: tuple[int, ...] = ()
    optical_running: bool = False
    optical_silent: bool = False
    capture_apps: tuple[PlaybackApplication, ...] = ()
    capture_client_nodes: tuple[int, ...] = ()
    capture_stereo_nodes: tuple[int, ...] = ()
    analog_pcm: str | None = None
    rca_mute_available: bool = False
    optical_path: OpticalPath | None = None
    optical_levels: OpticalLevels | None = None
    zxr_device: tuple[int, int, int | None] | None = None
    configured_sinks: tuple[str | None, ...] = ()
    ae9_optical_monitor: PlaybackMonitor | None = None
    ae9_analog_route: PlaybackRoute | None = None
    ae9_route_levels: tuple[tuple[float, ...], bool, tuple[str, ...]] | None = None
    ae9_device: tuple[int, int, int, str] | None = None
    ae9_analog_channels: tuple[str, ...] | None = None
    ae9_test_links: tuple[str, ...] = ()
    ae9_mic_feedback: bool = False
    ae9_defaults: tuple[tuple[str | None, ...], ...] = ()
    ae9_capture_readers: tuple[tuple[str, tuple[int, int] | bool | None], ...] = ()


@dataclass(frozen=True)
class SnapshotData:
    """Observed data only. Snapshot in audio.py qualifies the live targets."""

    card: CardState | None
    status: str
    session: Session | None = None
    simulated: bool = False
    generation: int | None = None
    clock_observation: tuple[int, rates.RatePlan] | None = None
    clock_owner: rates.ClockOwnership | None = None
    rate_policy: rates.Policy | None = None
    core_generation: int | None = None


@dataclass(frozen=True)
class RateConsent:
    preference: rates.Preference
    target: PlaybackTarget | None
    context: tuple
    plan: rates.RatePlan | None
    replace_forcing: bool = False
    prepare_speaker_layout: bool = False
