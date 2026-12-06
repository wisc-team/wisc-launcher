"""Offscreen OpenGL renderer for the Skins preview helper process."""

from __future__ import annotations

import array
import atexit
import math

from PIL import Image
from PyQt6.QtGui import QGuiApplication, QImage, QMatrix4x4, QOffscreenSurface, QOpenGLContext, QSurfaceFormat
from PyQt6.QtOpenGL import (
    QOpenGLBuffer,
    QOpenGLFramebufferObject,
    QOpenGLFramebufferObjectFormat,
    QOpenGLFunctions_2_0,
    QOpenGLShader,
    QOpenGLShaderProgram,
    QOpenGLTexture,
    QOpenGLVersionFunctionsFactory,
    QOpenGLVersionProfile,
)

PREVIEW_WIDTH = 300
PREVIEW_HEIGHT = 400
PREVIEW_SCALE = 9.8
PREVIEW_Y_OFFSET = 8.0
FRAME_WIDTH = PREVIEW_WIDTH * 3 // 2
FRAME_HEIGHT = PREVIEW_HEIGHT * 3 // 2
FRAME_FORMAT = QImage.Format.Format_ARGB32_Premultiplied

_GL_TRIANGLES = 0x0004
_GL_COLOR_BUFFER_BIT = 0x4000
_GL_DEPTH_BUFFER_BIT = 0x0100
_GL_DEPTH_TEST = 0x0B71
_GL_BLEND = 0x0BE2
_GL_ONE = 1
_GL_ONE_MINUS_SRC_ALPHA = 0x0303
_GL_CULL_FACE = 0x0B44

_FBO_SCALE = PREVIEW_SCALE * 1.5
_NDC_Y_OFFSET = -2.0 * PREVIEW_Y_OFFSET / PREVIEW_HEIGHT

PART_NAMES = ("head", "torso", "right_arm", "left_arm", "right_leg", "left_leg", "cape")
_PART_INDEX = {name: idx for idx, name in enumerate(PART_NAMES)}

