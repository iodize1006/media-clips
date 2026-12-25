"""Whisper in its own process (listen.Ear).

Started by listen.Ear at low priority (`nice`), it loads the model once and
then answers one request at a time over its stdin and stdout: the parent
sends 16 kHz mono float32 samples, the child sends back what Whisper heard.
It exits when the parent closes its stdin (the model released, or the app
gone), so the memory the model and its working buffers took goes back to
the system instead of staying with the app.

Frames both ways: a 4-byte big-endian length, then that many bytes. The
child's first frame is b"ready" once the model is loaded; a reply that
starts with b"!" is an error (the rest is its message, UTF-8).

Imported by listen.py for TRANSCRIBE only: nothing here is heavy at import.
"""

import os
import struct
import sys

# Temperature 0 only: no sampled retries, so a run gives the same answer
# every time (with them, one file scored 0.62, then 0.83).
TRANSCRIBE = dict(language="en", beam_size=1, vad_filter=True,
                  condition_on_previous_text=False, temperature=0.0)


def send(out, data):
    out.write(struct.pack(">I", len(data)))
    out.write(data)
    out.flush()


def recv(inp):
    """One frame, or None at end of input."""
    head = inp.read(4)
    if len(head) < 4:
        return None
    n, = struct.unpack(">I", head)
    data = inp.read(n)
    if len(data) < n:
        return None
    return data


def main(argv):
    path, threads = argv[1], int(argv[2])
    # The protocol gets its own copy of stdout; anything a library prints
    # goes to stderr (the app's log) instead of into the replies.
    out = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    inp = sys.stdin.buffer
    try:
        import numpy as np
        from faster_whisper import WhisperModel
        m = WhisperModel(path, device="cpu", compute_type="int8", cpu_threads=threads)
    except Exception as e:
        send(out, b"!" + f"{type(e).__name__}: {e}".encode())
        return 1
    send(out, b"ready")
    while True:
        data = recv(inp)
        if data is None:
            return 0
        try:
            samples = np.frombuffer(data, dtype=np.float32)
            segs, _ = m.transcribe(samples, **TRANSCRIBE)
            send(out, " ".join(s.text for s in segs).encode())
        except Exception as e:
            send(out, b"!" + f"{type(e).__name__}: {e}".encode())


if __name__ == "__main__":
    sys.exit(main(sys.argv))
