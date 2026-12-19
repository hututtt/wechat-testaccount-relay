#!/usr/bin/env python3
"""Transcribe a guest voice file (amr/mp3/wav) locally with faster-whisper.

Usage: transcribe_voice.py <audio_file>
Prints the transcript text only. Run with the whisper venv python:
  ~/workspace/tools/whisper-venv/bin/python transcribe_voice.py voice.amr
"""
import os
import subprocess
import sys
import tempfile
import wave

import numpy as np
from faster_whisper import WhisperModel


def load_wav_samples(path):
    """Read 16 kHz mono 16-bit WAV as float32 samples.

    Feeding samples directly avoids faster-whisper's PyAV decoding,
    which breaks when the installed PyAV lacks metadata_errors support.
    """
    with wave.open(path, "rb") as wf:
        frames = wf.readframes(wf.getnframes())
    return np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0


def main():
    src = sys.argv[1]
    with tempfile.TemporaryDirectory() as td:
        wav = os.path.join(td, "voice.wav")
        # pad 0.5s silence both ends: short voice notes otherwise get
        # clipped by the model/VAD and misheard
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", src,
             "-af", "adelay=500,apad=pad_dur=0.5,loudnorm",
             "-ar", "16000", "-ac", "1", wav],
            check=True)
        model = WhisperModel(
            "medium", device="cpu", compute_type="int8",
            download_root=os.path.expanduser("~/workspace/models"))
        segments, _info = model.transcribe(load_wav_samples(wav), language="zh", vad_filter=False, temperature=0, beam_size=5, initial_prompt="以下是普通话的句子。")
        text = "".join(seg.text for seg in segments).strip()
    print(text)


if __name__ == "__main__":
    main()