_VERTEX_SHADER = """
attribute vec3 a_pos;
attribute vec3 a_normal;
attribute vec2 a_uv;
attribute float a_shade;
attribute float a_part;

uniform mat4 u_part_mats[7];
uniform float u_cy;
uniform float u_sy;
uniform float u_cp;
uniform float u_sp;
uniform vec2 u_scale;
uniform float u_y_offset;

varying vec2 v_uv;
varying float v_light;

vec3 rotate_cam(vec3 p) {
    float rx = p.x * u_cy + p.z * u_sy;
    float rz = -p.x * u_sy + p.z * u_cy;
    float ry = p.y * u_cp - rz * u_sp;
    float fz = p.y * u_sp + rz * u_cp;
    return vec3(rx, ry, fz);
}

void main() {
    mat4 pmat = u_part_mats[int(a_part + 0.5)];
    vec3 world_pos = (pmat * vec4(a_pos, 1.0)).xyz;
    vec3 world_norm = (pmat * vec4(a_normal, 0.0)).xyz;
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

void main() {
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
        u0 = px / atlas_w
        v0 = py / atlas_h
        u1 = (px + fw) / atlas_w
        v1 = (py + fh) / atlas_h
        uvs = ((u0, v0), (u1, v0), (u1, v1), (u0, v1))
        shade = face_shades.get(face_name, 1.0)
        part_id = float(_PART_INDEX.get(part_name, 1))
        nx, ny, nz = normal
        target = overlay_floats if is_overlay else base_floats

        for idx in (0, 1, 2, 0, 2, 3):
            vx, vy, vz = points[idx]
            u, v = uvs[idx]
            target.extend((vx, vy, vz, nx, ny, nz, u, v, shade, part_id))

    base_count = len(base_floats) // 10
    overlay_count = len(overlay_floats) // 10
    combined = array.array("f", base_floats + overlay_floats)
    return qimage, combined.tobytes(), base_count, overlay_count


def _build_part_matrices(part_poses: dict[str, tuple[float, float, float, float, float, float]] | None) -> list[QMatrix4x4]:
    matrices: list[QMatrix4x4] = []
    for name in PART_NAMES:
        mat = QMatrix4x4()
        if part_poses and name in part_poses:
            tx, ty, tz, rx, ry, rz = part_poses[name]
            mat.translate(tx, ty, tz)
            if ry:
                mat.rotate(ry, 0.0, 1.0, 0.0)
            if rx:
                mat.rotate(rx, 1.0, 0.0, 0.0)
            if rz:
                mat.rotate(rz, 0.0, 0.0, 1.0)
        matrices.append(mat)
    return matrices


class _OffscreenGLRenderer:
    """Keep the context, surface, shaders, and uploaded mesh in one process."""

    def __init__(self) -> None:
        self._surface: QOffscreenSurface | None = None
        self._context: QOpenGLContext | None = None
        self._fbo: QOpenGLFramebufferObject | None = None
        self._gl: QOpenGLFunctions_2_0 | None = None
        self._program: QOpenGLShaderProgram | None = None
        self._shadow_program: QOpenGLShaderProgram | None = None
        self._vbo: QOpenGLBuffer | None = None
        self._shadow_vbo: QOpenGLBuffer | None = None
        self._texture: QOpenGLTexture | None = None
        self._base_count = 0
        self._overlay_count = 0

    def initialize(self) -> bool:
        fmt = QSurfaceFormat()
        fmt.setAlphaBufferSize(8)
        fmt.setDepthBufferSize(24)

        context = QOpenGLContext()
        context.setFormat(fmt)
        if not context.create():
            return False

        surface = QOffscreenSurface()
        surface.setFormat(context.format())
        surface.create()
        if not surface.isValid() or not context.makeCurrent(surface):
            surface.destroy()
            return False

        self._surface = surface
        self._context = context

        profile = QOpenGLVersionProfile()
        profile.setVersion(2, 0)
        gl = QOpenGLVersionFunctionsFactory.get(profile, context)
        if gl is None or not gl.initializeOpenGLFunctions():
            self.cleanup()
            return False
        self._gl = gl

        fbo_fmt = QOpenGLFramebufferObjectFormat()
        fbo_fmt.setAttachment(QOpenGLFramebufferObject.Attachment.Depth)
        fbo = QOpenGLFramebufferObject(FRAME_WIDTH, FRAME_HEIGHT, fbo_fmt)
        if not fbo.isValid():
            self.cleanup()
            return False
        self._fbo = fbo

        prog = QOpenGLShaderProgram()
        if (
            not prog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Vertex, _VERTEX_SHADER)
            or not prog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Fragment, _FRAGMENT_SHADER)
            or not prog.link()
        ):
            self.cleanup()
            return False
        self._program = prog

        sprog = QOpenGLShaderProgram()
        if (
            sprog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Vertex, _SHADOW_VERTEX_SHADER)
            and sprog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Fragment, _SHADOW_FRAGMENT_SHADER)
            and sprog.link()
        ):
            self._shadow_program = sprog
            sw = (84.0 * 1.5) / FRAME_WIDTH
            sh = (20.0 * 1.5) / FRAME_HEIGHT
            sy = (2.0 * _FBO_SCALE) / FRAME_HEIGHT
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

        context.doneCurrent()
        return True

    def set_mesh(self, atlas_img: QImage, vbytes: bytes, base_count: int, overlay_count: int) -> bool:
        assert self._context is not None and self._surface is not None
        if not self._context.makeCurrent(self._surface):
            return False

        try:
            if atlas_img.isNull() or not vbytes:
                return False
            if self._texture is not None:
                self._texture.destroy()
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
        finally:
            self._context.doneCurrent()

    def render_image(
        self,
        yaw: float,
        pitch: float,
        part_poses: dict[str, tuple[float, float, float, float, float, float]] | None = None,
    ) -> QImage | None:
        assert self._context is not None and self._surface is not None
        if self._texture is None or self._vbo is None or (self._base_count + self._overlay_count) == 0:
            return None
        if not self._context.makeCurrent(self._surface):
            return None

        try:
            return self._draw_frame(yaw, pitch, part_poses)
        finally:
            self._context.doneCurrent()

    def _draw_frame(
        self,
        yaw: float,
        pitch: float,
        part_poses: dict[str, tuple[float, float, float, float, float, float]] | None = None,
    ) -> QImage | None:
        assert self._fbo is not None and self._gl is not None and self._program is not None
        assert self._texture is not None and self._vbo is not None
        gl = self._gl
        if not self._fbo.bind():
            return None
        gl.glViewport(0, 0, FRAME_WIDTH, FRAME_HEIGHT)
        gl.glClearColor(0.0, 0.0, 0.0, 0.0)
        gl.glClear(_GL_COLOR_BUFFER_BIT | _GL_DEPTH_BUFFER_BIT)

        if self._shadow_program is not None and self._shadow_vbo is not None:
            gl.glDisable(_GL_DEPTH_TEST)
            gl.glEnable(_GL_BLEND)
            gl.glBlendFunc(_GL_ONE, _GL_ONE_MINUS_SRC_ALPHA)
            self._shadow_program.bind()
            self._shadow_vbo.bind()
            loc_pos = self._shadow_program.attributeLocation("a_pos")
            loc_uv = self._shadow_program.attributeLocation("a_uv")
            self._shadow_program.enableAttributeArray(loc_pos)
            self._shadow_program.enableAttributeArray(loc_uv)
            self._shadow_program.setAttributeBuffer(loc_pos, 0x1406, 0, 2, 16)
            self._shadow_program.setAttributeBuffer(loc_uv, 0x1406, 8, 2, 16)
            gl.glDrawArrays(_GL_TRIANGLES, 0, 6)
            self._shadow_program.disableAttributeArray(loc_pos)
            self._shadow_program.disableAttributeArray(loc_uv)
            self._shadow_vbo.release()
            self._shadow_program.release()

        gl.glEnable(_GL_DEPTH_TEST)
        gl.glDisable(_GL_CULL_FACE)
        gl.glDepthMask(True)

        yaw_rad = math.radians(yaw)
        pitch_rad = math.radians(pitch)
        sx = (2.0 * _FBO_SCALE) / FRAME_WIDTH
        sy = (2.0 * _FBO_SCALE) / FRAME_HEIGHT

        prog = self._program
        if not prog.bind() or not self._vbo.bind():
            return None
        self._texture.bind(0)
        prog.setUniformValue("u_tex", 0)
        for idx, mat in enumerate(_build_part_matrices(part_poses)):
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

        image = self._fbo.toImage()
        self._fbo.release()
        return image

    def cleanup(self) -> None:
        if self._context is not None and self._surface is not None:
            if self._context.makeCurrent(self._surface):
                if self._texture is not None:
                    self._texture.destroy()
                    self._texture = None
                if self._vbo is not None:
                    self._vbo.destroy()
                    self._vbo = None
                if self._shadow_vbo is not None:
                    self._shadow_vbo.destroy()
                    self._shadow_vbo = None
                self._fbo = None
                self._program = None
                self._shadow_program = None
                self._context.doneCurrent()
        if self._surface is not None:
            self._surface.destroy()
            self._surface = None
        self._context = None
        self._gl = None


_worker_app: QGuiApplication | None = None
_worker_renderer: _OffscreenGLRenderer | None = None


def initialize() -> bool:
    """Start Qt and the OpenGL context on the helper process's main thread."""
    global _worker_app, _worker_renderer
    _worker_app = QGuiApplication(["Wisc skin preview"])
    _worker_renderer = _OffscreenGLRenderer()
    atexit.register(_worker_renderer.cleanup)
    return _worker_renderer.initialize()


def render_frame(
    yaw: float,
    pitch: float,
    faces: list | None,
    part_poses: dict[str, tuple[float, float, float, float, float, float]] | None = None,
) -> bytes | None:
    """Upload changed geometry and return pixels ready to composite in the launcher."""
    renderer = _worker_renderer
    assert renderer is not None
    if faces is not None and not renderer.set_mesh(*_pack_skin_atlas(faces)):
        return None
    image = renderer.render_image(yaw, pitch, part_poses)
    if image is None or image.isNull():
        return None
    image = image.convertToFormat(FRAME_FORMAT)
    return image.constBits().asstring(image.sizeInBytes())


