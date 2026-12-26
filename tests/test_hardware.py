"""Unit tests for PipeWire/PulseAudio `pactl list sources` parsing."""

from capture_hertz.hardware import parse_pactl_sources

SAMPLE_PACTL_OUTPUT = """\
Source #55
\tState: SUSPENDED
\tName: alsa_output.pci-0000_00_1f.3.analog-stereo.monitor
\tDescription: Monitor of Built-in Audio Analog Stereo
\tDriver: PipeWire
\tActive Port: analog-output-speaker

Source #56
\tState: SUSPENDED
\tName: alsa_input.pci-0000_00_1f.3.analog-stereo
\tDescription: Built-in Audio Analog Stereo
\tDriver: PipeWire
\tPorts:
\t\tanalog-input-internal-mic: Internal Microphone (type: Mic, priority: 8900, availability group: Legacy 1, availability unknown)
\t\tanalog-input-mic: Microphone (type: Mic, priority: 8700, availability group: Legacy 2, not available)
\tActive Port: analog-input-internal-mic
"""


def test_parse_pactl_sources_extracts_ports_and_active_port():
    sources = parse_pactl_sources(SAMPLE_PACTL_OUTPUT)
    assert len(sources) == 2

    mic_src = sources[1]
    assert mic_src.name == "alsa_input.pci-0000_00_1f.3.analog-stereo"
    assert mic_src.active_port == "analog-input-internal-mic"
    assert len(mic_src.ports) == 2

    internal, external = mic_src.ports
    assert internal.name == "analog-input-internal-mic"
    assert internal.availability == "unknown"
    assert external.name == "analog-input-mic"
    assert external.availability == "not available"
