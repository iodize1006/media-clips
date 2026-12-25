"""vocab.py - the library's own words, for typo correction in search.

    VOCAB.start(IX.open_index)          # at app start: built in the background
    VOCAB.suggest("lighthose")          # -> "lighthouse" (or None)
    VOCAB.known("last")                 # -> True: a real word, never a typo of a title
    VOCAB.near("laying")                # -> ["lying", "playing", ...]: close phrases

Every word of 3+ letters in the indexed dialogue (lines.plain), with how
often it's used. Built once in the background at start (a scan of the
stored lines, about a minute of CPU on a whole library; no file reads),
then topped up with lines indexed since (ids only grow), at most every
REFRESH seconds and only when a search asks. Lines that left the index
still count: a suggestion is only used when it finds something
(search.fix_words checks), so a stale word costs nothing.

Until the first full scan is done, suggest() returns None (no correction)
and known() may say no to a common word. Words used only once are dropped
after each scan (they can't be suggested), roughly halving the list.
"""
import logging
import threading
import time
from collections import Counter, defaultdict

import search as SR

log = logging.getLogger("uvicorn.error")

REFRESH = 300          # seconds between top-ups
KNOWN = 20             # uses that make a word "known" (not taken for a title typo)
CHUNK = 50000


SHORT_RATIO = 50        # a 3-letter word's neighbour counts when used this many times as often (near())

class Vocab:
    def __init__(self):
        self.counts = {}
        self.buckets = defaultdict(list)    # (first letter, length) -> words
        self.last_id = 0
        self.ready = False
        self.lock = threading.Lock()
        self.busy = False
        self.last_scan = 0.0
        self.open_index = None
        self.cache = {}                     # suggest() answers, cleared when words change

    # ----- building -----

    def start(self, open_index):
        self.open_index = open_index
        self._spawn()

    def maybe_refresh(self):
        if self.open_index and not self.busy and time.time() - self.last_scan >= REFRESH:
            self._spawn()

    def _spawn(self):
        with self.lock:
            if self.busy:
                return
            self.busy = True
        threading.Thread(target=self._scan, name="vocab", daemon=True).start()

    def _scan(self):
        t0 = time.time()
        new = 0
        try:
            con = self.open_index()
            try:
                while True:
                    rows = con.execute("SELECT id, plain FROM lines WHERE id > ? ORDER BY id LIMIT ?",
                                       (self.last_id, CHUNK)).fetchall()
                    if not rows:
                        break
                    c = Counter()
                    for _, text in rows:
                        c.update(w for w in (text or "").split() if len(w) >= 3 and not w.isdigit())
                    self.add(c, ready=False)
                    self.last_id = rows[-1][0]
                    new += len(rows)
                    time.sleep(0.01)        # let searches in between on a long first scan
            finally:
                con.close()
            self.prune()
            if new and not self.ready:
                log.info("search: word list ready (%d words from %d lines, %.0f s)", len(self.counts), new, time.time() - t0)
            self.ready = True
        except Exception as e:
            log.warning("search: word list: %s", e)
        finally:
            self.last_scan = time.time()
            self.busy = False

    def add(self, counter, ready=True):
        """Merge word counts (tests call it directly: ready then)."""
        with self.lock:
            for w, n in counter.items():
                if w not in self.counts:
                    self.counts[w] = 0
                    self.buckets[(w[:1], len(w))].append(w)
                self.counts[w] += n
            self.cache.clear()
            if ready:
                self.ready = True

    def prune(self):
        """Words used once can't be suggested (suggest() wants 2+): dropped,
        which roughly halves the list (OCR misreads and one-off names)."""
        with self.lock:
            once = [w for w, n in self.counts.items() if n < 2]
            if not once:
                return
            for w in once:
                del self.counts[w]
            for k in list(self.buckets):
                kept = [w for w in self.buckets[k] if w in self.counts]
                if kept:
                    self.buckets[k] = kept
                else:
                    del self.buckets[k]
            self.cache.clear()

    # ----- asking -----

    def known(self, word):
        return self.counts.get(word, 0) >= KNOWN

    def near(self, word):
        """Library words within search.allowed() typos of word, closest and
        most used first (not the word itself), for close phrases: "laying"
        -> ["lying", "playing", "saying", ...]. One letter off anywhere,
        the first letter too; two off (words of 8+ letters) only with the
        same first letter. A 3-letter word gets its one-letter-off words too
        ("amd" -> "and"), only those used SHORT_RATIO times as
        often: OCR'd subtitles hold a few "amd"s of their own, and a real
        word ("cat") keeps its neighbours ("car") out. Only close phrases ask,
        where the words around it pick the right one."""
        cap = SR.allowed(word)
        w = SR.plain(word)
        short = not cap and len(w) == 3 and w.isalpha()
        if not self.ready or not (cap or short):
            return []
        key = ("near", w)
        if key in self.cache:
            return self.cache[key]
        with self.lock:
            floor = max(2, SHORT_RATIO * self.counts.get(w, 0)) if short else 2
            found = {c: 1 for c in _edits1(w) if c != w and self.counts.get(c, 0) >= floor}
            if cap >= 2:
                for n in range(len(w) - 2, len(w) + 3):
                    for cand in self.buckets.get((w[:1], n), ()):
                        if cand != w and cand not in found and self.counts[cand] >= 2:
                            d = SR.osa(w, cand, 2)
                            if d <= 2:
                                found[cand] = d
            out = sorted(found, key=lambda c: (found[c], -self.counts[c]))
            if len(self.cache) > 5000:
                self.cache.clear()
            self.cache[key] = out
        return out

    def suggest(self, word):
        """The closest library word within search.allowed() typos (a swap of
        two letters counts as one); the most used one on a tie. Same first
        letter: a typo there is rare and the list stays short."""
        cap = SR.allowed(word)
        if not cap or not self.ready:
            return None
        w = SR.plain(word)
        if w in self.cache:
            return self.cache[w]
        best = None
        with self.lock:
            for cand in _edits1(w):         # one letter off, the first letter too
                uses = self.counts.get(cand, 0)
                if uses >= 2 and cand != word:
                    key = (1, sorted(cand) != sorted(w), -uses)
                    if best is None or key < best[0]:
                        best = (key, cand)
            for n in range(len(w) - cap, len(w) + cap + 1):
                for cand in self.buckets.get((w[:1], n), ()):
                    uses = self.counts[cand]
                    if uses < 2 or cand == word:
                        continue
                    c = cand
                    d = SR.osa(w, c, cap)
                    if d > cap:
                        continue
                    # Same letters, two swapped ("wiat") beats one changed ("what").
                    key = (d, sorted(c) != sorted(w), -uses)
                    if best is None or key < best[0]:
                        best = (key, cand)
            if len(self.cache) > 5000:
                self.cache.clear()
            self.cache[w] = best[1] if best else None
        return self.cache[w]


_LETTERS = "abcdefghijklmnopqrstuvwxyz0123456789"


def _edits1(w):
    """Every string one edit from w (delete, swap neighbours, change, insert)."""
    splits = [(w[:i], w[i:]) for i in range(len(w) + 1)]
    out = {a + b[1:] for a, b in splits if b}
    out |= {a + b[1] + b[0] + b[2:] for a, b in splits if len(b) > 1}
    out |= {a + c + b[1:] for a, b in splits if b for c in _LETTERS}
    out |= {a + c + b for a, b in splits for c in _LETTERS}
    return out


VOCAB = Vocab()
