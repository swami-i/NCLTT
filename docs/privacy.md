---
title: NCLTT privacy policy
---

# NCLTT privacy policy

*Last updated 17 December 2026 (v1.14: update check)*

NCLTT runs entirely on your own computer. It has no accounts, no analytics, no advertising and no telemetry, and the developer receives no information about you or how you use it.

## What it connects to

To do its job, NCLTT contacts only these official tribunal websites:

- **nclat.nic.in**: the NCLAT live display board, court lists, cause lists and case status
- **nclt.gov.in**: NCLT display boards and cause lists
- **efiling.nclt.gov.in**: NCLT case status

The only things it sends them are what you ask it to look up: a bench or court, and a case number or item number. Those sites' own privacy policies apply to those requests.

**Updates.** Once an hour it also asks GitHub (**api.github.com**) whether a newer version of NCLTT has been released. That request carries nothing about you, your reminders or your cases, only what any web request does (your IP address, seen by GitHub). If you click *Update now*, the new version is downloaded from **github.com**. GitHub's privacy statement applies to those requests.

## What it stores

Your reminders, settings, a log file and downloaded cause lists are kept only on your computer, in `%LOCALAPPDATA%\NCLTT`. Nothing is uploaded. Uninstalling NCLTT (Settings > Apps > Installed apps > NCLTT > Uninstall) deletes them.

## Statement

This program will not transfer any information to other networked systems unless specifically requested by the user or the person installing or operating it. (The hourly update check sends no information about you; see *Updates* above.)

## Contact

Questions: open an issue at <https://github.com/swami-i/NCLTT/issues>.
