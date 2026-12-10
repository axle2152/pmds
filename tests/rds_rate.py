#!/usr/bin/env python3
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
Why not send RDS's own rate on the carrier's phase? What the data alone puts in the audio.

    python tests/rds_rate.py

A calculation for the specification's Appendix B, numpy only, a few seconds, not part of the
self-test. It compares PMDS as it is (93.75 bit/s, 8.6 degrees) with RDS's 1187.5 bit/s at
8.6 degrees, and at 30.6 degrees, which gives each bit the same energy as today. Each is one
sine cycle of phase per bit, random bits, a steady carrier and no program, through:
  synchronous detector   the output follows cos(phase): a tone at twice the bit rate
  envelope detector      after an IF filter of three tuned stages, -6 dB at +/-2.5 kHz,
                         centred 500 Hz and 1 kHz off the carrier (spec section 10)
  two night paths        0.3 ms apart, the second 6 dB down, over 24 phases between them,
                         read by an envelope detector
Levels are dB relative to 100% modulation over 50 Hz to 5 kHz, plain and A-weighted. For
today's PMDS this gives the -45 dB synchronous-detector tone and mistuned-radio figures inside
the ranges of spec section 10.
"""
import numpy as np

SEED = 5


def a_weight(f):
    """The A-weighting curve (IEC 61672), as a gain."""
    f = np.maximum(np.abs(f), 1e-3)
    ra = (12194.0 ** 2 * f ** 4 / ((f ** 2 + 20.6 ** 2) * np.sqrt((f ** 2 + 107.7 ** 2) * (f ** 2 + 737.9 ** 2))
                                   * (f ** 2 + 12194.0 ** 2)))
    return ra * 10 ** (2.0 / 20)


def phase(rng, rate, dev_deg, fs, secs=20):
    """One sine cycle of phase per bit: up then down for a 1, the reverse for a 0."""
    n = int(round(fs / rate))
    assert abs(fs / rate - n) < 1e-9, 'the sample rate must be a whole multiple of the bit rate'
    bits = rng.integers(0, 2, int(secs * rate))
    cycle = np.sin(2 * np.pi * np.arange(n) / n)
    return np.radians(dev_deg) * np.repeat(2 * bits - 1, n) * np.tile(cycle, len(bits))


def level(y, fs):
    """AC level of audio (carrier = 1) in dB relative to 100% modulation: (plain, A-weighted)."""
    y = y - y.mean()
    spec = np.fft.rfft(y)
    f = np.fft.rfftfreq(len(y), 1.0 / fs)
    band = (f >= 50) & (f <= 5000)
    full = len(y) ** 2 / 4.0                        # a sine of 100% modulation, the same scaling
    p = np.sum(np.abs(spec[band]) ** 2)
    pa = np.sum((np.abs(spec[band]) * a_weight(f[band])) ** 2)
    return 10 * np.log10(p / full + 1e-30), 10 * np.log10(pa / full + 1e-30)


def if_filter(s, fs, off_hz, half_width=2500.0, stages=3):
    """Tuned stages, -6 dB at +/-half_width overall, centred off_hz from the carrier."""
    f = np.fft.fftfreq(len(s), 1.0 / fs)
    b = half_width / np.sqrt(0.5 ** (-2.0 / stages) - 1)
    return np.fft.ifft(np.fft.fft(s) / (1 + 1j * (f - off_hz) / b) ** stages)


def measure(rng, rate, dev_deg, fs):
    s = np.exp(1j * phase(rng, rate, dev_deg, fs))
    out = {'sync': level(np.real(s), fs)}
    for off in (500, 1000):
        e = np.abs(if_filter(s, fs, off))
        out['off%d' % off] = level(e / e.mean(), fs)
    d = int(round(0.3e-3 * fs))
    night = []
    for phi in np.linspace(0, 2 * np.pi, 24, endpoint=False):
        e = np.abs(s[d:] + 0.5 * np.exp(1j * phi) * s[:-d])
        night.append(level(e / e.mean(), fs))
    out['night'] = tuple(np.median(np.array(night), axis=0))
    out['snr'] = 20 * np.log10(np.radians(dev_deg)) + 10 * np.log10(10000.0 / rate)
    return out


def main():
    rng = np.random.default_rng(SEED)
    cases = [('93.75 bit/s, 8.6 deg', 93.75, 8.6, 48000),
             ('1187.5 bit/s, 8.6 deg', 1187.5, 8.6, 47500),
             ('1187.5 bit/s, 30.6 deg', 1187.5, 30.6, 47500)]
    res = [(name, measure(rng, rate, dev, fs)) for name, rate, dev, fs in cases]
    rows = [('Synchronous detector', 'sync'),
            ('Envelope detector, IF filter 500 Hz off centre', 'off500'),
            ('Envelope detector, IF filter 1 kHz off centre', 'off1000'),
            ('Envelope detector, two night paths (median)', 'night')]
    print('Data alone, dB relative to 100% modulation, A-weighted (plain in brackets)\n')
    print('%-48s' % '' + ''.join('%-26s' % name for name, _ in res))
    for label, key in rows:
        print('%-48s' % label + ''.join('%-26s' % ('%6.1f  (%6.1f)' % (r[key][1], r[key][0])) for _, r in res))
    print('%-48s' % 'Data SNR against C/N in 10 kHz' + ''.join('%-26s' % ('%+6.1f dB' % r['snr']) for _, r in res))
    print('\nTwo equal night paths 0.3 ms apart put a null %.0f Hz from the carrier.' % (1 / (2 * 0.3e-3)))


if __name__ == '__main__':
    main()
