#!/usr/bin/env python3
# Copyright 2026 Michael Foley
# SPDX-License-Identifier: GPL-3.0-or-later
"""
test_addon.py - does PMDS decode through the all-mode-receiver tuner's AM receiver?

    python tests/test_addon.py
    python tests/test_addon.py --radio /path/to/all-mode-receiver

End to end, in GNU Radio: a simulated AM station (a carrier with a 1 kHz tone at 50%, PMDS
from pmds.Encoder at 8.6 degrees, noise for 40 dB C/N) goes in where the dongle would, at the
receiver's 960 ksps, into all-mode-receiver's own AMReceiver with the PMDS add-on attached the
way the tuner attaches it. Then the station data the tuner shows must be right: call letters,
name, RadioText, the alert, and the receiver must never mistake the data for a C-QUAM stereo
pilot, before or after PMDS syncs. Runs with and without an alert, faster than real time.

And the RDS legend (rds_synced), through the tuner's own add-on code with bits fed straight to
the framer: off before anything is heard; off for a sync taken on two good blocks and dropped on
the next (noise passes that now and then: before, the tuner kept the add-on's first report and
the legend stayed lit until a retune); lit once a sync holds; off again when it's lost.

Needs GNU Radio and a copy of all-mode-receiver: --radio, or the ALL_MODE_RECEIVER
environment variable, or a folder named all-mode-receiver beside this repository. Without
either, it says so and stops.
"""
import argparse
import math
import os
import sys
import threading
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
TOP = os.path.dirname(HERE)
sys.path.insert(0, TOP)
failed = 0
ALERT_TEXT = 'This is a test of the AM data alert flag.'      # replaces the RadioText while on


def check(name, ok, detail):
    global failed
    failed += not ok
    print(f"  {'ok  ' if ok else 'FAIL'} {name:44s} {detail}")


def station(secs, alert, fs=48000):
    """The station at 48 kHz complex baseband: 1 + 0.5 sin(1 kHz), with PMDS on its phase."""
    from pmds.encoder import Encoder
    e = Encoder(samp_rate=fs, deviation=8.6, call='WAMD', ps='AM 1650',
                rt='Hello, AM radio', rt_file='', alert=alert, alert_text=ALERT_TEXT,
                facility_id=73977)
    e.quiet = True
    t = np.arange(int(secs * fs)) / fs
    carrier = (1.0 + 0.5 * np.sin(2 * np.pi * 1000.0 * t)).astype(np.complex64)
    return e.modulate(carrier)


