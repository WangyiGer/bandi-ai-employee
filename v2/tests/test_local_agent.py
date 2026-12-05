from __future__ import annotations

from bandi.local_agent import _capability_tier


def test_capability_tier_tracks_permissions():
    assert _capability_tier(write=False, dangerous=False) == 0
    assert _capability_tier(write=True, dangerous=False) == 1
    assert _capability_tier(write=False, dangerous=True) == 2
    assert _capability_tier(write=True, dangerous=True) == 2
