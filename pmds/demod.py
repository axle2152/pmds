# Copyright 2026 Michael Foley
# SPDX-License-Identifier: Apache-2.0
#
# Licensed under the Apache License, Version 2.0 (the "License"); you may not use this file
# except in compliance with the License. You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software distributed under the
# License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND,
# either express or implied. See the License for the specific language governing permissions
# and limitations under the License.
"""
PMDS demodulator: bits from the carrier's phase, then the framer, with no GNU Radio dependency.

Input: complex baseband with the carrier locked onto the real axis (a slow, about 1 Hz carrier
PLL ahead of this, then low-passed to about +/-500 Hz and decimated to fs). BPSK at 93.75
bit/s only; other rates and modulations are on the experimental-qpsk branch.

The carrier's phase is measured against a local carrier reference (averaged over 4 bits
centred on the sample, so fading faster than the 1 Hz PLL can follow is taken out, and the
program's own AM doesn't multiply what's left). Then the program's leak is taken out:
multipath, or another station's carrier on the channel, turns some of the program's bass into
phase, right in the data's band. The receiver has the program (the envelope), so over a few
bits at a time it finds how much of the envelope and of its slope shows in the phase, and
subtracts that. Then a matched filter for the one-sine-per-bit biphase, bit timing from the
phase with the most matched-filter energy (tracks clock drift between the transmitter and the
receiver, either way), then block sync on the offset words (following bit slips from dropped
samples or timing jumps), single-bit correction where the block type is known, and the group
fields (pmds.framer). cn_db() gives the C/N the data sees. set_strict(True) turns the
correction off.
"""
import math

import numpy as np

from .codec import BIT_RATE
from .framer import CompactFramer


