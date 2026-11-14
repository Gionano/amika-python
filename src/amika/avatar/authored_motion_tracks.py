"""Native lifecycle adapter for the reference recorded idle/talking controls.

The read-only live2dCompanion.js controls supplied fade/loop settings. Its current
update loop restarts idle and updates an already-started action manager; this
adapter explicitly ties recorded talking ownership to the native speaking state.
Models without recorded motions retain their separate authored pose controllers.
No asset discovery, I/O, Core evaluation, or playback acknowledgment occurs here.
"""

from dataclasses import dataclass, replace
import math
from threading import current_thread

from .native_motion import MotionToken, MotionTracks, NativeMotion


class AuthoredMotionError(ValueError):
    """Recorded motion ownership cannot advance safely."""


@dataclass(frozen=True)
class AuthoredMotionState:
    idle_token: MotionToken | None
    talking_token: MotionToken | None
    stopping: bool
    speaking: bool
    bank_enabled: bool


def _motion(value, *, talking=False):
    if value is None:
        return None
    if not isinstance(value, NativeMotion):
        raise AuthoredMotionError("Recorded motions must be admitted NativeMotion values.")
    if talking:
        return replace(value, fade_in=.3, fade_out=.4)
    return replace(value, fade_in=.45)


class AuthoredMotionTracks:
    """Own recorded loops on one motion controller without cancelling foreigners.

    Both recorded loops fade in once. Speech/bank transitions request the owned
    talking loop's .4-second stop; repeated updates never extend its tail.
    A stopped loop restarts only after all entries on that track finish.
    """

    def __init__(self, idle=None, talking=None):
        self._idle = _motion(idle)
        self._talking = _motion(talking, talking=True)
        self._thread = current_thread()
        self._tracks = None
        self._last_time = None
        self._talking_token = None
        self._retired = False
        self._state = AuthoredMotionState(None, None, False, False, False)

    @property
    def idle(self):
        return self._idle

    @property
    def talking(self):
        return self._talking

    @property
    def state(self):
        return self._state

    def _configuration(self, tracks):
        if not isinstance(tracks, MotionTracks):
            raise AuthoredMotionError("Recorded loops require one admitted MotionTracks controller.")
        if self._tracks is not None and tracks is not self._tracks:
            raise AuthoredMotionError("Recorded loops cannot move to another model controller.")
        # Validate both clips before starting idle or changing either channel.
        for motion in (self._idle, self._talking):
            if motion is None:
                continue
            if (motion.parameters != tracks.parameters or motion.parts != tracks.parts
                    or motion.eye_blink_ids != tracks.eye_blink_ids
                    or motion.lip_sync_ids != tracks.lip_sync_ids
                    or motion.part_opacity_behavior != tracks.part_opacity_behavior):
                raise AuthoredMotionError("Recorded motion catalogues differ from the owned model.")

    def update(self, tracks: MotionTracks, now, *, speaking=False, bank_enabled=False):
        if self._retired or current_thread() is not self._thread:
            raise AuthoredMotionError("Recorded motion adapter is retired or owned by another thread.")
        if type(now) not in (int, float):
            raise AuthoredMotionError("Recorded motion clocks must be finite numbers.")
        try:
            now = float(now)
        except OverflowError:
            raise AuthoredMotionError("Recorded motion clock exceeds its limit.") from None
        if not math.isfinite(now) or not 0 <= now <= 1e12:
            raise AuthoredMotionError("Recorded motion clock exceeds its limit.")
        if self._last_time is not None and now < self._last_time:
            raise AuthoredMotionError("Recorded motion clocks must be monotonic.")
        if type(speaking) is not bool or type(bank_enabled) is not bool:
            raise AuthoredMotionError("Speech and bank flags must be boolean.")
        self._configuration(tracks)
        idle_finished = tracks.is_finished("idle", now)
        action_finished = tracks.is_finished("action", now)
        current_action = tracks.current_token("action", now)
        desired = speaking and not bank_enabled
        try:
            if self._idle is not None and idle_finished:
                tracks.start_idle(self._idle, now, loop=True, loop_fade_in=False)
            if self._talking_token is not None and current_action not in (None, self._talking_token):
                # A newer action belongs to someone else; the old token cannot
                # stop or replace that action on a late speech/bank transition.
                self._talking_token = None
            if not desired:
                if self._talking_token is not None and current_action == self._talking_token:
                    tracks.cancel(self._talking_token, now, fade_out=.4)
            elif self._talking is not None and action_finished:
                self._talking_token = tracks.start_action(
                    self._talking, now, loop=True, loop_fade_in=False)
            action = tracks.current_token("action", now)
            finished = tracks.is_finished("action", now)
            owned_action = action if action == self._talking_token else None
            stopping = self._talking_token is not None and action is None and not finished
            if finished:
                self._talking_token = None
            state = AuthoredMotionState(tracks.current_token("idle", now), owned_action,
                stopping, speaking, bank_enabled)
        except Exception:
            self._retired = True
            raise
        self._tracks, self._last_time, self._state = tracks, now, state
        return state