def run(secs, alert=0):
    from gnuradio import gr, blocks, analog, filter
    from radio.am import AMReceiver
    import radio.addons
    import pmds_addon
    from pmds.codec import callsign_to_pi

    class EntryPoint:                    # what the installed entry point would hand the tuner
        name = 'pmds'

        def load(self):
            return pmds_addon.Addon
    radio.addons._entry_points = lambda: [EntryPoint()]
    x = station(secs, alert)

    class Dongle(gr.hier_block2):
        """The station where the dongle would be: 960 ksps, 20 kHz below the tuned LO, noise."""
        def __init__(self, rate, ch_rate=48000):
            gr.hier_block2.__init__(self, 'pmds_station', gr.io_signature(0, 0, 0),
                                    gr.io_signature(1, 1, gr.sizeof_gr_complex))
            src = blocks.vector_source_c(x.tolist(), False)
            up = filter.rational_resampler_ccc(rate // ch_rate, 1)
            self.lo = analog.sig_source_c(rate, analog.GR_COS_WAVE, 0.0, 0.1)
            mix, add = blocks.multiply_cc(), blocks.add_cc()
            n0 = 0.1 ** 2 * 1e-4 / 1e4 * rate                  # 40 dB C/N in 10 kHz
            noise = analog.noise_source_c(analog.GR_GAUSSIAN, math.sqrt(n0), 11)
            self.connect(src, up, (mix, 0))
            self.connect(self.lo, (mix, 1))
            self.connect(mix, (add, 0))
            self.connect(noise, (add, 1))
            self.connect(add, self)
            self.station_hz = self.centre = 1650e3

        def set_center_freq(self, f, *a):
            self.centre = f
            self.lo.set_frequency(self.station_hz - self.centre)
            return f

        def get_gain_range(self, *a):
            raise RuntimeError('none')

        def __getattr__(self, name):               # the other osmosdr settings: accepted
            if name.startswith('__'):
                raise AttributeError(name)
            try:        # GNU Radio's own methods first: 3.10.1 finds them (to_basic_block...) here
                return getattr(object.__getattribute__(self, '_impl'), name)
            except AttributeError:
                return lambda *a, **k: 0

    class Rx(AMReceiver):
        def _make_source(self, args):
            return Dongle(self.samp_rate)

        def _make_audio_sink(self, rate, device):
            return blocks.null_sink(gr.sizeof_float)

    rx = Rx(freq=1650e3)
    rx.set_auto_ceiling(8000)
    rx.set_if_mode('auto')
    rx.set_wide(False)
    done = threading.Event()
    rx.start()
    threading.Thread(target=lambda: (rx.wait(), done.set()), daemon=True).start()
    t0, synced_at, stereo_last = time.monotonic(), None, None
    while not done.is_set():
        try:
            rx.update_blend()
        except RuntimeError:
            pass                                          # the watchdog, once the station ends
        now = time.monotonic()                            # the receiver's own clock: its stereo
        if rx.rds_synced and synced_at is None:           # blend fades in wall-clock time
            synced_at = now
        if rx.pilot_on or rx.current_blend > 0:
            stereo_last = now
        time.sleep(0.02)
    rx._update_addons(time.monotonic())
    a = rx.addons[0] if rx.addons else None
    print(f"PMDS{', alert on' if alert else ''}: {secs:.0f} s of station "
          f"in {time.monotonic() - t0:.0f} s")
    check('the add-on attached to the AM receiver', a is not None and a.alive,
          'PMDS' if a is not None else 'not attached')
    if a is None:
        return
    check('in sync', rx.rds_synced, f"synced {rx.rds_synced}")
    check('call letters', (rx.rds_pi, rx.rds_call) == (callsign_to_pi('WAMD'), 'WAMD'),
          f"PI {rx.rds_pi if rx.rds_pi is None else format(rx.rds_pi, '04X')} {rx.rds_call}")
    check('station name', rx.rds_ps == 'AM 1650 ', repr(rx.rds_ps))
    want_rt = ALERT_TEXT if alert else 'Hello, AM radio'
    check('RadioText (the alert text, during an alert)', rx.rds_rt == want_rt, repr(rx.rds_rt))
    check('the alert', rx.station.get('alert', 0) == alert, f"alert {rx.station.get('alert')}")
    check('blocks lost', rx.rds_bler < 5, f"{rx.rds_bler:.0f}%")
    # the tuner's pilot test (a steady tone at exactly 25 Hz, well clear of its surroundings)
    # must not take the data for a C-QUAM pilot
    check('no stereo from the data, ever', stereo_last is None,
          'never stereo' if stereo_last is None else
          f"stereo at {stereo_last - t0:.1f} s" + (f" (PMDS synced at {synced_at - t0:.1f} s)" if synced_at else ''))
    check("the add-on's line and meter for the window",
          a.readout().startswith('PMDS synced') and a.meter()[0] == 'PMDS data', a.readout()[:60])
    fr = a.obj.pmds_best()                           # the add-on itself, inside the tuner's wrapper
    on, off = fr.sync_time()
    c = fr.counts
    check('its second line: exact counts and times since tuning',
          f"{c['clean']} clean, {c['fixed']} repaired, {c['lost']} lost" in a.readout()
          and abs(on + off - fr.elapsed()) < 1e-6 and fr.syncs >= 1 and on > 0,
          a.readout().split('\n')[-1][:90])


def lamp():
    """The RDS legend through the tuner's own add-on code (radio.addons.Attached and the
    receiver's _update_addons), the add-on's framer fed bits directly."""
    import types
    import radio.addons
    from radio.receiver import Receiver
    import pmds_addon
    from pmds import Encoder, codec
    from pmds.framer import CompactFramer

    class Bits:                                       # what the add-on asks its decoder for
        bit_rate, log = 93.75, None

        def __init__(self):
            self.n, self.fr = 0, None

        def now(self):
            return self.n / self.bit_rate

        def best(self):
            return self.fr

        def dev_deg(self):
            return 8.6

        def snr_db(self):
            return 30.0

        def cn_db(self):
            return 40.0

        def feed(self, bits):
            for b in bits:
                self.n += 1
                self.fr.push(int(b))

    dec = Bits()
    dec.fr = CompactFramer(dec)
    obj = pmds_addon.Addon.__new__(pmds_addon.Addon)  # the add-on without its GNU Radio data path
    obj.decoder, obj._pi, obj._call = dec, None, None
    rx = types.SimpleNamespace(addons=[radio.addons.Attached('pmds', obj)], station={},
                               has=lambda feature: False, **radio.addons.STATION_DEFAULTS)

    def legend():
        Receiver._update_addons(rx, dec.now())
        return rx.rds_synced if rx.addons[0].alive else None   # None: the add-on stopped
    e = Encoder(samp_rate=6000, call='WAMD', ps='AM 1650', rt='Hello, AM radio', rt_file='')
    e.quiet = True

    def group():
        _, blocks, nbits = e.next_group()
        return codec.blocks_to_bits(blocks, nbits)
    print('\nThe RDS legend')
    rng = np.random.default_rng(5)
    dec.feed(rng.integers(0, 2, 300))
    check('nothing heard: off', (legend(), dec.fr.syncs) == (False, 0), f"syncs {dec.fr.syncs}")
    dec.feed(group())                                 # two good blocks: sync taken, not yet held
    held = dec.fr.synced
    check('two good blocks (sync taken, not yet held): off', held and legend() is False, f"framer synced {held}")
    bad = group()[:CompactFramer.N].copy()            # the next block damaged: sync dropped
    bad[[3, 17, 30]] ^= 1
    dec.feed(bad)
    check('the next block bad (sync dropped, no data ever): off',
          not dec.fr.synced and dec.fr.syncs == 1 and dec.fr.last_group_t < 0 and legend() is False,
          f"framer synced {dec.fr.synced}, syncs {dec.fr.syncs}")
    dec.feed(np.concatenate([group() for _ in range(12)]))
    check('a sync that holds: lit', legend() is True and rx.rds_call == 'WAMD', f"{rx.rds_synced}, {rx.rds_call}")
    dec.feed(rng.integers(0, 2, 47 * 12))
    check('lost again: off', not dec.fr.synced and legend() is False, f"framer synced {dec.fr.synced}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument('--radio', default=os.environ.get('ALL_MODE_RECEIVER',
                                                       os.path.join(os.path.dirname(TOP), 'all-mode-receiver')))
    a = ap.parse_args()
    try:
        from gnuradio import gr
    except ImportError:
        print('GNU Radio is not installed here, so there is nothing to test.')
        return 0
    if not os.path.isfile(os.path.join(a.radio, 'radio', 'am.py')):
        print(f'all-mode-receiver not found at {a.radio}: give its folder with --radio.')
        return 0
    sys.path.insert(0, os.path.abspath(a.radio))
    print('GNU Radio', gr.version(), '| all-mode-receiver at', os.path.abspath(a.radio))
    lamp()
    run(30)
    run(30, alert=2)
    print('\nAll passed.' if not failed else f'\n{failed} failed.')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
