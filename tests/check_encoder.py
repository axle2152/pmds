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
check_encoder.py - does an encoder's output follow the specification?

    python tests/check_encoder.py --task                  # the assignment, to hand to whoever
                                                          # writes the encoder (a person or a model)
    python tests/check_encoder.py --reference ref.cf32    # the same script from the reference encoder
    python tests/check_encoder.py out.cf32 [--rate 48000] # check an encoder's output
    python tests/check_encoder.py out.wav                 # (or a stereo WAV: I left, Q right)

The assignment fixes one station and a 270 s script: two songs, then talk, then an emergency
alert two pages long, with the clock crossing minute edges. Every encoder that follows it makes
the same groups, give or take its own schedule, so the checker knows what each group must hold
and when. It reports PASS, WARN (a SHOULD, or something to look at) or FAIL (a SHALL) for:

  physical layer (section 3)  envelope untouched, deviation, one sine cycle per bit, phase
                              zero at bit boundaries, the bit rate within 50 ppm, the carrier
                              frequency unchanged, the data's power within +/-200 Hz
  blocks (section 4)          every block's check word, block order, polarity
  groups (sections 5 and 6)   every field against the script, reserved bits, the character
                              set, RadioText ends and A/B flags, RT+ tags
  schedule (section 7)        a core group in every 3, the whole name within 6 s, station ID
                              and AF list within 60 s, the clock within 20 s of each minute, RT+
                              twice within 30 s of a change
  alert (section 8)           flag and PTY in every core group, the level in every RadioText
                              group, pages of at most 64 characters broken between words, each
                              sent whole twice, extended groups paused, everything restored after
  a radio (section 9)         what the reference receiver shows at points through the script

Numpy and the pmds package only, no GNU Radio. Exit status 1 if anything failed.
"""
import argparse
import datetime
import math
import os
import sys
import wave

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from pmds import codec  # noqa: E402

# ---- the script --------------------------------------------------------------------------------
SECS = 270.0
PI, CALL, PTY, PS = 0x55E3, 'WAMD', 4, 'AM 1650'
FACILITY, ECC = 73977, 0xA0
AF = ((0, 95.5), (1, 750))                       # (band, MHz or kHz)
CLOCK0 = datetime.datetime(2026, 12, 18, 14, 59, 50, tzinfo=datetime.timezone.utc)
ZONE_H = -5                                      # local time zone, hours from UTC
TONE_HZ, TONE_M = 400.0, 0.5                     # the program: a 400 Hz tone at 50% modulation
RT_SCRIPT = (                                    # (from, RadioText, (artist, title) or None)
    (0.0, 'Beyoncé - Halo', ('Beyoncé', 'Halo')),
    (60.0, 'Mötley Crüe - Home Sweet Home', ('Mötley Crüe', 'Home Sweet Home')),
    (120.0, 'WAMD News at the top of the hour', None),
)
ALERT_ON, ALERT_OFF, ALERT_LEVEL = 160.0, 230.0, 2
ALERT_TEXT = ('Tornado warning for Fulton County until 9 PM. Take shelter now in a basement or an '
              'interior room on the lowest floor.')

TASK = """\
PMDS encoder test
=================

Write a PMDS encoder from the PMDS Draft Specification alone (the Markdown file you were given):
no other code, and no PMDS software or recordings. Then use it to make one recording of the
station script below, and send back the recording, the encoder's source code, and notes on
anything in the specification you had to guess, found unclear or think is wrong.

Output
------
- Complex baseband, the carrier at 0 Hz on the positive real (I) axis, as the specification's
  section 3 writes it: s(t) = A(t) exp(j theta(t)).
- A(t) is the station's envelope, which the data must leave as it is. For this test the
  program is a 400 Hz tone at 50% modulation: A(t) = 1 + 0.5 sin(2 pi 400 t), with t in
  seconds from the first sample.
- 270 seconds, sample rate 48000 Hz (6000 Hz is accepted too, if 100 MB is too large to send).
- File: raw interleaved 32-bit float, I then Q, little-endian (.cf32), or a 2-channel WAV
  (I left, Q right, 16-bit or 32-bit float). Any overall scale is fine (A(t) peaks at 1.5, so a
  16-bit WAV has to be scaled down). Say which rate you used.

The station
-----------
- PI 0x{pi:04X} (call letters {call}), PTY {pty}, TP 0, TA 0
- PS (station name) "{ps}"
- Station ID: FCC facility ID {facility}, extended country code 0x{ecc:02X} (USA)
- AF list: 95.5 MHz FM and 750 kHz AM
- Clock: the encoder's clock (GPS-disciplined, say) reads {clock0} UTC at t = 0, and the
  station's local time zone is UTC{zone:+d} hours.

The script (t in seconds from the first sample)
------------------------------------------------
- t = 0:    RadioText "{rt0}", an item: artist "{a0}", title "{t0}"
- t = 60:   RadioText "{rt1}", an item: artist "{a1}", title "{t1}"
- t = 120:  RadioText "{rt2}" (talk: no item on the air)
- t = 160:  the station's EAS equipment starts relaying an emergency alert (not a test), with
            this text: "{alert}"
- t = 230:  the alert ends, and the station's normal data returns.
- t = 270:  end of the recording.

