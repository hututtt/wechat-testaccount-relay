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

from faster_whisper import WhisperModel


def main():
    src = sys.argv[1]
    with tempfile.TemporaryDirectory() as td:
        wav = os.path.join(td, "voice.wav")
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", src,
             "-ar", "16000", "-ac", "1", wav],
            check=True)
        model = WhisperModel(
            "small", device="cpu", compute_type="int8",
            download_root=os.path.expanduser("~/workspace/models"))
        segments, _info = model.transcribe(wav, language="zh", vad_filter=True, beam_size=5, initial_prompt="以下是普通话的句子。")
        text = "".join(seg.text for seg in segments).strip()
    print(text)


if __name__ == "__main__":
    main()
