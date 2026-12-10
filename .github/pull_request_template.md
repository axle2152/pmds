## Summary

<!-- What this changes and why, in a few lines. -->

## Changes

<!-- The parts touched: specification, Python package, C decoder, firmware, GNU Radio tools, documentation. -->

## Testing

- [ ] `python tests/test_pmds.py` passes
- [ ] `python tests/test_c.py` passes (if the decoder or `c/` changed), and `python c/sync_firmware.py` was run after changing `c/`
- [ ] `python tests/test_addon.py` passes (if `pmds_addon.py` or the decoder changed)
- [ ] The `.grc`'s embedded copies match (if `pmds_encoder.py` or `skywave_channel.py` changed)

## Specification

- [ ] Nothing sent on the air or measured changed, or the specification is updated: Appendix A vectors, section 11, revision history

## Licences

- [ ] Nothing in `pmds/`, `c/` or `firmware/` imports GNU Radio or copies from the GPL files
