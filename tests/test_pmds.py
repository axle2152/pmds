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
PMDS self-test, no GNU Radio needed:  python tests/test_pmds.py   (or pytest)

  check code   no undetectable 1 to 3 bit errors at 47 bits; offsets can't be confused by
               1 or 2 bit errors; all-ones is not a valid block; PI codes from call letters
  vectors      the blocks in Appendix A of the draft specification
  loopback     Encoder -> Demodulator on a clean carrier gives back PI, PS, RadioText and
               the extended fields, a long RT+ title included
  slips        with samples dropped now and then, the framer follows the slip and keeps decoding
  clocks       a transmitter bit clock 100 ppm fast or slow costs no blocks
  alerts       an emergency alert shows, with its text, and clears when it ends; one group
               that signals an alert doesn't raise it, nor do RadioText groups alone; two in
               a row with a core group among them do
  one station  a PI is taken after two core groups in a row, and everything shown for the
               station before goes; another station's groups on the channel (a short visit,
               an extended group, RadioText) never show under this station's name
  sample rate  the encoder refuses a sample rate that puts the bit rate out of tolerance
  one rate     encoder and decoder run 93.75 bit/s only and refuse any other rate
  alert pages  a test alert (PTY 30, level 1) shows as a test; a long alert text goes out in
               pages of up to 64 characters broken between words (a word longer than that at
               the 64th, runs of spaces as one), each page whole twice, the
               A/B flag changing with each; an alert nobody confirms times out after 20 s
  repairs      a repaired PS half or extended group shows only once a second copy agrees;
               strict mode repairs nothing
  counts       the exact counts of clean, repaired and lost blocks since tuning, the time
               since tuning and how it splits between in sync and not (which add up to it),
               and how often sync was found; all of it starts over on a retune
  reserved     reserved bits, RadioText alert level 3 and extended types 4 to 15 are ignored
  text         an A/B change clears the RadioText, which then fills in segment order up to the
               first gap; accents kept where G0 has the letter, dropped or spaced where not
  fields       the clock group follows the given time's zone; a clock group out of range is
               ignored; RT+ "item running" off clears artist and title, and a new item toggle
               clears the last item's; PS keeps its spaces; an alert that changes level starts
               its text again from the first page
  RT+ ends     after a song, station text naming no item sends RT+ with item running 0 and
               the artist and title go; a now-playing JSON's artist and title are found in the
               RadioText even with characters the RDS set doesn't have
  schedule     extended slots: the clock within 20 s of each new minute, RT+ twice within 30 s
               of a change, station ID and AF list within 60 s, a core group in every 3 and the
               whole name within 6 s, for many start times and moments of change
  encoder      the reference encoder on tests/check_encoder.py's station script: every check
               of the specification's sections 3 to 8 passes
  sketch copy  the Teensy sketch's copy of the C decoder matches c/ (the C decoder itself is
               checked against this one by tests/test_c.py, which needs a C compiler)
