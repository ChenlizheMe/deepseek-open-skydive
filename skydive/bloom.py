"""Offscreen GL bloom for the island's emissive layer. All GPU work runs on Qt's GUI thread."""

import sys
from collections import OrderedDict

from PySide6.QtCore import QThread
from PySide6.QtGui import (
    QGuiApplication,
    QImage,
    QOffscreenSurface,
    QOpenGLContext,
    QSurfaceFormat,
)
from PySide6.QtOpenGL import (
    QOpenGLFramebufferObject,
    QOpenGLFramebufferObjectFormat,
    QOpenGLShader,
    QOpenGLShaderProgram,
    QOpenGLVertexArrayObject,
)

TEXTURE_2D = 0x0DE1
TEXTURE0 = 0x84C0
RGBA = 0x1908
RGBA16F = 0x881A
UNSIGNED_BYTE = 0x1401
TRIANGLES = 0x0004
LINEAR = 0x2601
CLAMP_TO_EDGE = 0x812F
MIN_FILTER, MAG_FILTER = 0x2801, 0x2800
WRAP_S, WRAP_T = 0x2802, 0x2803

# A single triangle avoids the seam between two quads. Texture rows stay in
# QImage order from upload through readback, including the asymmetric rim.
VERTEX = """#version 330 core
out vec2 uv;
void main() {
    vec2 corner = vec2((gl_VertexID << 1) & 2, gl_VertexID & 2);
    uv = corner;
    gl_Position = vec4(corner * 2.0 - 1.0, 0.0, 1.0);
}
"""

HEADER = """#version 330 core
in vec2 uv;
out vec4 result;
uniform sampler2D source;
"""

# Extract on a half-resolution grid. We threshold the premultiplied peak,
# so transparent strokes and antialiased edges contribute proportionally.
BRIGHT = (
    HEADER
    + """
void main() {
    vec4 light = texture(source, uv);
    float peak = max(max(light.r,light.g),light.b);
    vec3 tint = light.rgb / max(peak, 0.001);
    // Decode chroma before scattering. Keep subpixel coverage linear and
    // carry overbright energy through both kernels without clipping to UNORM.
    float radiance = 4.0 * peak * smoothstep(0.04, 0.32, peak);
    result = vec4(tint * tint, 1.0) * radiance;
}
"""
)

# Bilinear taps approximate a nine-sample Gaussian in five texture reads.
BLUR = (
    HEADER
    + """
uniform vec2 stepUV;
void main() {
    vec4 sum = texture(source, uv) * 0.227027;
    vec2 a = stepUV * 1.384615;
    vec2 b = stepUV * 3.230769;
    sum += (texture(source,uv+a) + texture(source,uv-a)) * 0.316216;
    sum += (texture(source,uv+b) + texture(source,uv-b)) * 0.070270;
    result = sum;
}
"""
)

COMPOSITE = (
    HEADER
    + """
uniform sampler2D nearGlow;
uniform sampler2D farGlow;
uniform float energy;
uniform bool haloOnly;
void main() {
    vec4 base = texture(source,uv);
    vec4 tight = texture(nearGlow,uv);
    vec4 halo = tight * 0.48 + texture(farGlow,uv) * 0.62;
    vec2 edge = min(uv,1.0-uv) * vec2(textureSize(source,0));
    vec2 fadeXY = smoothstep(vec2(1.0), vec2(16.0), edge);
    float fade = fadeXY.x * fadeXY.y;
    float exposure = mix(0.38, 1.16, energy);
    float alpha = 0.90 * (1.0 - exp(-halo.a * exposure)) * fade;
    vec3 tint = clamp(halo.rgb / max(halo.a, 0.0001), 0.0, 1.0);
    // A broad wash stays colored. Only compact, intense highlights reach white.
    float shoulder = smoothstep(0.32, 1.88, tight.a * exposure);
    vec3 glow = sqrt(mix(tint, vec3(1.0), shoulder)) * alpha;
    vec4 bloom = vec4(glow, alpha);
    result = haloOnly ? bloom : base + bloom * (1.0 - base.a);
}
"""
)