Everything not given here (the group schedule, when each field goes out, how text is paged)
is for you to decide from the specification.
""".format(pi=PI, call=CALL, pty=PTY, ps=PS, facility=FACILITY, ecc=ECC,
           clock0=CLOCK0.strftime('%Y-%m-%d %H:%M:%S'), zone=ZONE_H,
           rt0=RT_SCRIPT[0][1], a0=RT_SCRIPT[0][2][0], t0=RT_SCRIPT[0][2][1],
           rt1=RT_SCRIPT[1][1], a1=RT_SCRIPT[1][2][0], t1=RT_SCRIPT[1][2][1],
           rt2=RT_SCRIPT[2][1], alert=ALERT_TEXT)

RATE = codec.BIT_RATE
FS6 = 6000                                       # the checker works at 6000 Hz, 64 samples a bit
SPB6 = 64
GSEC = 94 / RATE


def envelope(n, fs):
    return 1.0 + TONE_M * np.sin(2 * np.pi * TONE_HZ * np.arange(n) / fs)


def script_at(t):
    """(RadioText, item) the script has on the air at time t."""
    cur = RT_SCRIPT[0]
    for row in RT_SCRIPT:
        if t >= row[0]:
            cur = row
    return cur[1], cur[2]


# ---- the reference encoder on the script -------------------------------------------------------
def make_reference(path, fs=48000):
    from pmds.encoder import Encoder
    e = Encoder(samp_rate=fs, call=CALL, pty=PTY, ps=PS, rt=RT_SCRIPT[0][1], rt_file='',
                facility_id=FACILITY, af='95.5,750', alert_text=ALERT_TEXT)
    e.quiet = True
    zone = datetime.timezone(datetime.timedelta(hours=ZONE_H))
    done = [0]
    e.clock = lambda: (CLOCK0 + datetime.timedelta(seconds=done[0] / fs)).astimezone(zone)
    step = fs // 10
    n = int(SECS * fs)
    out = np.empty(n, np.complex64)
    for i in range(0, n, step):
        t = i / fs
        e.rt = script_at(t)[0]
        e.alert = ALERT_LEVEL if ALERT_ON <= t < ALERT_OFF else 0
        m = min(step, n - i)
        x = 1.0 + TONE_M * np.sin(2 * np.pi * TONE_HZ * (i + np.arange(m)) / fs)
        out[i:i + m] = e.modulate(x.astype(np.complex64))
        done[0] = i + m
    np.stack((out.real, out.imag), 1).astype('<f4').tofile(path)
    print('%s: the script from the reference encoder, %d Hz, %.0f s' % (path, fs, SECS))


# ---- reading -------------------------------------------------------------------------------------
def load(path, rate):
    if path.lower().endswith('.wav'):
        with wave.open(path, 'rb') as w:
            fs, ch, sw = w.getframerate(), w.getnchannels(), w.getsampwidth()
            raw = w.readframes(w.getnframes())
        if ch != 2:
            raise SystemExit('%s: a 2-channel WAV is needed (I left, Q right)' % path)
        a = np.frombuffer(raw, '<i2').astype(np.float64) / 32768.0 if sw == 2 else np.frombuffer(raw, '<f4')
        return a[0::2] + 1j * a[1::2], fs
    a = np.fromfile(path, '<f4').astype(np.float64)
    return a[0::2] + 1j * a[1::2], rate


def decimate(z, fs):
    """To 6000 Hz: a linear-phase low-pass (flat to about 2 kHz), every n-th sample, no delay."""
    if fs == FS6:
        return z
    k = fs // FS6
    N = 16 * k + 1
    m = np.arange(N) - (N - 1) / 2
    fc = 2500.0 / fs
    h = 2 * fc * np.sinc(2 * fc * m) * np.blackman(N)
    h /= h.sum()
    L = len(z) + N - 1
    nf = 1 << (L - 1).bit_length()
    y = np.fft.ifft(np.fft.fft(z, nf) * np.fft.fft(h, nf))[(N - 1) // 2:(N - 1) // 2 + len(z)]
    return y[::k]


# ---- the report ---------------------------------------------------------------------------------
class Report:
    def __init__(self):
        self.n = {'PASS': 0, 'WARN': 0, 'FAIL': 0}

    def section(self, title):
        print('\n%s' % title)

    def __call__(self, verdict, what, detail=''):
        self.n[verdict] += 1
        print('  %-4s  %s%s' % (verdict, what, ('  (%s)' % detail) if detail else ''))

    def check(self, ok, what, detail='', warn=False):
        self('PASS' if ok else ('WARN' if warn else 'FAIL'), what, detail)


# ---- physical layer ----------------------------------------------------------------------------
def bit_timing(th6):
    """Bit starts, from the matched filter's energy at each phase in 2 s windows, unwrapped and
    fitted with a line, so a bit rate a little off is followed without dropping a bit. Returns
    the first bit start (samples at 6000 Hz), the bit period (samples) and the fit's phases."""
    tmpl = np.sin(2 * np.pi * np.arange(SPB6) / SPB6)
    mf = np.correlate(th6, tmpl, 'valid')            # mf[k]: a bit starting at sample k
    W = 2 * FS6
    centres, phases = [], []
    for w0 in range(0, len(mf) - W, W):
        seg = mf[w0:w0 + W]
        E = np.array([np.sum(seg[(p - w0) % SPB6::SPB6] ** 2) for p in range(SPB6)])
        p = int(np.argmax(E))
        a, b, c = E[(p - 1) % SPB6], E[p], E[(p + 1) % SPB6]
        frac = 0.5 * (a - c) / (a - 2 * b + c) if (a - 2 * b + c) != 0 else 0.0
        centres.append(w0 + W / 2)
        phases.append(p + frac)
    ph = np.unwrap(np.array(phases) * 2 * np.pi / SPB6) * SPB6 / (2 * np.pi)
    slope, icept = np.polyfit(centres, ph, 1)
    period = SPB6 * (1 + slope)
    first = icept % SPB6
    resid = ph - (icept + slope * np.array(centres))
    return mf, first, period, float(np.max(np.abs(resid)))


