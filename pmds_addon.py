# Copyright 2026 Michael Foley
# SPDX-License-Identifier: GPL-3.0-or-later
#
# This program is free software: you can redistribute it and/or modify it under the terms of
# the GNU General Public License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY;
# without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.
# See the GNU General Public License for more details: <https://www.gnu.org/licenses/>.
"""
pmds_addon.py - PMDS for the all-mode-receiver tuner
====================================================
Install this repository once (pip install -e <this folder>) and the all-mode-receiver tuner
finds PMDS by itself: on AM it decodes PMDS station data and shows it the way it shows RDS on
FM (call letters, name, RadioText, program type, the alert), with a PMDS lamp and meters in
the Advanced window, and the PMDS data monitor on key I. Without it the tuner is a plain AM
radio. The tuner finds it through the all_mode_receiver.addons entry point in pyproject.toml.

The data path, on the AM receiver's channel (48 kHz, before its own carrier lock):
  carrier PLL   about 1 Hz, below where the data has its energy. The AM receiver's own
                4 Hz lock (set for C-QUAM) would follow and cancel part of the data.
  data channel  low-pass to 500 Hz (the data is within about +/-200 Hz), decimated by 8 to
                6000 Hz
  decoder       one PmdsDecoder, 93.75 bit/s BPSK

PmdsDecoder, data_path() and the constants are also what pmds_check.py and
pmds_channel_test.py use, so the bench tools decode exactly as the tuner does.
"""
import math

import numpy as np
from gnuradio import gr, filter, analog
from gnuradio.filter import firdes

from pmds.codec import pi_to_callsign
from pmds.demod import Demodulator

PMDS_FS    = 6000                             # data path sample rate: 64 samples per bit
PLL_HZ     = 1.0                              # carrier PLL; a 4 Hz one follows (and eats) part of the data
PLL_PULL_HZ = 60.0                            # how far off frequency the PLL will pull in


# ---------------------------------------------------------------------------
# PMDS decoder block
# ---------------------------------------------------------------------------
# The signal processing and the framer are pmds.Demodulator (pmds/demod.py, pmds/framer.py);
# this is the GNU Radio block around it.

class PmdsDecoder(Demodulator, gr.sync_block):
    """pmds.Demodulator as a GNU Radio sink: complex in at fs, carrier on the real axis."""

    def __init__(self, fs=6000):
        gr.sync_block.__init__(self, name='PMDS decoder', in_sig=[np.complex64], out_sig=None)
        Demodulator.__init__(self, fs)

    def work(self, input_items, output_items):
        return self.process(input_items[0])