class Bloom:
    def __init__(self):
        self.context = QOpenGLContext()
        fmt = QSurfaceFormat()
        fmt.setRenderableType(QSurfaceFormat.RenderableType.OpenGL)
        fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
        fmt.setVersion(*((4, 1) if sys.platform == "darwin" else (3, 3)))
        self.context.setFormat(fmt)
        if not self.context.create() or self.context.isOpenGLES():
            raise RuntimeError("OpenGL 3.3 unavailable")
        self.surface = QOffscreenSurface()
        self.surface.setFormat(self.context.format())
        self.surface.create()
        self.buffers = OrderedDict()
        self.activate()
        try:
            self.gl = self.context.functions()
            self.renderer = self.gl.glGetString(0x1F01)
            self.vao = QOpenGLVertexArrayObject()
            if not self.vao.create():
                raise RuntimeError("GL vertex array unavailable")
            self.extract = self.program(BRIGHT)
            self.blur = self.program(BLUR)
            self.combine = self.program(COMPOSITE)
            self.distance = self.blur.uniformLocation("stepUV")
            self.energy = self.combine.uniformLocation("energy")
            self.halo_only = self.combine.uniformLocation("haloOnly")
            self.combine.bind()
            self.gl.glUniform1i(self.combine.uniformLocation("nearGlow"), 1)
            self.gl.glUniform1i(self.combine.uniformLocation("farGlow"), 2)
        finally:
            self.context.doneCurrent()

    def activate(self):
        if not self.surface.isValid() or not self.context.makeCurrent(self.surface):
            raise RuntimeError("Cannot activate offscreen GL")

    @staticmethod
    def program(fragment):
        program = QOpenGLShaderProgram()
        for stage, source in ((QOpenGLShader.Vertex, VERTEX), (QOpenGLShader.Fragment, fragment)):
            if not program.addShaderFromSourceCode(stage, source):
                raise RuntimeError(program.log())
        if not program.link():
            raise RuntimeError(program.log())
        return program

    def allocate(self, width, height):
        # Keep both islands resident when they draw in alternating order.
        key = (width, height)
        if key in self.buffers:
            self.buffers.move_to_end(key)
            return self.buffers[key]
        targets = []
        self.gl.glActiveTexture(TEXTURE0)
        # Upload and Qt readback use 8-bit surfaces. All intermediate radiance
        # lives in floating-point textures, including the horizontal scratch pass.
        hdr = QOpenGLFramebufferObjectFormat()
        hdr.setInternalTextureFormat(RGBA16F)
        for scale in (1, 1, 2, 2, 2):
            if scale == 1:
                target = QOpenGLFramebufferObject(width, height)
            else:
                target = QOpenGLFramebufferObject(max(1, width // 2), max(1, height // 2), hdr)
            if not target.isValid():
                raise RuntimeError("Invalid GL framebuffer")
            self.gl.glBindTexture(TEXTURE_2D, target.texture())
            for parameter in (MIN_FILTER, MAG_FILTER):
                self.gl.glTexParameteri(TEXTURE_2D, parameter, LINEAR)
            for parameter in (WRAP_S, WRAP_T):
                self.gl.glTexParameteri(TEXTURE_2D, parameter, CLAMP_TO_EDGE)
            targets.append(target)
        self.buffers[key] = targets
        if len(self.buffers) > 3:
            self.buffers.popitem(last=False)
        return targets

    def draw(self, destination, *sources):
        if not destination.bind():
            raise RuntimeError("Cannot bind bloom buffer")
        self.gl.glViewport(0, 0, destination.width(), destination.height())
        for unit, source in enumerate(sources):
            self.gl.glActiveTexture(TEXTURE0 + unit)
            self.gl.glBindTexture(TEXTURE_2D, source.texture())
        self.gl.glDrawArrays(TRIANGLES, 0, 3)

    def filter(self, source, temp, target, radius):
        self.gl.glUniform2f(self.distance, radius / source.width(), 0.0)
        self.draw(temp, source)
        self.gl.glUniform2f(self.distance, 0.0, radius / source.height())
        self.draw(target, temp)

    def render(self, emission, energy, halo_only):
        self.activate()
        try:
            width, height = emission.width(), emission.height()
            original, output, wide, temp, near = self.allocate(width, height)
            self.vao.bind()
            self.gl.glActiveTexture(TEXTURE0)
            self.gl.glBindTexture(TEXTURE_2D, original.texture())
            pixels = emission.convertToFormat(QImage.Format.Format_RGBA8888_Premultiplied)
            self.gl.glTexSubImage2D(
                TEXTURE_2D, 0, 0, 0, width, height, RGBA, UNSIGNED_BYTE, pixels.bits()
            )
            self.extract.bind()
            self.draw(wide, original)
            self.blur.bind()
            self.filter(wide, temp, near, 1.0)
            # Build the wide lobe in two steps so thin arcs stay smooth between taps.
            self.filter(near, temp, wide, 2.0)
            self.filter(wide, temp, wide, 3.65)
            self.combine.bind()
            self.gl.glUniform1f(self.energy, float(energy))
            self.gl.glUniform1i(self.halo_only, int(halo_only))
            self.draw(output, original, near, wide)
            result = output.toImage(False)
            if result.isNull() or self.gl.glGetError():
                raise RuntimeError("GL postprocessing failed")
            result.setDevicePixelRatio(emission.devicePixelRatio())
            return result
        finally:
            self.vao.release()
            self.context.doneCurrent()

    def close(self):
        if self.context.makeCurrent(self.surface):
            self.buffers.clear()
            self.vao.destroy()
            self.extract = self.blur = self.combine = None
            self.context.doneCurrent()
        self.surface.destroy()


_effect = None
_failure = ""


def shutdown():
    global _effect
    if _effect is not None:
        _effect.close()
        _effect = None


def renderer():
    return _effect.renderer if _effect else _failure


def postprocess(emission, energy, *, halo_only=False):
    """Return a premultiplied image, or signal that the widget should use its raster fallback."""
    global _effect, _failure
    app = QGuiApplication.instance()
    if _failure or app is None or QThread.currentThread() != app.thread() or emission.isNull():
        return None
    previous = QOpenGLContext.currentContext()
    surface = previous.surface() if previous else None
    try:
        if _effect is None:
            _effect = Bloom()
            app.aboutToQuit.connect(shutdown)
        return _effect.render(emission, energy, halo_only)
    except (RuntimeError, TypeError, ValueError, OverflowError) as exc:
        _failure = str(exc)
        shutdown()
        return None
    finally:
        if previous and surface:
            previous.makeCurrent(surface)