"""
import datetime
import itertools
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from pmds import codec, Encoder, Demodulator  # noqa: E402

# Appendix A: (blocks as built here, expected 47-bit blocks in hex)
WAMD_PS = (codec.text_to_codes('AM 1650', True) + [0x20] * 8)[:8]


def _vectors():
    pi = codec.callsign_to_pi('WAMD')
    rt = codec.rt_segments(codec.text_to_codes('Hello, AM radio'))
    return [
        ('core PS 1-4', codec.core_group(pi, 4, 0, 0, 1, 0, WAMD_PS), ('2AF190800406', '20A690188702')),
        ('core PS 5-8', codec.core_group(pi, 4, 0, 0, 1, 1, WAMD_PS), ('2AF190C003B5', '1B1A98100588')),
        ('core alert', codec.core_group(pi, 31, 0, 0, 1, 0, WAMD_PS, 1), ('2AF1FCA007D7', '20A690188702')),
        ('RT seg 0', codec.rt_group(0, 0, rt[0]), ('02432B6360CA', '379610208309')),
        ('RT seg 1', codec.rt_group(1, 0, rt[1]), ('1269039308ED', '3234B7868111')),
        ('RT seg 0, emergency', codec.rt_group(0, 0, rt[0], 2), ('02432B6360CA', '379610209297')),
        ('station ID', codec.ext_station(pi, 73977), ('2AF1800902EB', '7CD000000160')),
        ('AF list', codec.ext_af(pi, [codec.af_code(95.5), codec.af_code(750)]),
         ('2AF18A284A23', '1800000007DC')),
        ('clock', codec.ext_clock(pi, datetime.datetime(2026, 11, 13, 15, 27, tzinfo=datetime.timezone.utc)),
         ('2AF193BEB104', '5ED800000714')),
        ('RT+', codec.ext_rtplus(pi, 1, 1, (1, 8, 17), (4, 0, 5)), ('2AF19E0909B4', '0080100007A1')),
        ('clock, west of UTC', codec.ext_clock(pi, datetime.datetime(
            2026, 12, 18, 10, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=-5)))),
         ('2AF193BF4150', '1E05400004C1')),
        ('AF list of five', codec.ext_af(pi, [codec.af_code(f) for f in (95.5, 101.1, 750, 1650, 540)]),
         ('2AF18D2820E5', '224D808886B2')),
    ]


def test_check_code():
    syn = [codec.syndrome(1 << i) for i in range(47)]
    assert all(syn)
    assert not any(syn[i] == syn[j] for i, j in itertools.combinations(range(47), 2))
    assert not any(syn[i] ^ syn[j] ^ syn[k] == 0 for i, j, k in itertools.combinations(range(47), 3))
    one_two = set(syn) | {syn[i] ^ syn[j] for i, j in itertools.combinations(range(47), 2)}
    offs = list(codec.OFFSET.values())
    assert not any(a ^ b in one_two for a, b in itertools.combinations(offs, 2))
    assert codec.syndrome((1 << 47) - 1) not in offs
    assert codec.callsign_to_pi('WAMD') == 0x55E3
    # NRSC-4-B D.7: x0yz is sent as Axyz, xy00 as AFxy, and x000 goes through both
    for call, pi in (('KACR', 0xA145), ('KEOE', 0xAF1C), ('KAAA', 0xAFA1), ('WSB', 0x99A3), ('KZZZ', 0x54A7)):
        assert codec.callsign_to_pi(call) == pi, (call, '%04X' % codec.callsign_to_pi(call))
        assert codec.pi_to_callsign(pi) == call, (call, codec.pi_to_callsign(pi))


def test_vectors():
    for name, blocks, want in _vectors():
        got = tuple('%012X' % b for b in blocks)
        assert got == want, (name, got, want)
        assert all(codec.syndrome(b) in codec.OFFSET.values() for b in blocks), name


def test_loopback():
    fs = 6000
    rt = 'Queen - Bohemian Rhapsody (Remastered 2011 Extended Version)'
    e = Encoder(samp_rate=fs, deviation=15.0, bit_rate=93.75, call='WAMD', ps='AM 1650',
                rt=rt, rt_file='', facility_id=73977, af='95.5,750')
    e.quiet = True
    t0 = datetime.datetime(2026, 11, 13, 15, 27, 5, tzinfo=datetime.timezone.utc)
    e.clock = lambda: t0 + datetime.timedelta(seconds=e._gtime())    # simulated time, not the PC's
    d = Demodulator(fs, 93.75)
    carrier = np.ones(fs, np.complex64)
    for _ in range(45):                                  # 45 seconds
        d.process(e.modulate(carrier))
    assert d.pi == 0x55E3, d.pi
    assert d.ps == 'AM 1650 ', repr(d.ps)
    assert d.rt == rt, repr(d.rt)
    assert d.compact.facility_id == 73977
    assert d.compact.af_list == ['95.5 MHz', '750 kHz'], d.compact.af_list
    assert d.compact.clock == '2026-11-13 15:27 UTC (local +0 h)', d.compact.clock
    # the title is 52 characters: it has to travel in RT+ tag 1, which holds 64 (tag 2 holds 32)
    assert (d.compact.artist, d.compact.title) == ('Queen', rt[8:]), (d.compact.artist, d.compact.title)
    assert d.compact.counts['lost'] == 0 and d.compact.counts['fixed'] == 0, d.compact.counts


def test_slips():
    fs = 6000
    e = Encoder(samp_rate=fs, deviation=8.6, call='WAMD', ps='AM 1650', rt='Slip test', rt_file='')
    e.quiet = True
    y = e.modulate(np.ones(120 * fs, np.complex64))       # 2 minutes
    rng = np.random.default_rng(3)
    parts, i = [], 0
    while i < len(y):                                     # drop 5 to 300 samples every 4 to 8 s
        j = min(len(y), i + int(rng.uniform(4, 8) * fs))
        parts.append(y[i:j])
        i = j + int(rng.integers(5, 300))
    z = np.concatenate(parts)
    got = {}
    for slip in (False, True):
        d = Demodulator(fs, 93.75)
        d.compact.SLIP_SEARCH = slip
        for k in range(0, len(z), 3000):
            d.process(z[k:k + 3000])
        got[slip] = (d.compact.groups, d.compact.slips_found)
        assert d.ps == 'AM 1650 ' and d.rt == 'Slip test', (slip, d.ps, d.rt)
    assert got[True][1] > 0 and got[False][1] == 0, got
    assert got[True][0] > 1.3 * got[False][0], got     # following slips keeps far more groups


def test_alert_in_rt():
    # three core groups, then one RadioText group, and so on
    fs = 6000
    e = Encoder(samp_rate=fs, call='WAMD', ps='AM 1650', rt='x', rt_file='', rt_every=3, alert=2,
                alert_text='Tornado warning for Fulton County until 9 PM.')
    e.quiet = True
    d = Demodulator(fs, 93.75)
    seen = []
    d.log = lambda fr, kind, f: seen.append((kind, f.get('alert')))
    for _ in range(20):
        d.process(e.modulate(np.ones(fs, np.complex64)))
    assert d.compact.alert == 2, d.compact.alert
    assert ('rt', 2) in seen, seen[:6]
    assert d.rt.startswith('Tornado warning'), d.rt
    e.alert = 0
    for _ in range(10):
        d.process(e.modulate(np.ones(fs, np.complex64)))
    assert d.compact.alert == 0


def test_clock_offset():
    # the transmitter's bit clock against the receiver's sample clock, 100 ppm either way
    fs = 6000
    e = Encoder(samp_rate=fs, call='WAMD', ps='AM 1650', rt='Clock test', rt_file='')
    e.quiet = True
    y = e.modulate(np.ones(300 * fs, np.complex64))       # 5 minutes: the timing wraps 2 or 3 times
    for ppm in (+100, -100):
        t = np.arange(int(len(y) / (1 + ppm * 1e-6)) - 1) * (1 + ppm * 1e-6)
        i = t.astype(int)
        z = y[i] * (1 - (t - i)) + y[i + 1] * (t - i)
        d = Demodulator(fs, 93.75)
        for k in range(0, len(z), 3000):
            d.process(z[k:k + 3000])
        c = d.compact
        assert c.counts['lost'] == 0 and c.slips_found == 0, (ppm, c.counts, c.slips_found)
        assert c.counts['clean'] > 590, (ppm, c.counts)       # every block of the 5 minutes


# ---- the framer alone, fed bits ----
class _Bits:
    """What a framer needs from its demodulator, for tests that feed it bits."""
    bit_rate, log = 93.75, None

    def __init__(self):
        self.n = 0
        self.fr = None

    def now(self):
        return self.n / self.bit_rate

    def feed(self, bits):
        for b in bits:
            self.n += 1
            self.fr.push(int(b))
            self.fr.alert_tick()


def _framer():
    from pmds.framer import CompactFramer
    dec = _Bits()
    dec.fr = CompactFramer(dec)
    return dec, dec.fr


def _station(call, ps, rt, **kw):
    e = Encoder(samp_rate=6000, call=call, ps=ps, rt=rt, rt_file='', **kw)
    e.quiet = True
    return e


def _groups(e, n=1, kinds=None):
    """The bits of the next n groups; with kinds, skip ahead to the next group of one of them."""
    out = []
    while len(out) < n:
        kind, blocks, nbits = e.next_group()
        if kinds is None or kind.rstrip('0123456789') in kinds:
            out.append(codec.blocks_to_bits(blocks, nbits))
    return np.concatenate(out)


def test_alert_needs_two():
    a = _station('WAMD', 'AM 1650', 'Ordinary text')
    dec, fr = _framer()
    dec.feed(_groups(a, 12))
    assert fr.pi == 0x55E3 and fr.alert == 0
    pi, ps = 0x55E3, (codec.text_to_codes('AM 1650', True) + [0x20] * 8)[:8]
    one = codec.blocks_to_bits(codec.core_group(pi, 31, 0, 0, 0, 0, ps, 1))
    dec.feed(one)                                         # one group says emergency: not enough
    dec.feed(_groups(a, 6))
    assert fr.alert == 0, fr.alert
    text = codec.blocks_to_bits(codec.rt_group(0, 0, codec.text_to_codes('Ordinary'), 2))
    dec.feed(np.concatenate((text, text, text)))          # RadioText groups alone: not enough either
    assert fr.alert == 0, fr.alert
    dec.feed(_groups(a, 6))
    dec.feed(np.concatenate((text, one)))                 # two in a row, one of them a core group
    assert fr.alert == 2, fr.alert
    dec.feed(_groups(a, 4))                               # and it ends
    assert fr.alert == 0, fr.alert
    dec.feed(np.concatenate((one, one)))                  # two core groups
    assert fr.alert == 2, fr.alert


def test_one_station():
    a = _station('WAMD', 'AM 1650', 'Elvis Presley - Suspicious Minds', facility_id=73977, af='95.5')
    b = _station('KZZZ', 'OTHER', 'The other station, with other text', facility_id=12345, af='101.1')
    a_rt, b_ps = 'Elvis Presley - Suspicious Minds', 'OTHER   '
    dec, fr = _framer()
    shown = []
    dec.log = lambda f, kind, fields: shown.append((f.pi, f.ps, f.rt, f.facility_id, tuple(f.af_list)))

    def ours_only():
        for pi, ps, rt, fac, af in shown:
            assert pi in (None, 0x55E3), '%04X' % pi
            assert ps in (None, 'AM 1650 '), ps
            assert a_rt.startswith(rt), rt
            assert fac in (None, 73977) and af in ((), ('95.5 MHz',)), (fac, af)

    dec.feed(_groups(a, 1))
    assert fr.pi is None                                  # one core group is not yet a station
    dec.feed(_groups(a, 70))
    assert (fr.pi, fr.ps, fr.rt) == (0x55E3, 'AM 1650 ', a_rt), (fr.pi, fr.ps, fr.rt)
    assert (fr.facility_id, fr.af_list, fr.artist) == (73977, ['95.5 MHz'], 'Elvis Presley')
    ours_only()

    # the other station's groups exactly in step with ours, so nothing slips: an extended group
    # and a core group. Each names its station, so neither is ours to show. (A RadioText group
    # carries no PI; exactly in step, and clean on both sides, is the one way it could pass.)
    for kinds in (('station', 'af'), ('core',)):
        dec.feed(_groups(b, 1, kinds))
        dec.feed(_groups(a, 3))
    ours_only()
    assert (fr.pi, fr.rt, fr.facility_id, fr.af_list) == (0x55E3, a_rt, 73977, ['95.5 MHz'])

    # a short visit out of step, as when the other station fades up for a few seconds: three
    # of its groups over ours, 13 bits off our block boundaries, then ours again where they were
    bits, visit = _groups(a, 24), _groups(b, 3)
    bits[94 + 13:94 + 13 + len(visit)] = visit
    dec.feed(bits)
    ours_only()
    assert fr.slips_found >= 1 and (fr.pi, fr.rt) == (0x55E3, a_rt), (fr.slips_found, fr.pi, fr.rt)

    # the other station takes over: two of its core groups in a row, and everything of ours goes
    shown.clear()
    dec.feed(_groups(b, 2, ('core',)))
    assert (fr.pi, fr.rt, fr.facility_id, fr.af_list, fr.artist, fr.clock) == (0x54A7, '', None, [], None, None)
    dec.feed(_groups(b, 70))
    assert (fr.ps, fr.rt, fr.facility_id, fr.af_list) == (b_ps, 'The other station, with other text',
                                                          12345, ['101.1 MHz'])


def test_sample_rate():
    def run(rate, strict=True):
        e = Encoder(samp_rate=rate, rt_file='')
        e.quiet, e.strict_rate = True, strict
        e.modulate(np.ones(4, np.complex64))
    for rate in (192000, 96000, 48000, 6000):
        run(rate)
    for rate in (44100, 250000):                          # 851 ppm and 125 ppm off
        try:
            run(rate)
        except ValueError:
            pass
        else:
            raise AssertionError('%d Hz was accepted' % rate)
    run(44100, strict=False)                              # the GNU Radio block's choice: a warning


def _payload(blocks):
    """The 52-bit payload of an extended group."""
    return (((blocks[0] >> 11) & 0xFFFF) << 36) | (blocks[1] >> 11)


def test_clock_zone():
    utc = datetime.timezone.utc
    est = datetime.timezone(datetime.timedelta(hours=-5))
    want = codec.ext_clock(0x55E3, datetime.datetime(2026, 11, 13, 15, 27, tzinfo=utc))
    assert codec.ext_clock(0x55E3, datetime.datetime(2026, 11, 13, 15, 27)) == want   # no zone: UTC
    v = _payload(codec.ext_clock(0x55E3, datetime.datetime(2026, 11, 13, 10, 27, tzinfo=est)))
    assert v >> 24 == _payload(want) >> 24, '%013X' % v       # the same day, hour and minute (UTC)
    assert (v >> 18) & 63 == 32 | 10, '%013X' % v             # west of UTC, 10 half hours
    v = _payload(codec.ext_clock(0x55E3, datetime.datetime(2026, 11, 13, 23, 30, tzinfo=est)))
    mjd = (datetime.date(2026, 11, 14) - datetime.date(1858, 11, 17)).days
    assert (v >> 35, (v >> 30) & 31, (v >> 24) & 63) == (mjd, 4, 30), '%013X' % v   # the next day in UTC


def test_ext_fields():
    a = _station('WAMD', 'AM 1650', 'Elvis Presley - Suspicious Minds')
    dec, fr = _framer()
    dec.feed(_groups(a, 40))
    assert (fr.artist, fr.title) == ('Elvis Presley', 'Suspicious Minds'), (fr.artist, fr.title)

    def ext(blocks):
        dec.feed(codec.blocks_to_bits(blocks))
    pi, mjd = 0x55E3, (datetime.date(2026, 11, 13) - datetime.date(1858, 11, 17)).days
    ext(codec.ext_clock(pi, datetime.datetime(2026, 11, 13, 15, 27, tzinfo=datetime.timezone.utc)))
    good = '2026-11-13 15:27 UTC (local +0 h)'
    assert fr.clock == good, fr.clock
    for hh, mm, off in ((24, 0, 0), (31, 63, 0), (12, 60, 0), (12, 0, 29)):   # out of range: ignored
        ext(codec.ext_group(pi, codec.EXT_CLOCK, (mjd << 35) | (hh << 30) | (mm << 24) | (off << 18)))
        assert fr.clock == good, (hh, mm, off, fr.clock)

    tags = ((1, 16, 16), (4, 0, 13))                     # title, artist, as the encoder sends them
    ext(codec.ext_rtplus(pi, 1, 0, *tags))               # no item running (an advert): nothing shown
    assert (fr.artist, fr.title) == (None, None), (fr.artist, fr.title)
    ext(codec.ext_rtplus(pi, 1, 1, *tags))               # the item again
    assert (fr.artist, fr.title) == ('Elvis Presley', 'Suspicious Minds'), (fr.artist, fr.title)
    ext(codec.ext_rtplus(pi, 0, 1, (1, 16, 16), None))   # a new item, title only: the old artist goes
    assert (fr.artist, fr.title) == (None, 'Suspicious Minds'), (fr.artist, fr.title)

    ext(codec.ext_af(pi, [codec.af_code(95.5), 0x100 | 5, 0x000, codec.af_code(1650), 0x100 | 134]))
    assert fr.af_list == ['95.5 MHz', '1650 kHz'], fr.af_list   # entries outside the tables dropped
    ext(codec.ext_group(pi, codec.EXT_AF, (6 << 49) | (codec.af_code(101.1) << 40)))
    assert fr.af_list == ['95.5 MHz', '1650 kHz'], fr.af_list   # a count of 6: the group ignored


def test_rtplus_item_end():
    # a song, then station text naming no item: RT+ with item running 0 clears artist and title
    a = _station('WAMD', 'AM 1650', 'Fleetwood Mac - Go Your Own Way', facility_id=73977)
    dec, fr = _framer()
    dec.feed(_groups(a, 120))
    assert (fr.artist, fr.title) == ('Fleetwood Mac', 'Go Your Own Way'), (fr.artist, fr.title)
    a.rt = 'WAMD News Talk 1650'
    dec.feed(_groups(a, 120))
    assert fr.rt == 'WAMD News Talk 1650' and (fr.artist, fr.title) == (None, None), (fr.rt, fr.artist, fr.title)
    # a rotation that shows the song in one part and the station in the other: the song is on
    # the air throughout, so the artist and title stay; when the now-playing file names no song,
    # they go
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        np_txt = os.path.join(tmp, 'np.txt')
        with open(np_txt, 'w') as f:
            f.write('Fleetwood Mac - Go Your Own Way')
        b = _station('WAMD', 'AM 1650', '', facility_id=73977)
        b._file_prog = '1t:\\r"%s"/1t:WAMD News Talk 1650' % np_txt
        dec, fr = _framer()
        shown, gaps = False, 0
        for g in range(300):
            dec.feed(_groups(b, 1))
            if fr.artist:
                shown = True
            elif shown:
                gaps += 1
        assert shown and not gaps and fr.title == 'Go Your Own Way', (shown, gaps, fr.title)
        with open(np_txt, 'w') as f:
            f.write('Talk all night')
        dec.feed(_groups(b, 200))
        assert (fr.artist, fr.title) == (None, None), (fr.rt, fr.artist, fr.title)
    # artist and title from a now-playing JSON, with characters the RDS set doesn't have
    text = codec.codes_to_text(codec.text_to_codes('Guns N\u2019 Roses - Sweet Child O\u2019 Mine'))
    assert codec.rtplus_tags(text, 'Guns N\u2019 Roses', 'Sweet Child O\u2019 Mine') == [(1, 16, 19), (4, 0, 13)]


def test_ext_schedule():
    # extended slots, for many start times within the minute and many moments of a song change:
    # the clock within 20 s of each new minute (and the right minute), RT+ twice within 30 s of
    # the change, the station ID and AF list never more than 60 s apart, a core group in every 3
    # and the whole name within 6 s
    gsec = 94 / 93.75
    worst = dict(rtplus=0.0, station=0.0, af=0.0, clock=0.0, ps=0.0)
    for start in range(0, 60, 7):
        for change in range(30, 80, 3):
            e = _station('WAMD', 'AM 1650', 'Artist One - Title One', facility_id=73977, af='95.5,750')
            t0 = datetime.datetime(2026, 12, 18, 14, 59, start, tzinfo=datetime.timezone.utc)
            e.clock = lambda e=e, t0=t0: t0 + datetime.timedelta(seconds=e._gtime() - gsec)   # group start
            seen, kinds, halves = {}, [], {}
            for g in range(200):
                if g == change:
                    e.rt = 'Artist Two - Title Two'
                kind, blocks, _ = e.next_group()
                end = (g + 1) * gsec
                kinds.append(kind)
                if kind.startswith('core'):                  # each half of the name within 6 s
                    worst['ps'] = max(worst['ps'], end - halves.get(kind, 0.0))
                    halves[kind] = end
                if kind in ('station', 'af', 'rt+', 'clock'):
                    seen.setdefault(kind, []).append(end)
                if kind == 'clock':
                    d1 = blocks[0] >> 11
                    v = ((d1 & 0xFFFF) << 36) | (blocks[1] >> 11)
                    sent = ((v >> 30) & 31, (v >> 24) & 63)
                    t = t0 + datetime.timedelta(seconds=g * gsec)
                    assert sent == (t.hour, t.minute), (start, change, sent, t)
            for name in ('station', 'af'):
                ts = [0.0] + seen[name]
                worst[name] = max(worst[name], max(b - a for a, b in zip(ts, ts[1:])))
            after = [t for t in seen['rt+'] if t > change * gsec]
            worst['rtplus'] = max(worst['rtplus'], after[1] - change * gsec)
            for m in range(1, 4):                        # each minute that began after the start
                edge = 60 * m - start
                if edge + 25 < 200 * gsec:
                    worst['clock'] = max(worst['clock'], min(t for t in seen['clock'] if t > edge) - edge)
            assert all('core0' in kinds[i:i + 3] or 'core1' in kinds[i:i + 3] for i in range(len(kinds) - 2))
    assert worst['rtplus'] <= 30 and worst['clock'] <= 20, worst
    assert worst['station'] <= 60 and worst['af'] <= 60 and worst['ps'] <= 6, worst
    # and each half of the name within 6 s with an alert's pause and catch-up in the way
    e = _station('WAMD', 'AM 1650', 'Artist One - Title One', facility_id=73977, af='95.5,750')
    last, wait = {}, 0.0
    for g in range(300):
        e.alert = 2 if 100 <= g < 170 else 0
        kind = e.next_group()[0]
        if kind.startswith('core'):
            wait = max(wait, (g - last.get(kind, -1)) * gsec)
            last[kind] = g
    assert wait <= 6, wait


def test_encoder_check():
    # the reference encoder on tests/check_encoder.py's script, at 6000 Hz: every check passes
    import contextlib
    import importlib.util
    import io
    import tempfile
    here = os.path.dirname(os.path.abspath(__file__))
    spec = importlib.util.spec_from_file_location('check_encoder', os.path.join(here, 'check_encoder.py'))
    ce = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ce)
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, 'ref.cf32')
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ce.make_reference(path, 6000)
            r = ce.check(path, 6000)
    lines = [ln for ln in out.getvalue().splitlines() if 'FAIL' in ln or 'WARN' in ln]
    assert r.n['FAIL'] == 0 and r.n['WARN'] == 0, lines


def test_ps_spaces():
    for ps, want in (('  WAMD', '  WAMD  '), ('AM  1650', 'AM  1650'), ('WAMD\r\n', 'WAMD    '),
                     ('A LONGER NAME', 'A LONGER')):
        e = _station('WAMD', ps, 'x')
        assert codec.codes_to_text(e._ps_codes()) == want, (ps, codec.codes_to_text(e._ps_codes()))
    dec, fr = _framer()
    dec.feed(_groups(_station('WAMD', '  WAMD', 'x'), 8))
    assert fr.ps == '  WAMD  ', repr(fr.ps)


def test_alert_escalation():
    e = _station('WAMD', 'AM 1650', 'x', alert=1,
                 alert_text='Tornado warning for Fulton County until 9 PM. Take shelter now in a basement '
                            'or an interior room on the lowest floor. Stay away from windows. Leave mobile '
                            'homes for a sturdy building.')
    pages = e._alert_pages()
    assert len(set(p[:4] for p in pages)) >= 3, pages
    while e._page < 1:                                   # the test reaches its second page
        e.next_group()
    for _ in range(6):                                   # partway through it
        e.next_group()
    assert e._page == 1 and e._seg > 0, (e._page, e._seg)
    e.alert = 2                                          # and becomes an emergency
    kind, blocks, _ = e.next_group()
    while not kind.startswith('rt'):
        kind, blocks, _ = e.next_group()
    b1, b2 = blocks[0] >> 11, blocks[1] >> 11
    text = codec.codes_to_text([(b1 >> (8 * (3 - i))) & 0xFF for i in range(4)])
    assert (kind, b2 & 3, text) == ('rt0', 2, pages[0][:4]), (kind, b2 & 3, text)


def test_one_rate():
    # 93.75 bit/s BPSK only: other rates are on the experimental-qpsk branch
    assert Demodulator().bit_rate == 93.75 and Encoder().bit_rate == 93.75
    assert len(Demodulator().framers) == 1
    for make in (lambda: Demodulator(6000, 46.875), lambda: Encoder(bit_rate=187.5)):
        try:
            make()
        except ValueError as e:
            assert 'experimental-qpsk' in str(e), e
        else:
            raise AssertionError('another bit rate was accepted')


def _rt_groups(e, n):
    """The next n RadioText groups the encoder sends, as (segment, A/B, level, 8 characters)."""
    out = []
    while len(out) < n:
        kind, blocks, _ = e.next_group()
        if kind.startswith('rt'):
            b1, b2 = blocks[0] >> 11, blocks[1] >> 11
            codes = [(b1 >> (8 * (3 - i))) & 0xFF for i in range(4)] + \
                    [(b2 >> (4 + 8 * (3 - i))) & 0xFF for i in range(4)]
            out.append(((b1 >> 33) & 7, (b1 >> 32) & 1, b2 & 3, codes))
    return out


def test_alert_pages():
    text = ('Tornado warning for Fulton County until 9 PM. Take shelter now in a basement or an '
            'interior room on the lowest floor. Stay away from windows. Leave mobile homes for a '
            'sturdy building.')
    e = _station('WAMD', 'AM 1650', 'x', alert=1, alert_text=text)
    pages = e._alert_pages()
    assert len(pages) == 3 and ' '.join(pages) == text, pages      # broken between words, nothing lost
    assert all(len(codec.text_to_codes(p)) <= 64 for p in pages), [len(p) for p in pages]
    long = _station('WAMD', 'AM 1650', 'x', alert=2, alert_text='See  ' + 'x' * 70 + '   now')
    assert long._alert_pages() == ['See', 'x' * 64, 'xxxxxx now'], long._alert_pages()  # broken at the 64th
    sent = _rt_groups(e, 80)
    assert all(level == 1 for _, _, level, _ in sent)                # a test: level 1 in every group
    runs, cur = [], None                                             # runs of groups with one A/B flag
    for seg, ab, _, codes in sent:
        if cur is None or ab != cur[0]:
            cur = [ab, []]
            runs.append(cur)
        cur[1].append((seg, codes))
    for k, (ab, groups) in enumerate(runs[:len(pages)]):
        segs = codec.rt_segments(codec.text_to_codes(pages[k]))
        assert [g[0] for g in groups] == list(range(len(segs))) * 2, (k, [g[0] for g in groups])
        assert [g[1] for g in groups] == segs * 2, k                 # the page, whole, twice
        assert k == 0 or ab != runs[k - 1][0]
    # and a receiver shows it as a test, with the text
    dec, fr = _framer()
    dec.feed(_groups(_station('WAMD', 'AM 1650', 'x', alert=1, alert_text='Short test text.'), 12))
    assert (fr.alert, fr.pty, fr.rt) == (1, 30, 'Short test text.'), (fr.alert, fr.pty, fr.rt)


def test_alert_timeout():
    a = _station('WAMD', 'AM 1650', 'Ordinary text')
    dec, fr = _framer()
    dec.feed(_groups(a, 12))
    ps = (codec.text_to_codes('AM 1650', True) + [0x20] * 8)[:8]
    alarm = codec.blocks_to_bits(codec.core_group(0x55E3, 31, 0, 0, 0, 0, ps, 1))
    dec.feed(np.concatenate((alarm, alarm)))
    assert fr.alert == 2
    rng = np.random.default_rng(7)                       # then the signal is gone: no group at all
    dec.feed(rng.integers(0, 2, int(15 * 93.75)))
    assert fr.alert == 2, 'timed out too soon'
    dec.feed(rng.integers(0, 2, int(6 * 93.75)))         # 21 s with nothing to confirm it
    assert fr.alert == 0, 'never timed out'


def _flip(blocks, i, bit):
    """The group with one bit of block i flipped (bit 0 is the last check bit)."""
    out = list(blocks)
    out[i] ^= 1 << bit
    return out


def test_repairs():
    pi = 0x55E3
    new = (codec.text_to_codes('XY 1650', True) + [0x20] * 8)[:8]
    hurt = codec.blocks_to_bits(_flip(codec.core_group(pi, 4, 0, 0, 1, 0, new), 1, 30))   # a character bit
    fac = codec.blocks_to_bits(_flip(codec.ext_station(pi, 12345), 1, 40))
    for strict in (False, True):
        dec, fr = _framer()
        fr.strict = strict
        dec.feed(_groups(_station('WAMD', 'AM 1650', 'x', facility_id=73977), 30))
        assert (fr.ps, fr.facility_id) == ('AM 1650 ', 73977)
        dec.feed(hurt)
        dec.feed(fac)
        assert (fr.ps, fr.facility_id) == ('AM 1650 ', 73977), (strict, fr.ps, fr.facility_id)  # held
        dec.feed(hurt)
        dec.feed(fac)
        if strict:                                       # nothing repaired, so nothing changes
            assert (fr.ps, fr.facility_id) == ('AM 1650 ', 73977), (fr.ps, fr.facility_id)
            assert fr.counts['fixed'] == 0 and fr.counts['lost'] >= 4, fr.counts
        else:                                            # the second copy agrees: shown
            assert (fr.ps, fr.facility_id) == ('XY 1650 ', 12345), (fr.ps, fr.facility_id)
            assert fr.counts['fixed'] == 4, fr.counts


def test_counts():
    fs = 6000
    e = Encoder(samp_rate=fs, deviation=8.6, call='WAMD', ps='AM 1650', rt='Count test', rt_file='')
    e.quiet = True
    d = Demodulator(fs, 93.75)
    fr = d.compact
    for _ in range(30):                                  # 30 s of the station
        d.process(e.modulate(np.ones(fs, np.complex64)))
    on, off = fr.sync_time()
    assert fr.synced and fr.syncs == 1 and 27.0 < on < 30.0, (fr.synced, fr.syncs, on, off)
    assert fr.counts['clean'] > 50 and fr.counts['fixed'] == 0 and fr.counts['lost'] == 0, fr.counts
    for _ in range(15):                                  # then 15 s of carrier, no data
        d.process(np.ones(fs, np.complex64))
    on2, off2 = fr.sync_time()
    assert not fr.synced and fr.syncs == 1, (fr.synced, fr.syncs)
    assert abs(fr.elapsed() - 45.0) < 0.1 and abs(on2 + off2 - fr.elapsed()) < 1e-9, (fr.elapsed(), on2, off2)
    assert on < on2 < on + 6.0 and 0 < fr.counts['lost'] < 15, (on, on2, fr.counts)   # sync held a few blocks
    d.reset()                                            # a retune: everything starts over
    d.process(np.ones(fs, np.complex64))
    assert fr.elapsed() < 1.1 and fr.sync_time()[0] == 0.0 and fr.syncs == 0, (fr.elapsed(), fr.sync_time())
    assert fr.counts == {'clean': 0, 'fixed': 0, 'lost': 0}, fr.counts


def test_reserved():
    pi = 0x55E3
    a = _station('WAMD', 'AM 1650', 'Elvis Presley - Suspicious Minds', facility_id=73977, af='95.5')
    dec, fr = _framer()
    dec.feed(_groups(a, 40))
    before = (fr.pi, fr.ps, fr.rt, fr.pty, fr.facility_id, list(fr.af_list), fr.clock, fr.artist, fr.title)
    ps = (codec.text_to_codes('AM 1650', True) + [0x20] * 8)[:8]
    core = codec.core_group(pi, 4, 0, 0, 1, 0, ps)
    b1, b2 = core[0] >> 11, core[1] >> 11
    spare = [codec.make_block(b1 | 0x3FF, codec.OFFSET['core1']),           # block 1 bits 9 to 0
             codec.make_block(b2 | 0xF, codec.OFFSET['core2'])]             # block 2 bits 3 to 0
    rt = codec.rt_segments(codec.text_to_codes(fr.rt))

    def level3(seg):                                     # rt_group() won't send the reserved level
        g = codec.rt_group(seg, fr._ab, rt[seg])
        return [g[0], codec.make_block((g[1] >> 11) | 3, codec.OFFSET['rt2'])]
    groups = [spare, spare] + [level3(0)] * 3
    groups += [codec.ext_group(pi, typ, (0x5A5A5A5A5A5A5 * typ) & ((1 << 52) - 1)) for typ in range(4, 16)]
    rtb = codec.rt_group(1, fr._ab, rt[1])
    groups += [[rtb[0], codec.make_block((rtb[1] >> 11) | 0xC, codec.OFFSET['rt2'])]]   # block 2 bits 3, 2
    dec.feed(np.concatenate([codec.blocks_to_bits(g) for g in groups]))
    after = (fr.pi, fr.ps, fr.rt, fr.pty, fr.facility_id, list(fr.af_list), fr.clock, fr.artist, fr.title)
    assert after == before and fr.alert == 0, (before, after, fr.alert)
    assert fr.counts['lost'] == 0 and fr.counts['fixed'] == 0, fr.counts
    # level 3 is no alert: after an emergency core group it doesn't make the second of two
    alarm = codec.core_group(pi, 31, 0, 0, 1, 0, ps, 1)
    dec.feed(np.concatenate([codec.blocks_to_bits(g) for g in (alarm, level3(0))]))
    assert fr.alert == 0, fr.alert


def test_text():
    dec, fr = _framer()
    dec.feed(_groups(_station('WAMD', 'AM 1650', 'First text, the old one'), 30))
    assert fr.rt == 'First text, the old one', fr.rt
    ab = 1 - fr._ab
    new = codec.rt_segments(codec.text_to_codes('Second message here'))

    def rt(seg):
        dec.feed(codec.blocks_to_bits(codec.rt_group(seg, ab, new[seg])))
    rt(1)                                                # an A/B change, segment 1 first: the old text
    assert fr.rt == '', repr(fr.rt)                      # goes, and nothing shows past the gap
    rt(0)
    assert fr.rt == 'Second message h', repr(fr.rt)      # segments 0 and 1, in order
    rt(2)
    assert fr.rt == 'Second message here', repr(fr.rt)
    # G0: accents kept where the table has the letter, plain letter where it doesn't, else a space
    for text, want in (('Beyoncé ¿Qué tal? Ñandú, 72°F, 5 €', 'Beyoncé ¿Qué tal? Ñandú, 72°F, 5 €'),
                       ('Dvořák Łódź Ā', 'Dvořák ódź A'), ('“Hi” – it’s…', '"Hi" - it\'s...'),
                       ('é ß', 'é ß')):
        got = codec.codes_to_text(codec.text_to_codes(text))
        assert got == want, (text, got)
    assert codec.codes_to_text(codec.text_to_codes('café', upper=True)) == 'CAFÉ'


def test_sketch_copy():
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'c'))
    import sync_firmware
    assert not sync_firmware.stale(), 'run python c/sync_firmware.py: ' + ', '.join(sync_firmware.stale())


if __name__ == '__main__':
    for t in (test_check_code, test_vectors, test_loopback, test_slips, test_clock_offset, test_alert_in_rt,
              test_alert_needs_two, test_one_station, test_sample_rate, test_clock_zone, test_ext_fields,
              test_ps_spaces, test_alert_escalation, test_alert_pages, test_alert_timeout, test_repairs,
              test_counts, test_reserved, test_text, test_one_rate, test_rtplus_item_end, test_ext_schedule,
              test_encoder_check, test_sketch_copy):
        t()
        print('ok  ', t.__name__)
