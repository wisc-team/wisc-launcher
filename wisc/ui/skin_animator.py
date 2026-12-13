"""Procedural motion for the Minecraft skin rig."""

from __future__ import annotations

from dataclasses import dataclass
import math
import random

from wisc.services.skins import CAPE_BAND_HEIGHT, CAPE_JOINTS, SkinPose, rotate_skin_point


@dataclass
class _Spring:
    value: float = 0.0
    velocity: float = 0.0

    def step(self, target: float, dt: float, response: float) -> float:
        # Exact critically damped step for a fixed target over this frame.
        displacement = self.value - target
        slope = self.velocity + response * displacement
        decay = math.exp(-response * dt)
        self.value = target + (displacement + slope * dt) * decay
        self.velocity = (self.velocity - response * slope * dt) * decay
        if abs(self.value - target) < 0.006 and abs(self.velocity) < 0.03:
            self.value = target
            self.velocity = 0.0
        return self.value


class SkinAnimator:
    """Keep the feet planted and animate joints above the hips."""

    def __init__(self, rng: random.Random | None = None) -> None:
        self._rng = rng if rng is not None else random.Random()
        self.reset()

    def reset(self) -> None:
        self._time = 0.0
        self._idle_weight = _Spring()
        self._head_yaw = _Spring()
        self._head_pitch = _Spring()
        self._arm_swing = _Spring()
        self._cape_swing = _Spring()
        self._cape_lift = _Spring()
        self._cape_flutter = _Spring()
        self._glance = (0.0, 0.0)
        self._glance_time = 1.8

    def _idle_gaze(self, dt: float) -> tuple[float, float]:
        self._glance_time -= dt
        if self._glance_time <= 0.0:
            if self._glance[0]:
                self._glance = (0.0, 0.0)
                self._glance_time = self._rng.uniform(2.4, 5.4)
            else:
                side = self._rng.choice((-1, 1))
                self._glance = (side * self._rng.uniform(10.0, 18.0), self._rng.uniform(-5.0, 4.0))
                self._glance_time = self._rng.uniform(0.65, 1.15)
        return self._glance

    def _flex_cape(self, pose: SkinPose, flutter: float) -> None:
        x, y, z, pitch, yaw, roll = pose["cape"]
        rotation = (math.radians(pitch), math.radians(yaw), math.radians(roll))
        phase = self._time * math.tau * 1.55
        joints = CAPE_JOINTS[1:]
        # The wave travels downwards and grows toward the loose hem.
        for band, joint in enumerate(joints):
            drop = (band + 0.5) / len(joints)
            bend = math.radians(flutter * drop * math.sin(phase - 5.0 * drop))
            dx, dy, dz = rotate_skin_point(
                0.0, -CAPE_BAND_HEIGHT * math.cos(bend), -CAPE_BAND_HEIGHT * math.sin(bend), *rotation,
            )
            x, y, z = x + dx, y + dy, z + dz
            pose[joint] = (x, y, z, pitch, yaw, roll)

    def step(
        self,
        dt: float,
        rest: SkinPose,
        *,
        idle: bool = True,
        spin_vel: float = 0.0,
        tilt_vel: float = 0.0,
        gaze: tuple[float, float] | None = None,
        dragging: bool = False,
    ) -> SkinPose:
        dt = min(0.1, max(0.0, dt))
        self._time += dt
        idle_weight = self._idle_weight.step(float(idle), dt, 10.0)
        breath = math.sin(self._time * math.tau / 4.5) * idle_weight
        shift = math.sin(self._time * math.tau / 7.4) * idle_weight
        chest = (breath * 1.5 - shift * 0.4, shift * 1.5, shift * 1.35)

        if gaze is None:
            gaze = self._idle_gaze(dt) if idle and not dragging else (0.0, 0.0)
        gaze_yaw, gaze_pitch = gaze
        head_yaw = self._head_yaw.step(gaze_yaw, dt, 13.0)
        head_pitch = self._head_pitch.step(gaze_pitch, dt, 13.0)

        turn = max(-1.0, min(1.0, spin_vel / 260.0))
        arm_swing = self._arm_swing.step(turn * 8.0 if idle else 0.0, dt, 11.0)
        outward = (0.9 + breath * 0.55 + abs(arm_swing) * 0.24) * idle_weight

        offsets = {
            "head": (head_pitch - chest[0] * 0.7, head_yaw - chest[1] * 0.75,
                     -chest[2] * 0.8 - head_yaw * 0.09),
            "right_arm": (breath * 1.35 + arm_swing, 0.0, -outward),
            "left_arm": (breath * 1.15 - arm_swing, 0.0, outward),
        }
        flutter = 0.0
        if "cape" in rest:
            cape_speed = min(1.0, math.hypot(turn, tilt_vel / 120.0))
            cape_swing = self._cape_swing.step(turn * 12.0, dt, 9.0)
            cape_lift = self._cape_lift.step(cape_speed * 21.0, dt, 10.0)
            flutter = self._cape_flutter.step(cape_speed * 38.0, dt, 9.0)
            offsets["cape"] = (breath * 1.5 + cape_lift, 0.0, cape_swing)
        hx, hy, hz, rx, ry, rz = rest["torso"]
        torso_angles = (rx + chest[0], ry + chest[1], rz + chest[2])
        chest_rad = tuple(math.radians(angle) for angle in chest)
        pose = {**rest, "torso": (hx, hy, hz, *torso_angles)}
        for name, (drx, dry, drz) in offsets.items():
            if name not in rest:
                continue
            x, y, z, rx, ry, rz = rest[name]
            # The neck, shoulders and cape move with the chest about the hip joint.
            x, y, z = rotate_skin_point(x - hx, y - hy, z - hz, *chest_rad)
            pose[name] = (hx + x, hy + y, hz + z, rx + chest[0] + drx, ry + chest[1] + dry, rz + chest[2] + drz)
        if flutter >= 0.35:
            self._flex_cape(pose, flutter)
        return pose