class Demodulator:
    """Station data from the carrier-locked channel at fs (complex, carrier on the real axis).
    The matched filter's template is zero-mean, so a slow phase error left by the carrier PLL
    barely registers. bit_rate is there so an old script asking for another rate is told why
    it can't have one."""

    E_ALPHA   = 1 / 16.0      # timing energy average, per bit
    SWITCH    = 1.15          # another timing phase must beat the current one by this much
    LEVEL_A   = 0.05          # data level / SNR average, per bit
    ENV_FLOOR = None          # normalize by the envelope, not below this share of the carrier (None: by the carrier)
    LOCAL_BITS = 4            # carrier reference averaged over this many bits (0: the slow 1 s average)
    CANCEL_BITS = 8           # the program's leak is fitted and removed over this many bits (0: not at all)
    CANCEL_RIDGE = 1e-4       # keeps the fit quiet when there is no program to fit
    CANCEL_FLOOR = 0.05       # a fit that explains less of the phase's power than this share is noise

    def __init__(self, fs=6000, bit_rate=BIT_RATE):
        if float(bit_rate) != BIT_RATE:
            raise ValueError('PMDS runs at %g bit/s only (asked for %g); other rates are on the '
                             'experimental-qpsk branch' % (BIT_RATE, float(bit_rate)))
        self.fs, self.bit_rate = float(fs), BIT_RATE
        self.spb = int(round(self.fs / self.bit_rate))
        n = self.spb
        self._tmpl = np.sin(2 * np.pi * np.arange(n) / n) / (n / 2.0)   # a clean bit reads +/- its peak phase
        self._reset_req = False
        self.log = None                           # optional log(framer, kind, fields) per group
        self._n, self._t = 0, None                # the clock, which the framer reads as it starts
        self.compact = CompactFramer(self)
        self.framers = (self.compact,)
        self._clear()

    def reset(self):
        """Forget everything (retune). Safe from any thread: done at the next work()."""
        self._reset_req = True

    def set_strict(self, on):
        for f in self.framers:
            f.strict = bool(on)

    def _clear(self):
        self._reset_req = False
        self._hist = np.zeros(self.spb - 1)
        self._c = None                           # slow carrier phasor (what the PLL leaves)
        self._L = max(2, int(self.LOCAL_BITS or 1) * self.spb)
        self._zh = np.zeros(self._L, np.complex128)
        self._W = max(2, int(self.CANCEL_BITS or 1) * self.spb)
        self._eh = np.ones(self._W + 1)           # envelope and phase, the last W samples
        self._th_h = np.zeros(self._W)
        self._E = [0.0] * self.spb                # matched-filter energy at each timing phase
        self._best, self._n, self._last = 0, 0, -10 ** 9   # _n: samples so far, the clock
        self._t = None                                # time of the bit being decided, if any
        self._amp, self._var = 0.0, 1.0
        for f in self.framers:
            f.reset()

    # ---- the framer and its fields ----
    def best(self):
        return self.compact

    # the framer's fields, so a decoder reads like a framer
    synced = property(lambda self: self.best().synced)
    pi = property(lambda self: self.best().pi)
    ps = property(lambda self: self.best().ps)
    rt = property(lambda self: self.best().rt)
    pty = property(lambda self: self.best().pty)
    tp = property(lambda self: self.best().tp)
    ta = property(lambda self: self.best().ta)
    alert = property(lambda self: self.best().alert)
    groups = property(lambda self: self.best().groups)
    last_group_t = property(lambda self: self.best().last_group_t)

    def rate(self):
        return self.best().rate()

    def bler(self):
        return self.best().bler()

    def fixed(self):
        return self.best().fixed()

    def now(self):
        """Seconds of signal so far; while bits are being decided, the time of the bit itself."""
        t = self._t
        return t if t is not None else self._n / self.fs

    def dev_deg(self):
        return math.degrees(self._amp)

    def snr_db(self):
        return 10 * math.log10(max(self._amp ** 2, 1e-12) / max(self._var, 1e-12))

    def cn_db(self):
        """Carrier-to-noise in 10 kHz as the data sees it, worked back from the data SNR:
        noise inside the data's own band counts, a quiet band elsewhere doesn't. The data SNR
        is C/N (10 kHz) + 20 log10(deviation in rad) + 10 log10(10 kHz x bit time), within
        about 0.5 dB in simulation from 6 to 20 dB C/N. None while the deviation is unknown."""
        dev = math.radians(self.dev_deg())
        if dev < math.radians(0.5):
            return None
        return self.snr_db() - 20 * math.log10(dev) - 10 * math.log10(1e4 / self.bit_rate)

    # ---- signal ----
    def process(self, z):
        """Feed the next samples (complex, carrier on the real axis, at fs). Returns how
        many were taken, which is all of them."""
        if self._reset_req:
            self._clear()
        z = np.asarray(z).astype(np.complex128)
        m = len(z)
        if m == 0:
            return 0
        mean = complex(np.mean(z))
        if self._c is None:
            self._c = mean if abs(mean) > 0 else 1.0 + 0j
        self._c += (1 - math.exp(-m / self.fs)) * (mean - self._c)        # about 1 s
        zc = z * np.conj(self._c)
        if self.LOCAL_BITS:
            # the carrier measured locally, over a few whole bits (a bit's phase swing averages
            # out), so fast fading phase the 1 Hz PLL can't follow is taken out here
            L = self._L
            zz = np.concatenate((self._zh, z))
            cs = np.concatenate(([0j], np.cumsum(zz)))
            ref = (cs[L:L + m] - cs[:m]) / L                     # mean of the L samples before ...
            zd = zz[L // 2:L // 2 + m]                           # ... centred on this one
            self._zh = zz[len(zz) - L:]
            u = zd * np.conj(ref) / np.maximum(np.abs(ref) ** 2, 1e-6 * abs(self._c) ** 2)
            th = u.imag                                          # the phase; u.real is the envelope
            if self.CANCEL_BITS:
                th = self._cancel(u.real, th)
        elif self.ENV_FLOOR:
            # the quadrature over the envelope: sin(phase). The program's own AM no longer
            # multiplies whatever phase error the PLL leaves; in a trough the floor keeps it
            # from spinning the way the bare phase angle would.
            ac = abs(self._c)
            th = zc.imag / (np.maximum(np.abs(z), self.ENV_FLOOR * ac) * max(ac, 1e-10))
        else:
            # the quadrature over the carrier: envelope x sin(phase)
            th = zc.imag / max(abs(self._c) ** 2, 1e-20)
        buf = np.concatenate((self._hist, th))
        self._hist = buf[len(buf) - (self.spb - 1):]
        mf = np.correlate(buf, self._tmpl, 'valid')                          # bit ending at each sample
        self._timing(mf.tolist())
        return m

    def _timing(self, mf):
        """Bit timing, one matched-filter output (the bit ending at that sample) at a time.
        Each timing phase keeps its energy averaged over about 16 bits. The bit is decided at
        the current phase, and only then are the phases compared: the current phase's average
        has just taken in this bit, so every other phase's is older. Compared at any other
        moment, some phase's average would be fresher than the current one's, and a burst of
        energy (two carriers on the channel beating) reaches it first: a phase half a bit away
        then looks better for one bit, the timing goes there and back, and a bit is added or
        dropped each time. A new phase is taken at its next turn at least half a bit after the
        last decision: earlier by up to half a bit (a transmitter clock a little fast), its
        bit comes up to a bit sooner; later, it waits for the next bit."""
        spb, half, a, sw, fs = self.spb, self.spb // 2, self.E_ALPHA, self.SWITCH, self.fs
        E, n, best, last = self._E, self._n, self._best, self._last
        for v in mf:
            j = n % spb
            E[j] += a * (v * v - E[j])
            if j == best and n - last >= half:        # never two bits closer than half a bit
                last = n
                self._t = n / fs
                self._bit(v)
                k = max(range(spb), key=E.__getitem__)
                if E[k] > sw * E[best]:
                    best = k
            n += 1
        self._n, self._best, self._last = n, best, last
        self._t = None

    def _cancel(self, env, th):
        """Take the program's leak out of the phase. Over a window of CANCEL_BITS bits centred
        on each sample, fit the phase by least squares to the envelope and to the envelope's
        slope (a leak that depends on frequency, as two paths make it, shows as slope), and
        subtract the fit. With no leak the fit still explains a few percent of the phase's
        power, by chance, and subtracting that only adds noise (it cost 4% of groups at 3 dB
        C/N). So a fit that explains less than CANCEL_FLOOR of the power is not used at all,
        and one that explains twice that or more is used in full.
        Costs CANCEL_BITS / 2 bits of delay."""
        W, m = self._W, len(th)
        e = np.concatenate((self._eh, env))
        t = np.concatenate((self._th_h, th))
        self._eh, self._th_h = e[len(e) - (W + 1):], t[len(t) - W:]
        d = np.diff(e) * (self.fs / 600.0)                # the slope, scaled to match e near 100 Hz
        e = e[1:]

        def mean(x):                                      # window i covers samples i .. i + W - 1
            cs = np.concatenate(([0.0], np.cumsum(x)))
            return (cs[W:W + m] - cs[:m]) / W
        me, md, mt = mean(e), mean(d), mean(t)
        see = mean(e * e) - me * me + self.CANCEL_RIDGE
        sdd = mean(d * d) - md * md + self.CANCEL_RIDGE
        sed = mean(e * d) - me * md
        set_, sdt = mean(e * t) - me * mt, mean(d * t) - md * mt
        det = see * sdd - sed * sed
        k1, k2 = (set_ * sdd - sdt * sed) / det, (sdt * see - set_ * sed) / det
        told = k1 * set_ + k2 * sdt                       # how much of the phase's power the fit explains
        share = told / np.maximum(mean(t * t) - mt * mt, 1e-30)
        keep = np.clip(share / self.CANCEL_FLOOR - 1.0, 0.0, 1.0)   # none below the floor, all from twice it
        c = W // 2                                        # the sample in the middle of each window
        return t[c:c + m] - keep * (k1 * (e[c:c + m] - me) + k2 * (d[c:c + m] - md))

    def _bit(self, v):
        a = abs(v)
        self._amp += self.LEVEL_A * (a - self._amp)
        self._var += self.LEVEL_A * ((a - self._amp) ** 2 - self._var)
        bit = 1 if v > 0 else 0
        for f in self.framers:
            f.push(bit)
            f.alert_tick()
