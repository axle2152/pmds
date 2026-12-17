# Contributing to PMDS

Thanks for your interest. PMDS is an experimental draft, not a standard, and the most useful
help right now is evidence from real radios and real stations, and a fresh pair of eyes on the
specification.

## Ways to help

- **Bench and on-air reports.** What you transmitted or received, on what equipment, and what a
  radio did with it. Recordings are welcome: say the file format, the sample rate and the
  frequency it was tuned to, since a raw I/Q file carries none of them. The
  [field report form](https://github.com/axle2152/pmds/issues/new?template=field_report.yml)
  asks for the details that matter.
- **Listening tests.** Whether a radio plays anything it shouldn't on a PMDS station, car radios
  above all (specification, sections 10 and 12).
- **A decoder of your own.** Written from the specification alone, without the reference code.
  Where you had to guess, the specification needs fixing; tell us where.
- **Review of the specification.** Questions and proposals are welcome as issues. The
  [specification form](https://github.com/axle2152/pmds/issues/new?template=spec_feedback.yml)
  asks which section.
- **Prior art.** Anything published that the specification's section 2 doesn't list yet.

## Before a pull request

Install from this folder and run the tests:

    pip install -e .
    python tests/test_pmds.py     # every time
    python tests/test_c.py        # when the decoder or c/ changes (needs a C compiler)
    python tests/test_addon.py    # when pmds_addon.py changes (needs GNU Radio)
    python tests/check_encoder.py --reference ref.cf32 && python tests/check_encoder.py ref.cf32
                                  # when the encoder changes: its output against the specification

On Ubuntu 22.04 install with `pip install --user --no-build-isolation -e .` instead.

A few rules keep the pieces in step:

- **The specification is the intent.** Where it and the code disagree, the code is the bug. A
  change to what is sent, or to a measured result, updates the specification too: its
  Appendix A test vectors, section 11 and the revision history.
- **Two decoders, one answer.** The C decoder in `c/` must give exactly the same bits as the
  Python one; `tests/test_c.py` checks that. After changing `c/`, run
  `python c/sync_firmware.py` to refresh the Teensy sketch's copy.
- **New physical layers go on the `experimental-qpsk` branch first**, compared with today's
  signal on the same simulator presets, false-display runs, co-channel test and audibility
  measures, then by ear. Main changes only when a variant wins.
- **Plain language.** The README is written for a general reader; keep it that way.

## Licences

The repository has three, by part:

| Part | Licence |
| --- | --- |
| `docs/PMDS_Draft_Specification.md` | CC BY 4.0 |
| `pmds/`, `c/`, `firmware/` | Apache License 2.0 |
| The GNU Radio tools at the top level (`pmds_*.py`, `skywave_channel.py`, `am_data_tx.grc`) | GPL 3.0 or later |

A contribution is accepted under the licence of the files it changes. Keep the Apache parts
free of GPL code: nothing in `pmds/`, `c/` or `firmware/` may import GNU Radio or copy from the
GPL files.

## What stays out

- **HD Radio (NRSC-5) code.** It's proprietary and licensed; no flowgraphs, decoders or signal
  simulators for it.
- **Code that carries out an attack.** Spoofing PMDS data is a known weakness of this version,
  documented in the specification's section 12. Discuss it openly, but don't contribute tools
  that do it. See [SECURITY.md](SECURITY.md).
