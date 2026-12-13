"""Local conditioning repair for the pinned 100 fps Pallas RVC pipeline.

All spectral checks are on the isolated *input*, before the user's transpose.
Nothing here replaces the singer, retriever, formants or notes globally.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

SR = 16000
HOP = 160


def runs(mask):
    edges = np.flatnonzero(np.diff(np.r_[False, mask, False]))
    return edges.reshape(-1, 2)


@dataclass
class PitchPlan:
    hz: np.ndarray
    slips: np.ndarray
    unvoiced: np.ndarray

    @property
    def changed(self):
        return self.slips | self.unvoiced


def _support(audio, indices, low, high):
    """Require independent harmonics, not just the shared partial of two voices.

    E.g. a 350 Hz harmony and 525 Hz lead both have energy at 1050 Hz.
    Score 525 and 1575 separately: a strong third harmonic of a *single*
    350 Hz singer is not evidence of an erroneous drop.
    """
    offsets = np.arange(-480, 480)
    frames = audio[indices[:, None] * HOP + offsets + 480]
    spectrum = np.abs(np.fft.rfft(frames * np.hanning(960), n=2048))
    harm = np.arange(1, 6)
    rows = np.arange(len(indices))[:, None, None]

    def partials(f):
        centers = np.rint(f[:, None] * harm * 2048 / SR).astype(int)
        bins = centers[:, :, None] + np.arange(-4, 5)
        peaks = spectrum[rows, bins]
        freq = (centers + peaks.argmax(axis=2) - 4) * SR / 2048
        return peaks.max(axis=2), freq / harm

    lo, _ = partials(low)
    hi, pitch = partials(high)
    # Only odd/even harmonics that distinguish the hypotheses may vote.
    relative = high[:, None] / low[:, None] * harm
    unique = np.abs(relative - np.rint(relative)) > .18
    independent = hi * unique
    strong = independent > np.maximum(hi.max(axis=1, keepdims=True) * .065, .01)
    evidence = (
        (strong.sum(axis=1) >= 2)
        & (hi[:, :3].max(axis=1) > lo[:, :2].max(axis=1) * 1.12)
        & (independent.max(axis=1) > lo[:, :2].max(axis=1) * .34)
    )
    # A genuine octave below contains odd partials. Without them only allow
    # a brief, two-sided tracker hiccup (never a sustained octave change).
    octave = np.abs(high / low - 2.) < .07
    evidence[octave] = (
        (lo[octave, ::2].max(axis=1) < hi[octave, 0] * .14)
        & (hi[octave, 0] > .05)
    )
    weighted = hi ** 2
    return evidence, (pitch * weighted).sum(axis=1) / (weighted.sum(axis=1) + 1e-12)


def _slips(raw, audio):
    """Follow a nearby high note only through an evidenced lower-line switch."""
    result = raw.copy()
    for direction in (1, -1):
        f = raw[::direction]
        high, low = f[:-1], f[1:]
        candidates = np.flatnonzero(
            (high >= 300) & (high <= 1050) & (low >= 155)
            & (high > low * 1.16) & (high < low * 2.07)
        )
        for edge in candidates:
            begin = edge + 1
            # Stable lead on at least one side, never an isolated high spike.
            anchor = f[max(0, begin - 4):begin]
            if len(anchor) < 3 or np.ptp(anchor[-3:]) > .075 * f[edge]:
                continue
            base = np.median(anchor[-3:])
            if abs(f[edge] / base - 1) > .06:
                continue
            tail = f[begin:begin + 76]
            below = (tail < base / 1.12) & (abs(tail / f[begin] - 1) < .20)
            # One or two good frames can split a long error. Bridge for
            # detection, but never replace the good frames themselves.
            lead = abs(tail / base - 1) < .06
            gap = np.zeros(len(tail), bool)
            gap[1:-1] = below[:-2] & lead[1:-1] & below[2:]
            pair = below[:-3] & lead[1:-2] & lead[2:-1] & below[3:]
            gap[1:-2] |= pair
            gap[2:-1] |= pair
            outside = np.flatnonzero(~(below | gap))
            n = int(outside[0]) if len(outside) else len(tail)
            if not n or n > 75:
                continue
            after = f[begin+n:begin+n+3]
            returns = len(after) == 3 and np.all(abs(after / base - 1) < .075)
            ratio = base / np.median(tail[:n])
            if ratio > 1.75 and (n > 8 or not returns):
                continue
            # A one-sided correction requires a clear sustained competing
            # voice and a note ending, rather than merely the next pitch step.
            if not returns and (n < 5 or not np.any(f[begin+n:begin+n+6] == 0)):
                continue
            start = begin if direction == 1 else len(raw) - begin - n
            idx = np.arange(start, start + n)[~gap[:n][::direction]]
            if np.any(result[idx] != raw[idx]):
                continue
            # Preserve the slope through a real attack. Isolated correct
            # frames are useful interior anchors for the spectral search.
            end = np.median(after) if returns else base
            if len(after) and abs(after[0] / base - 1) < .10 and not returns:
                end = after[0]
            inner = np.flatnonzero(gap[:n])
            goal = np.interp(np.arange(n), np.r_[-1, inner, n], np.r_[base, tail[inner], end])
            goal = goal[~gap[:n]][::direction]
            ok, measured = _support(audio, idx, raw[idx], goal)
            # Keep measured vibrato, and do not extrapolate into an
            # unsupported attack/release or across a long missing region.
            support = ok & (abs(measured / goal - 1.) < .05)
            if support.mean() < .55:
                continue
            first, last = np.flatnonzero(support)[[0, -1]]
            core = slice(first, last+1)
            if (not returns or n > 10) and support[core].mean() < .75:
                continue
            if np.diff(idx[support]).max(initial=0) > 5:
                continue
            track = np.interp(idx[core], idx[support], measured[support])
            result[idx[core]] = .25 * goal[core] + .75 * track
    return result


def plan_pitch(raw, samples, *, pad_frames=0):
    """Locate breaks and unvoiced consonants erased by upstream interpolation."""
    raw = np.asarray(raw, dtype=np.float64)
    if raw.ndim != 1 or not np.isfinite(raw).all() or np.any(raw < 0):
        raise ValueError("Invalid raw RMVPE track")
    if len(samples) < (len(raw) - 1) * HOP:
        raise ValueError("RMVPE track exceeds audio length")
    padded = np.pad(samples, 480)
    hz = _slips(raw, padded)
    unvoiced = np.zeros(len(raw), bool)
    # Do not pulse breath/noise or pass it fully through the retrieval index.
    # Leave 10/20 ms estimator holes and low-level silence alone. Reject a
    # lost-but-still-periodic vowel instead of turning it into a consonant.
    for i, j in runs(raw == 0):
        if j-i < 3:
            continue
        for k in range(i, j, 256):
            idx = np.arange(k, min(j, k+256))
            frames = padded[idx[:, None]*HOP + 480 + np.arange(-240, 240)]
            mag = np.abs(np.fft.rfft(frames, n=1024))
            corr = np.fft.irfft(mag**2, n=1024)
            # Normalize for the decreasing overlap at longer periods. A
            # periodic low voice must not trip the detector just because
            # only one complete cycle fits in the analysis window.
            lags = np.arange(15, 321)  # ~50–1067 Hz
            sums = np.cumsum(frames.astype(float)**2, axis=1)
            norm = np.sqrt(sums[:, -1-lags] * (sums[:, -1:] - sums[:, lags-1]))
            periodic = (corr[:, lags] > .65 * np.maximum(1e-9, norm)).any(axis=1)
            unvoiced[idx] = (corr[:, 0] > 480 * .001**2) & ~periodic
    for i, j in runs(unvoiced):
        if j-i < 3:
            unvoiced[i:j] = False
    if pad_frames:
        real = slice(pad_frames, -pad_frames)
        hz, raw, unvoiced = hz[real], raw[real], unvoiced[real]
    return PitchPlan(hz, hz != raw, unvoiced)


def corrected_f0(original, plan, key, pad_frames):
    """Update continuous and discrete features together, once, at the original key."""
    coarse, fine = (a.copy() for a in original)
    mask = plan.changed
    idx = pad_frames + np.flatnonzero(mask)
    hz = np.where(plan.unvoiced[mask], 0., plan.hz[mask] * 2**(key/12))
    fine[idx] = hz
    # Same 1..255 mel mapping as infer/vc/pipeline.py at 4338f12.
    lo, hi = np.log1p(np.array([50., 1100.])/700)
    bins = (np.log1p(hz/700) - lo) * 254 / (hi-lo) + 1
    coarse[idx] = np.rint(bins.clip(1, 255))
    return coarse, fine


def _align_edges(original, candidate, i, j, n):
    """One integer lag (≤2.5 ms), not a time warp. Avoid phase cancellation."""
    radius = min(n//4, i, len(candidate)-j)
    if not radius:
        return 0

    def correlation(start):
        x = original[start:start+n].astype(float)
        y = candidate[start-radius:start+n+radius].astype(float)
        x -= x.mean()
        energy = np.correlate(y*y, np.ones(n))
        norm = np.sqrt(np.dot(x, x)*energy)
        corr = np.correlate(y, x) / np.maximum(1., norm)
        return corr if corr.max() > .55 else np.zeros_like(corr)

    left, right = correlation(i), correlation(j-n)
    lags = np.arange(-radius, radius+1)
    score = np.minimum(left, right) + .35*(left + right) - .08*abs(lags)/radius
    best = score.argmax()
    return int(lags[best]) if score[best] > score[radius] + .10 else 0


def patch_pcm(original, candidate, changed, rate):
    """Copy only marked runs and a 10 ms crossfade. Never re-level the song."""
    if original.shape != candidate.shape or original.dtype != np.int16 or candidate.dtype != np.int16:
        raise ValueError("Expected matching RVC int16 renders")
    result = original.copy()
    # One frame of context for boundary fades, merging overlapping patches.
    mask = np.convolve(np.pad(changed, 1).astype(int), np.ones(3), mode="valid") > 0
    for a, b in runs(mask):
        i = max(0, round(a * rate / 100))
        j = min(len(original), round(b * rate / 100))
        if i >= j:
            continue
        n = min(rate // 100, (j-i)//2)
        w = np.ones(j-i)
        if n:
            ramp = np.sin(np.linspace(0., np.pi/2, n))**2
            w[:n], w[-n:] = ramp, ramp[::-1]
        lag = _align_edges(original, candidate, i, j, n)
        result[i:j] = np.rint(original[i:j]*(1-w) + candidate[i+lag:j+lag]*w)
    return result


def repair_chunk_clicks(pcm, joins, rate):
    """De-step known NSF joins only; no filtering, resampling or time shift.

    Each independent synthesis restarts the excitation phase. If both sides
    carry the same high note but the join has a unique slope outlier, spread
    only that excess step symmetrically across at most one millisecond.
    """
    result = pcm
    repaired = []
    for index, hz in joins:
        if not 300 <= hz <= 1100:
            continue
        period = round(rate / hz)
        span = 3 * period
        if index < span or index + span > len(pcm):
            continue
        x = pcm[index-span:index+span].astype(float)
        diff = np.diff(x)
        jump = diff[span-1]
        nearby = max(np.abs(diff[:span-1]).max(), np.abs(diff[span:]).max())
        if abs(jump) <= max(512, 3 * nearby):
            continue

        # Reject a consonant, a genuine onset, silence or a pitch change.
        def periodic(y):
            y = y - y.mean()
            a, b = y[:-period], y[period:]
            power = a @ a + b @ b
            return power > 0 and 2 * (a @ b) > .7 * power

        if not (periodic(x[:span]) and periodic(x[span:])):
            continue
        excess = jump - .5 * (diff[span-2] + diff[span])
        n = min(rate // 2000, period // 4)
        ramp = .25 * (1 - np.cos(np.linspace(0., np.pi, n)))
        patch = np.rint(x[span-n:span+n] + excess * np.r_[ramp, -ramp[::-1]])
        if (patch.min() < x.min() or patch.max() > x.max()
                or np.abs(np.diff(patch)).max() >= .5 * abs(jump)):
            continue
        if result is pcm:
            result = pcm.copy()
        result[index-n:index+n] = patch
        repaired.append(index / rate)
    if repaired:
        print("[RVC 拼接纠错] 高音断点（秒）：" +
              ", ".join(f"{t:.3f}" for t in repaired), flush=True)
    return result


class GuardedPitch:
    """Mixin for the pinned Pipeline. One instance per inference request.

    Keep the first render intact: changing even one F0 value shifts the phase
    of all later NSF pulses. A second pass uses the same random stream, and
    only its flagged sections are kept, *after* the upstream RMS/peak stages.
    """

    def get_f0(self, x, p_len, f0_up_key, f0_method):
        if self._replay:
            return self._fixed

        import os
        import torch
        from infer.rmvpe import RMVPE

        class Capture(RMVPE):
            def infer_from_audio(detector, audio, thred=0.03):
                raw = super().infer_from_audio(audio, thred=thred)
                detector.raw_hz = raw.copy()  # upstream interpolates in place
                return raw

        self.model_rmvpe = Capture(
            os.path.join(os.environ["rmvpe_root"], "rmvpe.pt"),
            is_half=self.is_half, device=self.device,
        )
        original = super().get_f0(x, p_len, f0_up_key, f0_method)
        pad = self.t_pad // self.window
        self._pitch_scale = 2 ** (f0_up_key / 12)
        self._plan = plan_pitch(self.model_rmvpe.raw_hz[:p_len], x, pad_frames=pad)
        self._plan.unvoiced &= original[1][pad:p_len-pad] > 0
        if self._plan.changed.any():
            self._fixed = corrected_f0(original, self._plan, f0_up_key, pad)
            self._cpu_state = torch.get_rng_state()
            if self._cuda:
                self._gpu_state = torch.cuda.get_rng_state(self.device)
        return original

    def vc(self, model, net_g, sid, audio0, pitch, pitchf, *args):
        pcm = super().vc(model, net_g, sid, audio0, pitch, pitchf, *args)
        if not self._replay:
            # The pinned pipeline cuts on frame boundaries. HuBERT can drop
            # a final frame on each chunk. The pitch cursor and PCM position
            # therefore advance on different clocks.
            n = pitch.shape[-1] - 2 * (self.t_pad // self.window)
            count = max(0, len(pcm) - 2 * self.t_pad_tgt)
            rendered = count // self._samples_per_frame
            if not 0 <= rendered <= n:
                raise ValueError("Unexpected RVC chunk length")
            if self._cursor >= 2:
                notes = self._plan.hz[self._cursor-2:self._cursor+2] * self._pitch_scale
                if len(notes) == 4 and notes.min() > 0 and notes.max() < 1.06 * notes.min():
                    self._joins.append((self._written, float(np.median(notes))))
            self._masks.append(self._plan.changed[self._cursor:self._cursor + rendered])
            self._written += count
            self._cursor += n
        return pcm

    def render(self, rate, *args):
        import torch

        self._replay = False
        self._cuda = str(self.device).startswith("cuda")
        self._samples_per_frame = self.t_pad_tgt // (self.t_pad // self.window)
        self._cursor = self._written = 0
        self._joins = []
        self._masks = []
        original = self.pipeline(*args)
        plan = self._plan
        spots = ", ".join(f"{a/100:.2f}–{b/100:.2f}" for a, b in runs(plan.slips)[:24])
        print(
            f"[RVC 局部纠错] 高音误跳候选 {plan.slips.sum()} 帧（秒：{spots or '无'}）；"
            f"恢复清音 {plan.unvoiced.sum()} 帧，每帧 10 ms。", flush=True,
        )
        if not self._masks:
            return original
        mask = np.concatenate(self._masks)
        if mask.any():
            self._replay = True
            with torch.random.fork_rng(devices=[self.device] if self._cuda else []):
                torch.set_rng_state(self._cpu_state)
                if self._cuda:
                    torch.cuda.set_rng_state(self._gpu_state, self.device)
                candidate = self.pipeline(*args)
            original = patch_pcm(original, candidate, mask, rate)

        # Only native-rate output has exact, single-sample join positions.
        if rate == self._samples_per_frame * 100:
            return repair_chunk_clicks(original, self._joins, rate)
        return original
