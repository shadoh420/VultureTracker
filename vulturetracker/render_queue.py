"""Background render queue, cache pruning, measurement, and worker dispatch mixin for GUI State."""


def _gui():
    from . import gui
    return gui


class RenderQueueMixin:
    """Worker-queue, measurement, and render-cache management extracted from gui.State."""

    def _measure_later(self, files):
        """The sample files measured ahead of the page asking, on one thread per State: a reload while it runs leaves
        its list for that thread (replacing a list not yet started) instead of starting another. The hand-over has a
        lock of its own: with State.lock the thread waiting for it held up the edit that had just reloaded (tools/bench.py:
        edit->live about 2x on demo2 and demo3)."""
        g = _gui()
        with self._measure_guard:
            self._to_measure = files
            if self._measuring:
                return
            self._measuring = True
        g.threading.Thread(target=self._measure_files, name=f"measure {self.song_path}", daemon=True).start()

    def _measure_files(self):
        g = _gui()
        while True:
            with self._measure_guard:
                files, self._to_measure = self._to_measure, None
                if files is None:
                    self._measuring = False
                    return
            for f in files:
                try:
                    if g.Path(f).exists():
                        self.measured(f)
                except Exception:  # noqa: BLE001 - logged; the thread lives on for the next reload's list
                    g._log.exception("Measuring %s failed", f)

    def _put(self, prio, job):
        self.jobs.put((prio, next(self._seq), job))

    def set_want(self, cand):
        """The candidate the page is listening to (None: the song): its pending render jumps the queue."""
        with self.lock:
            self.want = cand
            self.meta["selected_candidate"] = cand
            self.save_meta()
            k = self.key(cand)
            if self.renders.get(k, {}).get("status") == "queued":
                self._put(1, (k, cand))

    def match_db(self, cand):
        """The gain in dB that brings `cand` to the loudness of the slot's current sample (measure.sample_lufs: both WAVs
        play from the same slot, so pitch, envelopes and volume commands cancel); None when either cannot be measured."""
        g = _gui()
        cur = self.current_file()
        a = self.measured(cur).get("lufs") if cur and g.Path(cur).exists() else None
        b = self.measured(cand).get("lufs") if g.Path(cand).exists() else None
        return round(a - b, 1) if a is not None and b is not None else None

    def set_match(self, on):
        with self.lock:
            self.meta["match_level"] = bool(on)
            self.save_meta()
            self.queue_all()

    def raw_file(self, i):
        """What SAMPLE ALONE plays for candidate `i`: its WAV, or with MATCH LEVEL on a copy at the matched gain less
        MATCH_PAD dB (nothing else plays then, so the pad changes no comparison and keeps a boost from clipping)."""
        g = _gui()
        c = self.cand(i)
        db = self.match_db(c) if self.meta.get("match_level") else None
        if db is None:
            return c
        out = self.cache_dir / "match" / f"{g.hashlib.sha1(f'{g._stamp(c)}|{db}'.encode()).hexdigest()[:16]}.wav"
        if not out.exists():  # ponytail: never pruned (_prune globs the cache's own WAVs); one small copy per candidate and gain
            import numpy as np
            w = g.read_wav(c)
            x = np.asarray(w.channels if len(w.channels) > 1 else w.channels * 2, float) * (256 if w.out_bits == 8 else 1)
            x = np.clip(np.round(x * 10 ** ((db - g.MATCH_PAD) / 20)), -32768, 32767).astype("<i2")
            out.parent.mkdir(exist_ok=True)
            g._atomic(out, g.wav_bytes(x[:2].T.tobytes(), w.rate))
        return str(out)

    def meter_key(self):
        g = _gui()
        return g.hashlib.sha1(f"{self.ckey()}|{g.json.dumps(self.mix(), sort_keys=True)}".encode()).hexdigest()[:16]

    def measured(self, path):
        g = _gui()
        try:
            st = g.Path(path).stat()
            stamp = (st.st_mtime, st.st_size)
        except OSError:
            stamp = None
        with self._measure_guard:
            if path in self.meas and self.meas_stamp.get(path) == stamp:
                return self.meas[path]
        try:
            res = g.measure(path)
        except (OSError, ValueError) as e:
            res = {"error": str(e)}
        with self._measure_guard:
            self.meas_stamp[path] = stamp
            self.meas[path] = res
            return res

    def queue_all(self):
        g = _gui()
        with self.lock:
            for c in [None, *self.cands()]:  # the song as it is first, then the candidates
                k = self.key(c)
                if k not in self.renders:
                    f = self.cache_dir / f"{k}.wav"
                    if f.exists():
                        self.renders[k] = {"status": "ready", "file": str(f), "error": None, "peak": g._peak(f.read_bytes()[44:])}
                    else:
                        self.renders[k] = {"status": "queued", "file": str(f), "error": None}
                        self._put(1 if c == self.want else 2 if c is None else 3, (k, c))
            mk = self.meter_key()
            if self.facts and (not self.meters or self.meters["key"] != mk):
                self.meters = {"key": mk, "status": "queued", "levels": None, "mix": self.mix(), "error": None}
                self._put(4, ("meters", mk))

    def compiled_it(self, cand=None, whole=False):
        """The tryout section (`whole`: the whole song) compiled with `cand` in the slot (None: the song as it is), memoised
        per compile key."""
        g = _gui()
        with self.lock:
            inst = g.copy.deepcopy(self.mix().get("instrument") or {})
            if whole and not cand and self.it and self.it_stamps == (self._stamps or "|".join(g._stamp(f) for f in self.files)) and not any(int(n) in (self.song.get("instruments") or {}) for n in inst):
                return self.it  # the song as reload compiled it: the same bytes as compiling it again from the dict
            ck = self.ckey(cand) + ("|whole" if whole else "")
            hit = self.compiled.get(ck)
            if hit is not None:
                return hit
            span = None
            if not whole and self.orders and self.facts:
                a, b = self.orders
                playable = self.facts['orders']
                if not 0 <= a < b <= len(playable):
                    raise ValueError('Selected order range is no longer valid')
                span = (playable[a]['order'], playable[b-1]['order']+1)
            base, slot = g.api.tryout_song(self.song, span, compiled=self.mod), self.slot
        for n, edit in inst.items():
            if int(n) in (base.get("instruments") or {}):
                base["instruments"][int(n)] = g.voice_entry(base["instruments"][int(n)], edit)
        if cand:
            g.api.swap_sample(base, slot, g.Path(cand).resolve())
        it = g.api.compile_song(base, self.base_dir)[0]
        with self.lock:  # several workers: the memo changes under the lock only
            while len(self.compiled) >= 8:
                self.compiled.pop(next(iter(self.compiled)))
            self.compiled[ck] = it
        return it

    def live_it(self):
        """What the live engine plays: the whole song as it is now with the unwritten mix (faders patched into the header,
        the instrument panel compiled in); mutes are the engine's own."""
        g = _gui()
        return g.patch_it(self.compiled_it(whole=True), (), self.mix())

    def retry(self, path):
        with self.lock:
            k = self.key(path)
            self.renders[k] = {"status": "queued", "file": str(self.cache_dir / f"{k}.wav"), "error": None}
            self._put(1, (k, path))

    def _worker(self):
        g = _gui()
        while not self.closed:
            job = self.jobs.get()[2]
            if job[0] == "close":
                return
            if job[0] in ("export", "build", "meters", "recipe", "fetch", "synthesis"):
                try:
                    if job[0] == 'export':
                        from .export import run
                        run(job[1], g._encode)
                    elif job[0] == "build":
                        self._build(job[1])
                    elif job[0] == "meters":
                        self._meters(job[1])
                    elif job[0] == "synthesis":
                        g.agent.agent_sounds.render_job(self, job[1])
                    elif job[0] == "recipe":
                        self._recipe_render(*job[1])
                    else:
                        self._fetch_synth(job[1])
                except Exception as e:  # noqa: BLE001 - what a job's own handler did not expect: it fails alone, the worker goes on
                    self._job_failed(job, f"{type(e).__name__}: {e}")
                continue
            k, cand = job
            with self.lock:
                if self.renders.get(k, {}).get("status") != "queued":
                    continue
                if self.key(cand) != k:  # settings changed since queueing; queue_all has queued the current key
                    self.renders.pop(k, None)
                    continue
                self.renders[k]["status"] = "rendering"
                silenced, mix, slot = self.silenced(), self.mix(), self.slot
                db = self.match_db(cand) if cand and self.meta.get("match_level") else None
            try:
                if self.mod is not None and self.mod.native_score is not None:
                    bundle = self.prepared_playback(g.RATE * 2, cand)
                    data, gain, plan = bundle['backing_it'], bundle['gain'], bundle['plan']
                else:
                    data, gain, plan = g.patch_it(self.compiled_it(cand), silenced, mix), 1.0, None
                    if db:
                        data, gain = g.match_level(data, slot, db)
                if plan is not None and bundle.get('snapshot') is not None:
                    from .export import render
                    pcm = render(bundle['snapshot'], cancel=lambda: self.closed or self.key(cand) != k)
                else:
                    with g.LoadedModule(data, rate=g.RATE, oversample=2, plan=plan) as lm:
                        pcm = lm.render(g.RATE)
                if gain != 1.0:
                    pcm = g.scale_pcm(pcm, gain)
                out = self.cache_dir / f"{k}.wav"
                g._write_pcm(out, pcm)
                with self.lock:
                    if self.key(cand) != k:
                        self.renders.pop(k, None)
                        continue
                    self.renders.setdefault(k, {"file": str(out), "error": None}).update(status="ready", file=str(out), peak=g._peak(pcm))
                if cand is None or cand == self.want:
                    g.mix_numbers(out)  # measured now, so the page's next poll does not wait for it
                self._prune()
            except Exception as e:  # noqa: BLE001 - shown in the UI, worker must survive
                with self.lock:
                    self.renders.setdefault(k, {"file": str(self.cache_dir / f"{k}.wav")}).update(status="failed", error=f"{type(e).__name__}: {e}")

    def _job_failed(self, job, error):
        """The job ends in its own failed state with the message, as the page shows it."""
        g = _gui()
        g._log.exception("A %s job failed", job[0])
        error = g.logged(error)
        with self.lock:
            if job[0] == "export":
                job[1]["result"].update(status="failed", error=error)
            elif job[0] == "build":
                self.build = {"status": "failed", "error": error}
            elif job[0] == "meters" and self.meters:
                self.meters.update(status="failed", error=error)
            elif job[0] in ("recipe", "fetch") and self.recipe_job:
                self.recipe_job.update(status="failed", error=error)
            elif job[0] == "synthesis":
                job[1].update(status="failed", error=error)

    def _meters(self, mk):
        g = _gui()
        with self.lock:
            if not self.meters or self.meters["key"] != mk or not self.facts:
                return
            self.meters["status"] = "measuring"
            mix, nch = self.meters["mix"], len(self.facts["channels"])
        try:
            snapshot = None
            if self.mod is not None and self.mod.native_score is not None:
                if self.orders:
                    from .export import snapshot as export_snapshot
                    with self.lock:
                        base, region = g.copy.deepcopy(self.song), self._order_region(self.orders)
                    snapshot = export_snapshot(base, self.base_dir, region=region, mix=mix, tail=0)
                    data, plan = snapshot['render_it'], snapshot['plan']
                else:
                    bundle = self.prepared_playback(g.RATE, whole=True)
                    data, plan = bundle['backing_it'], bundle['plan']
            else:
                data, plan = g.patch_it(self.compiled_it(), (), mix), None
            levels = g.channel_levels(data, nch, cancel=lambda: self.meters["key"] != mk,
                                    plan=plan, snapshot=snapshot)
            with self.lock:
                if levels is not None and self.meters["key"] == mk:
                    self.meters.update(status="ready", levels=levels)
        except Exception as e:  # noqa: BLE001
            with self.lock:
                if self.meters["key"] == mk:
                    self.meters.update(status="failed", error=f"{type(e).__name__}: {e}")

    def _prune(self, keep=60, limit=None):
        """Every mute or fader change leaves a render in the cache: keep the newest `keep` WAVs and, of those, no more
        than `limit` bytes (CACHE_BYTES; the newest always stays), re-queue what is current."""
        g = _gui()
        limit = g.CACHE_BYTES if limit is None else limit
        with self.lock:
            wavs = []
            for p in self.cache_dir.glob("*.wav"):
                try:
                    s = p.stat()
                except FileNotFoundError:
                    continue
                wavs.append((s.st_mtime, s.st_size, p))
            total = 0
            for i, (_, size, p) in enumerate(sorted(wavs, reverse=True)):
                total += size
                if i >= keep or (i and total > limit):
                    p.unlink(missing_ok=True)
                    self.renders.pop(p.stem, None)
            self.queue_all()