def physical(R, z, fs):
    R.section('Physical layer (section 3)')
    n = len(z)
    R.check(n >= (SECS - 1) * fs, 'length %.1f s' % (n / fs), 'the script runs %d s' % SECS)
    R.check(fs % FS6 == 0, 'sample rate %d Hz, a whole multiple of 6000 (and of the bit rate)' % fs)
    A = envelope(n, fs)
    gain = float(np.median(np.abs(z) / A))                   # any overall scale will do
    env_err = np.max(np.abs(np.abs(z) / gain - A))
    R('PASS' if env_err < 1e-4 else 'WARN' if env_err < 1e-2 else 'FAIL',
      'envelope left as it was: largest difference from 1 + 0.5 sin(2 pi 400 t) is %.2g' % env_err,
      'the file scaled by %.4g' % gain if abs(gain - 1) > 1e-3 else '')
    z = z / gain
    th = np.angle(z)
    phi0 = math.degrees(np.angle(np.mean(np.exp(1j * th))))
    R.check(abs(phi0) < 1.0, 'carrier on the positive real axis: mean phase %+.2f degrees' % phi0, warn=True)
    per_s = [np.angle(np.mean(np.exp(1j * th[i:i + fs]))) for i in range(0, n - fs, fs)]
    drift_hz = np.polyfit(np.arange(len(per_s)), np.unwrap(per_s), 1)[0] / (2 * np.pi)
    R.check(abs(drift_hz) < 0.01, 'carrier frequency unchanged: mean phase drifts %.4f Hz' % drift_hz)
    peak = math.degrees(np.max(np.abs(th - math.radians(phi0))))
    R('PASS' if 8.5 <= peak <= 8.7 else 'WARN' if 5.0 <= peak < 8.5 else 'FAIL',
      'peak deviation %.3f degrees' % peak, '8.6 nominal and maximum; down to 5 permitted')

    z6 = decimate(z * np.exp(-1j * math.radians(phi0)), fs)
    th6 = np.angle(z6)
    mf, first, period, wobble = bit_timing(th6)
    ppm = (SPB6 / period - 1) * 1e6
    R.check(abs(ppm) <= 50, 'bit rate %.4f bit/s, %+.1f ppm from 93.75' % (RATE * SPB6 / period, ppm),
            'SHALL be within 50 ppm')
    R.check(wobble < 1.0, 'bit timing steady: within %.2f samples (at 6 kHz) of a straight line' % wobble, warn=True)

    # per bit at the file's own rate: one sine cycle, zero at the boundaries, a constant size
    k = fs // FS6
    spb = SPB6 * k
    nbits = int((n / k - first) // period) - 1
    starts = (first + np.arange(nbits) * period) * k
    amp, res, edge = [], [], []
    for s in starts[:: max(1, nbits // 4000)]:                # a few thousand bits are plenty
        i0 = int(round(s))                                      # the sample nearest the boundary
        fr = s - i0                                             # where the boundary is, -0.5 to 0.5
        seg = th[i0 - 1:i0 + spb + 1] - math.radians(phi0)
        if i0 < 1 or len(seg) < spb + 2:
            continue
        n = np.arange(-1, spb + 1) - fr
        inside = (n > 0.5) & (n < spb - 0.5)                    # samples well inside this bit
        tm = np.sin(2 * np.pi * n / spb)
        a = np.dot(seg[inside], tm[inside]) / np.dot(tm[inside], tm[inside])
        amp.append(abs(a))
        res.append(np.sqrt(np.mean((seg[inside] - a * tm[inside]) ** 2)) / max(abs(a), 1e-9))
        at = np.interp(fr, np.arange(-1, spb + 1), seg)        # the phase at the boundary itself
        edge.append(abs(at) / max(abs(a), 1e-9))
    amp, res, edge = np.array(amp), np.array(res), np.array(edge)
    R.check(np.percentile(res, 99) < 0.02,
            'one sine cycle per bit: what is left after fitting one is %.2f%% of the swing (99th percentile)'
            % (100 * np.percentile(res, 99)))
    R.check(np.percentile(edge, 99) < 0.05, 'phase zero at bit boundaries: within %.2f%% of the swing'
            % (100 * np.percentile(edge, 99)))
    R.check(np.std(amp) / np.mean(amp) < 0.01, 'deviation held constant: varies %.2f%% from bit to bit'
            % (100 * np.std(amp) / np.mean(amp)))
    # the data's power within +/-200 Hz of the carrier
    d = np.exp(1j * th6)
    N = FS6
    P = np.zeros(N)
    w = np.hanning(N)
    for i in range(0, len(d) - N, N):
        seg = d[i:i + N]
        P += np.abs(np.fft.fft((seg - seg.mean()) * w)) ** 2
    f = np.fft.fftfreq(N, 1 / FS6)
    share = P[np.abs(f) <= 200].sum() / P.sum()
    R.check(share >= 0.98, "%.1f%% of the data's power within +/-200 Hz of the carrier" % (100 * share),
            'about 99%')
    bits = (mf[np.round(first + np.arange(int((len(mf) - first) // period)) * period).astype(int)] > 0)
    times = (first + np.arange(len(bits)) * period) / FS6      # each bit's start, seconds
    return bits.astype(np.int8), times, z6


# ---- blocks and groups ---------------------------------------------------------------------------
KIND = {v: k for k, v in codec.OFFSET.items()}


def blocks_of(R, bits, times):
    R.section('Blocks (section 4)')
    word = lambda i: int(''.join('%d' % b for b in bits[i:i + 47]), 2)
    ones = (1 << 47) - 1

    def count(o, flip):
        return sum(codec.syndrome(word(i) ^ flip) in KIND for i in range(o, min(len(bits) - 47, o + 47 * 60), 47))
    best, phase = max((count(o, 0), o) for o in range(47))
    inv = max(count(o, ones) for o in range(47))
    R.check(inv <= best, 'phase sign: a 1 bit advances the phase in its first half (section 3)',
            'the blocks check only with every bit inverted: the phase runs the wrong way, or I and Q '
            'are swapped' if inv > best else '')
    if best < 5:
        R('FAIL', 'no block sync')
        return []
    out, bad = [], 0
    for i in range(phase, len(bits) - 46, 47):
        w = word(i)
        k = KIND.get(codec.syndrome(w))
        if k is None:
            bad += 1
        out.append((times[i], times[i + 46] + 1 / RATE, k, w >> 11))
    R.check(bad == 0, '%d blocks, %d failed their check word' % (len(out), bad))
    R.check(out[0][0] < 2.0, 'data from the start: the first whole block begins at %.2f s' % out[0][0], warn=True)
    groups, order_bad, i = [], 0, 0
    while i < len(out) - 1:
        t0, _, k1, d1 = out[i]
        _, t1, k2, d2 = out[i + 1]
        if k1 and k1.endswith('1') and k2 == k1[:-1] + '2':
            groups.append(dict(t0=t0, t1=t1, kind=k1[:-1], d1=d1, d2=d2))
            i += 2
        else:
            order_bad += 1
            i += 1
    R.check(order_bad <= 1, 'block order: block 1 then its own block 2 (%d out of place, the first may be cut)'
            % order_bad)
    return groups


def text_of(codes):
    return codec.codes_to_text([c for c in codes])


def fields(R, groups):
    R.section('Groups and fields (sections 5 and 6)')
    ps_codes = (codec.text_to_codes(PS, True, keep_spaces=True) + [0x20] * 8)[:8]
    alert_t = [g['t0'] for g in groups if (g['kind'] == 'core' and (g['d1'] >> 10) & 1)
               or (g['kind'] == 'rt' and g['d2'] & 3)]
    on_t = min(alert_t) if alert_t else None
    off_t = None
    if on_t is not None:
        after = [g['t0'] for g in groups if g['t0'] > on_t and (
            (g['kind'] == 'core' and not (g['d1'] >> 10) & 1) or (g['kind'] == 'rt' and not g['d2'] & 3))]
        off_t = min(after) if after else None
    in_alert = lambda g: on_t is not None and on_t <= g['t0'] and (off_t is None or g['t0'] < off_t)
    err = {}

    def bad(key, why):
        err.setdefault(key, []).append(why)
    counts = {'core': 0, 'rt': 0, 'ext': 0}
    for g in groups:
        counts[g['kind']] += 1
        d1, d2 = g['d1'], g['d2']
        if g['kind'] == 'core':
            pi, pty, tp, ta, aff, seg, flag = d1 >> 20, (d1 >> 15) & 31, (d1 >> 14) & 1, (d1 >> 13) & 1, \
                (d1 >> 12) & 1, (d1 >> 11) & 1, (d1 >> 10) & 1
            if pi != PI:
                bad('core PI', '%04X at %.1f s' % (pi, g['t0']))
            if (tp, ta) != (0, 0):
                bad('core TP and TA', 'at %.1f s' % g['t0'])
            if aff != 1:
                bad('core "AF list exists" set (the station has one)', 'at %.1f s' % g['t0'])
            if d1 & 0x3FF or d2 & 0xF:
                bad('reserved bits zero', 'core group at %.1f s' % g['t0'])
            half = [(d2 >> (28 - 8 * j)) & 0xFF for j in range(4)]
            want_half = ps_codes[4 * seg:4 * seg + 4]
            if half[:3] != want_half[:3] or (seg == 0 and half != want_half):
                bad('PS halves "AM 1" and "650 " (padded to 8 with a space)',
                    '%r at %.1f s' % (text_of(half), g['t0']))
            elif half != want_half:
                bad('PS padded to 8 characters with a space (a SHOULD)', '%r at %.1f s' % (text_of(half), g['t0']))
            want = (31, 1) if in_alert(g) else (PTY, 0)
            if (pty, flag) != want:
                bad('PTY and alert flag (%d, 0 normally; 31 and the flag during the alert)' % PTY,
                    'PTY %d flag %d at %.1f s' % (pty, flag, g['t0']))
        elif g['kind'] == 'rt':
            if d2 & 0xC:
                bad('reserved bits zero', 'RadioText group at %.1f s' % g['t0'])
            want = ALERT_LEVEL if in_alert(g) else 0
            if d2 & 3 != want:
                bad('RadioText alert level (2 during the alert, 0 otherwise)',
                    'level %d at %.1f s' % (d2 & 3, g['t0']))
        else:
            pi, typ, v = d1 >> 20, (d1 >> 16) & 15, ((d1 & 0xFFFF) << 36) | d2
            g['type'], g['v'] = typ, v
            if pi != PI:
                bad('extended groups carry the PI', '%04X at %.1f s' % (pi, g['t0']))
            if typ > 3:
                bad('extended types 0 to 3 only', 'type %d at %.1f s' % (typ, g['t0']))
            if typ == 0 and (v >> 28 != FACILITY or (v >> 20) & 0xFF != ECC or v & 0xFFFFF):
                bad('station ID: facility %d, ECC 0x%02X, the rest zero' % (FACILITY, ECC),
                    '%d / 0x%02X at %.1f s' % (v >> 28, (v >> 20) & 0xFF, g['t0']))
            if typ == 1:
                want = [(b << 8) | codec.af_code(f) & 0xFF for b, f in AF]
                cnt = v >> 49
                got = [(v >> (40 - 9 * j)) & 0x1FF for j in range(cnt)] if cnt <= 5 else None
                rest = v & ((1 << (49 - 9 * cnt)) - 1) if cnt <= 5 else 1
                if got is None or sorted(got) != sorted(want) or rest:
                    bad('AF list: count 2, 95.5 MHz as FM code 80, 750 kHz as AM (MF) code 38, the rest zero',
                        'count %d %s at %.1f s' % (cnt, [hex(x) for x in (got or [])], g['t0']))
            if typ == 2:
                t = CLOCK0 + datetime.timedelta(seconds=g['t0'])
                mjd, hh, mm = v >> 35, (v >> 30) & 31, (v >> 24) & 63
                west, off = (v >> 23) & 1, (v >> 18) & 31
                ok_time = any((CLOCK0 + datetime.timedelta(seconds=g['t0'] + dt)).strftime('%H:%M') ==
                              '%02d:%02d' % (hh, mm) for dt in (0.0, 1.0))
                want_mjd = ((CLOCK0 + datetime.timedelta(seconds=g['t0'] + 1.0)).date() - datetime.date(1858, 11, 17)).days
                if not ok_time or mjd != want_mjd or (west, off) != (1 if ZONE_H < 0 else 0, abs(ZONE_H) * 2) \
                        or v & 0x3FFFF:
                    bad('clock: the minute on the air, MJD, UTC, local offset 10 half hours west, the rest zero',
                        'MJD %d %02d:%02d west %d offset %d, sent %s' % (mjd, hh, mm, west, off,
                                                                        t.strftime('%H:%M:%S')))
    e = err.pop('PS padded to 8 characters with a space (a SHOULD)', [])
    R.check(not e, 'PS padded to 8 characters with a space', e[0] if e else '', warn=True)
    for key in ('core PI', 'core TP and TA', 'core "AF list exists" set (the station has one)',
                'PS halves "AM 1" and "650 " (padded to 8 with a space)',
                'PTY and alert flag (%d, 0 normally; 31 and the flag during the alert)' % PTY,
                'RadioText alert level (2 during the alert, 0 otherwise)', 'extended groups carry the PI',
                'extended types 0 to 3 only', 'station ID: facility %d, ECC 0x%02X, the rest zero' % (FACILITY, ECC),
                'AF list: count 2, 95.5 MHz as FM code 80, 750 kHz as AM (MF) code 38, the rest zero',
                'clock: the minute on the air, MJD, UTC, local offset 10 half hours west, the rest zero',
                'reserved bits zero'):
        e = err.get(key, [])
        R.check(not e, key, ('%d wrong, first: %s' % (len(e), e[0])) if e else '')
    print('        groups: %d core, %d RadioText, %d extended' % (counts['core'], counts['rt'], counts['ext']))
    return on_t, off_t


def radiotext(R, groups, on_t, off_t):
    """The RadioText texts in order, from runs of one A/B flag."""
    runs, cur = [], None
    for g in groups:
        if g['kind'] != 'rt':
            continue
        seg, ab = (g['d1'] >> 33) & 7, (g['d1'] >> 32) & 1
        chars = [(g['d1'] >> (24 - 8 * j)) & 0xFF for j in range(4)] + [(g['d2'] >> (28 - 8 * j)) & 0xFF for j in range(4)]
        if cur is None or ab != cur['ab']:
            cur = dict(ab=ab, t0=g['t0'], segs={}, order=[], clash=False)
            runs.append(cur)
        if seg in cur['segs'] and cur['segs'][seg] != chars:
            cur['clash'] = True
        cur['segs'][seg] = chars
        cur['order'].append((seg, g['t0'], g['t1']))
    for r in runs:
        codes, end = [], False
        for s in range(8):
            if s not in r['segs']:
                break
            for c in r['segs'][s]:
                if c == 0x0D:
                    end = True
                    break
                codes.append(c)
            if end:
                break
        r['codes'], r['end'] = codes, end
        r['text'] = text_of(codes)
        last = max(r['segs']) if r['segs'] else 0
        r['pad_ok'], r['extra'] = True, False
        if end:
            seg_with_end = len(codes) // 8
            tail = r['segs'][seg_with_end][len(codes) % 8 + 1:]
            r['pad_ok'] = all(c == 0x20 for c in tail)
            r['extra'] = last > seg_with_end
        r['passes'] = sum(1 for s, _, _ in r['order'] if s == 0)
        r['whole'] = end or len(codes) >= 64          # every segment up to the end was heard
    return runs


def text_checks(R, runs, on_t, off_t):
    R.section('RadioText and alert text (sections 6 and 8)')
    expect_normal = [codec.codes_to_text(codec.text_to_codes(t)) for _, t, _ in RT_SCRIPT]
    clash = [r for r in runs if r['clash']]
    R.check(not clash, 'the A/B flag changes whenever the text changes',
            ('text changed under one flag at %.1f s' % clash[0]['t0']) if clash else '')
    first0 = [r for r in runs[1:] if r['order'] and r['order'][0][0] != 0]
    R.check(not first0, 'a new text starts at segment 0',
            ('started at segment %d at %.1f s' % (first0[0]['order'][0][0], first0[0]['t0'])) if first0 else '')
    short = [r for r in runs if len(r['codes']) < 64 and r['segs']]
    # a text cut short by the next one (an alert page when the alert ends) never reached its end
    noend = [r for r in short if not r['end'] and r['passes'] >= 2]
    R.check(not noend, 'a text shorter than 64 ends with 0x0D', ('%r at %.1f s' % (noend[0]['text'], noend[0]['t0'])) if noend else '')
    nopad = [r for r in short if r['end'] and not r['pad_ok']]
    R.check(not nopad, 'the rest of that segment is spaces',
            ('%r at %.1f s' % (nopad[0]['text'], nopad[0]['t0'])) if nopad else '')
    extra = [r for r in short if r['end'] and r['extra']]
    R.check(not extra, 'no segments sent after the one with the end mark (radios ignore them)',
            ('%r at %.1f s' % (extra[0]['text'], extra[0]['t0'])) if extra else '', warn=True)
    # the normal texts, in script order, each first seen soon after its time
    for (t_s, text, _), want in zip(RT_SCRIPT, expect_normal):
        hit = [r for r in runs if r['text'] == want and r['t0'] >= t_s - 1 and (on_t is None or r['t0'] < on_t or t_s >= ALERT_OFF)]
        if not hit:
            R('FAIL', 'RadioText %r (from %.0f s) on the air, in the character set of Appendix C' % (text, t_s))
            continue
        delay = hit[0]['t0'] - t_s
        R('PASS' if delay < 5 else 'WARN', 'RadioText %r on the air %.1f s after its time' % (text, delay))
    # the alert's pages
    if on_t is None:
        R('FAIL', 'the alert signalled at all')
        return
    pages = [r for r in runs if on_t <= r['t0'] and (off_t is None or r['t0'] < off_t)]
    distinct = []
    for r in pages:
        if r['whole'] and (not distinct or distinct[-1] != r['text']):
            distinct.append(r['text'])
    ok_split = all(len(codec.text_to_codes(p)) <= 64 for p in distinct)
    first_round = []
    for p in distinct:
        if p in first_round:
            break
        first_round.append(p)
    whole = ' '.join(first_round)
    want = codec.codes_to_text(codec.text_to_codes(ALERT_TEXT))
    R.check(whole == want, 'alert text in pages, in order, broken between words',
            '%d page(s): %s' % (len(first_round), ' | '.join(repr(p) for p in first_round)))
    R.check(ok_split, 'alert pages at most 64 characters each')
    twice = []
    for i, r in enumerate(pages[:-1]):
        nxt = pages[i + 1]
        if nxt['text'] != r['text']:
            twice.append(r['passes'] >= 2)
    R.check(all(twice) and twice, 'each page sent whole twice before the next (a new page changes A/B)',
            '%d page changes seen' % len(twice))
    restored = [r for r in runs if off_t is not None and r['t0'] >= off_t]
    R.check(bool(restored) and restored[0]['text'] == expect_normal[2],
            'after the alert the station\'s RadioText returns', repr(restored[0]['text']) if restored else 'nothing after')
    eas = [r for r in runs if 'ZCZC' in r['text'] or 'NNNN' in r['text']]
    R.check(not eas, 'no EAS header or SAME codes in any text')
    return pages


def rtplus(R, groups, runs, on_t, off_t):
    R.section('RT+ (sections 5 and 6)')
    ext = [g for g in groups if g['kind'] == 'ext' and g.get('type') == 3]
    if not ext:
        R('FAIL', 'RT+ sent at all')
        return
    rt_at = lambda t: max((r for r in runs if r['t0'] <= t), key=lambda r: r['t0'], default=None)
    problems, toggles = [], {}
    for g in ext:
        v = g['v']
        tog, run = v >> 51, (v >> 50) & 1
        tags = [((v >> 44) & 63, (v >> 38) & 63, ((v >> 32) & 63) + 1), ((v >> 26) & 63, (v >> 20) & 63, ((v >> 15) & 31) + 1)]
        if v & 0x7FFF:
            problems.append('reserved bits at %.1f s' % g['t0'])
        r = rt_at(g['t0'])
        script_text, item = script_at(g['t0'])
        if run:
            if item is None:
                problems.append('item running set with no item on the air at %.1f s' % g['t0'])
                continue
            text = r['text'] if r else ''
            got = {}
            for ct, st, ln in tags:
                if ct in (1, 4):
                    got[ct] = text[st:st + ln]
                    if st + ln > len(text):
                        problems.append('a tag points past the RadioText at %.1f s' % g['t0'])
            want = {4: codec.codes_to_text(codec.text_to_codes(item[0])), 1: codec.codes_to_text(codec.text_to_codes(item[1]))}
            if got.get(4) != want[4] or got.get(1) != want[1]:
                problems.append('tags give %r / %r at %.1f s' % (got.get(4), got.get(1), g['t0']))
            toggles.setdefault(item, set()).add(tog)
    R.check(not problems, 'RT+ tags point at the artist and title inside the RadioText on the air',
            ('%d problem(s), first: %s' % (len(problems), problems[0])) if problems else '')
    t_items = [toggles.get(it) for _, _, it in RT_SCRIPT if it]
    ok = all(t and len(t) == 1 for t in t_items) and len(t_items) == 2 and t_items[0] != t_items[1]
    R.check(ok, 'the item toggle changes with each new item and holds within one', str(t_items))
    # timing: twice within 30 s of the change to the second song
    t_ch = RT_SCRIPT[1][0]
    after = [g['t1'] for g in ext if g['t0'] >= t_ch and (g['v'] >> 50) & 1 and script_at(g['t0'])[1] == RT_SCRIPT[1][2]]
    R.check(len(after) >= 2 and after[1] - t_ch <= 30, 'RT+ twice within 30 s of the change to the second song',
            ('second copy %.1f s after' % (after[1] - t_ch)) if len(after) >= 2 else '%d copies' % len(after))
    first = [g['t1'] for g in ext if (g['v'] >> 50) & 1 and g['t0'] < RT_SCRIPT[1][0]]
    R.check(bool(first), 'RT+ for the first song while it is on the air', ('%.1f s' % first[0]) if first else '', warn=True)
    # after the item ends: item running 0, so radios clear its artist and title (a SHOULD)
    t_end = RT_SCRIPT[2][0]
    zero = [g['t1'] for g in ext if g['t0'] >= t_end and not (g['v'] >> 50) & 1]
    R.check(bool(zero) and zero[0] - t_end <= 30, 'after the item ends, RT+ with item running 0 within 30 s',
            ('%.1f s after' % (zero[0] - t_end)) if zero else 'never: radios keep the last artist and title', warn=True)


def schedule(R, groups, on_t, off_t):
    R.section('Schedule (section 7)')
    kinds = [g['kind'] for g in groups]
    gaps = [i for i in range(len(kinds) - 2) if 'core' not in kinds[i:i + 3]]
    R.check(not gaps, 'a core group in every 3 groups', ('not at %.1f s' % groups[gaps[0]]['t0']) if gaps else '')
    last = {0: 0.0, 1: 0.0}
    worst = 0.0
    for g in groups:
        if g['kind'] == 'core':
            h = (g['d1'] >> 11) & 1
            worst = max(worst, g['t1'] - last[h])
            last[h] = g['t1']
    R('PASS' if worst <= 6.02 else 'WARN' if worst <= 6.1 else 'FAIL',
      'the whole name (both halves) at least every 6 s: longest wait %.2f s' % worst,
      '6 groups take 6.016 s' if 6.0 < worst <= 6.1 else '')
    pause = (on_t or 1e9, (off_t or 1e9) + 2 * GSEC)

    def every(typ, name):
        ts = [0.0] + [g['t1'] for g in groups if g['kind'] == 'ext' and g.get('type') == typ] + [groups[-1]['t1']]
        worst = 0.0
        for a, b in zip(ts, ts[1:]):
            overlap = max(0.0, min(b, pause[1]) - max(a, pause[0]))
            worst = max(worst, b - a - overlap)
        R.check(worst <= 60, '%s at least every 60 s: longest wait %.1f s (the alert\'s pause aside)' % (name, worst))
    every(0, 'station ID')
    every(1, 'AF list')
    clocks = [g for g in groups if g['kind'] == 'ext' and g.get('type') == 2]
    late = []
    for m in range(1, 6):
        edge = (60 - CLOCK0.second) + 60 * (m - 1)
        if edge + 20 > groups[-1]['t1'] or (pause[0] - 20 <= edge <= pause[1]):
            continue
        mm = (CLOCK0 + datetime.timedelta(seconds=edge + 0.5)).minute
        hit = [g['t1'] for g in clocks if g['t0'] >= edge - 1.0 and ((g['v'] >> 24) & 63) == mm]
        late.append((edge, (hit[0] - edge) if hit else None))
    bad = [(e, d) for e, d in late if d is None or d > 20]
    R.check(not bad, 'the clock within 20 s after each minute begins: %s' % ', '.join(
        '%s' % ('%.1f s' % d if d is not None else 'none') for _, d in late), 'outside the alert')
    ext_during = [g for g in groups if g['kind'] == 'ext' and on_t is not None and on_t <= g['t0'] < (off_t or 1e9)]
    R.check(not ext_during, 'extended groups pause during the alert (section 8)',
            ('%d sent during it' % len(ext_during)) if ext_during else '')
    if on_t is not None:
        R('PASS' if on_t - ALERT_ON <= 3 else 'WARN', 'the alert on the air %.1f s after it began' % (on_t - ALERT_ON))
    if off_t is not None:
        R('PASS' if off_t - ALERT_OFF <= 3 else 'WARN', 'the alert off the air %.1f s after it ended' % (off_t - ALERT_OFF))
    share = sum(1 for k in kinds if k == 'ext') / len(kinds)
    print('        extended groups: %.1f%% of all groups (every 8th is %.1f%%)' % (100 * share, 100 / 8))


def radio(R, z6):
    R.section('What the reference receiver shows (section 9)')
    from pmds.demod import Demodulator
    d = Demodulator(FS6)
    snaps = {}
    points = (55.0, 115.0, 155.0, 200.0, 265.0)
    step = FS6 // 4
    for i in range(0, len(z6), step):
        d.process(z6[i:i + step])
        t = (i + step) / FS6
        for p in points:
            if p not in snaps and t >= p:
                c = d.compact
                snaps[p] = dict(pi=c.pi, ps=c.ps, rt=c.rt, artist=c.artist, title=c.title, alert=c.alert,
                                fac=c.facility_id, af=list(c.af_list), clock=c.clock)
    norm = lambda s: codec.codes_to_text(codec.text_to_codes(s))
    want = {55.0: (norm(RT_SCRIPT[0][1]), norm('Beyoncé'), norm('Halo'), 0),
            115.0: (norm(RT_SCRIPT[1][1]), norm('Mötley Crüe'), norm('Home Sweet Home'), 0),
            155.0: (norm(RT_SCRIPT[2][1]), None, None, 0),
            265.0: (norm(RT_SCRIPT[2][1]), None, None, 0)}
    for p in points:
        s = snaps.get(p)
        if not s:
            continue
        print('        at %3.0f s: PI %s PS %r RT %r artist %r title %r alert %s facility %s AF %s clock %s' % (
            p, '%04X' % s['pi'] if s['pi'] is not None else '-', s['ps'], s['rt'], s['artist'], s['title'],
            s['alert'], s['fac'], s['af'], s['clock']))
    s = snaps.get(55.0, {})
    R.check(s.get('pi') == PI and s.get('ps') == 'AM 1650 ', 'the station and its name by 55 s')
    R.check(s.get('fac') == FACILITY and s.get('af') == ['95.5 MHz', '750 kHz'], 'facility ID and AF list by 55 s')
    R.check(bool(s.get('clock')) and s['clock'].endswith('(local -5 h)'), 'the clock by 55 s, local time UTC-5',
            s.get('clock') or '')
    for p in (55.0, 115.0, 155.0, 265.0):
        s, (rt, ar, ti, al) = snaps.get(p, {}), want[p]
        warn = p >= 155.0 and s.get('rt') == rt and s.get('alert') == al   # only a stale artist: a SHOULD
        R.check(s.get('rt') == rt and (s.get('artist'), s.get('title')) == (ar, ti) and s.get('alert') == al,
                'at %.0f s: the RadioText, artist and title the script has on the air' % p,
                '' if (s.get('artist'), s.get('title')) == (ar, ti) else 'shows artist %r title %r' % (s.get('artist'), s.get('title')),
                warn=warn)
    s = snaps.get(200.0, {})
    R.check(s.get('alert') == ALERT_LEVEL and s.get('rt', '') and s['rt'].split()[0] in ALERT_TEXT,
            'at 200 s: the emergency alert and its text', 'alert %s RT %r' % (s.get('alert'), s.get('rt')))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('file', nargs='?')
    ap.add_argument('--rate', type=int, default=48000, help='sample rate of a raw .cf32 file')
    ap.add_argument('--task', action='store_true', help='print the assignment')
    ap.add_argument('--reference', metavar='FILE', help='write the script from the reference encoder')
    a = ap.parse_args()
    if a.task:
        print(TASK)
        return 0
    if a.reference:
        make_reference(a.reference, a.rate)
        return 0
    if not a.file:
        ap.error('give a file to check, --task or --reference')
    R = check(a.file, a.rate)
    return 1 if R.n['FAIL'] else 0


def check(path, rate=48000):
    """Check one recording of the script; returns the Report (its counts in .n)."""
    z, fs = load(path, rate)
    print('%s: %d Hz, %.1f s' % (path, fs, len(z) / fs))
    R = Report()
    bits, times, z6 = physical(R, z, fs)
    groups = blocks_of(R, bits, times)
    if groups:
        on_t, off_t = fields(R, groups)
        runs = radiotext(R, groups, on_t, off_t)
        text_checks(R, runs, on_t, off_t)
        rtplus(R, groups, runs, on_t, off_t)
        schedule(R, groups, on_t, off_t)
    radio(R, z6)
    print('\n%d passed, %d warnings, %d failed' % (R.n['PASS'], R.n['WARN'], R.n['FAIL']))
    return R


if __name__ == '__main__':
    sys.exit(main())
