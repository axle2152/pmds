# Security

## What to report privately

Bugs that a crafted signal or file could use to make the reference code misbehave, for
example:

- the C decoder or the Teensy firmware reading past a buffer, crashing or hanging on a
  malformed WAV file or I/Q stream;
- the Python encoder or decoder doing something unsafe with the text files it reads
  (`rt_file`, `alert_file` and the like);
- the tuner add-on misbehaving on a crafted signal.

Report these through GitHub's private vulnerability reporting: on the repository's
**Security** tab, choose **Report a vulnerability**. Please don't open a public issue for
them. Include what you sent, what happened and the version (`pmds.__version__`, or the commit).

## What isn't a vulnerability report

**Spoofing.** Anyone can put PMDS data on a station's channel, with little power and no access
to the station. That is a known property of this version, set out in the specification's
section 12, and the reason receivers don't break in or change the volume for an alert
(section 8). Ideas for dealing with it are welcome as ordinary issues. Please don't post
working attack tools.

## Versions

Fixes go into `main` and the next release. This is a volunteer project, so replies are best
effort.
