"""Load a trusted HHTools export and render a single pose on the GL owner thread."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from io import BytesIO
from itertools import product
from pathlib import Path
from zipfile import ZipFile

import mujoco as mj
import numpy as np

WIDTH, HEIGHT = 640, 360


@dataclass(frozen=True)
class Scene:
    """Only the server supplies paths. An empty entry selects the built-in example."""

    xml: Path | None = None
    trajectory: Path | bytes | None = field(default=None, repr=False)
    projects: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if (self.xml is None) != (self.trajectory is None):
            raise ValueError("A replay needs both the MuJoCo XML and the HHTools NPZ")
        if not isinstance(self.projects, tuple) or any(
            not isinstance(project, str) or not project or ":" in project
            for project in self.projects
        ):
            raise ValueError("Invalid project allowlist")


@dataclass(frozen=True)
class View:
    frame: int = 0
    azimuth: float = 115.0
    elevation: float = -12.0
    zoom: float = 1.0


def _array(archive: ZipFile, key: str, limit: int) -> np.ndarray:
    """Check NPY dimensions before numpy allocates memory from a declared shape."""
    info = archive.getinfo(key + ".npy")
    if info.file_size > limit:
        raise ValueError("Array exceeds the playback budget")
    with archive.open(info) as stream:
        version = np.lib.format.read_magic(stream)
        if version == (1, 0):
            shape, _, dtype = np.lib.format.read_array_header_1_0(stream)
        elif version == (2, 0):
            shape, _, dtype = np.lib.format.read_array_header_2_0(stream)
        else:
            raise ValueError("Unsupported array version")
        if (
            dtype.kind not in "fiuUS"
            or len(shape) > 2
            or math.prod(shape) * dtype.itemsize != info.file_size - stream.tell()
        ):
            raise ValueError("Invalid array header")
        stream.seek(0)
        return np.load(stream, allow_pickle=False)


def load_trajectory(model: mj.MjModel, path: Path | bytes) -> tuple[np.ndarray, float]:
    """Map named scalar joints into MuJoCo qpos, including the free root at offset 0."""
    if (
        not 7 <= model.nq <= 512
        or model.jnt_type[0] != mj.mjtJoint.mjJNT_FREE
        or any(
            kind not in (mj.mjtJoint.mjJNT_HINGE, mj.mjtJoint.mjJNT_SLIDE)
            for kind in model.jnt_type[1:]
        )
    ):
        raise ValueError("Expected one floating root followed by scalar joints")
    limit = 128 * 1024**2
    if (len(path) if isinstance(path, bytes) else Path(path).stat().st_size) > limit:
        raise ValueError("Scene archive exceeds 128 MiB")
    with ZipFile(BytesIO(path) if isinstance(path, bytes) else path) as archive:
        if sum(info.file_size for info in archive.infolist()) > limit:
            raise ValueError("Scene archive exceeds 128 MiB uncompressed")
        q = _array(archive, "joint_q", limit)
        names = _array(archive, "dof_names", 1024**2)
        fmt = _array(archive, "root_quat_format", 4096).item()
        rates = [
            float(_array(archive, key, 4096).item())
            for key in ("fps", "sample_rate")
            if key + ".npy" in archive.namelist()
        ]
        if not rates or not math.isclose(rates[0], rates[-1], rel_tol=1e-5):
            raise ValueError("Missing or conflicting sample rates")
        fps = rates[-1]
    if (
        q.ndim != 2
        or not 1 <= len(q) <= 300_000
        or q.shape[1] != model.nq
        or q.size * 8 > limit
        or q.dtype.kind not in "fiu"
        or not np.isfinite(q).all()
        or not 0 < fps <= 1000
    ):
        raise ValueError("Invalid joint_q or sample rate")
    if names.shape != (model.nq - 7,) or names.dtype.kind not in "SU":
        raise ValueError("Expected one name per joint")
    dofs = names.astype(str).tolist()
    if any(not name for name in dofs) or len(set(dofs)) != len(dofs):
        raise ValueError("Joint names must be unique and non-empty")
    columns = {name: i for i, name in enumerate(dofs, 7)}
    if isinstance(fmt, bytes):
        fmt = fmt.decode("ascii")
    if fmt not in ("xyzw", "wxyz"):
        raise ValueError("Unknown root quaternion convention")
    qpos = np.empty(q.shape, dtype=np.float64)
    qpos[:, :3] = q[:, :3]
    qpos[:, 3:7] = q[:, [6, 3, 4, 5]] if fmt == "xyzw" else q[:, 3:7]
    norm = np.linalg.norm(qpos[:, 3:7], axis=1, keepdims=True)
    if np.any(norm < 1e-8) or not np.isfinite(norm).all():
        raise ValueError("Invalid root orientation")
    qpos[:, 3:7] /= norm
    for joint_id in range(1, model.njnt):
        name = model.joint(joint_id).name
        if name not in columns:
            raise ValueError("Model and trajectory joints differ")
        qpos[:, model.jnt_qposadr[joint_id]] = q[:, columns[name]]
    return qpos, fps


_DEMO_XML = """
<mujoco>
  <visual>
    <headlight ambient=".52 .52 .52" diffuse=".5 .5 .5"/>
    <rgba haze=".14 .19 .26 1"/>
  </visual>
  <asset>
    <texture type="skybox" builtin="gradient" rgb1=".19 .28 .40" rgb2=".09 .12 .17"
             width="128" height="512"/>
    <texture name="floor" type="2d" builtin="checker" rgb1=".23 .31 .40" rgb2=".20 .27 .35"
             width="256" height="256"/>
    <material name="mat" texture="floor" texrepeat="2 2" texuniform="true"/>
  </asset>
  <default><geom rgba=".78 .86 .92 1"/></default>
  <worldbody>
    <light pos="1 -2 4" dir="-.25 .5 -1" diffuse=".8 .8 .8"/>
    <geom type="plane" size="0 0 .05" material="mat"/>
    <body pos="0 0 .83">
      <freejoint/>
      <geom type="box" pos="0 0 .17" size=".2 .11 .26" rgba=".09 .49 .94 1"/>
      <geom type="sphere" size=".15" pos="0 0 .62"/>
      <geom type="box" size=".105 .048 .04" pos="0 -.11 .63" rgba=".04 .11 .2 1"/>
      <body pos=".28 0 .35">
        <joint name="right" axis="0 1 0"/>
        <geom type="capsule" size=".065" fromto="0 0 0 0 0 -.48"/>
        <geom type="sphere" pos="0 0 -.52" size=".08" rgba=".09 .49 .94 1"/>
      </body>
      <body pos="-.28 0 .35">
        <joint name="left" axis="1 0 0"/>
        <geom type="capsule" size=".065" fromto="0 0 0 0 0 -.48"/>
      </body>
      <geom type="capsule" size=".082" fromto=".12 0 -.08 .12 0 -.74"/>
      <geom type="capsule" size=".082" fromto="-.12 0 -.08 -.12 0 -.74"/>
    </body>
  </worldbody>
