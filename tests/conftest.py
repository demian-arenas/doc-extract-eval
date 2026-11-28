"""Shared pytest configuration.

The Hypothesis ``ci`` profile is derandomized so property tests are reproducible;
``make check`` and CI select it with ``--hypothesis-profile=ci``.
"""

from hypothesis import settings

settings.register_profile("ci", derandomize=True, max_examples=200, deadline=None)
