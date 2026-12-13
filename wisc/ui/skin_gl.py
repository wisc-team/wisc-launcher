"""Offscreen OpenGL scene for the Skins preview rendered via GLRenderService."""

from __future__ import annotations

import array
from dataclasses import dataclass
import math

from PIL import Image
from PyQt6.QtGui import QImage, QMatrix4x4
from PyQt6.QtOpenGL import QOpenGLBuffer, QOpenGLTexture

from wisc.services.skins import (
    CAPE_BAND_HEIGHT, CAPE_JOINTS, PREVIEW_HEIGHT, PREVIEW_SCALE, PREVIEW_WIDTH, PREVIEW_Y_OFFSET, SkinPose,
    cape_face_bands, cape_joint_vertex,
)
from wisc.ui.gl_service import GLRenderContext, GLScene

FRAME_WIDTH = PREVIEW_WIDTH * 3 // 2
FRAME_HEIGHT = PREVIEW_HEIGHT * 3 // 2

_GL_TRIANGLES = 0x0004
_GL_COLOR_BUFFER_BIT = 0x4000
_GL_DEPTH_BUFFER_BIT = 0x0100
_GL_DEPTH_TEST = 0x0B71
_GL_BLEND = 0x0BE2
_GL_ONE = 1
_GL_ONE_MINUS_SRC_ALPHA = 0x0303
_GL_CULL_FACE = 0x0B44

_NDC_Y_OFFSET = -2.0 * PREVIEW_Y_OFFSET / PREVIEW_HEIGHT

PART_NAMES = ("head", "torso", "right_arm", "left_arm", "right_leg", "left_leg", *CAPE_JOINTS)
_PART_INDEX = {name: idx for idx, name in enumerate(PART_NAMES)}
_CAPE_PART = _PART_INDEX["cape"]

_SKIN_PROG_KEY = "skin_mesh_v1"
_SHADOW_PROG_KEY = "skin_shadow_v1"

_VERTEX_SHADER = (
    f"#define SKIN_PART_COUNT {len(PART_NAMES)}\n"
    f"#define CAPE_FIRST_PART {_CAPE_PART}\n"
) + """
attribute vec3 a_pos;
attribute vec3 a_normal;
attribute vec2 a_uv;
attribute float a_shade;
attribute float a_part;

uniform mat4 u_part_mats[SKIN_PART_COUNT];
uniform float u_cy;
uniform float u_sy;
uniform float u_cp;
uniform float u_sp;
uniform vec2 u_scale;
uniform float u_y_offset;

varying vec2 v_uv;
varying float v_light;
varying float v_cape;

vec3 rotate_cam(vec3 p) {
    float rx = p.x * u_cy + p.z * u_sy;
    float rz = -p.x * u_sy + p.z * u_cy;
    float ry = p.y * u_cp - rz * u_sp;
    float fz = p.y * u_sp + rz * u_cp;
    return vec3(rx, ry, fz);
}

void main() {
    int part = int(a_part + 0.5);
    mat4 pmat = u_part_mats[part];
    vec3 world_pos = (pmat * vec4(a_pos, 1.0)).xyz;
    vec3 world_norm = (pmat * vec4(a_normal, 0.0)).xyz;
    v_cape = part >= CAPE_FIRST_PART ? 1.0 : 0.0;
    if (v_cape > 0.5 && a_normal.z != 0.0) {
        // Average the bend either side of the seam for smooth lighting.
        int above = part > CAPE_FIRST_PART ? part - 1 : part;
        int below = part < SKIN_PART_COUNT - 1 ? part + 1 : part;
        vec3 down = u_part_mats[below][3].xyz - u_part_mats[above][3].xyz;
        world_norm = cross(down, pmat[0].xyz) * a_normal.z;
    }
    vec3 cam_pos = rotate_cam(world_pos);
    vec3 cam_norm = normalize(rotate_cam(world_norm));
    vec3 light_dir = normalize(vec3(0.35, 0.75, 0.55));
    float diff = max(0.0, dot(cam_norm, light_dir));
    v_light = clamp((0.55 + 0.45 * diff) * a_shade, 0.40, 1.25);
    v_uv = a_uv;
    float ndc_x = cam_pos.x * u_scale.x;
    float ndc_y = cam_pos.y * u_scale.y + u_y_offset;
    float ndc_z = -cam_pos.z / 48.0;
    gl_Position = vec4(ndc_x, ndc_y, ndc_z, 1.0);
}
"""