def data_path(tb, src, ch_rate):
    """Build the PMDS data path on a channel at ch_rate (a multiple of 6000 Hz, carrier near
    0 Hz) and connect it: tb.connect(src, PLL, data channel, decoder). Returns
    (pll, data_lp, decoder)."""
    pll = analog.pll_carriertracking_cc(2 * math.pi * PLL_HZ / ch_rate,
                                        2 * math.pi * PLL_PULL_HZ / ch_rate,
                                        -2 * math.pi * PLL_PULL_HZ / ch_rate)
    taps = firdes.low_pass(1.0, ch_rate, 500.0, 300.0, filter.window.WIN_HAMMING)
    lp = filter.fir_filter_ccf(int(ch_rate) // PMDS_FS, taps)
    dec = PmdsDecoder(PMDS_FS)
    tb.connect(src, pll, lp, dec)
    return pll, lp, dec


def clock(secs):
    """Seconds as m:ss, or h:mm:ss from an hour (the readout and the data monitor)."""
    s = int(secs)
    return '%d:%02d:%02d' % (s // 3600, s // 60 % 60, s % 60) if s >= 3600 else '%d:%02d' % (s // 60, s % 60)


def confirmed(fr):
    """In sync, and past the block that confirms it. The framer takes sync on two good blocks in
    a row, which noise (or a C-QUAM station's L-R) passes now and then, and drops it again when
    the next block fails; it empties its block results on taking sync and fills them from that
    next block on. So nothing lights for a sync that never held. A slip, moved to while in sync,
    keeps its results and stays confirmed."""
    return bool(fr.synced and fr.results)


# ---------------------------------------------------------------------------
# The add-on (the interface is all-mode-receiver's docs/ADDONS.md)
# ---------------------------------------------------------------------------

class Addon:
    """PMDS on the all-mode-receiver AM receiver."""
    BANDS = ('AM',)
    NAME = 'PMDS'

    def __init__(self, rx):
        self.pll, self.lp, self.decoder = data_path(rx, rx.addon_tap(), rx.ch_rate)
        self._pi, self._call = None, None

    # ---- what the PMDS data monitor (pmds_monitor.py) uses ----
    def set_pmds_strict(self, on):
        """Strict: no error correction, so the block counts show the raw channel."""
        self.decoder.set_strict(on)

    def pmds_best(self):
        """The framer: block counts, the station on show, the group log."""
        return self.decoder.best()

    # ---- the add-on interface ----
    def reset(self):
        self.decoder.reset()

    def update(self, now):
        best = self.pmds_best()
        if not best.syncs:
            return None                                  # never in sync since tuning: nothing to say
        # Once sync has been found, always say whether it holds: the tuner keeps the last report
        # when update() returns None, so a sync found on noise and lost before a group came
        # through (no data yet, as before tuning) left the RDS legend lit until the next retune.
        # No 'mono' report: the tuner decides stereo by its own pilot test (a steady tone at
        # exactly 25 Hz, standing well clear of its surroundings), which PMDS data doesn't pass,
        # and a pilot it hears always wins. That way a false PMDS sync on a real C-QUAM station,
        # whose L-R sits on the same phase (bass panned to one side puts plenty in PMDS's band),
        # can't cost the station its stereo.
        out = dict(synced=confirmed(best), rate=best.rate(), bler=best.bler(), fixed=best.fixed(),
                   dev_deg=best.dev_deg(), snr_db=best.snr_db(), cn_db=best.cn_db())
        if best.pi is not None:
            if best.pi != self._pi:
                self._pi, self._call = best.pi, pi_to_callsign(best.pi)
            out.update(pi=best.pi, call=self._call, ps=best.ps or '', rt=best.rt or '',
                       pty=best.pty, tp=best.tp, ta=best.ta, alert=best.alert or 0,
                       af=list(best.af_list), ct=best.clock, facility_id=best.facility_id,
                       artist=best.artist, title=best.title)
        return out

    def readout(self):
        best = self.pmds_best()
        if best.last_group_t < 0 and not best.synced:
            return f'PMDS: searching   tuned {clock(best.elapsed())}'
        cn = best.cn_db()
        song = ' / '.join(x for x in (best.artist, best.title) if x)
        extra = '   '.join(x for x in (
            f"facility {best.facility_id}" if best.facility_id else '',
            f"RT+ {song}" if song else '') if x)
        c, (on, off), el = best.counts, best.sync_time(), best.elapsed()
        return (f"PMDS {'synced' if best.synced else 'lost'}   "
                f"data {best.dev_deg():4.1f} deg  SNR {best.snr_db():4.1f} dB  "
                f"C/N {'--' if cn is None else f'{cn:.1f} dB'} in-band   {best.fixed():3.0f}% repaired"
                + (f"   {extra}" if extra else '')
                + f"\nPMDS since tune {clock(el)}: in sync {clock(on)} ({100.0 * on / el if el > 0 else 0.0:.1f}%), "
                f"not {clock(off)}, sync found {best.syncs}x   blocks {c['clean']} clean, "
                f"{c['fixed']} repaired, {c['lost']} lost")

    def meter(self):
        best = self.pmds_best()
        heard = best.last_group_t >= 0 or best.synced
        if best.synced:
            return ('PMDS data', max(0.0, min(best.snr_db(), 40.0)) / 40.0, f"{best.dev_deg():4.1f} deg")
        return ('PMDS data', 0.0, 'lost' if heard else 'none')

    @classmethod
    def make_window(cls, parent, current):
        """The PMDS data monitor: every block and group as the decoders see them."""
        from pmds_monitor import PmdsMonitor
        return PmdsMonitor(parent, current)
