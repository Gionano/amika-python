"""Native audio prototypes; device capture always requires an explicit command."""

from .clock import PlaybackClock, PlaybackIdentity, PlaybackResult

__all__ = ["PlaybackClock", "PlaybackIdentity", "PlaybackResult"]