_FRAGMENT_SHADER = """
uniform sampler2D u_tex;
varying vec2 v_uv;
varying float v_light;
varying float v_cape;

void main() {
    // The rig uses clockwise winding for the outside of each face.
    if (v_cape > 0.5 && gl_FrontFacing) {
        discard;
    }
    vec4 tex = texture2D(u_tex, v_uv);
    if (tex.a < 0.05) {
        discard;
    }
    vec3 lit = clamp(tex.rgb * v_light, 0.0, 1.0);
    gl_FragColor = vec4(lit * tex.a, tex.a);
}
"""

_SHADOW_VERTEX_SHADER = """
attribute vec2 a_pos;
attribute vec2 a_uv;
varying vec2 v_uv;
void main() {
    v_uv = a_uv;
    gl_Position = vec4(a_pos, 0.85, 1.0);
}
"""

_SHADOW_FRAGMENT_SHADER = """
varying vec2 v_uv;
void main() {
    float d = length(v_uv * 2.0 - 1.0);
    float alpha = (1.0 - smoothstep(0.15, 1.0, d)) * 0.18;
    gl_FragColor = vec4(0.0, 0.0, 0.0, alpha);
}
"""


@dataclass(frozen=True)
class SkinRenderPayload:
    """Frame parameters submitted to SkinGLScene."""

    yaw: float
    pitch: float
    faces: list | None
    part_poses: SkinPose | None = None
    width: int = FRAME_WIDTH
    height: int = FRAME_HEIGHT


def _pack_skin_atlas(faces: list) -> tuple[QImage, bytes, int, int]:
    """Pack face textures into one RGBA atlas and build interleaved vertex arrays."""
    if not faces:
        return QImage(), b"", 0, 0

    pad = 1
    atlas_w = 256
    x, y, row_h = pad, pad, 0
    placements = []
    for face in faces:
        tex: Image.Image = face[2]
        fw, fh = tex.size
        if x + fw + pad > atlas_w:
            x = pad
            y += row_h + pad
            row_h = 0
        placements.append((x, y, fw, fh))
        x += fw + pad
        row_h = max(row_h, fh)

    atlas_h = max(32, 1 << (y + row_h + pad - 1).bit_length())
    atlas_img = Image.new("RGBA", (atlas_w, atlas_h), (0, 0, 0, 0))
    for face, (px, py, _fw, _fh) in zip(faces, placements):
        tex = face[2]
        if tex.mode != "RGBA":
            tex = tex.convert("RGBA")
        atlas_img.paste(tex, (px, py))

    qimage = QImage(
        atlas_img.tobytes(),
        atlas_w,
        atlas_h,
        atlas_w * 4,
        QImage.Format.Format_RGBA8888,
    ).copy()

    base_floats: list[float] = []
    overlay_floats: list[float] = []
    face_shades = {"top": 1.15, "bottom": 0.60, "left": 0.88, "right": 0.88}

    for (points, normal, _tex, face_name, is_overlay, part_name), (px, py, fw, fh) in zip(faces, placements):
        is_cape = part_name == "cape"
        u0 = px / atlas_w
        u1 = (px + fw) / atlas_w
        shade = face_shades.get(face_name, 1.0)
        nx, ny, nz = normal
        target = overlay_floats if is_overlay else base_floats
        bands = cape_face_bands(points, CAPE_BAND_HEIGHT) if is_cape and not ny else ((points, 0, fh),)
        for band, top, bottom in bands:
            # Adjacent cape quads share UVs on the same atlas rectangle.
            v0, v1 = (py + top) / atlas_h, (py + bottom) / atlas_h
            uvs = ((u0, v0), (u1, v0), (u1, v1), (u0, v1))
            for idx in (0, 1, 2, 0, 2, 3):
                point = band[idx]
                joint, (vx, vy, vz) = cape_joint_vertex(point) if is_cape else (part_name, point)
                part_id = float(_PART_INDEX.get(joint, 1))
                u, v = uvs[idx]
                target.extend((vx, vy, vz, nx, ny, nz, u, v, shade, part_id))

    base_count = len(base_floats) // 10
    overlay_count = len(overlay_floats) // 10
    combined = array.array("f", base_floats + overlay_floats)
    return qimage, combined.tobytes(), base_count, overlay_count