</mujoco>
"""


class Renderer:
    """Construct, render and close on the same thread, including on client disconnect."""

    def __init__(self, scene: Scene):
        if scene.xml is None:
            model = mj.MjModel.from_xml_string(_DEMO_XML)
            self.fps = 30.0
            self.poses = np.tile(model.qpos0, (120, 1))
            phase = np.arange(len(self.poses)) * (2 * np.pi / len(self.poses))
            self.poses[:, 7] = -1.4 + 1.2 * np.cos(phase)
            self.poses[:, 8] = 0.35 * np.sin(phase * 2)
        else:
            assert scene.trajectory is not None
            model = mj.MjModel.from_xml_path(str(scene.xml))
            self.poses, self.fps = load_trajectory(model, scene.trajectory)
        self.model = model
        self.data = mj.MjData(model)
        model.vis.global_.offwidth = WIDTH
        model.vis.global_.offheight = HEIGHT
        self.camera = mj.MjvCamera()
        mj.mjv_defaultCamera(self.camera)
        self._studio = not np.any(model.geom_bodyid == 0)
        if self._studio:
            model.vis.headlight.active = 1
            model.vis.headlight.ambient[:] = [0.49, 0.51, 0.55]
            model.vis.headlight.diffuse[:] = [0.25, 0.26, 0.28]
            model.vis.headlight.specular[:] = 0.15
            model.vis.rgba.fog[:] = [0.93, 0.95, 0.98, 1.0]
            model.vis.map.fogstart = 5.5
            model.vis.map.fogend = 9.0
        self._moving = (model.geom_bodyid > 0) & (model.geom_group <= 2)
        if not self._moving.any():
            raise ValueError("The replay needs visible robot geometry")
        boxes = model.geom_aabb[self._moving]
        signs = np.array(list(product((-1, 1), repeat=3)))
        self._corners = boxes[:, None, :3] + boxes[:, None, 3:] * signs
        mj.mj_forward(model, self.data)
        # Avoid zooming in on crouches. Let the camera back up for extended poses.
        self._rest_distance = self._frame_robot(View())
        self.renderer = mj.Renderer(model, height=HEIGHT, width=WIDTH)
        self._last: View | None = None
        self._pixels: np.ndarray | None = None

    def _frame_robot(self, view: View) -> float:
        """Fit the projected corners of each moving visual, accounting for depth."""
        rotations = self.data.geom_xmat[self._moving].reshape(-1, 3, 3)
        positions = self.data.geom_xpos[self._moving, None, :]
        points = (self._corners @ rotations.swapaxes(1, 2) + positions).reshape(-1, 3)
        center = (points.max(axis=0) + points.min(axis=0)) / 2
        self.camera.lookat[:] = center
        az, el = np.radians([view.azimuth, view.elevation])
        forward = np.array([np.cos(az) * np.cos(el), np.sin(az) * np.cos(el), np.sin(el)])
        right = np.array([np.sin(az), -np.cos(az), 0])
        up = np.cross(right, forward)
        relative = points - center
        span = np.maximum(np.abs(relative @ up), np.abs(relative @ right) * HEIGHT / WIDTH)
        tangent = math.tan(math.radians(self.model.vis.global_.fovy) / 2)
        return float(np.max(1.18 * span / tangent - relative @ forward))

    def _add_studio(self) -> None:
        """Decorate the render scene only, leaving simulation geometry untouched."""
        scene = self.renderer.scene
        camera = scene.camera[0]
        if not self.model.nlight and scene.nlight < len(scene.lights):
            light = scene.lights[scene.nlight]
            if hasattr(light, "type"):
                light.type = mj.mjtLightType.mjLIGHT_DIRECTIONAL
            else:
                light.directional = 1
            light.pos[:] = self.camera.lookat + [2, 1, 4]
            light.dir[:] = [-0.436, -0.218, -0.873]
            light.diffuse[:] = [0.33, 0.32, 0.30]
            light.specular[:] = 0.12
            light.castshadow = 1
            scene.nlight += 1

        identity = np.eye(3).ravel()

        def box(size, pos, color, mat=identity):
            if scene.ngeom >= scene.maxgeom:
                return
            geom = scene.geoms[scene.ngeom]
            mj.mjv_initGeom(geom, mj.mjtGeom.mjGEOM_BOX, size, pos, mat, color)
            geom.specular = 0
            scene.ngeom += 1

        # A distant backdrop fades into fog. The grid is anchored to world coordinates.
        depth = camera.frustum_far * 0.9
        axes = np.column_stack((np.cross(camera.forward, camera.up), camera.up, -camera.forward))
        scene.flags[mj.mjtRndFlag.mjRND_FOG] = 1
        box(
            [depth, depth, 0.01],
            camera.pos + depth * camera.forward,
            [0.76, 0.80, 0.84, 1],
            axes.ravel(),
        )
        if camera.pos[2] < 0:
            return
        x, y = np.round(2 * self.camera.lookat[:2]) / 2
        box([depth, depth, 0.01], [x, y, -0.014], [0.88, 0.91, 0.95, 1])
        for i in range(-20, 21):
            color = [0.71, 0.76, 0.83, 1]
            box([10, 0.002, 0.0005], [x, y + i / 2, -0.002], color)
            box([0.002, 10, 0.0005], [x + i / 2, y, -0.002], color)

    def render(self, view: View) -> np.ndarray:
        if self._last == view and self._pixels is not None:
            return self._pixels
        self.data.qpos[:] = self.poses[view.frame]
        self.data.time = view.frame / self.fps
        mj.mj_forward(self.model, self.data)
        self.camera.distance = max(self._rest_distance, self._frame_robot(view)) / view.zoom
        self.camera.azimuth = view.azimuth
        self.camera.elevation = view.elevation
        self.renderer.update_scene(self.data, camera=self.camera)
        if self._studio:
            self._add_studio()
        self._pixels = self.renderer.render()
        self._last = view
        return self._pixels

    def close(self) -> None:
        self.renderer.close()
