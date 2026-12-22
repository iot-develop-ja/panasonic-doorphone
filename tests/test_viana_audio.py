import asyncio
import struct
import wave

import pytest

from custom_components.panasonic_doorphone.viana import audio, media


def test_pcm_to_frames_pads_last_frame():
    frames = audio.pcm_to_frames([0] * 200)
    assert len(frames) == 2 and all(len(f) == 160 for f in frames)
    assert frames[0][0] == audio.SILENCE and frames[1][-1] == audio.SILENCE


def test_alaw_roundtrip_close():
    frames = audio.pcm_to_frames([1000, -1000, 8000, -8000])
    decoded = media.pcma_decode(frames[0][:4])
    for want, got in zip([1000, -1000, 8000, -8000], decoded):
        assert abs(want - got) <= abs(want) * 0.06 + 16


def test_wav_load_resamples_and_downmixes(tmp_path):
    path = tmp_path / "a.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(struct.pack("<hh", 100, 300) * 1600)  # 0.1 s
    samples = audio.wav_to_pcm8k(str(path))
    assert len(samples) == 800 and set(samples) == {200}
    assert len(audio.load_frames(str(path))) == 5


def test_raw_alaw_file(tmp_path):
    path = tmp_path / "a.alaw"
    path.write_bytes(b"\x01" * 161)
    frames = audio.load_frames(str(path))
    assert len(frames) == 2 and frames[1][0] == 1 and frames[1][1] == audio.SILENCE


def test_wav_rejects_8bit(tmp_path):
    path = tmp_path / "b.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(1)
        w.setframerate(8000)
        w.writeframes(b"\x80" * 10)
    with pytest.raises(audio.AudioError):
        audio.wav_to_pcm8k(str(path))


def test_play_frames_schedule_and_stop():
    t = [0.0]
    sleeps = []

    async def fake_sleep(d):
        sleeps.append(round(d, 6))
        t[0] += d

    got = []
    frames = audio.silence_frames(0.1)
    assert len(frames) == 5
    n = asyncio.run(audio.play_frames(lambda f: got.append(f) or True, frames, sleep=fake_sleep, clock=lambda: t[0]))
    assert n == 5 and sleeps == [0.02] * 5

    n = asyncio.run(audio.play_frames(lambda f: len(got) < 7 and got.append(f) is None, frames, sleep=fake_sleep, clock=lambda: t[0]))
    assert n == 2


def test_bad_frame_length():
    with pytest.raises(audio.AudioError):
        asyncio.run(audio.play_frames(lambda f: True, [b"x"], clock=lambda: 0.0))


def test_connect_change_request():
    from custom_components.panasonic_doorphone.viana import calls

    text = calls.build_connect_change(0x1234, "abc", 9)
    assert '"request": "connectChange"' in text and '"connectKind": 1' in text and '"seqNo": 9' in text
    assert "SDP" not in text