def _build_part_matrices(part_poses: SkinPose | None) -> list[QMatrix4x4]:
    matrices: list[QMatrix4x4] = []
    names = PART_NAMES
    if part_poses is not None and "cape" not in part_poses:
        names = PART_NAMES[:_CAPE_PART]
    for index, name in enumerate(names):
        values = part_poses.get(name) if part_poses is not None else None
        if values is None and index > _CAPE_PART:
            mat = QMatrix4x4(matrices[_CAPE_PART])
            mat.translate(0.0, -(index - _CAPE_PART) * CAPE_BAND_HEIGHT, 0.0)
        else:
            mat = QMatrix4x4()
            if values is not None:
                tx, ty, tz, rx, ry, rz = values
                mat.translate(tx, ty, tz)
                if ry:
                    mat.rotate(ry, 0.0, 1.0, 0.0)
                if rx:
                    mat.rotate(rx, 1.0, 0.0, 0.0)
                if rz:
                    mat.rotate(rz, 0.0, 0.0, 1.0)
        matrices.append(mat)
    return matrices


class SkinGLScene(GLScene):
    """Per-widget Minecraft skin mesh and texture state inside the shared GL context."""

    def __init__(self) -> None:
        self._vbo: QOpenGLBuffer | None = None
        self._shadow_vbo: QOpenGLBuffer | None = None
        self._texture: QOpenGLTexture | None = None
        self._base_count = 0
        self._overlay_count = 0

    def _ensure_shadow_vbo(self) -> QOpenGLBuffer | None:
        if self._shadow_vbo is not None:
            return self._shadow_vbo
        sw = 68.0 / PREVIEW_WIDTH
        sh = 16.0 / PREVIEW_HEIGHT
        sy = (2.0 * PREVIEW_SCALE) / PREVIEW_HEIGHT
        cy_shadow = _NDC_Y_OFFSET - 16.0 * sy
        shadow_quad = array.array(
            "f",
            [
                -sw, cy_shadow - sh, 0.0, 0.0,
                sw, cy_shadow - sh, 1.0, 0.0,
                sw, cy_shadow + sh, 1.0, 1.0,
                -sw, cy_shadow - sh, 0.0, 0.0,
                sw, cy_shadow + sh, 1.0, 1.0,
                -sw, cy_shadow + sh, 0.0, 1.0,
            ],
        ).tobytes()
        svbo = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
        if svbo.create() and svbo.bind():
            svbo.allocate(shadow_quad, len(shadow_quad))
            svbo.release()
            self._shadow_vbo = svbo
        return self._shadow_vbo

    def _set_mesh(self, atlas_img: QImage, vbytes: bytes, base_count: int, overlay_count: int) -> bool:
        if atlas_img.isNull() or not vbytes:
            return False
        if self._texture is not None:
            self._texture.destroy()
            self._texture = None
        tex = QOpenGLTexture(atlas_img, QOpenGLTexture.MipMapGeneration.DontGenerateMipMaps)
        self._texture = tex
        if not tex.isCreated():
            return False
        tex.setMinificationFilter(QOpenGLTexture.Filter.Nearest)
        tex.setMagnificationFilter(QOpenGLTexture.Filter.Nearest)
        tex.setWrapMode(QOpenGLTexture.WrapMode.ClampToEdge)
        if self._vbo is None:
            self._vbo = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
            if not self._vbo.create():
                return False
        if not self._vbo.bind():
            return False
        self._vbo.allocate(vbytes, len(vbytes))
        self._vbo.release()
        self._base_count = base_count
        self._overlay_count = overlay_count
        return True

    def render(self, ctx: GLRenderContext, payload: SkinRenderPayload) -> QImage | None:
        if payload.faces is not None:
            if not self._set_mesh(*_pack_skin_atlas(payload.faces)):
                return None

        if self._texture is None or self._vbo is None or (self._base_count + self._overlay_count) == 0:
            return None

        prog = ctx.get_program(_SKIN_PROG_KEY, _VERTEX_SHADER, _FRAGMENT_SHADER)
        if prog is None:
            return None

        width = max(1, payload.width)
        height = max(1, payload.height)
        fbo = ctx.acquire_fbo(width, height, depth=True)
        if fbo is None:
            return None

        try:
            gl = ctx.gl
            if not fbo.bind():
                return None
            gl.glViewport(0, 0, width, height)
            gl.glClearColor(0.0, 0.0, 0.0, 0.0)
            gl.glDepthMask(True)
            gl.glClear(_GL_COLOR_BUFFER_BIT | _GL_DEPTH_BUFFER_BIT)

            sprog = ctx.get_program(_SHADOW_PROG_KEY, _SHADOW_VERTEX_SHADER, _SHADOW_FRAGMENT_SHADER)
            svbo = self._ensure_shadow_vbo()
            if sprog is not None and svbo is not None:
                gl.glDisable(_GL_DEPTH_TEST)
                gl.glEnable(_GL_BLEND)
                gl.glBlendFunc(_GL_ONE, _GL_ONE_MINUS_SRC_ALPHA)
                sprog.bind()
                svbo.bind()
                loc_pos = sprog.attributeLocation("a_pos")
                loc_uv = sprog.attributeLocation("a_uv")
                sprog.enableAttributeArray(loc_pos)
                sprog.enableAttributeArray(loc_uv)
                sprog.setAttributeBuffer(loc_pos, 0x1406, 0, 2, 16)
                sprog.setAttributeBuffer(loc_uv, 0x1406, 8, 2, 16)
                gl.glDrawArrays(_GL_TRIANGLES, 0, 6)
                sprog.disableAttributeArray(loc_pos)
                sprog.disableAttributeArray(loc_uv)
                svbo.release()
                sprog.release()

            gl.glEnable(_GL_DEPTH_TEST)
            gl.glDisable(_GL_CULL_FACE)

            yaw_rad = math.radians(payload.yaw)
            pitch_rad = math.radians(payload.pitch)
            sx = (2.0 * PREVIEW_SCALE) / PREVIEW_WIDTH
            sy = (2.0 * PREVIEW_SCALE) / PREVIEW_HEIGHT

            if not prog.bind() or not self._vbo.bind():
                prog.release()
                return None
            self._texture.bind(0)
            prog.setUniformValue("u_tex", 0)
            for idx, mat in enumerate(_build_part_matrices(payload.part_poses)):
                prog.setUniformValue(f"u_part_mats[{idx}]", mat)
            prog.setUniformValue("u_cy", math.cos(yaw_rad))
            prog.setUniformValue("u_sy", math.sin(yaw_rad))
            prog.setUniformValue("u_cp", math.cos(pitch_rad))
            prog.setUniformValue("u_sp", math.sin(pitch_rad))
            prog.setUniformValue("u_scale", sx, sy)
            prog.setUniformValue("u_y_offset", _NDC_Y_OFFSET)

            stride = 10 * 4
            a_pos = prog.attributeLocation("a_pos")
            a_norm = prog.attributeLocation("a_normal")
            a_uv = prog.attributeLocation("a_uv")
            a_shade = prog.attributeLocation("a_shade")
            a_part = prog.attributeLocation("a_part")
            for loc, offset, size in (
                (a_pos, 0, 3),
                (a_norm, 12, 3),
                (a_uv, 24, 2),
                (a_shade, 32, 1),
                (a_part, 36, 1),
            ):
                prog.enableAttributeArray(loc)
                prog.setAttributeBuffer(loc, 0x1406, offset, size, stride)

            if self._base_count > 0:
                gl.glDisable(_GL_BLEND)
                gl.glDrawArrays(_GL_TRIANGLES, 0, self._base_count)

            if self._overlay_count > 0:
                gl.glEnable(_GL_BLEND)
                gl.glBlendFunc(_GL_ONE, _GL_ONE_MINUS_SRC_ALPHA)
                gl.glDrawArrays(_GL_TRIANGLES, self._base_count, self._overlay_count)

            for loc in (a_pos, a_norm, a_uv, a_shade, a_part):
                prog.disableAttributeArray(loc)
            self._vbo.release()
            self._texture.release()
            prog.release()

            return fbo.toImage()
        finally:
            fbo.release()
            ctx.release_fbo(fbo)

    def cleanup(self, ctx: GLRenderContext) -> None:
        if self._texture is not None:
            self._texture.destroy()
            self._texture = None
        if self._vbo is not None:
            self._vbo.destroy()
            self._vbo = None
        if self._shadow_vbo is not None:
            self._shadow_vbo.destroy()
            self._shadow_vbo = None
