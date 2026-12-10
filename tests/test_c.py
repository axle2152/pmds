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
test_c.py - the C decoder (c/) against the Python one. Needs a C compiler; no GNU Radio.

    python tests/test_c.py

  same bits     the same 6000 Hz signal through pmds.Demodulator and the C decoder gives the
                same bit decisions at the same moments, the same groups and the same station:
                clean, noisy, dropped samples, a 100 ppm clock, a second station taking over
  front end     I/Q at 44100 Hz with the station 12 kHz up and a tuning error: the C front end
                finds the carrier and decodes the station; a WAV whose fmt chunk is too short is
                refused
  ext fields    clock groups out of range ignored, RT+ "item running" and the item toggle
                obeyed, the same as the Python decoder
  rules         a repaired PS half or extended group held until a second copy agrees, strict
                mode repairing nothing, reserved bits, RadioText alert level 3 and extended
                types 4 to 15 ignored: the same as the Python decoder
  tables        the C copies of the character set, the call-letter rules and the AF codes match
                pmds.codec
  edges         an input rate whose resampler won't fit (44120 Hz) is refused without writing
                past the filter; a retune keeps the leak canceller as the caller set it; no
                call letters at all give no PI
  sketch        the Teensy sketch's copy of the decoder is current
"""
import os
import shutil
import subprocess
import sys
import tempfile

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
TOP = os.path.dirname(HERE)
C = os.path.join(TOP, 'c')
sys.path.insert(0, TOP)
sys.path.insert(0, C)
from pmds import Encoder, Demodulator, codec  # noqa: E402
import make_test_iq  # noqa: E402

FS = 6000
SRC = ['pmds_framer.c', 'pmds_demod.c', 'pmds_front.c', 'pmds_text.c']
STATION = dict(call='WAMD', ps='AM 1650', rt='Queen - Bohemian Rhapsody (Remastered 2011 Extended Version)',
               facility_id=73977, af='95.5,750')
failed = 0


def check(name, ok, detail=''):
    global failed
    failed += not ok
    print('%s  %-44s %s' % ('ok  ' if ok else 'FAIL', name, detail), flush=True)


def compiler():
    for cc in (os.environ.get('CC'), 'cc', 'gcc', 'clang'):
        if cc and shutil.which(cc):
            return cc
    return None


def build(cc, tmp):
    exe = os.path.join(tmp, 'pmds_decode')
    subprocess.run([cc, '-std=c99', '-O2', '-Wall', '-Wextra', '-pedantic', '-Werror', '-o', exe,
                    os.path.join(C, 'tools', 'pmds_decode.c')] + [os.path.join(C, s) for s in SRC] + ['-lm'],
                   check=True)
    return exe


def station(secs, seed, cn_db=None, **kw):
    rng = np.random.default_rng(seed)
    e = Encoder(samp_rate=FS, rt_file='', **dict(STATION, **kw))
    e.quiet = True
    n = int(secs * FS)
    w = np.fft.rfft(rng.standard_normal(n))
    w[np.fft.rfftfreq(n, 1 / FS) > 2500] = 0
    prog = np.fft.irfft(w, n)
    env = np.clip(1 + 0.25 * prog / prog.std(), 0.02, 2.25)
    z = e.modulate(env.astype(np.complex64)).astype(np.complex128)
    if cn_db is not None:
        sd = np.sqrt(FS / (10 ** (cn_db / 10) * 1e4) / 2)
        z += sd * (rng.standard_normal(n) + 1j * rng.standard_normal(n))
    return z


def py_decode(z, strict=False):
    d = Demodulator(FS, 93.75)
    d.set_strict(strict)
    bits, groups = [], []
    orig = d._bit

    def hook(v):
        bits.append((round(d._t * FS), 1 if v > 0 else 0))
        orig(v)
    d._bit = hook
    d.log = lambda fr, kind, f: groups.append((kind, round(fr.now() * FS)))
    for k in range(0, len(z), 1000):
        d.process(z[k:k + 1000])
    return d.compact, bits, groups


def c_decode(exe, tmp, path, args):
    out = subprocess.run([exe] + args + [path], capture_output=True, text=True, check=True).stdout
    bits, groups, s = [], [], {}
    for line in out.splitlines():
        p = line.split()
        if p[0] == 'B':
            bits.append((round(float(p[1]) * FS), int(p[3])))
        elif p[0] == 'G':
            groups.append((p[1], round(float(p[2][2:]) * FS)))
        elif p[0] == 'S':
            k, _, v = line[2:].partition('=')
            s[k] = v
    return bits, groups, s


def same_bits(exe, tmp, name, z, strict=False):
    path = os.path.join(tmp, 'in.cf64')
    np.column_stack((z.real, z.imag)).astype(np.float64).tofile(path)
    fr, pb, pg = py_decode(z, strict)
    cb, cg, s = c_decode(exe, tmp, path, ['--demod', '--bits', '--groups'] + (['--strict'] if strict else []))
    shown = (s.get('ps'), s.get('rt'), s.get('pi')) == (fr.ps, fr.rt, '%04X' % fr.pi if fr.pi is not None else None)
    check('same bits: ' + name, pb == cb and pg == cg and shown,
          '%d bits, %d groups%s' % (len(cb), len(cg), '' if shown else ', shown differs'))


def test_same_bits(exe, tmp):
    same_bits(exe, tmp, 'clean', station(40, 1))
    same_bits(exe, tmp, '4 dB C/N, many repairs', station(60, 4, cn_db=4))
    same_bits(exe, tmp, '4 dB C/N, strict: no repairs', station(60, 4, cn_db=4), strict=True)
    z = station(60, 6, cn_db=15)
    rng = np.random.default_rng(3)
    parts, i = [], 0
    while i < len(z):                                   # drop 5 to 300 samples every 4 to 8 s
        j = min(len(z), i + int(rng.uniform(4, 8) * FS))
        parts.append(z[i:j])
        i = j + int(rng.integers(5, 300))
    same_bits(exe, tmp, 'dropped samples', np.concatenate(parts))
    z = station(240, 7, cn_db=12)
    t = np.arange(int(len(z) / 1.0001) - 1) * 1.0001   # transmitter clock 100 ppm fast
    k = t.astype(int)
    same_bits(exe, tmp, 'clock 100 ppm fast', z[k] * (1 - (t - k)) + z[k + 1] * (t - k))
    a = station(90, 8, cn_db=15)
    b = station(90, 9, cn_db=15, call='KZZZ', ps='OTHER', rt='The other station', facility_id=12345, af='101.1')
    same_bits(exe, tmp, 'second station visits, then takes over',
              np.concatenate((a[:30 * FS], b[1234:1234 + 3 * FS], a[33 * FS:50 * FS], b[50 * FS + 777:])))


def from_groups(groups, dev_deg=8.6):
    """A clean 6000 Hz signal carrying exactly these groups (lists of blocks), bit for bit."""
    bits = np.concatenate([codec.blocks_to_bits(g) for g in groups])
    tmpl = np.sin(2 * np.pi * np.arange(64) / 64)
    return np.exp(1j * np.radians(dev_deg) * ((2.0 * bits - 1)[:, None] * tmpl[None, :]).ravel())


def test_ext_fields(exe, tmp):
    import datetime
    e = Encoder(samp_rate=FS, rt_file='', **STATION)
    e.quiet = True
    head = [e.next_group()[1] for _ in range(40)]        # PI, PS, RadioText and RT+ from the encoder
    pi, rt = 0x55E3, STATION['rt']
    ps = (codec.text_to_codes('AM 1650', True) + [0x20] * 8)[:8]
    tail = [codec.core_group(pi, 4, 0, 0, 1, s, ps) for s in (0, 1, 0)]   # so the last one decodes
    mjd = (datetime.date(2026, 11, 13) - datetime.date(1858, 11, 17)).days
    west = datetime.timezone(datetime.timedelta(hours=-5))
    bad = [codec.ext_group(pi, codec.EXT_CLOCK, (mjd << 35) | (hh << 30) | (mm << 24) | (off << 18))
           for hh, mm, off in ((24, 0, 0), (31, 63, 0), (12, 60, 0), (12, 0, 29))]
    cases = (
        ('clock out of range ignored, no item running',
         [codec.ext_clock(pi, datetime.datetime(2026, 11, 13, 10, 27, tzinfo=west))] + bad +
         [codec.ext_rtplus(pi, 1, 0, (1, 8, 52), (4, 0, 5))],
         ('2026-11-13 15:27 UTC (local -5 h)', None, None)),
        ('new item toggle clears the old artist',
         [codec.ext_rtplus(pi, 0, 1, (1, 8, 52), None)],
         (None, None, rt[8:])),
    )
    for name, groups, (clock, artist, title) in cases:
        z = from_groups(head + groups + tail)
        path = os.path.join(tmp, 'ext.cf64')
        np.column_stack((z.real, z.imag)).astype(np.float64).tofile(path)
        fr, _, _ = py_decode(z)
        _, _, s = c_decode(exe, tmp, path, ['--demod'])
        got_c = (s.get('clock') if clock else None, s.get('artist'), s.get('title'))
        got_py = (fr.clock if clock else None, fr.artist, fr.title)
        check('ext fields: ' + name, got_c == got_py == (clock, artist, title), '%s / %s' % (got_c, got_py))
    af = [codec.ext_af(pi, [codec.af_code(95.5), 0x100 | 5, 0x000, codec.af_code(1650), 0x100 | 134]),
          codec.ext_group(pi, codec.EXT_AF, (6 << 49) | (codec.af_code(101.1) << 40))]
    z = from_groups(head + af + tail)
    path = os.path.join(tmp, 'ext.cf64')
    np.column_stack((z.real, z.imag)).astype(np.float64).tofile(path)
    fr, _, _ = py_decode(z)
    _, _, s = c_decode(exe, tmp, path, ['--demod'])
    got_c, got_py = s.get('af'), ', '.join(fr.af_list)
    check('ext fields: AF entries outside the tables and a count of 6 ignored',
          got_c == got_py == '95.5 MHz, 1650 kHz', '%s / %s' % (got_c, got_py))


def test_rules(exe, tmp):
    e = Encoder(samp_rate=FS, rt_file='', **STATION)
    e.quiet = True
    head = [e.next_group()[1] for _ in range(40)]
    pi = 0x55E3
    ps = (codec.text_to_codes('AM 1650', True) + [0x20] * 8)[:8]
    tail = [codec.core_group(pi, 4, 0, 0, 1, 1, ps)] * 3                  # PS half 1 only
    new = (codec.text_to_codes('XY 1650', True) + [0x20] * 8)[:8]
    hurt = list(codec.core_group(pi, 4, 0, 0, 1, 0, new))
    hurt[1] ^= 1 << 30                                                     # one character bit
    fac = list(codec.ext_station(pi, 12345))
    fac[1] ^= 1 << 40
    core = codec.core_group(pi, 4, 0, 0, 1, 0, ps)
    spare = [codec.make_block((core[0] >> 11) | 0x3FF, codec.OFFSET['core1']),
             codec.make_block((core[1] >> 11) | 0xF, codec.OFFSET['core2'])]
    rt0 = codec.rt_segments(codec.text_to_codes(STATION['rt']))[0]
    ab = e._ab
    plain = codec.rt_group(0, ab, rt0)
    level3 = [plain[0], codec.make_block((plain[1] >> 11) | 3, codec.OFFSET['rt2'])]
    reserved = [spare, spare, level3, level3] + \
        [codec.ext_group(pi, typ, (0x5A5A5A5A5A5A5 * typ) & ((1 << 52) - 1)) for typ in range(4, 16)] + \
        [codec.core_group(pi, 31, 0, 0, 1, 0, ps, 1), level3]             # level 3 doesn't confirm an alert
    cases = (('one repaired copy held', [hurt, fac], False, ('AM 1650 ', '73977', '0')),
             ('a second copy agrees: shown', [hurt, fac, hurt, fac], False, ('XY 1650 ', '12345', '0')),
             ('strict: never repaired', [hurt, fac, hurt, fac], True, ('AM 1650 ', '73977', '0')),
             ('reserved bits and types ignored', reserved, False, ('AM 1650 ', '73977', '0')))
    for name, groups, strict, want in cases:
        z = from_groups(head + groups + tail)
        path = os.path.join(tmp, 'rules.cf64')
        np.column_stack((z.real, z.imag)).astype(np.float64).tofile(path)
        fr, _, _ = py_decode(z, strict)
        _, _, s = c_decode(exe, tmp, path, ['--demod'] + (['--strict'] if strict else []))
        got_c = (s.get('ps'), s.get('facility'), s.get('alert'))
        got_py = (fr.ps, str(fr.facility_id), str(fr.alert))
        same_rest = s.get('rt') == fr.rt == STATION['rt']
        check('rules: ' + name, got_c == got_py == want and same_rest, '%s / %s' % (got_c, got_py))


def test_edges(cc, tmp):
    prog = os.path.join(tmp, 'edges.c')
    open(prog, 'w').write(r'''#include <stdio.h>
#include <string.h>
#include "pmds.h"
static struct { pmds_front f; unsigned char guard[65536]; } t;
int main(void) { int i, intact = 1, r441, r4412;
  memset(t.guard, 0xA5, sizeof t.guard);
  r4412 = pmds_front_init(&t.f, 44120, 12000.0);       /* 56 taps x 150 phases: too many */
  for (i = 0; i < (int)sizeof t.guard; i++) intact &= t.guard[i] == 0xA5;
  r441 = pmds_front_init(&t.f, 44100, 12000.0);
  t.f.dm.cancel = 0;
  pmds_front_retune(&t.f, 12000.0);
  printf("%d %d %d %d %u\n", r4412, intact, r441, t.f.dm.cancel, (unsigned)pmds_call_to_pi(NULL));
  return 0; }''')
    exe = os.path.join(tmp, 'edges')
    subprocess.run([cc, '-std=c99', '-Wall', '-Wextra', '-pedantic', '-Werror', '-I', C, '-o', exe, prog] +
                   [os.path.join(C, s) for s in SRC] + ['-lm'], check=True)
    r4412, intact, r441, cancel, nul = subprocess.run([exe], capture_output=True, text=True, check=True).stdout.split()
    check('edges: 44120 Hz refused, nothing overwritten', (r4412, intact) == ('-1', '1'), '%s %s' % (r4412, intact))
    check('edges: 44100 Hz taken', r441 == '0', r441)
    check('edges: retune keeps the canceller off', cancel == '0', cancel)
    check('edges: no call letters, no PI', nul == '0', nul)


def test_front_end(exe, tmp):
    for name, args in (('44100 Hz, strong', dict()), ('44100 Hz, 37 Hz off, 12 dB C/N', dict(offset_hz=37, cn_db=12)),
                       ('44100 Hz, 420 Hz off, 8 dB C/N', dict(offset_hz=-420, cn_db=8))):
        path = os.path.join(tmp, 'IN.WAV' if 'strong' in name else 'in.wav')   # make_test_iq names them PMDS01.WAV
        make_test_iq.write_wav(path, make_test_iq.make(60, seed=5, **dict(STATION, **args)))
        _, _, s = c_decode(exe, tmp, path, ['--if', '12000'])
        groups = int(s['groups'])
        ok = s.get('ps') == 'AM 1650 ' and s.get('rt') == STATION['rt'] and groups >= 55
        check('front end: ' + name, ok, '%d of 60 groups, carrier at %s' % (groups, s.get('if_hz', '').split()[0]))
    good = open(path, 'rb').read()                      # the same file, its fmt chunk claiming 8 bytes
    i = good.index(b'fmt ')
    bad = os.path.join(tmp, 'BADFMT.WAV')
    open(bad, 'wb').write(good[:i + 4] + (8).to_bytes(4, 'little') + good[i + 8:])
    r = subprocess.run([exe, '--if', '12000', bad], capture_output=True, text=True)
    check('front end: a fmt chunk too short is refused', r.returncode == 1 and 'not a WAV' in r.stderr,
          r.stderr.strip())


def test_tables(cc, tmp):
    prog = os.path.join(tmp, 'tables.c')
    open(prog, 'w').write('''#include <stdio.h>
#include "pmds.h"
int main(void) { char c[5]; int i; const char *calls[] = {"WAMD","KAAA","KACR","KEOE","WEHS","WSB","KZZZ","KDKA",0};
  for (i = 0x20; i < 0x100; i++) printf("%02X %s\\n", i, pmds_g0_utf8((uint8_t)i));
  for (i = 0; calls[i]; i++) { unsigned pi = pmds_call_to_pi(calls[i]); printf("C %s %04X %s\\n", calls[i], pi, pmds_pi_to_call((uint16_t)pi, c) ? c : "-"); }
  for (i = 0; i < 0x200; i++) { char t[24]; pmds_af_text((uint16_t)i, t, sizeof t); printf("A %03X %s\\n", i, t); }
  return 0; }''')
    exe = os.path.join(tmp, 'tables')
    subprocess.run([cc, '-std=c99', '-I', C, '-o', exe, prog, os.path.join(C, 'pmds_text.c')], check=True)
    out = subprocess.run([exe], capture_output=True, check=True).stdout.decode('utf-8').splitlines()
    g0_ok = all(line[3:] == (codec.G0[int(line[:2], 16)] or '') for line in out if line[:2] not in ('C ', 'A '))
    check('tables: G0 character set', g0_ok)
    calls_ok = True
    for line in out:
        if line.startswith('C '):
            _, call, pi, back = line.split()
            calls_ok &= int(pi, 16) == codec.callsign_to_pi(call) and back == call
    check('tables: call letters to PI and back', calls_ok)
    af_ok, n = True, 0                                  # every band and code, FM and AM, as Python shows it
    for line in out:
        if line.startswith('A '):
            _, entry, text = line.split(' ', 2)
            af_ok &= text == codec.af_freq(int(entry, 16))
            n += 1
    check('tables: AF entries to frequencies (FM and the RDS MF code)', af_ok and n == 0x200)


def test_sketch_copy():
    sys.path.insert(0, C)
    import sync_firmware
    stale = sync_firmware.stale()
    check('sketch: firmware/teensy_rx has the current decoder', not stale,
          'run python c/sync_firmware.py' if stale else '')


def main():
    test_sketch_copy()
    cc = compiler()
    if not cc:
        print('No C compiler here (cc, gcc or clang), so the C decoder was not tested.')
        return 1 if failed else 0
    tmp = tempfile.mkdtemp(prefix='pmds_c_')
    try:
        exe = build(cc, tmp)
        test_tables(cc, tmp)
        test_edges(cc, tmp)
        test_same_bits(exe, tmp)
        test_ext_fields(exe, tmp)
        test_rules(exe, tmp)
        test_front_end(exe, tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print('\nAll passed.' if not failed else '\n%d failed.' % failed)
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
