"""Real-browser automation for the Xuexitong platform.

The engine drives a normal Chromium-family browser over the DevTools protocol and
operates the published Chaoxing pages exactly as a person would. It never signs or
replays platform packets, so the platform sees the same requests as a manual study
session. Every public operation is fail-closed and reports short error codes.
"""
