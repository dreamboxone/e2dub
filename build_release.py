#!/usr/bin/env python3
"""Build the two public e2dub packages: one DEB and one universal IPK."""
import build_deb
import build_oealliance_ipk


def build():
    build_deb.build()
    build_oealliance_ipk.build()


if __name__ == "__main__":
    build()
